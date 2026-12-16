"""The ticket state machine. Code decides when a ticket moves; the model works inside Diagnosing only.

    New -> Diagnosing -> Awaiting approval --(person: Approved)--> Applying -> Testing
        -> Awaiting release --(person: Released)--> Done
    Rejected (person) -> Diagnosing, with the consultant's comment
    Testing fails -> rollback -> Diagnosing; a second failure -> Handed over
    Not an authorization problem -> Done; SoD, excessive, no fit, refusals -> Handed over
"""

from __future__ import annotations

import base64
import html
import logging
import re
import time
from typing import Any

from pydantic import ValidationError

from raf.agent.base import Agent, Attachment, Diagnosis, TicketInput
from raf.agent.crew import Crew
from raf.config import Settings
from raf.monday.board import Board, BoardError, Item
from raf.orchestrator import render
from raf.orchestrator.state import StateStore, TicketState
from raf.spec import ChangeSpec
from raf.tools import RafTools, ToolRefused

log = logging.getLogger(__name__)

IMAGE_EXT = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
TEXT_EXT = {"txt", "csv", "log", "json"}
MAX_ATTACHMENT = 5 * 1024 * 1024
MAX_REJECTIONS = 3
MAX_TEST_FAILURES = 2
MAX_APPROVAL_WAITS = 5  # ticks to wait for the approval to show in monday's activity log


class Orchestrator:
    def __init__(self, settings: Settings, board: Board, tools: RafTools, agent: Agent, state: StateStore):
        self.s = settings
        self.L = settings.labels
        self.board = board
        self.tools = tools
        self.agent = agent
        self.crew = Crew.for_agent(agent)
        self.state = state

    # ------------------------------------------------------------------ loop
    @property
    def actionable(self) -> list[str]:
        L = self.L
        return [L.new, L.diagnosing, L.rejected, L.approved, L.applying, L.sap_change_done, L.testing, L.released]

    async def tick(self) -> int:
        items = self.board.items_with_status(self.actionable)
        for item in items:
            try:
                await self.process(item)
            except Exception as e:  # one bad ticket must not stop the board
                log.exception("ticket %s failed", item.id)
                self._safe_handover(item.id, "orchestrator", f"{type(e).__name__}: {e}")
        return len(items)

    async def process(self, item: Item) -> None:
        st = self.state.get(item.id)
        L = self.L
        if item.status in (L.new, L.diagnosing):
            await self.diagnose(item, st)
        elif item.status == L.rejected:
            if st.change_id and not await self._undo_for_rejection(item, st):
                return
            st.rejections += 1
            st.feedback.extend(self._new_comments(item, st) or ["The consultant rejected the proposal without a comment."])
            self.state.put(st)
            if st.rejections > MAX_REJECTIONS:
                self._finish(item.id, st, L.handed_over, render.failure("diagnosis", f"Rejected {st.rejections} times."), "handed_over")
            else:
                await self.diagnose(item, st)
        elif item.status in (L.approved, L.applying, L.sap_change_done):
            await self.apply(item, st)
        elif item.status == L.testing:
            if st.change_id and st.spec:
                await self.test(item, st, ChangeSpec.model_validate(st.spec), None)
            else:
                self._finish(item.id, st, L.handed_over, render.failure("testing", "No change on record to test."), "handed_over")
        elif item.status == L.released:
            spec = ChangeSpec.model_validate(st.spec) if st.spec else None
            if st.transport_manual and not st.transport:
                # manual mode: the person created the request; check in SAP that it holds the role
                trkorr = (item.transport or "").strip()
                try:
                    if not trkorr:
                        raise ToolRefused("enter the transport request number before closing")
                    tr = await self.tools.call("create_transport", change_id=st.change_id, description="",
                                               ticket_id=item.id, trkorr=trkorr)
                    st.transport = tr["transport"]
                except ToolRefused as e:
                    self.board.post_update(item.id, render.failure("transport check", str(e)).replace(
                        "Handed over to a person.", "Fix it and confirm again."))
                    self.board.set_status(item.id, L.awaiting_release)
                    return
            release = None
            if st.transport and not st.transport_manual:
                # gate 2 passed: the factory releases the request it created (raf-mcp re-reads the release on the board)
                try:
                    release = await self.tools.call("release_transport", change_id=st.change_id, ticket_id=item.id)
                except ToolRefused as e:
                    self.board.post_update(item.id, render.failure("transport release", str(e)).replace(
                        "Handed over to a person.", "Fix it and set the status to Released again."))
                    self.board.set_status(item.id, L.awaiting_release)
                    return
            self._finish(item.id, st, L.done, render.summary(spec, st.transport or item.transport or None, release), "done")

    # ------------------------------------------------------------------ helpers
    def _integration_ids(self) -> set[str]:
        return {self.board.me_id(), *self.s.integration_user_ids}

    def _new_comments(self, item: Item, st: TicketState) -> list[str]:
        """Comments people wrote since the factory's last update (updates are newest first)."""
        mine = self._integration_ids()
        fresh = []
        for u in item.updates:
            if u.creator_id in mine:
                break
            if u.id not in st.seen_comment_ids and (u.text or u.body):
                fresh.append(u)
        st.seen_comment_ids.extend(u.id for u in fresh)
        return [f"Consultant comment: {(u.text or u.body).strip()[:2000]}" for u in reversed(fresh)]

    def _attachments(self, item: Item) -> list[Attachment]:
        out = []
        for a in item.assets:
            try:
                data = self.board.download_asset(a)
            except (BoardError, OSError) as e:
                log.warning("cannot download %s on %s: %s", a.name, item.id, e)
                continue
            if len(data) > MAX_ATTACHMENT:
                continue
            ext = a.extension or a.name.rsplit(".", 1)[-1].lower()
            if ext in IMAGE_EXT:
                out.append(Attachment(name=a.name, media_type=IMAGE_EXT[ext], data_b64=base64.b64encode(data).decode()))
            elif ext == "pdf":
                out.append(Attachment(name=a.name, media_type="application/pdf", data_b64=base64.b64encode(data).decode()))
            elif ext in TEXT_EXT:
                out.append(Attachment(name=a.name, media_type="text/plain", text=data.decode("utf-8", "replace")[:20000]))
        return out

    def _finish(self, item_id: str, st: TicketState, status: str, body: str, outcome: str) -> None:
        self.board.post_update(item_id, body)
        self.board.set_status(item_id, status)
        st.outcome = outcome
        self.state.put(st)

    def _safe_handover(self, item_id: str, stage: str, msg: str) -> None:
        try:
            st = self.state.get(item_id)
            self._finish(item_id, st, self.L.handed_over, render.failure(stage, msg), "handed_over")
        except Exception:
            log.exception("could not hand over ticket %s", item_id)

    async def _undo_for_rejection(self, item: Item, st: TicketState) -> bool:
        """Rejected after a change was applied (e.g. at gate 2): roll it back before re-diagnosing."""
        if st.transport:
            self._finish(item.id, st, self.L.handed_over,
                         render.failure("rejection", f"The change is already in transport {st.transport}; undo it by hand."),
                         "handed_over")
            return False
        try:
            await self.tools.call("rollback_change", change_id=st.change_id, ticket_id=item.id)
        except ToolRefused as e:
            self._finish(item.id, st, self.L.handed_over, render.failure("rollback", str(e)), "handed_over")
            return False
        self.board.post_update(item.id, render.failure("rejection", "The applied change was rolled back.").replace(
            "Handed over to a person.", "Back to diagnosis."))
        st.change_id = None
        self.state.put(st)
        return True

    # ------------------------------------------------------------------ diagnosing
    async def diagnose(self, item: Item, st: TicketState) -> None:
        L = self.L
        self.board.set_status(item.id, L.diagnosing)
        ticket = TicketInput(
            ticket_id=item.id, title=item.name, description=item.description, sap_user=item.sap_user,
            attachments=self._attachments(item), feedback=list(st.feedback),
        )
        t0 = time.monotonic()
        st.attempt += 1
        self.state.put(st)

        def record(run: Any) -> None:  # live progress for the UI
            st.agent_runs.append({**run.model_dump(), "attempt": st.attempt})
            self.state.put(st)

        result = await self.crew.run(ticket, self.tools, verify=lambda d: self._verify_proposal(item, d), on_run=record)
        diag, check = result.diagnosis, result.problem
        st.timings["diagnosis_s"] = round(time.monotonic() - t0, 2)
        st.outcome = diag.outcome
        self.state.put(st)

        if check:
            reason = "sod_conflict" if check.startswith("SoD") else "policy_denied" if check.startswith("deny list") else "other"
            diag = diag.model_copy(update={"outcome": "hand_over", "handover_reason": reason, "spec": None})
            st.handover_reason = reason
            self._finish(item.id, st, L.handed_over, render.handover(diag, check), "handed_over")
            return
        if diag.outcome == "not_authorization_problem":
            self._finish(item.id, st, L.done, render.not_auth(diag), "not_authorization_problem")
            return
        if diag.outcome == "hand_over":
            st.handover_reason = diag.handover_reason
            extra = ""
            if result.review and result.review.verdict == "escalate":
                extra = "Reviewer: " + "; ".join(result.review.concerns or [result.review.summary])
            self._finish(item.id, st, L.handed_over, render.handover(diag, extra), "handed_over")
            return

        assert diag.spec
        spec = diag.spec
        h = spec.hash()
        self.board.post_update(item.id, render.proposal(diag, spec, result.simulation, result.sod, result=result))
        self.board.set_text(item.id, "proposal_hash", h)
        self.board.set_status(item.id, L.awaiting_approval)
        st.spec = spec.model_dump(mode="json", exclude_none=True)
        st.spec_hash = h
        st.change_id = None
        st.outcome = "proposed"
        self.state.put(st)

    async def _verify_proposal(self, item: Item, diag: Diagnosis) -> tuple[str | None, dict, dict]:
        """Code re-checks what the agent claims before a person sees it. Returns (problem, simulation, sod)."""
        spec = diag.spec
        if diag.outcome != "propose" or spec is None:
            return None, {}, {}
        if spec.ticket_id != item.id:
            return f"the spec is for ticket {spec.ticket_id}, not {item.id}", {}, {}
        if not spec.user or spec.user != item.sap_user:
            return f"the spec targets user {spec.user}, but the ticket is for {item.sap_user or 'no user'}", {}, {}
        payload = spec.model_dump(mode="json", exclude_none=True)
        try:
            sim = await self.tools.call("simulate_change", spec=payload)
            sod = await self.tools.call("check_sod", user_id=spec.user, spec=payload)
        except ToolRefused as e:
            return f"simulation failed: {e}", {}, {}
        if sim["policy_violations"]:
            return "deny list: " + "; ".join(sim["policy_violations"]), sim, sod
        if not sod["clean"]:
            return f"SoD: {sod['new_violations']}", sim, sod
        if not sim["predicted_tests"].get("all_ok"):
            return f"the simulated tests do not hold: {sim['predicted_tests']}", sim, sod
        return None, sim, sod

    # ------------------------------------------------------------------ applying
    def _recover_spec(self, item: Item) -> ChangeSpec | None:
        """If local state is lost, take the spec from the proposal on the ticket, matched by hash."""
        for u in item.updates:
            body = u.body or u.text
            if item.proposal_hash and item.proposal_hash in body:
                m = re.search(r"<pre>(.*?)</pre>", body, re.S)
                if m:
                    try:
                        spec = ChangeSpec.model_validate_json(html.unescape(m.group(1)))
                    except ValidationError:
                        continue
                    if spec.hash() == item.proposal_hash:
                        return spec
        return None

    async def apply(self, item: Item, st: TicketState) -> None:
        L = self.L
        spec = ChangeSpec.model_validate(st.spec) if st.spec else self._recover_spec(item)
        if spec is None or spec.hash() != item.proposal_hash:
            self._finish(item.id, st, L.handed_over,
                         render.failure("applying", "The approved proposal could not be matched to a change spec."), "handed_over")
            return
        st.spec = spec.model_dump(mode="json", exclude_none=True)
        self.board.set_status(item.id, L.applying)
        t0 = time.monotonic()
        try:
            applied = await self.tools.call("apply_change", spec=st.spec, ticket_id=item.id)
        except ToolRefused as e:
            transient = any(m in str(e) for m in ("activity log has no approval", "cannot read"))
            if transient and st.approval_waits < MAX_APPROVAL_WAITS:
                # monday's activity log can lag the status change; stay in Applying and retry next tick
                st.approval_waits += 1
                self.state.put(st)
                log.info("ticket %s: approval not visible yet (%s), retrying", item.id, e)
                return
            self._finish(item.id, st, L.handed_over, render.failure("applying", str(e)), "apply_refused")
            return
        st.approval_waits = 0
        st.change_id = applied["change_id"]
        if applied.get("pending"):
            # manual mode: a person makes the change in PFCG, then confirms; the next call verifies it
            first = item.status != L.sap_change_done
            self.board.post_update(item.id, render.manual_change(applied, first))
            self.board.set_status(item.id, L.awaiting_sap_change)
            self.state.put(st)
            return
        st.timings["apply_s"] = round(time.monotonic() - t0, 2)
        self.state.put(st)
        await self.test(item, st, spec, applied)

    async def test(self, item: Item, st: TicketState, spec: ChangeSpec, applied: dict[str, Any] | None) -> None:
        L = self.L
        self.board.set_status(item.id, L.testing)
        assert st.change_id
        checks = [{**c.model_dump(), "expect": "pass"} for c in spec.tests.must_pass] + [
            {**c.model_dump(), "expect": "fail"} for c in spec.tests.must_fail
        ]
        try:
            tests = await self.tools.call("run_auth_test", user_id=spec.user, checks=checks, ticket_id=item.id,
                                          change_id=st.change_id)  # the server runs the approved spec's tests
        except ToolRefused as e:
            self._finish(item.id, st, L.handed_over, render.failure("testing", str(e)), "handed_over")
            return

        if tests["all_passed"]:
            transport = None
            note = ""
            if spec.type == "assign_role_to_user":
                note = ("User assignments are client-specific and are not transported. Repeat the assignment in the "
                        "quality client (or let CUA distribute it), then set the status to Released.")
            else:
                try:
                    transport = await self.tools.call("create_transport", change_id=st.change_id,
                                                      description=spec.describe(), ticket_id=item.id)
                except ToolRefused as e:
                    self._finish(item.id, st, L.handed_over, render.failure("transport", str(e)), "handed_over")
                    return
                if transport.get("manual"):
                    st.transport_manual = True
                    note = "Put the role on a transport request in SAP: " + " ".join(transport["steps"])
                    transport = None
                else:
                    st.transport = transport["transport"]
                    self.board.set_text(item.id, "transport", st.transport)
            applied = applied or {"change_id": st.change_id, "diff": {}, "before": {}, "after": {}}
            self._finish(item.id, st, L.awaiting_release, render.evidence(spec, applied, tests, transport, note),
                         "awaiting_release")
            return

        rollback = None
        try:
            rollback = await self.tools.call("rollback_change", change_id=st.change_id, ticket_id=item.id)
        except ToolRefused as e:
            self._finish(item.id, st, L.handed_over,
                         render.failure("rollback", f"Tests failed and the rollback was refused: {e}"), "handed_over")
            return
        st.test_failures += 1
        final = st.test_failures >= MAX_TEST_FAILURES
        failed = [r for r in tests["results"] if not r["passed"]]
        st.feedback.append(
            f"Attempt {st.test_failures}: after '{spec.describe()}' these tests failed and the change was rolled back: {failed}"
        )
        st.change_id = None
        self.state.put(st)
        self.board.post_update(item.id, render.test_failure(spec, tests, rollback, st.test_failures, final))
        if final:
            self.board.set_status(item.id, L.handed_over)
            st.outcome = "handed_over"
            self.state.put(st)
        else:
            await self.diagnose(self.board.get_item(item.id) or item, st)
