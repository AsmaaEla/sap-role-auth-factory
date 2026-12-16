"""The factory's back-channel to the Linear issue a ticket came from."""

import json

import httpx
import pytest

from raf import linear
from raf.config import StatusLabels


class FakeLinear:
    def __init__(self):
        self.comments: list[tuple[str, str]] = []
        self.state = {"type": "unstarted"}
        self.moves: list[str] = []
        self.auth: list[str] = []

    def handle(self, req: httpx.Request) -> httpx.Response:
        self.auth.append(req.headers.get("authorization", ""))
        body = json.loads(req.content)
        q, v = body["query"], body["variables"]
        if "commentCreate" in q:
            self.comments.append((v["i"]["issueId"], v["i"]["body"]))
            return httpx.Response(200, json={"data": {"commentCreate": {"success": True, "comment": {"id": "c1"}}}})
        if "issueUpdate" in q:
            self.moves.append(v["s"])
            return httpx.Response(200, json={"data": {"issueUpdate": {"success": True}}})
        if "issue(id" in q:
            states = [{"id": "s-todo", "name": "Todo", "type": "unstarted", "position": 1},
                      {"id": "s-prog", "name": "In Progress", "type": "started", "position": 2},
                      {"id": "s-review", "name": "In Review", "type": "started", "position": 3},
                      {"id": "s-done", "name": "Done", "type": "completed", "position": 4}]
            return httpx.Response(200, json={"data": {"issue": {"state": self.state, "team": {"states": {"nodes": states}}}}})
        return httpx.Response(200, json={"errors": [{"message": "unknown query"}]})


def test_client_comments_and_moves_the_issue():
    fake = FakeLinear()
    c = linear.LinearClient("lin_api_x", transport=httpx.MockTransport(fake.handle))
    c.comment("iss-1", "hello")
    assert fake.comments == [("iss-1", "hello")] and fake.auth[0] == "lin_api_x"  # personal keys: no "Bearer"
    assert c.move("iss-1", "started") == "In Progress" and fake.moves == ["s-prog"]  # first started state
    fake.state = {"type": "started"}
    assert c.move("iss-1", "started") is None  # already there
    with pytest.raises(linear.LinearError):
        c.query("query { nope }")
    with pytest.raises(linear.LinearError):
        linear.LinearClient("")


def test_status_comments_tell_the_requester_what_happened():
    L = StatusLabels()
    proposal = ('<h3>RAF proposal: gate 1</h3><p class="plain"><b>In plain words.</b> RAF_AP01 is blocked from parking '
                'in company code 1010.</p><p><b>Diagnosis.</b> RAF_AP01 fails F_BKPF_BUK ACTVT=77 BUKRS=1010 in FB60, '
                "per SAP's user trace (SUAUTHVALTRC).</p><p><b>Change.</b> Add F_BKPF_BUK to role Z_RAF_AP_CLERK in the "
                "development client.</p><ul><li>must pass: F_BKPF_BUK ACTVT=77 BUKRS=1010</li>"
                "<li>must fail: F_BKPF_BUK ACTVT=77 BUKRS=3010</li></ul>")
    msg = linear.status_comment(L.awaiting_approval, "1001", [proposal], L, {})
    assert "blocked from parking" in msg and "gate 1" in msg and "- must fail: F_BKPF_BUK ACTVT=77 BUKRS=3010" in msg
    evidence = ("<h3>RAF evidence: gate 2</h3><p><b>Change applied:</b> Add F_BKPF_BUK (change c1).</p>"
                "<p><b>Diff:</b> authorizations added F_BKPF_BUK ACTVT=77 BUKRS=1010.</p><ul><li>PASS: a expected pass</li><li>PASS: b expected fail</li></ul>")
    msg = linear.status_comment(L.awaiting_release, "1001", [evidence], L,
                                {"system": "SAP S4H client 100", "transport": "S4HK903420", "approver": "the AP lead"})
    assert "Tests: 2/2 passed" in msg and "S4HK903420" in msg and "approved by the AP lead" in msg
    assert "Add F_BKPF_BUK (change c1)" in msg and "authorizations added" in msg and "\n\n\n" not in msg
    done = ("<h3>RAF: done</h3><p>Add F_BKPF_BUK to role Z_RAF_AP_CLERK. Transport S4HK903420 released by the factory. "
            "SAP noted: Could not start transport control program tp</p>")
    msg = linear.status_comment(L.done, "1001", [done], L, {"release": {
        "trkorr": "S4HK903420", "tasks": ["S4HK903421"], "status": "R", "export": "Could not start tp"},
        "system": "SAP S4H client 100"})
    assert msg.startswith("**Done.** Add F_BKPF_BUK to role Z_RAF_AP_CLERK.\n") and "task S4HK903421" in msg
    assert "tp" not in msg.split("\n")[0] and "usual transport route" in msg
    assert linear.status_comment(L.approved, "1001", [], L, {}) is None  # in-between steps stay quiet
