"""An in-memory board with an activity log, for tests, the evaluation and local demos.

Every mutation is attributed to a user, so the approval checks that rely on "who
changed the status" can be exercised exactly as on monday.com.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

from raf.monday.board import Asset, BoardError, ColumnEvent, Item, Update


class FakeBoard:
    def __init__(self, integration_user: str = "9000", clock_step: timedelta = timedelta(seconds=1)):
        self.integration_user = integration_user
        self._items: dict[str, Item] = {}
        self._history: list[ColumnEvent] = []
        self._history_item: list[str] = []
        self._files: dict[str, bytes] = {}
        self._next_id = 1000
        self._ids = self._id_counter()
        self._now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
        self._step = clock_step
        self.on_change: Callable[[], None] | None = None  # called after every change (persistence)

    def _id_counter(self) -> Iterator[int]:
        while True:
            n = self._next_id
            self._next_id += 1
            yield n

    def _changed(self) -> None:
        if self.on_change:
            self.on_change()

    # ------------------------------------------------------------------ persistence
    def to_dict(self) -> dict:
        return {
            "integration_user": self.integration_user,
            "items": {k: v.model_dump(mode="json") for k, v in self._items.items()},
            "history": [{"item": i, **e.model_dump(mode="json")} for e, i in zip(self._history, self._history_item, strict=True)],
            "files": {k: base64.b64encode(v).decode() for k, v in self._files.items()},
            "next_id": self._next_id,
            "now": self._now.isoformat(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> FakeBoard:
        b = cls(integration_user=d["integration_user"])
        b._items = {k: Item.model_validate(v) for k, v in d["items"].items()}
        for h in d["history"]:
            item = h.pop("item")
            b._history.append(ColumnEvent.model_validate(h))
            b._history_item.append(item)
        b._files = {k: base64.b64decode(v) for k, v in d["files"].items()}
        b._next_id = d["next_id"]
        b._now = datetime.fromisoformat(d["now"])
        return b

    def _tick(self) -> datetime:
        self._now += self._step
        return self._now

    # -------------------------------------------------------- requester / consultant actions
    def create_item(
        self,
        name: str,
        description: str = "",
        sap_user: str = "",
        status: str = "New",
        item_id: str | None = None,
        attachments: list[tuple[str, bytes]] | None = None,
        requester: str = "100",
    ) -> Item:
        iid = item_id or str(next(self._ids))
        assets = []
        for fname, data in attachments or []:
            aid = str(next(self._ids))
            self._files[aid] = data
            assets.append(Asset(id=aid, name=fname, extension=fname.rsplit(".", 1)[-1].lower()))
        self._items[iid] = Item(id=iid, name=name, description=description, sap_user=sap_user, assets=assets,
                                creator_id=requester)
        self._record(iid, "status", status, requester)
        return self._items[iid]

    def act_set_status(self, item_id: str, label: str, user: str) -> None:
        """A person (or anyone) changes the status."""
        self._record(item_id, "status", label, user)

    def act_set_approver(self, item_id: str, user_ids: list[str], user: str) -> None:
        self._item(item_id).approver_ids = list(user_ids)
        self._history.append(ColumnEvent(column="approver", user_id=user, at=self._tick(), value=",".join(user_ids)))
        self._history_item.append(item_id)
        self._changed()

    def act_comment(self, item_id: str, text: str, user: str) -> str:
        return self._add_update(item_id, text, user)

    def approve(self, item_id: str, user: str) -> None:
        """What the board automation does: the status goes to Approved and the person lands in Approver."""
        self.act_set_status(item_id, "Approved", user)
        self.act_set_approver(item_id, [user], user)

    # ------------------------------------------------------------------ Board protocol
    def _item(self, item_id: str) -> Item:
        if item_id not in self._items:
            raise BoardError(f"item {item_id} not found")
        return self._items[item_id]

    def _record(self, item_id: str, column: str, value: str, user: str) -> None:
        item = self._item(item_id)
        if column == "status":
            item.status = value
        elif column == "proposal_hash":
            item.proposal_hash = value
        elif column == "transport":
            item.transport = value
        else:
            raise BoardError(f"unknown column {column}")
        self._history.append(ColumnEvent(column=column, user_id=user, at=self._tick(), value=value))
        self._history_item.append(item_id)
        self._changed()

    def _add_update(self, item_id: str, body: str, user: str) -> str:
        uid = str(next(self._ids))
        self._item(item_id).updates.insert(
            0, Update(id=uid, body=body, text=body, creator_id=user, created_at=self._tick())
        )
        self._changed()
        return uid

    def me_id(self) -> str:
        return self.integration_user

    def items_with_status(self, labels: list[str]) -> list[Item]:
        return [i.model_copy(deep=True) for i in self._items.values() if i.status in labels]

    def get_item(self, item_id: str) -> Item | None:
        i = self._items.get(item_id)
        return i.model_copy(deep=True) if i else None

    def set_status(self, item_id: str, label: str) -> None:
        self._record(item_id, "status", label, self.integration_user)

    def set_text(self, item_id: str, column: str, value: str) -> None:
        self._record(item_id, column, value, self.integration_user)

    def post_update(self, item_id: str, body: str) -> str:
        return self._add_update(item_id, body, self.integration_user)

    def column_history(self, item_id: str, column: str) -> list[ColumnEvent]:
        return [e for e, i in zip(self._history, self._history_item, strict=True) if i == item_id and e.column == column]

    def download_asset(self, asset: Asset) -> bytes:
        return self._files[asset.id]

    def status_trail(self, item_id: str) -> list[str]:
        return [e.value for e in self.column_history(item_id, "status")]
