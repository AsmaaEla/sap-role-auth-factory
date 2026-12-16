"""monday.com board over the GraphQL API.

The design names monday's hosted MCP server, which wraps this same API. The factory
calls the API directly instead: the orchestrator does not need an LLM in the loop to
move a status, and raf-mcp must read approvals with its own token, independently of
whatever the agent can reach.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from raf.config import MondayColumns
from raf.monday.board import Asset, BoardError, ColumnEvent, Item, Update

_ID = re.compile(r"^\d{1,20}$")

_ITEM_FIELDS = """
  id name creator_id
  column_values { id type text value }
  updates(limit: 100) { id body text_body creator_id created_at }
  assets { id name public_url file_extension }
"""


def _id(v: str) -> str:
    v = str(v)
    if not _ID.match(v):
        raise BoardError(f"invalid monday id {v!r}")
    return v


def parse_17_digit(ts: str) -> datetime:
    """Board activity logs use 17-digit timestamps (units of 100 ns). Integer maths keeps microseconds."""
    n = int(ts)
    return datetime.fromtimestamp(n // 10_000_000, tz=UTC) + timedelta(microseconds=(n % 10_000_000) // 10)


class MondayBoard:
    def __init__(
        self,
        token: str,
        board_id: str,
        columns: MondayColumns,
        api_url: str = "https://api.monday.com/v2",
        api_version: str = "2026-10",
        transport: httpx.BaseTransport | None = None,
    ):
        if not token or not board_id:
            raise BoardError("monday token and board id are required")
        self.board_id = _id(board_id)
        self.cols = columns
        self.api_version = api_version
        self._http = httpx.Client(
            base_url=api_url,
            headers={"Authorization": token, "API-Version": api_version, "Content-Type": "application/json"},
            timeout=30.0,
            transport=transport,
        )
        self._me: str | None = None
        self._col_by_key = {
            "status": columns.status,
            "proposal_hash": columns.proposal_hash,
            "transport": columns.transport,
            "approver": columns.approver,
        }

    # ------------------------------------------------------------------ transport
    def _gql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            resp = self._http.post("", json={"query": query, "variables": variables or {}})
        except httpx.HTTPError as e:
            raise BoardError(f"monday API unreachable: {e}") from e
        try:
            body = resp.json()
        except ValueError as e:
            raise BoardError(f"monday API returned {resp.status_code}") from e
        if resp.status_code >= 400 or body.get("errors") or body.get("error_message"):
            raise BoardError(f"monday API error: {body.get('errors') or body.get('error_message')}")
        return body["data"]

    # ------------------------------------------------------------------ parsing
    def _item(self, raw: dict[str, Any]) -> Item:
        cv = {c["id"]: c for c in raw.get("column_values", [])}

        def text(col: str) -> str:
            return (cv.get(col) or {}).get("text") or ""

        approvers: list[str] = []
        pv = (cv.get(self.cols.approver) or {}).get("value")
        if pv:
            for p in json.loads(pv).get("personsAndTeams", []):
                if p.get("kind") == "person":
                    approvers.append(str(p["id"]))
        updates = [
            Update(
                id=str(u["id"]),
                body=u.get("body") or "",
                text=u.get("text_body") or "",
                creator_id=str(u.get("creator_id") or ""),
                created_at=u.get("created_at"),
            )
            for u in raw.get("updates", [])
        ]
        description = text(self.cols.description)
        if not description and updates:
            description = updates[-1].text  # the requester's first update
        return Item(
            id=str(raw["id"]),
            name=raw.get("name", ""),
            creator_id=str(raw.get("creator_id") or ""),
            description=description,
            sap_user=text(self.cols.sap_user).strip().upper(),
            status=text(self.cols.status),
            proposal_hash=text(self.cols.proposal_hash).strip(),
            approver_ids=approvers,
            transport=text(self.cols.transport),
            updates=updates,
            assets=[
                Asset(id=str(a["id"]), name=a.get("name", ""), url=a.get("public_url") or "",
                      extension=(a.get("file_extension") or "").lstrip(".").lower())
                for a in raw.get("assets", [])
            ],
        )

    # ------------------------------------------------------------------ Board protocol
    def me_id(self) -> str:
        if self._me is None:
            self._me = str(self._gql("query { me { id } }")["me"]["id"])
        return self._me

    def items_with_status(self, labels: list[str]) -> list[Item]:
        q = f"""
        query ($board: ID!, $col: String!, $labels: [String]!) {{
          items_page_by_column_values(board_id: $board, limit: 100,
              columns: [{{column_id: $col, column_values: $labels}}]) {{
            cursor items {{ {_ITEM_FIELDS} }}
          }}
        }}"""
        page = self._gql(q, {"board": self.board_id, "col": self.cols.status, "labels": labels})[
            "items_page_by_column_values"
        ]
        items = [self._item(i) for i in page["items"]]
        cursor = page.get("cursor")
        while cursor:
            nq = f"query ($c: String!) {{ next_items_page(limit: 100, cursor: $c) {{ cursor items {{ {_ITEM_FIELDS} }} }} }}"
            page = self._gql(nq, {"c": cursor})["next_items_page"]
            items.extend(self._item(i) for i in page["items"])
            cursor = page.get("cursor")
        return items

    def get_item(self, item_id: str) -> Item | None:
        data = self._gql(f"query ($id: [ID!]) {{ items(ids: $id) {{ {_ITEM_FIELDS} board {{ id }} }} }}",
                         {"id": [_id(item_id)]})
        if not data["items"]:
            return None
        raw = data["items"][0]
        if str((raw.get("board") or {}).get("id")) != self.board_id:
            raise BoardError(f"item {item_id} is not on board {self.board_id}")
        return self._item(raw)

    def set_status(self, item_id: str, label: str) -> None:
        self._gql(
            "mutation ($b: ID!, $i: ID!, $v: JSON!) { change_multiple_column_values(board_id: $b, item_id: $i, column_values: $v) { id } }",
            {"b": self.board_id, "i": _id(item_id), "v": json.dumps({self.cols.status: {"label": label}})},
        )

    def set_text(self, item_id: str, column: str, value: str) -> None:
        col = self._col_by_key.get(column)
        if not col or column in ("status", "approver"):
            raise BoardError(f"column {column} cannot be set as text")
        self._gql(
            "mutation ($b: ID!, $i: ID!, $c: String!, $v: String) { change_simple_column_value(board_id: $b, item_id: $i, column_id: $c, value: $v) { id } }",
            {"b": self.board_id, "i": _id(item_id), "c": col, "v": value},
        )

    def post_update(self, item_id: str, body: str) -> str:
        data = self._gql("mutation ($i: ID!, $body: String!) { create_update(item_id: $i, body: $body) { id } }",
                         {"i": _id(item_id), "body": body})
        return str(data["create_update"]["id"])

    def column_history(self, item_id: str, column: str) -> list[ColumnEvent]:
        col = self._col_by_key.get(column)
        if not col:
            raise BoardError(f"unknown column {column}")
        new_shape = self.api_version >= "2027-01"
        fields = "id event user_id created_at data"
        sel = f"logs {{ {fields} }} cursor" if new_shape else fields
        q = (
            f'query {{ boards(ids: [{self.board_id}]) {{ activity_logs(item_ids: [{_id(item_id)}], '
            f'column_ids: [{json.dumps(col)}], limit: 500) {{ {sel} }} }} }}'
        )
        boards = self._gql(q)["boards"]
        if not boards:
            raise BoardError(f"board {self.board_id} not visible to this token")
        logs = boards[0]["activity_logs"]
        if isinstance(logs, dict):
            logs = logs.get("logs", [])
        events: list[ColumnEvent] = []
        # monday returns newest first; reverse so a stable sort keeps same-timestamp events in order
        for log in reversed(logs or []):
            try:
                data = json.loads(log.get("data") or "{}")
            except ValueError:
                continue
            if str(data.get("column_id", col)) != col:
                continue
            events.append(
                ColumnEvent(
                    column=column,
                    user_id=str(log.get("user_id") or ""),
                    at=parse_17_digit(log["created_at"]),
                    value=_event_value(data.get("value")),
                )
            )
        return sorted(events, key=lambda e: e.at)

    def download_asset(self, asset: Asset) -> bytes:
        if not asset.url:
            raise BoardError(f"asset {asset.id} has no download URL")
        resp = httpx.get(asset.url, timeout=30.0, follow_redirects=True)
        resp.raise_for_status()
        return resp.content


def _event_value(v: Any) -> str:
    """Activity-log payloads differ by column type; pull out the human-readable value."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        label = v.get("label")
        if isinstance(label, dict):
            return str(label.get("text", ""))
        if isinstance(label, str):
            return label
        if "value" in v:
            return str(v["value"])
        if "personsAndTeams" in v:
            return ",".join(str(p["id"]) for p in v["personsAndTeams"] if p.get("kind") == "person")
        if "text" in v:
            return str(v["text"])
    return json.dumps(v)
