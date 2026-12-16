"""Gate 1, verified by raf-mcp itself before any write.

The server reads the monday.com item with its own token and requires:

1. the item's status is Approved (or Applying, which the orchestrator sets just before
   it asks for the write);
2. the proposal posted on the item by the factory carries the hash of the change spec
   it was given, and the Proposal hash column holds the same value, last written by the
   factory (so nobody can slip a hand-made spec past the approver);
3. the latest change of the status to Approved was made by a person who is not an
   integration account and not the requester (and is on the approver allow-list if one
   is configured), who also appears in the Approver column;
4. that approval happened after the proposal hash was last written, so a proposal that
   changed after approval is not approved;
5. nothing but the move to Applying happened to the status since.

The agent cannot satisfy these by writing to the board: it posts through the
integration account, which never counts as an approver.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from raf.config import Settings
from raf.monday.board import Board, BoardError


class ApprovalError(Exception):
    pass


@dataclass(frozen=True)
class Approval:
    ticket_id: str
    approver_id: str
    approved_at: datetime
    spec_hash: str


class ApprovalVerifier:
    def __init__(self, board: Board, settings: Settings):
        self.board = board
        self.settings = settings

    def integration_ids(self) -> set[str]:
        ids = set(self.settings.integration_user_ids)
        ids.add(self.board.me_id())
        return ids

    def verify(self, ticket_id: str, spec_hash: str) -> Approval:
        labels = self.settings.labels
        try:
            item = self.board.get_item(ticket_id)
        except BoardError as e:
            raise ApprovalError(f"cannot read ticket {ticket_id} on the board: {e}") from e
        if item is None:
            raise ApprovalError(f"ticket {ticket_id} does not exist on the board")

        in_progress = (labels.applying, labels.awaiting_sap_change, labels.sap_change_done)
        if item.status not in (labels.approved, *in_progress):
            raise ApprovalError(f"ticket {ticket_id} is '{item.status}', not '{labels.approved}'")

        if item.proposal_hash != spec_hash:
            raise ApprovalError(
                f"the approved proposal hash ({item.proposal_hash or 'empty'}) does not match this change spec ({spec_hash})"
            )
        integration = self.integration_ids()
        if not any(spec_hash in (u.text or u.body) and u.creator_id in integration for u in item.updates):
            raise ApprovalError("no proposal posted by the factory shows this change spec's hash")

        try:
            status_events = self.board.column_history(ticket_id, "status")
            hash_events = self.board.column_history(ticket_id, "proposal_hash")
        except BoardError as e:
            raise ApprovalError(f"cannot read the ticket's activity log: {e}") from e

        if not hash_events:
            raise ApprovalError("the proposal hash was never recorded on the board")
        last_hash_change = hash_events[-1]
        if last_hash_change.value != spec_hash:
            raise ApprovalError("the activity log shows a different proposal hash than the column")
        if last_hash_change.user_id not in integration:
            raise ApprovalError("the proposal hash was last written by someone other than the factory")

        approvals = [i for i, e in enumerate(status_events) if e.value == labels.approved]
        if not approvals:
            raise ApprovalError("the activity log has no approval")
        idx = approvals[-1]
        approval = status_events[idx]

        if approval.at <= last_hash_change.at:
            raise ApprovalError("the proposal changed after it was approved; it needs a new approval")

        if approval.user_id in integration or not approval.user_id:
            raise ApprovalError("the approval was made by an integration account, not a person")
        if self.settings.approver_ids and approval.user_id not in self.settings.approver_ids:
            raise ApprovalError(f"user {approval.user_id} is not an authorised approver")
        if approval.user_id not in item.approver_ids:
            raise ApprovalError("the person who approved is not in the Approver column")
        if item.creator_id and approval.user_id == item.creator_id:
            raise ApprovalError("the requester cannot approve their own ticket")

        for later in status_events[idx + 1 :]:
            if later.value not in in_progress:
                raise ApprovalError(f"the status changed to '{later.value}' after approval")

        return Approval(ticket_id=ticket_id, approver_id=approval.user_id, approved_at=approval.at, spec_hash=spec_hash)

    def verify_release(self, ticket_id: str) -> str:
        """Gate 2: the ticket's status was last set to Released by a person (not an integration account,
        not the requester, on the approver allow-list if one is set). Returns that person's ID."""
        labels = self.settings.labels
        try:
            item = self.board.get_item(ticket_id)
            events = self.board.column_history(ticket_id, "status")
        except BoardError as e:
            raise ApprovalError(f"cannot read ticket {ticket_id} on the board: {e}") from e
        if item is None:
            raise ApprovalError(f"ticket {ticket_id} does not exist on the board")
        if item.status != labels.released:
            raise ApprovalError(f"ticket {ticket_id} is '{item.status}', not '{labels.released}'")
        if not events or events[-1].value != labels.released:
            raise ApprovalError("the activity log does not show the release")
        who = events[-1].user_id
        if not who or who in self.integration_ids():
            raise ApprovalError("the release was set by an integration account, not a person")
        if self.settings.approver_ids and who not in self.settings.approver_ids:
            raise ApprovalError(f"user {who} is not an authorised approver")
        if item.creator_id and who == item.creator_id:
            raise ApprovalError("the requester cannot release their own change")
        return who
