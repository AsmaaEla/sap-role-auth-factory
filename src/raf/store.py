"""raf-mcp's own records: changes with their before images, and the audit log."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class ChangeRecord(BaseModel):
    change_id: str
    ticket_id: str
    spec_hash: str
    spec: dict[str, Any]
    kind: str
    target: str
    approver_id: str = ""
    approved_at: str = ""
    before: dict[str, Any]
    after: dict[str, Any]
    status: str = "applied"  # pending | awaiting_manual | applied | failed | rolled_back
    manual: dict[str, Any] = Field(default_factory=dict)
    tests: list[dict[str, Any]] | None = None
    tests_passed: bool | None = None
    transport: str | None = None
    transport_released: dict[str, Any] = Field(default_factory=dict)  # trkorr, released_by, export, approver_id
    created_at: str = ""


class ChangeStore:
    def __init__(self, path: Path | str = ":memory:"):
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS changes (
                change_id TEXT PRIMARY KEY, ticket_id TEXT, spec_hash TEXT, record TEXT, created_at TEXT)"""
        )
        self._db.commit()

    def new_id(self) -> str:
        return "CHG-" + uuid.uuid4().hex[:10].upper()

    def save(self, rec: ChangeRecord) -> None:
        if not rec.created_at:
            rec.created_at = datetime.now(UTC).isoformat()
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO changes VALUES (?,?,?,?,?)",
                (rec.change_id, rec.ticket_id, rec.spec_hash, rec.model_dump_json(), rec.created_at),
            )
            self._db.commit()

    def get(self, change_id: str) -> ChangeRecord | None:
        row = self._db.execute("SELECT record FROM changes WHERE change_id=?", (change_id,)).fetchone()
        return ChangeRecord.model_validate_json(row[0]) if row else None

    def for_hash(self, spec_hash: str) -> list[ChangeRecord]:
        return [
            ChangeRecord.model_validate_json(r)
            for (r,) in self._db.execute(
                "SELECT record FROM changes WHERE spec_hash=? ORDER BY created_at DESC", (spec_hash,)
            )
        ]

    def all(self) -> list[ChangeRecord]:
        return [ChangeRecord.model_validate_json(r) for (r,) in self._db.execute("SELECT record FROM changes ORDER BY created_at")]

    def for_ticket(self, ticket_id: str) -> list[ChangeRecord]:
        return [
            ChangeRecord.model_validate_json(r)
            for (r,) in self._db.execute(
                "SELECT record FROM changes WHERE ticket_id=? ORDER BY created_at", (ticket_id,)
            )
        ]


class AuditLog:
    """Append-only JSON lines: ticket, tool, input, result, SAP user, time."""

    def __init__(self, path: Path | None, sap_user: str):
        self.path = path
        self.sap_user = sap_user
        self.entries: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                for line in path.read_text().splitlines():
                    try:
                        self.entries.append(json.loads(line))
                    except ValueError:
                        continue

    def record(self, tool: str, ticket_id: str | None, args: dict[str, Any], ok: bool, result: Any) -> None:
        entry = {
            "time": datetime.now(UTC).isoformat(),
            "ticket_id": ticket_id,
            "tool": tool,
            "input": args,
            "ok": ok,
            "result": result,
            "sap_user": self.sap_user,
        }
        line = json.dumps(entry, default=str)
        with self._lock:
            self.entries.append(entry)
            if self.path:
                with self.path.open("a") as f:
                    f.write(line + "\n")
