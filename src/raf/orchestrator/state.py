"""The orchestrator's memory per ticket: the last proposal, attempts, and timings."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class TicketState(BaseModel):
    item_id: str
    spec: dict[str, Any] | None = None
    spec_hash: str | None = None
    change_id: str | None = None
    transport: str | None = None
    transport_manual: bool = False
    test_failures: int = 0
    rejections: int = 0
    approval_waits: int = 0
    feedback: list[str] = Field(default_factory=list)
    seen_comment_ids: list[str] = Field(default_factory=list)
    timings: dict[str, float] = Field(default_factory=dict)
    outcome: str | None = None
    handover_reason: str | None = None
    attempt: int = 0
    agent_runs: list[dict[str, Any]] = Field(default_factory=list)


class StateStore:
    def __init__(self, path: Path | str = ":memory:"):
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        self._db.execute("CREATE TABLE IF NOT EXISTS tickets (item_id TEXT PRIMARY KEY, state TEXT)")
        self._db.commit()

    def get(self, item_id: str) -> TicketState:
        row = self._db.execute("SELECT state FROM tickets WHERE item_id=?", (item_id,)).fetchone()
        return TicketState.model_validate_json(row[0]) if row else TicketState(item_id=item_id)

    def put(self, st: TicketState) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO tickets VALUES (?,?)", (st.item_id, st.model_dump_json()))
            self._db.commit()

    def all(self) -> list[TicketState]:
        return [TicketState.model_validate_json(r) for (r,) in self._db.execute("SELECT state FROM tickets")]

    def dump(self) -> str:
        return json.dumps([s.model_dump() for s in self.all()], indent=2)
