"""Back-channel to Linear: the factory reports progress on the issue that started the ticket.

A webhook only creates the ticket (see raf.intake). From then on the requester follows the work
where they asked for it: the factory comments on the Linear issue at each step and moves the
issue's workflow state (started while it works, completed when the change is released). It never
reads approvals from Linear; the gates stay on the factory's own board.

Auth: a Linear personal API key (``RAF_LINEAR_API_KEY``), sent as the Authorization header.
"""

from __future__ import annotations

import html
import re
from typing import Any

import httpx

API = "https://api.linear.app/graphql"


class LinearError(RuntimeError):
    pass


class LinearClient:
    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None, timeout: float = 15.0):
        if not api_key:
            raise LinearError("no Linear API key")
        self._http = httpx.Client(headers={"Authorization": api_key, "Content-Type": "application/json"},
                                  timeout=timeout, transport=transport)

    def query(self, q: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            r = self._http.post(API, json={"query": q, "variables": variables or {}})
        except httpx.HTTPError as e:
            raise LinearError(f"Linear is not reachable: {e}") from e
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200 or body.get("errors"):
            msg = "; ".join(e.get("message", "") for e in body.get("errors") or []) or f"HTTP {r.status_code}"
            raise LinearError(f"Linear refused the request: {msg}")
        return body["data"]

    def comment(self, issue_id: str, body: str) -> str:
        d = self.query("mutation($i: CommentCreateInput!) { commentCreate(input: $i) { success comment { id } } }",
                       {"i": {"issueId": issue_id, "body": body}})
        if not d["commentCreate"]["success"]:
            raise LinearError("Linear did not store the comment")
        return d["commentCreate"]["comment"]["id"]

    def move(self, issue_id: str, state_type: str) -> str | None:
        """Move the issue to its team's first workflow state of this type ('started', 'completed')."""
        d = self.query("query($id: String!) { issue(id: $id) { state { type } team { states { nodes { id name type position } } } } }",
                       {"id": issue_id})
        issue = d["issue"]
        if issue["state"]["type"] == state_type:
            return None
        states = sorted((s for s in issue["team"]["states"]["nodes"] if s["type"] == state_type), key=lambda s: s["position"])
        if not states:
            return None
        self.query("mutation($id: String!, $s: String!) { issueUpdate(id: $id, input: {stateId: $s}) { success } }",
                   {"id": issue_id, "s": states[0]["id"]})
        return states[0]["name"]


# ---------------------------------------------------------------- what the factory says on the issue
def _section(body: str, label: str) -> str:
    m = re.search(rf"<b>{re.escape(label)}[.:]?</b>\s*(.*?)</p>", body, re.S)
    return html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""


def _items(body: str) -> list[str]:
    return [html.unescape(re.sub(r"<[^>]+>", "", x)).strip() for x in re.findall(r"<li>(.*?)</li>", body, re.S)]


def status_comment(status: str, ticket_id: str, updates: list[str], labels: Any, extra: dict[str, Any]) -> str | None:
    """Markdown for the Linear issue when the ticket reaches ``status``; None when nothing is worth saying.

    ``updates`` are the factory's board posts, newest first (HTML from raf.orchestrator.render)."""
    last = updates[0] if updates else ""
    sysname = extra.get("system", "SAP")
    if status in (labels.new, labels.diagnosing):
        return (f"**Role & Auth Factory** picked this up as ticket #{ticket_id}. Five agents are reading it and "
                f"checking your roles and failed authorization checks in {sysname}. Nothing changes in SAP without a "
                "person's approval.")
    if status == labels.awaiting_approval:
        plain = _section(last, "In plain words") or _section(last, "Diagnosis")
        change = _section(last, "Change")
        tests = [i for i in _items(last) if i.startswith(("must pass", "must fail"))]
        lines = ["**Diagnosis ready** (waiting for an approver: gate 1)", "", plain]
        if change:
            lines += ["", f"**Proposed change:** {change}"]
        if tests:
            lines += ["", "**Tests after the change:**", *[f"- {t}" for t in tests]]
        return "\n".join(lines)
    if status == labels.awaiting_release:
        tests = [i for i in _items(last) if i.startswith(("PASS", "FAIL"))]
        passed = sum(t.startswith("PASS") for t in tests)
        lines = [f"**Approved and applied** by the factory in {sysname}" + (f" (approved by {extra['approver']})" if extra.get("approver") else "")]
        lines += [x for part in (_section(last, "Change applied"), _section(last, "Diff")) if part
                  for x in ("", part.replace("Diff:", "").strip())]
        if tests:
            lines += ["", f"**Tests: {passed}/{len(tests)} passed**", *[f"- {t}" for t in tests]]
        if extra.get("transport"):
            lines += ["", f"**Transport request {extra['transport']}** created with the role on it, waiting for release "
                          "approval (gate 2)."]
        return "\n".join(lines)
    if status == labels.done:
        rel = extra.get("release") or {}
        change = re.split(r"\s+Transport [A-Z0-9]{3}K\d{6}", _plain(last))[0].strip()  # the transport gets its own line
        lines = ["**Done.** " + change]
        if rel.get("trkorr"):
            tasks = ", ".join(rel.get("tasks") or [])
            lines += ["", f"Transport {rel['trkorr']}" + (f" (task {tasks})" if tasks else "")
                      + f" is released (status {rel.get('status', 'R')} in {sysname})."]
            if rel.get("export") not in (None, "ok"):
                lines += ["The import into the test and production systems follows your usual transport route."]
        lines += ["", "Please try again; reply here if anything is still blocked."]
        return "\n".join(lines)
    if status == labels.handed_over:
        return "**Handed over to a person.** " + _plain(last)
    return None


def _plain(body: str) -> str:
    """The text of a board post without its heading and tags."""
    text = body.split("</h3>", 1)[-1]
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))).strip()
