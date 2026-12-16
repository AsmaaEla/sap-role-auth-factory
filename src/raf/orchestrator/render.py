"""What the consultant reads on the ticket at each step. monday.com updates accept simple HTML."""

from __future__ import annotations

import html
import json
from typing import Any

from raf.agent.base import Diagnosis
from raf.spec import AuthCheck, ChangeSpec


def _e(s: Any) -> str:
    return html.escape(str(s))


def _check(c: AuthCheck | dict) -> str:
    d = c.model_dump() if isinstance(c, AuthCheck) else c
    vals = {k: "/".join(v) if isinstance(v, list) else v for k, v in d["fields"].items()}
    return _e(d["object"] + " " + " ".join(f"{k}={v}" for k, v in vals.items()))


def proposal(diag: Diagnosis, spec: ChangeSpec, sim: dict, sod: dict, result: Any = None) -> str:
    h = spec.hash()
    others = [u for u in sim.get("affected_users", []) if u != spec.user]
    parts = ["<h3>RAF proposal: gate 1</h3>"]
    if result is not None and result.explanation:
        parts.append(f"<p class=\"plain\"><b>In plain words.</b> {_e(result.explanation)}</p>")
    review = getattr(result, "review", None)
    if review is not None:
        label = {"approve": "agrees", "revise": "has concerns", "escalate": "escalated"}[review.verdict]
        parts.append(f"<p><b>Reviewer {label}.</b> {_e(review.summary)}</p>")
        if review.concerns:
            parts.append("<ul>" + "".join(f"<li><b>Concern:</b> {_e(c)}</li>" for c in review.concerns) + "</ul>")
        if review.notes:
            parts.append("<ul>" + "".join(f"<li>{_e(n)}</li>" for n in review.notes) + "</ul>")
    parts += [
        f"<p><b>Diagnosis.</b> {_e(diag.diagnosis)}</p>",
        f"<p><b>Change.</b> {_e(spec.describe())} in {_e('the development client')}.</p>",
        f"<p><b>Users affected:</b> {len(sim.get('affected_users', []))}"
        + (f" (other users gaining access: {_e(', '.join(others))})" if others else "")
        + "</p>",
        "<p><b>SoD:</b> " + ("clean" if sod.get("clean") else _e(sod.get("new_violations"))) + "</p>",
    ]
    if sod.get("existing_violations"):
        parts.append(f"<p>Pre-existing SoD conflicts (not caused by this change): {_e(sod['existing_violations'])}</p>")
    if "role_diff" in sim:
        d = sim["role_diff"]
        parts.append(f"<p><b>Role diff.</b> Transactions added: {_e(', '.join(d['tcodes_added']) or 'none')}. "
                     f"Authorizations added: {_e('; '.join(_check(a) for a in d['authorizations_added']) or 'none')}.</p>")
    elif "access_gained" in sim:
        g = sim["access_gained"]
        parts.append(f"<p><b>Access gained with {_e(g['role'])}:</b> transactions {_e(', '.join(g['tcodes']) or 'none')}.</p>")
    tests = getattr(result, "tests", None)
    if tests is not None and tests.probes:
        blocked = sum(1 for p in tests.probes if not p.granted_after)
        parts.append(f"<p><b>Tester.</b> Tried {len(tests.probes)} ways the change could grant too much: "
                     f"{blocked} stay blocked.</p>")
        items = [f"<li><b>Finding:</b> {_e(f)}</li>" for f in tests.findings] + [f"<li>{_e(i)}</li>" for i in tests.info]
        if items:
            parts.append("<ul>" + "".join(items) + "</ul>")
    parts.append("<p><b>Tests after the change.</b></p><ul>")
    for c in spec.tests.must_pass:
        parts.append(f"<li>must pass: {_check(c)}</li>")
    for c in spec.tests.must_fail:
        parts.append(f"<li>must fail: {_check(c)}</li>")
    parts.append("</ul>")
    if diag.alternatives:
        parts.append("<p><b>Alternatives considered.</b></p><ul>")
        parts.extend(f"<li>{_e(a.option)}: {_e(a.why_not)}</li>" for a in diag.alternatives)
        parts.append("</ul>")
    if sim.get("warnings"):
        parts.append(f"<p><b>Warnings:</b> {_e('; '.join(sim['warnings']))}</p>")
    parts.append("<p>To approve, set the status to <b>Approved</b>. To send it back, set <b>Rejected</b> and add a comment.</p>")
    parts.append(f"<p><b>Proposal hash:</b> <code>{_e(h)}</code></p>")
    parts.append(f"<pre>{_e(json.dumps(spec.model_dump(mode='json', exclude_none=True), indent=2))}</pre>")
    return "\n".join(parts)


def not_auth(diag: Diagnosis) -> str:
    return f"<h3>RAF: no authorization change needed</h3><p>{_e(diag.diagnosis)}</p>"


def handover(diag: Diagnosis, extra: str = "") -> str:
    parts = [
        "<h3>RAF: handed over to a person</h3>",
        f"<p><b>Reason:</b> {_e((diag.handover_reason or 'other').replace('_', ' '))}</p>",
        f"<p>{_e(diag.diagnosis)}</p>",
    ]
    if diag.alternatives:
        parts.append("<ul>" + "".join(f"<li>{_e(a.option)}: {_e(a.why_not)}</li>" for a in diag.alternatives) + "</ul>")
    if diag.spec:
        parts.append(f"<pre>{_e(json.dumps(diag.spec.model_dump(mode='json', exclude_none=True), indent=2))}</pre>")
    if extra:
        parts.append(f"<p>{_e(extra)}</p>")
    return "\n".join(parts)


def manual_change(applied: dict, first: bool) -> str:
    if applied.get("missing") and not first:
        return ("<h3>RAF: change not found in SAP yet</h3><p>The factory read the role again and is still missing:</p><ul>"
                + "".join(f"<li>{_e(m)}</li>" for m in applied["missing"])
                + "</ul><p>Finish the steps below, then confirm again.</p><ol>"
                + "".join(f"<li>{_e(s)}</li>" for s in applied.get("steps", [])) + "</ol>")
    exp = applied.get("expected") or {}
    want = [f"transaction {t}" for t in exp.get("tcodes_added", [])] + [
        _check(a) for a in exp.get("authorizations_added", [])]
    return ("<h3>RAF: make this change in SAP</h3>"
            "<p>This SAP connection uses standard functions only, and SAP has no standard remote function to change "
            "a role's content. Make the approved change in PFCG, then confirm. The factory checks the role in SAP "
            "before running the tests.</p>"
            f"<p><b>{_e(applied.get('title', ''))}</b></p><ol>"
            + "".join(f"<li>{_e(s)}</li>" for s in applied.get("steps", [])) + "</ol>"
            + (f"<p><b>Expected in the role afterwards:</b> {_e('; '.join(want))}</p>" if want else ""))


def evidence(spec: ChangeSpec, applied: dict, tests: dict, transport: dict | None, note: str = "") -> str:
    parts = ["<h3>RAF evidence: gate 2</h3>", f"<p><b>Change applied:</b> {_e(spec.describe())} (change {_e(applied['change_id'])}).</p>"]
    diff = applied.get("diff") or {}
    if "roles_added" in diff:
        parts.append(f"<p><b>Before:</b> {_e(', '.join(a['role'] for a in applied['before']['roles']) or 'no roles')}<br>"
                     f"<b>After:</b> {_e(', '.join(a['role'] for a in applied['after']['roles']))}</p>")
    else:
        parts.append(f"<p><b>Before:</b> {len(applied['before'].get('tcodes', []))} transactions, "
                     f"{len(applied['before'].get('authorizations', []))} authorizations. "
                     f"<b>After:</b> {len(applied['after'].get('tcodes', []))} transactions, "
                     f"{len(applied['after'].get('authorizations', []))} authorizations.</p>")
        parts.append(f"<p><b>Diff:</b> transactions added {_e(', '.join(diff.get('tcodes_added', [])) or 'none')}; "
                     f"authorizations added {_e('; '.join(_check(a) for a in diff.get('authorizations_added', [])) or 'none')}.</p>")
    parts.append("<p><b>Tests.</b></p><ul>")
    for r in tests["results"]:
        parts.append(f"<li>{'PASS' if r['passed'] else 'FAIL'}: {_check(r)} expected {_e(r['expect'])}, granted={_e(r['granted'])}</li>")
    parts.append("</ul>")
    if applied.get("other_changes"):
        parts.append(f"<p><b>Also changed in the role (not part of the proposal):</b> {_e(applied['other_changes'])}</p>")
    if transport:
        roles = ", ".join(transport.get("roles") or [])
        parts.append(f"<p><b>Transport request:</b> <code>{_e(transport['transport'])}</code> (unreleased)"
                     + (f", holding role {_e(roles)} (R3TR ACGR)" if roles else "") + ". "
                     "Set the status to <b>Released</b> to approve the release; the factory then releases it in SAP.</p>")
    if note:
        parts.append(f"<p>{_e(note)}</p>")
    return "\n".join(parts)


def test_failure(spec: ChangeSpec, tests: dict, rollback: dict | None, attempt: int, final: bool) -> str:
    parts = [f"<h3>RAF: tests failed (attempt {attempt})</h3>", f"<p>{_e(spec.describe())}</p><ul>"]
    for r in tests["results"]:
        parts.append(f"<li>{'PASS' if r['passed'] else 'FAIL'}: {_check(r)} expected {_e(r['expect'])}</li>")
    parts.append("</ul>")
    parts.append(f"<p>Rolled back: {_e(bool(rollback and rollback.get('restored')))}.</p>")
    parts.append("<p>Handed over to a person.</p>" if final else "<p>Back to diagnosis.</p>")
    return "\n".join(parts)


def failure(stage: str, message: str) -> str:
    return f"<h3>RAF: {_e(stage)} stopped</h3><p>{_e(message)}</p><p>Handed over to a person.</p>"


def summary(spec: ChangeSpec | None, transport: str | None, release: dict | None = None) -> str:
    what = _e(spec.describe()) if spec else "No change"
    if release and release.get("manual"):
        tr = f" Transport {_e(transport)}: {_e(' '.join(release.get('steps', [])))}"
    elif release:
        tasks = ", ".join(release.get("tasks") or [])
        tr = (f" Transport {_e(release['trkorr'])}" + (f" (task {_e(tasks)})" if tasks else "")
              + " released by the factory after a person approved the release.")
        if release.get("export") not in (None, "", "ok"):
            tr += f" SAP noted: {_e(release['export'])}"
    else:
        tr = f" Transport {_e(transport)} released." if transport else ""
    return f"<h3>RAF: done</h3><p>{what}.{tr}</p>"
