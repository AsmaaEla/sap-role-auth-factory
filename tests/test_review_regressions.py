"""Regression tests for bypasses found in review. Each test is one finding."""

from datetime import date, timedelta

import pytest

from raf.config import Settings
from raf.tools import ToolRefused

from .conftest import APPROVER, assign_spec, propose_on_board, t01_spec

pytestmark = pytest.mark.anyio


def _payload(spec):
    return spec.model_dump(mode="json", exclude_none=True)


def _approved(board, spec, user="RAF_AP01"):
    tid = spec.ticket_id
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    return tid


async def test_hash_written_by_a_person_is_not_trusted(tools, board, sap):
    """A requester writes the hash of a hand-made wider spec and comments it; the approver approves."""
    tid = board.create_item("FB60", "", "RAF_AP01", requester="100").id
    evil = t01_spec(tid)
    evil.authorization.fields["BUKRS"] = ["1710", "2010"]
    board.act_comment(tid, f"Proposal hash: {evil.hash()}", "100")
    board._record(tid, "proposal_hash", evil.hash(), "100")
    board.approve(tid, APPROVER)
    with pytest.raises(ToolRefused, match="factory"):
        await tools.call("apply_change", spec=_payload(evil), ticket_id=tid)
    assert sap.log == []


async def test_requester_cannot_approve_own_ticket(tools, board, sap):
    tid = board.create_item("FB60", "", "RAF_AP01", requester=APPROVER).id
    spec = t01_spec(tid)
    _approved(board, spec)
    with pytest.raises(ToolRefused, match="requester"):
        await tools.call("apply_change", spec=_payload(spec), ticket_id=tid)


async def test_test_gate_uses_the_approved_spec(tools, board, sap):
    tid = board.create_item("FB60", "", "RAF_AP01").id
    spec = t01_spec(tid)
    _approved(board, spec)
    applied = await tools.call("apply_change", spec=_payload(spec), ticket_id=tid)
    cid = applied["change_id"]
    with pytest.raises(ToolRefused, match="must be the approved spec"):
        await tools.call("run_auth_test", user_id="RAF_AP01", ticket_id=tid, change_id=cid,
                         checks=[{"object": "ZZZ", "fields": {"X": "1"}, "expect": "fail"}])
    with pytest.raises(ToolRefused, match="tested for RAF_AP01"):
        await tools.call("run_auth_test", user_id="RAF_BUY01", ticket_id=tid, change_id=cid)
    with pytest.raises(ToolRefused, match="no passing test run"):
        await tools.call("create_transport", change_id=cid, description="x")
    res = await tools.call("run_auth_test", user_id="RAF_AP01", ticket_id=tid, change_id=cid)
    assert res["all_passed"] and len(res["results"]) == 2


async def test_rollback_keeps_later_changes_to_the_same_role(tools, board, sap):
    a = board.create_item("A", "", "RAF_AP01").id
    spec_a = t01_spec(a)
    _approved(board, spec_a)
    ch_a = (await tools.call("apply_change", spec=_payload(spec_a), ticket_id=a))["change_id"]

    c = board.create_item("C", "", "RAF_AP01").id
    spec_c = t01_spec(c).model_copy(deep=True)
    spec_c.authorization.fields = {"BUKRS": ["3010"], "ACTVT": ["03"]}
    spec_c.tests.must_pass[0].fields = {"ACTVT": "03", "BUKRS": "3010"}
    _approved(board, spec_c)
    await tools.call("apply_change", spec=_payload(spec_c), ticket_id=c)

    await tools.call("rollback_change", change_id=ch_a, ticket_id=a)
    bukrs = [i.fields.get("BUKRS") for i in sap.get_role("Z_RAF_AP_CLERK").authorizations if i.object == "F_BKPF_BUK"]
    assert ["3010"] in bukrs and ["1710"] not in bukrs


async def test_rollback_of_assignment_keeps_roles_granted_later(tools, board, sap):
    t1 = board.create_item("PO", "", "RAF_WH01").id
    s1 = assign_spec(t1)
    _approved(board, s1)
    ch = (await tools.call("apply_change", spec=_payload(s1), ticket_id=t1))["change_id"]
    t2 = board.create_item("MM03", "", "RAF_WH01").id
    s2 = assign_spec(t2, role="Z_RAF_MAT_DISPLAY").model_copy(deep=True)
    s2.tests.must_pass[0].fields = {"TCD": "MM03"}
    _approved(board, s2)
    await tools.call("apply_change", spec=_payload(s2), ticket_id=t2)
    await tools.call("rollback_change", change_id=ch, ticket_id=t1)
    assert {a.role for a in sap.get_user("RAF_WH01").roles} == {"Z_RAF_WAREHOUSE", "Z_RAF_MAT_DISPLAY"}


async def test_approval_cannot_be_reused_after_rollback(tools, board, sap):
    tid = board.create_item("FB60", "", "RAF_AP01").id
    spec = t01_spec(tid)
    _approved(board, spec)
    ch = (await tools.call("apply_change", spec=_payload(spec), ticket_id=tid))["change_id"]
    await tools.call("rollback_change", change_id=ch, ticket_id=tid)
    with pytest.raises(ToolRefused, match="already used"):
        await tools.call("apply_change", spec=_payload(spec), ticket_id=tid)


async def test_rollback_needs_the_ticket(tools, board):
    tid = board.create_item("FB60", "", "RAF_AP01").id
    spec = t01_spec(tid)
    _approved(board, spec)
    ch = (await tools.call("apply_change", spec=_payload(spec), ticket_id=tid))["change_id"]
    with pytest.raises(ToolRefused, match="does not belong"):
        await tools.call("rollback_change", change_id=ch, ticket_id="999")


async def test_assigning_a_role_with_critical_wildcards_is_refused(tools, board, sap):
    sap._state["roles"]["Z_RAF_TABLES"] = {
        "description": "x", "tcodes": ["SE16"],
        "authorizations": [{"object": "S_TABU_DIS", "fields": {"DICBERCLS": ["*"], "ACTVT": ["03"]}}],
    }
    tid = board.create_item("tables", "", "RAF_WH01").id
    spec = assign_spec(tid, role="Z_RAF_TABLES").model_copy(deep=True)
    spec.tests.must_pass[0].fields = {"TCD": "SE16"}
    sim = await tools.call("simulate_change", spec=_payload(spec))
    assert any("critical object" in v for v in sim["policy_violations"])
    _approved(board, spec)
    with pytest.raises(ToolRefused, match="deny list"):
        await tools.call("apply_change", spec=_payload(spec), ticket_id=tid)
    assert sap.log == []


async def test_sod_counts_future_dated_assignments(tools, board, sap):
    start = (date.today() + timedelta(days=30)).isoformat()
    sap._state["users"]["RAF_PAY01"]["roles"] = [{"role": "Z_RAF_PAYMENTS", "valid_from": start, "valid_to": "9999-12-31"}]
    tid = board.create_item("BP", "", "RAF_PAY01").id
    spec = assign_spec(tid, user="RAF_PAY01", role="Z_RAF_VENDOR_MAINT").model_copy(deep=True)
    spec.tests.must_pass[0].fields = {"TCD": "BP"}
    sod = await tools.call("check_sod", user_id="RAF_PAY01", spec=_payload(spec))
    assert not sod["clean"] and sod["new_violations"][0]["rule_id"] == "SOD-01"


def test_config_is_normalized(monkeypatch):
    monkeypatch.setenv("RAF_DENIED_TCODES", "se38, sm59")
    monkeypatch.setenv("RAF_CRITICAL_OBJECTS", "s_develop")
    s = Settings.from_env()
    assert s.denied_tcodes == ("SE38", "SM59") and s.critical_objects == ("S_DEVELOP",)
    monkeypatch.setenv("RAF_ROLE_NAMESPACE", "")
    with pytest.raises(ValueError, match="namespace"):
        Settings.from_env()


async def test_rejected_after_apply_is_rolled_back(settings, sap, board, tools):
    from raf.agent.rules import RuleBasedAgent
    from raf.orchestrator.engine import Orchestrator
    from raf.orchestrator.state import StateStore

    from .conftest import add_failure

    add_failure(sap, "RAF_WH01", "S_TCODE", {"TCD": "ME23N"}, "ME23N")
    item = board.create_item("PO display", "need ME23N", "RAF_WH01")
    orch = Orchestrator(settings, board, tools, RuleBasedAgent(), StateStore(":memory:"))
    await orch.tick()
    board.approve(item.id, APPROVER)
    await orch.tick()
    assert board.get_item(item.id).status == "Awaiting release"  # assignment: no transport
    board.act_set_status(item.id, "Rejected", APPROVER)
    await orch.tick()
    assert {a.role for a in sap.get_user("RAF_WH01").roles} == {"Z_RAF_WAREHOUSE"}  # rolled back
    assert board.get_item(item.id).status == "Awaiting approval"  # re-diagnosed, needs a new approval


def test_tcode_mentions_with_dash_or_dot():
    from raf.agent.rules import TCODE_MENTION

    text = "YOU ARE NOT AUTHORIZED TO USE TRANSACTION F-48. ALSO F.18, FB60 AND ME23N IN 1010 ON S/4"
    assert TCODE_MENTION.findall(text) == ["F-48", "F.18", "FB60", "ME23N"]
