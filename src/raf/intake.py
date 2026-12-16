"""Inbound tickets from any source: a generic JSON webhook, monday.com, Linear (or the UI).

Every source is normalized to ``IncomingTicket``. A webhook only *creates* a ticket and wakes
the factory; nothing in a payload is trusted for approval, which raf-mcp always re-reads from
the board itself before any write.

Authentication per source (declared in factory/webhooks/<source>.yaml):
- generic: the sandbox token in the URL (``?token=``), an ``Authorization: Bearer <token>``
  header, or an ``X-RAF-Signature: sha256=<hex HMAC of the raw body>`` header.
- monday:  the token in the URL (monday.com webhooks cannot send custom headers), plus its
  one-time ``challenge`` handshake.
- linear:  the token in the URL, and when a signing secret is set, the ``Linear-Signature``
  header (hex HMAC-SHA256 of the raw body) with a fresh ``webhookTimestamp``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

SOURCES = ("generic", "monday", "linear")
MAX_BODY = 1_000_000
MAX_ATTACHMENT = 4 * 1024 * 1024
LINEAR_MAX_AGE_S = 300

SAP_USER = re.compile(r"\bSAP[ _-]?user\s*(?:id)?\s*[:=]?\s*([A-Za-z][A-Za-z0-9_]{2,11})\b", re.I)


class Attachment(BaseModel):
    name: str = Field(max_length=120)
    text: str | None = Field(default=None, max_length=20000)
    content_base64: str | None = None

    def data(self) -> bytes:
        if self.content_base64:
            raw = base64.b64decode(self.content_base64, validate=True)
            if len(raw) > MAX_ATTACHMENT:
                raise ValueError(f"attachment {self.name} is larger than 4 MB")
            return raw
        return (self.text or "").encode()


class GenericTicket(BaseModel):
    """What a generic caller sends."""

    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    sap_user: str = Field(default="", max_length=12)
    external_id: str | None = Field(default=None, max_length=120)
    external_url: str | None = Field(default=None, max_length=500)
    reporter: str | None = Field(default=None, max_length=120)
    attachments: list[Attachment] = Field(default_factory=list, max_length=5)

    @field_validator("external_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v and not re.match(r"^https?://", v):
            raise ValueError("external_url must be an http(s) URL")
        return v


class IncomingTicket(BaseModel):
    source: str
    title: str
    description: str = ""
    sap_user: str = ""
    external_id: str | None = None
    external_url: str | None = None
    reporter: str | None = None
    attachments: list[tuple[str, bytes]] = Field(default_factory=list)


class Outcome(BaseModel):
    kind: Literal["ticket", "challenge", "ignored", "rejected"]
    ticket: IncomingTicket | None = None
    reason: str = ""
    challenge: str | None = None
    status: int = 200


def find_sap_user(*texts: str) -> str:
    for t in texts:
        if t and (m := SAP_USER.search(t)):
            return m.group(1).upper()
    return ""


# ----------------------------------------------------------------------------- auth
def _hmac_hex(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def token_ok(expected: str, *candidates: str | None) -> bool:
    return any(c and hmac.compare_digest(c, expected) for c in candidates)


def authenticate(source: str, token: str, body: bytes, headers: dict[str, str], query_token: str | None,
                 linear_secret: str | None = None, now_ms: int | None = None) -> str | None:
    """Return None when the delivery is authentic, or the reason it is not."""
    h = {k.lower(): v for k, v in headers.items()}
    bearer = h.get("authorization", "")
    bearer = bearer[7:].strip() if bearer.lower().startswith("bearer ") else None
    if source == "generic":
        sig = h.get("x-raf-signature", "")
        if sig.startswith("sha256=") and hmac.compare_digest(sig[7:], _hmac_hex(token, body)):
            return None
        return None if token_ok(token, query_token, bearer) else "missing or wrong token"
    if not token_ok(token, query_token):
        return "missing or wrong token in the webhook URL"
    if source == "linear" and linear_secret:
        sig = h.get("linear-signature", "")
        if not sig or not hmac.compare_digest(sig, _hmac_hex(linear_secret, body)):
            return "Linear signature does not match the signing secret"
        try:
            ts = int(json.loads(body).get("webhookTimestamp", 0))
        except (ValueError, AttributeError):
            ts = 0
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        if abs(now - ts) > LINEAR_MAX_AGE_S * 1000:
            return "Linear delivery is too old (possible replay)"
    return None


# ----------------------------------------------------------------------------- parsing
def parse(source: str, body: bytes, sap_user_column: str = "text_sap_user", linear_label: str = "sap") -> Outcome:
    if len(body) > MAX_BODY:
        return Outcome(kind="rejected", reason="payload larger than 1 MB", status=413)
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return Outcome(kind="rejected", reason="body is not JSON", status=400)
    if not isinstance(data, dict):
        return Outcome(kind="rejected", reason="body must be a JSON object", status=400)
    if source == "generic":
        return _generic(data)
    if source == "monday":
        return _monday(data, sap_user_column)
    if source == "linear":
        return _linear(data, linear_label)
    return Outcome(kind="rejected", reason=f"unknown source {source!r}", status=404)


def _generic(data: dict[str, Any]) -> Outcome:
    try:
        g = GenericTicket.model_validate(data)
        files = [(a.name, a.data()) for a in g.attachments]
    except (ValidationError, ValueError) as e:
        msg = e.errors(include_url=False) if isinstance(e, ValidationError) else str(e)
        return Outcome(kind="rejected", reason=f"invalid ticket: {msg}", status=422)
    return Outcome(kind="ticket", ticket=IncomingTicket(
        source="generic", title=g.title.strip(), description=g.description.strip(),
        sap_user=(g.sap_user or find_sap_user(g.description, g.title)).upper(), external_id=g.external_id,
        external_url=g.external_url, reporter=g.reporter, attachments=files))


def _column_text(v: Any) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        for k in ("text", "value"):
            if isinstance(v.get(k), str):
                return v[k]
        label = v.get("label")
        if isinstance(label, dict):
            return str(label.get("text", ""))
    return ""


def _monday(data: dict[str, Any], sap_user_column: str) -> Outcome:
    if "challenge" in data:
        return Outcome(kind="challenge", challenge=str(data["challenge"]))
    ev = data.get("event")
    if not isinstance(ev, dict):
        return Outcome(kind="rejected", reason="no monday.com event in the payload", status=400)
    if ev.get("type") not in ("create_pulse", "create_item"):
        return Outcome(kind="ignored", reason=f"monday.com event {ev.get('type')!r} does not create a ticket")
    cols = ev.get("columnValues") or {}
    texts = {k: _column_text(v) for k, v in cols.items()} if isinstance(cols, dict) else {}
    title = str(ev.get("pulseName") or "").strip()
    if not title:
        return Outcome(kind="rejected", reason="monday.com item has no name", status=422)
    description = "\n".join(t for k, t in texts.items() if k != sap_user_column and t and len(t) > 20)
    sap_user = texts.get(sap_user_column, "").strip().upper() or find_sap_user(title, description, *texts.values())
    board, item = ev.get("boardId"), ev.get("pulseId")
    return Outcome(kind="ticket", ticket=IncomingTicket(
        source="monday", title=title[:200], description=description[:5000], sap_user=sap_user[:12],
        external_id=f"{board}:{item}" if item else None,
        external_url=f"https://monday.com/boards/{board}/pulses/{item}" if board and item else None,
        reporter=str(ev.get("userId") or "") or None))


def _linear(data: dict[str, Any], label: str) -> Outcome:
    if data.get("type") != "Issue":
        return Outcome(kind="ignored", reason=f"Linear {data.get('type')!r} events do not create tickets")
    if data.get("action") != "create":
        return Outcome(kind="ignored", reason=f"Linear issue {data.get('action')!r} does not create a ticket")
    issue = data.get("data") or {}
    title = str(issue.get("title") or "").strip()
    description = str(issue.get("description") or "").strip()
    labels = [str(lb.get("name", "")) for lb in issue.get("labels") or [] if isinstance(lb, dict)]
    sap_user = find_sap_user(description, title)
    if not (sap_user or any(label.lower() in lb.lower() for lb in labels)):
        return Outcome(kind="ignored",
                       reason=f"not an SAP access issue (no 'SAP user: …' in the text and no label containing '{label}')")
    if not title:
        return Outcome(kind="rejected", reason="Linear issue has no title", status=422)
    actor = data.get("actor") or {}
    return Outcome(kind="ticket", ticket=IncomingTicket(
        source="linear", title=f"{issue.get('identifier', '')} {title}".strip()[:200], description=description[:5000],
        sap_user=sap_user, external_id=str(issue.get("id") or "") or None,
        external_url=data.get("url") or issue.get("url"), reporter=actor.get("name") or actor.get("email")))
