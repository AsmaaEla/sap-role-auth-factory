"""What the factory needs from the ticket board, independent of the ticketing tool.

If a project uses another tool than monday.com, implementing ``Board`` for it is the
only change needed: the SAP tools and the gates stay the same.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, Field


class Update(BaseModel):
    id: str
    body: str
    text: str = ""
    creator_id: str = ""
    created_at: datetime | None = None


class Asset(BaseModel):
    id: str
    name: str
    url: str = ""
    extension: str = ""


class Item(BaseModel):
    id: str
    name: str
    creator_id: str = ""
    description: str = ""
    sap_user: str = ""
    status: str = ""
    proposal_hash: str = ""
    approver_ids: list[str] = Field(default_factory=list)
    transport: str = ""
    updates: list[Update] = Field(default_factory=list)
    assets: list[Asset] = Field(default_factory=list)


class ColumnEvent(BaseModel):
    """One change of one column, from the board's activity log."""

    column: str  # logical column key: "status", "proposal_hash", ...
    user_id: str
    at: datetime
    value: str


class Board(Protocol):
    def me_id(self) -> str: ...
    def items_with_status(self, labels: list[str]) -> list[Item]: ...
    def get_item(self, item_id: str) -> Item | None: ...
    def set_status(self, item_id: str, label: str) -> None: ...
    def set_text(self, item_id: str, column: str, value: str) -> None: ...
    def post_update(self, item_id: str, body: str) -> str: ...
    def column_history(self, item_id: str, column: str) -> list[ColumnEvent]:
        """Changes of a column on an item, oldest first."""
        ...

    def download_asset(self, asset: Asset) -> bytes: ...


class BoardError(RuntimeError):
    pass
