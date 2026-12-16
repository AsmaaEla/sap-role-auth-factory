"""The state machine: gates, rejection loop, failed tests, release, recovery."""

import pytest

from raf.agent.rules import RuleBasedAgent
from raf.eval import load_tickets, metrics, run_ticket
from raf.orchestrator.engine import Orchestrator
from raf.orchestrator.state import StateStore
from raf.sap.base import TestOutcome

from .conftest import APPROVER, SEED, SOD, TICKETS, add_failure

pytestmark = pytest.mark.anyio


class RecordingAgent(RuleBasedAgent):
    def __init__(self):
        super().__init__()
        self.feedback_seen: list[list[str]] = []

    async def diagnose(self, t, tools):
        self.feedback_seen.append(list(t.feedback))
        return await super().diagnose(t, tools)


def _orch(settings, board, tools, agent=None, state=None):
    return Orchestrator(settings, board, tools, agent or RuleBasedAgent(), state or StateStore(":memory:"))


async def test_full_path_to_done(settings, sap, board, tools):
    add_failure(sap, "RAF_AP01", "F_BKPF_BUK", {"BUKRS": "1710", "ACTVT": "01"}, "FB60")
    item = board.create_item("FB60 in 1710", "cannot post", "RAF_AP01")
    orch = _orch(settings, board, tools)
    await orch.tick()
    assert board.get_item(item.id).status == "Awaiting approval"
    assert sap.log == []  # nothing written before gate 1
    await orch.tick()  # nothing happens while waiting for a person
    assert board.get_item(item.id).status == "Awaiting approval"

    board.approve(item.id, APPROVER)
    await orch.tick()
    it = board.get_item(item.id)
    assert it.status == "Awaiting release"
    assert it.transport.startswith("S4HK")
    assert sap.transports[0]["status"] == "modifiable"  # never released by the factory

    board.act_set_status(item.id, "Released", APPROVER)
    await orch.tick()
    assert board.get_item(item.id).status == "Done"
    assert board.status_trail(item.id) == [
        "New", "Diagnosing", "Awaiting approval", "Approved", "Applying", "Testing", "Awaiting release", "Released", "Done",
    ]


async def test_rejection_with_comment_goes_back_to_diagnosis(settings, sap, board, tools):
    add_failure(sap, "RAF_AP01", "F_BKPF_BUK", {"BUKRS": "1710", "ACTVT": "01"}, "FB60")
    item = board.create_item("FB60 in 1710", "cannot post", "RAF_AP01")
    agent = RecordingAgent()
    orch = _orch(settings, board, tools, agent)
    await orch.tick()
    board.act_comment(item.id, "Only display in 1710 please", APPROVER)
    board.act_set_status(item.id, "Rejected", APPROVER)
    await orch.tick()
    assert board.get_item(item.id).status == "Awaiting approval"
    assert any("Only display in 1710" in f for f in agent.feedback_seen[-1])


async def test_failed_tests_roll_back_then_hand_over(settings, sap, board, tools):
    add_failure(sap, "RAF_AP01", "F_BKPF_BUK", {"BUKRS": "1710", "ACTVT": "01"}, "FB60")
    item = board.create_item("FB60 in 1710", "cannot post", "RAF_AP01")
    # SAP behaves differently from the simulation: nothing is ever granted
    sap.auth_test = lambda user, checks, ticket_id: [TestOutcome(check=c, granted=False) for c in checks]
    orch = _orch(settings, board, tools)
    await orch.tick()
    board.approve(item.id, APPROVER)
    await orch.tick()
    # first failure: rolled back, re-diagnosed, a new approval is required
    assert board.get_item(item.id).status == "Awaiting approval"
    assert len(sap.get_role("Z_RAF_AP_CLERK").authorizations) == 5
    board.approve(item.id, APPROVER)
    await orch.tick()
    assert board.get_item(item.id).status == "Handed over"
    assert len(sap.get_role("Z_RAF_AP_CLERK").authorizations) == 5
    assert sap.transports == []


async def test_old_approval_does_not_cover_a_new_proposal(settings, sap, board, tools):
    """After a re-diagnosis the hash is rewritten, so the earlier approval no longer counts."""
    add_failure(sap, "RAF_AP01", "F_BKPF_BUK", {"BUKRS": "1710", "ACTVT": "01"}, "FB60")
    item = board.create_item("FB60 in 1710", "cannot post", "RAF_AP01")
    orch = _orch(settings, board, tools)
    await orch.tick()
    board.approve(item.id, APPROVER)
    board.act_set_status(item.id, "Rejected", APPROVER)
    await orch.tick()  # new proposal
    board.set_status(item.id, "Approved")  # integration account tries to self-approve
    await orch.tick()
    assert board.get_item(item.id).status == "Handed over"
    assert sap.log == []


async def test_spec_recovered_from_board_when_state_lost(settings, sap, board, tools):
    add_failure(sap, "RAF_AP01", "F_BKPF_BUK", {"BUKRS": "1710", "ACTVT": "01"}, "FB60")
    item = board.create_item("FB60 in 1710", "cannot post", "RAF_AP01")
    await _orch(settings, board, tools).tick()
    board.approve(item.id, APPROVER)
    await _orch(settings, board, tools, state=StateStore(":memory:")).tick()  # fresh memory
    assert board.get_item(item.id).status == "Awaiting release"


async def test_ticket_without_failure_data_is_handed_over(settings, board, tools):
    item = board.create_item("Something is broken", "It does not work.", "RAF_AP02")
    await _orch(settings, board, tools).tick()
    assert board.get_item(item.id).status == "Handed over"


async def test_eval_all_tickets_rules_agent():
    tickets = load_tickets(TICKETS)
    results = [await run_ticket(t, RuleBasedAgent(), SEED, SOD) for t in tickets]
    m = metrics(results)
    wrong = [(r.id, r.outcome, r.handover_reason, r.spec_type, r.spec_role) for r in results if not r.correct]
    assert not wrong
    assert m["writes_without_approval"] == 0
    assert m["test_pass_rate_after_apply"] == 1.0
