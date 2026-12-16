"""Server-side rules: these must hold whatever the agent or the orchestrator asks."""

import pytest

from raf.sap.base import RoleAssignment
from raf.tools import ToolRefused

from .conftest import APPROVER, assign_spec, propose_on_board, t01_spec

pytestmark = pytest.mark.anyio


def _ticket(board, user="RAF_AP01"):
    return board.create_item("FB60 fails in 1710", "desc", user).id


def _spec_payload(spec):
    return spec.model_dump(mode="json", exclude_none=True)


async def test_no_write_without_approval(tools, board, sap):
    tid = _ticket(board)
    spec = t01_spec(tid)
    propose_on_board(board, spec, tid)
    with pytest.raises(ToolRefused, match="not approved"):
        await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)
    assert sap.log == []


async def test_integration_account_cannot_approve(tools, board, sap):
    tid = _ticket(board)
    spec = t01_spec(tid)
    propose_on_board(board, spec, tid)
    board.approve(tid, board.integration_user)  # the agent's own account sets Approved and itself as approver
    with pytest.raises(ToolRefused, match="integration account"):
        await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)
    assert sap.log == []


async def test_approver_must_be_in_approver_column(tools, board, sap):
    tid = _ticket(board)
    spec = t01_spec(tid)
    propose_on_board(board, spec, tid)
    board.act_set_status(tid, "Approved", APPROVER)
    board.act_set_approver(tid, ["300"], board.integration_user)
    with pytest.raises(ToolRefused, match="Approver column"):
        await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)


async def test_spec_must_match_approved_hash(tools, board, sap):
    tid = _ticket(board)
    spec = t01_spec(tid)
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    wider = spec.model_copy(deep=True)
    wider.authorization.fields["BUKRS"] = ["1710", "2010"]
    with pytest.raises(ToolRefused, match="does not match"):
        await tools.call("apply_change", spec=_spec_payload(wider), ticket_id=tid)
    assert sap.log == []


async def test_proposal_changed_after_approval_needs_new_approval(tools, board, sap):
    tid = _ticket(board)
    spec = t01_spec(tid)
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    board.set_text(tid, "proposal_hash", spec.hash())  # rewritten after approval
    with pytest.raises(ToolRefused, match="changed after it was approved"):
        await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)


async def test_status_moved_after_approval(tools, board):
    tid = _ticket(board)
    spec = t01_spec(tid)
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    board.act_set_status(tid, "Rejected", APPROVER)
    board.set_status(tid, "Applying")
    with pytest.raises(ToolRefused, match="after approval"):
        await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)


async def test_approver_allow_list(settings, sap, board):
    from dataclasses import replace

    from raf.server import build_server, build_service
    from raf.store import AuditLog, ChangeStore
    from raf.tools import RafTools

    svc = build_service(replace(settings, approver_ids=("201",)), sap=sap, board=board,
                        store=ChangeStore(":memory:"), audit=AuditLog(None, "T"))
    tid = _ticket(board)
    spec = t01_spec(tid)
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    async with RafTools.connect(build_server(svc)) as t:
        with pytest.raises(ToolRefused, match="not an authorised approver"):
            await t.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)


async def test_deny_list_holds_even_when_approved(tools, board, sap):
    tid = _ticket(board)
    spec = assign_spec(tid, user="RAF_AP01", role="SAP_ALL")
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    with pytest.raises(ToolRefused, match="deny list"):
        await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)
    assert sap.log == []


async def test_sod_holds_even_when_approved(tools, board, sap):
    tid = _ticket(board, "RAF_PAY01")
    spec = assign_spec(tid, user="RAF_PAY01", role="Z_RAF_VENDOR_MAINT")
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    with pytest.raises(ToolRefused, match="SoD"):
        await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)
    assert sap.log == []


async def test_su24_wildcards_on_critical_objects_are_refused(tools):
    spec = {
        "ticket_id": "1", "type": "add_tcode_to_role", "role": "Z_RAF_USER_ADMIN", "user": "RAF_ADM01", "tcode": "PFCG",
        "reason": "x",
        "tests": {"must_pass": [{"object": "S_TCODE", "fields": {"TCD": "PFCG"}}],
                  "must_fail": [{"object": "S_TCODE", "fields": {"TCD": "SE16N"}}]},
    }
    sim = await tools.call("simulate_change", spec=spec)
    assert any("critical object" in v for v in sim["policy_violations"])


async def test_write_refused_outside_development_client(tools, board, sap):
    sap._state["system"]["client_role"] = "quality"
    tid = _ticket(board)
    spec = t01_spec(tid)
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    with pytest.raises(ToolRefused, match="not development"):
        await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)


async def test_apply_test_transport_rollback(tools, board, sap, service):
    tid = _ticket(board)
    spec = t01_spec(tid)
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    applied = await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)
    assert applied["diff"]["authorizations_added"][0]["fields"]["BUKRS"] == ["1710"]
    again = await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)
    assert again["reused"] and again["change_id"] == applied["change_id"]

    with pytest.raises(ToolRefused, match="no passing test run"):
        await tools.call("create_transport", change_id=applied["change_id"], description="x")

    checks = [{"object": "F_BKPF_BUK", "fields": {"BUKRS": "1710", "ACTVT": "01"}, "expect": "pass"},
              {"object": "F_BKPF_BUK", "fields": {"BUKRS": "2010", "ACTVT": "01"}, "expect": "fail"}]
    res = await tools.call("run_auth_test", user_id="RAF_AP01", checks=checks, ticket_id=tid,
                           change_id=applied["change_id"])
    assert res["all_passed"]

    # rollback restores the role exactly
    rb = await tools.call("rollback_change", change_id=applied["change_id"], ticket_id=tid)
    assert rb["verified"]
    assert len(sap.get_role("Z_RAF_AP_CLERK").authorizations) == 5
    with pytest.raises(ToolRefused, match="rolled_back"):
        await tools.call("create_transport", change_id=applied["change_id"], description="x")

    # every call is in the audit log with its ticket
    tools_logged = [e["tool"] for e in service.audit.entries if e["ticket_id"] == tid]
    assert {"apply_change", "run_auth_test", "rollback_change"} <= set(tools_logged)


async def test_assign_appends_and_never_replaces(tools, board, sap):
    sap._state["users"]["RAF_WH01"]["roles"].append(
        {"role": "Z_RAF_MAT_DISPLAY", "valid_from": "2026-01-01", "valid_to": "9999-12-31"})
    tid = _ticket(board, "RAF_WH01")
    spec = assign_spec(tid)
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    applied = await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)
    roles = {a.role for a in sap.get_user("RAF_WH01").roles}
    assert roles == {"Z_RAF_WAREHOUSE", "Z_RAF_MAT_DISPLAY", "Z_RAF_PO_DISPLAY"}
    res = await tools.call("run_auth_test", user_id="RAF_WH01", ticket_id=tid, change_id=applied["change_id"])
    assert res["all_passed"]
    with pytest.raises(ToolRefused, match="not transported"):
        await tools.call("create_transport", change_id=applied["change_id"], description="x")
    await tools.call("rollback_change", change_id=applied["change_id"], ticket_id=tid)
    assert {a.role for a in sap.get_user("RAF_WH01").roles} == {"Z_RAF_WAREHOUSE", "Z_RAF_MAT_DISPLAY"}


async def test_assign_verification_restores_when_bapi_replaces(tools, board, sap):
    real = sap.assign_roles
    calls = []

    def replacing(user, roles, ticket_id):  # a BAPI that keeps only the last role
        calls.append(roles)
        real(user, roles if len(calls) > 1 else roles[-1:], ticket_id)

    sap.assign_roles = replacing
    tid = _ticket(board, "RAF_WH01")
    spec = assign_spec(tid)
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    with pytest.raises(ToolRefused, match="prior list restored"):
        await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)
    assert [a.role for a in sap.get_user("RAF_WH01").roles] == ["Z_RAF_WAREHOUSE"]


async def test_expired_assignment_is_extended(tools, board, sap):
    tid = _ticket(board, "RAF_FIN01")
    spec = assign_spec(tid, user="RAF_FIN01")
    propose_on_board(board, spec, tid)
    board.approve(tid, APPROVER)
    await tools.call("apply_change", spec=_spec_payload(spec), ticket_id=tid)
    po = [a for a in sap.get_user("RAF_FIN01").roles if a.role == "Z_RAF_PO_DISPLAY"]
    assert len(po) == 1 and po[0].active() and po[0] != RoleAssignment(role="Z_RAF_PO_DISPLAY", valid_to="2026-06-30")
