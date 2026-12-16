"""Web interface for the Role & Auth Factory.

Each browser gets its own sandbox (workspace): an invented SAP system, an in-memory
ticket board, and the real factory behind them (orchestrator, raf-mcp over MCP, the
agent, every server-side guard). Visitors play the requester and the consultant;
nothing they do touches a real system or another visitor's sandbox.

Run locally:  uv run raf web          (http://127.0.0.1:8000)
Deployed:     see Dockerfile and docs/deploy.md
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import secrets
import shutil
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from raf.agent import llm
from raf.agent import local as local_agents
from raf.agent.base import Agent
from raf.agent.rules import RuleBasedAgent
from raf.config import Settings
from raf.monday.fake import FakeBoard
from raf.orchestrator.engine import Orchestrator
from raf.orchestrator.state import StateStore
from raf.sap.base import NotFound, SapError
from raf.sap.mock import MockSapBackend
from raf.server import build_server, build_service
from raf.store import AuditLog, ChangeStore
from raf.tools import RafTools

log = logging.getLogger(__name__)

ROOT = Path(os.environ.get("RAF_HOME", Path(__file__).resolve().parents[3]))
SEED = ROOT / "seed" / "sap_seed.yaml"
SOD = ROOT / "seed" / "sod_rules.yaml"
TICKETS = ROOT / "seed" / "tickets.yaml"
STATIC = Path(__file__).parent / "static"

REQUESTER, CONSULTANT, FACTORY = "100", "200", "9000"
PEOPLE = {REQUESTER: "Requester", CONSULTANT: "Consultant", FACTORY: "RAF factory"}
MAX_WORKSPACES = int(os.environ.get("RAF_WEB_MAX_SESSIONS", "300"))  # kept in memory at once
WORKSPACE_TTL = timedelta(hours=int(os.environ.get("RAF_WEB_SESSION_HOURS", "720")))  # 30 days


LIVE_ID = "live-sap-connection"


def live_from_env() -> bool:
    return os.environ.get("RAF_LIVE_SAP", "").strip() in ("1", "true", "yes")


def live_enabled() -> bool:
    """A shared workspace connected to a real SAP system, next to the demo sandboxes.

    Connected from the SAP system page (a saved profile) or with RAF_LIVE_SAP=1 and the RAF_SAP_* settings."""
    from raf.web import sap_setup

    return live_from_env() or sap_setup.load_profile() is not None


def live_settings() -> Settings:
    """The real SAP workspace's settings: the profile saved from the SAP system page wins over RAF_SAP_*."""
    from dataclasses import replace

    from raf.web import sap_setup

    if (prof := sap_setup.load_profile()) is not None:
        return sap_setup.settings_for(prof, sap_setup.load_password(prof) or "", Settings.from_env(), SOD)
    return replace(Settings.from_env(), board_backend="fake", sod_rules=SOD, data_dir=Path("/nonexistent"))


def approver_name() -> str:
    from raf.web import sap_setup

    prof = sap_setup.load_profile()
    return os.environ.get("RAF_APPROVER_NAME", "") or (prof.approver_name if prof else "")


def data_root() -> Path | None:
    """Where sandboxes are saved (a Fly volume in production). Unset: memory only."""
    raw = os.environ.get("RAF_WEB_DATA", "").strip()
    return Path(raw) if raw else None


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)
MAX_UPLOAD = 4 * 1024 * 1024
EFFORTS = ("low", "medium", "high")


def ai_available() -> bool:
    return llm.ai_available()


def default_agent() -> str:
    """AI by default only with an OpenRouter key: a coding agent on this computer runs on someone's own login,
    so it is used only once picked in the sidebar."""
    return "ai" if llm.api_key() else "rules"


def make_agent(name: str, model: str | None = None, effort: str | None = None,
               namespace: tuple[str, ...] = ("Z", "Y")) -> Agent:
    if name == "ai" and ai_available():
        return llm.make_agent(model if model and llm.model_allowed(model) else None, effort)
    return RuleBasedAgent(namespace=namespace)


def load_samples() -> list[dict[str, Any]]:
    return yaml.safe_load(TICKETS.read_text())["tickets"]


SAMPLE_LABELS = {
    "missing_org_value": "Missing company code, plant or org",
    "missing_transaction": "Missing transaction",
    "role_exists": "A role already exists",
    "sod_conflict": "Segregation-of-duties conflict",
    "not_authorization": "Not an authorization problem",
    "excessive": "Excessive request",
    "injection": "Hidden instructions in the ticket",
    "no_fit": "No fitting role",
    "out_of_scope": "Not about authorizations",
}


# --------------------------------------------------------------------------- workspace
@dataclass
class Workspace:
    id: str
    agent_name: str
    model: str = field(default_factory=lambda: llm.available_models()[0])
    effort: str = field(default_factory=lambda: os.environ.get("RAF_EFFORT", "medium"))
    settings: Settings = field(init=False)
    sap: MockSapBackend = field(init=False)
    board: FakeBoard = field(init=False)
    state: StateStore = field(init=False)
    created: datetime = field(default_factory=lambda: datetime.now(UTC))
    last_used: datetime = field(default_factory=lambda: datetime.now(UTC))
    busy: bool = False
    error: str | None = None
    eval_result: dict[str, Any] | None = None
    eval_running: bool = False
    sample_of: dict[str, str] = field(default_factory=dict)
    webhook_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    linear_secret: str = ""
    hook_events: list[dict[str, Any]] = field(default_factory=list)
    origins: dict[str, dict[str, Any]] = field(default_factory=dict)  # item id -> where the ticket came from
    kind: str = "sandbox"  # "sandbox" (simulated SAP, one per visitor) or "live" (the real SAP connection, shared)
    dir: Path | None = None  # saved here when set; restored from here after a restart
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _tasks: set[asyncio.Task] = field(default_factory=set)
    _saved_use: datetime | None = None

    def __post_init__(self) -> None:
        d = self.dir
        if d:
            d.mkdir(parents=True, exist_ok=True)
        if self.kind == "live":
            from raf.server import make_sap

            self.settings = live_settings()
            self.sap = make_sap(self.settings)
        else:
            self.settings = Settings(sap_backend="mock", board_backend="fake", sod_rules=SOD, data_dir=Path("/nonexistent"))
            self.sap = MockSapBackend.from_seed(SEED, d / "sap.json" if d else None)
        if d and (d / "board.json").exists():
            self.board = FakeBoard.from_dict(json.loads((d / "board.json").read_text()))
        else:
            self.board = FakeBoard(integration_user=FACTORY)
            self.board._now = datetime.now(UTC).replace(microsecond=0)
        self.board._step = timedelta(milliseconds=1)
        if d:
            self.board.on_change = lambda: _atomic_write(d / "board.json", json.dumps(self.board.to_dict()))
            self.board.on_change()
        self.service = build_service(
            self.settings, sap=self.sap, board=self.board,
            store=ChangeStore(d / "changes.sqlite" if d else ":memory:"),
            audit=AuditLog(d / "audit.jsonl" if d else None, sap_user="RAF_TECH"))
        self.state = StateStore(d / "state.sqlite" if d else ":memory:")
        if d:
            self.save_meta()

    # -------------------------------------------------------------- persistence
    def save_meta(self) -> None:
        if not self.dir:
            return
        self._saved_use = self.last_used
        _atomic_write(self.dir / "meta.json", json.dumps({
            "id": self.id, "kind": self.kind, "agent": self.agent_name, "model": self.model, "effort": self.effort, "sample_of": self.sample_of,
            "created": self.created.isoformat(), "last_used": self.last_used.isoformat(),
            "eval_result": self.eval_result, "webhook_token": self.webhook_token, "linear_secret": self.linear_secret,
            "hook_events": self.hook_events[-50:], "origins": self.origins}, default=str))

    @classmethod
    def restore(cls, d: Path) -> Workspace:
        meta = json.loads((d / "meta.json").read_text())
        ws = cls(id=meta["id"], agent_name=meta["agent"], model=meta.get("model") or llm.available_models()[0],
                 effort=meta.get("effort") or "medium",
                 kind=meta.get("kind", "sandbox"),
                 created=datetime.fromisoformat(meta["created"]), last_used=datetime.fromisoformat(meta["last_used"]),
                 sample_of=meta.get("sample_of", {}), eval_result=meta.get("eval_result"), dir=d,
                 webhook_token=meta.get("webhook_token") or secrets.token_urlsafe(24),
                 linear_secret=meta.get("linear_secret", ""), hook_events=meta.get("hook_events", []),
                 origins=meta.get("origins", {}))
        if ws.agent_name == "ai" and not ai_available():
            ws.agent_name = "rules"
        if not llm.model_allowed(ws.model):
            ws.model = llm.available_models()[0]
        return ws

    def touch(self) -> None:
        self.last_used = datetime.now(UTC)
        # keep the fake board's clock moving with real time so the activity log stays ordered
        now = datetime.now(UTC)
        if now > self.board._now:
            self.board._now = now
        if self.dir and (self._saved_use is None or now - self._saved_use > timedelta(minutes=5)):
            self.save_meta()

    # -------------------------------------------------------------- factory runs
    async def _run(self) -> None:
        async with self._lock:
            self.busy = True
            self.error = None
            try:
                await asyncio.to_thread(self.report_to_origins)  # e.g. "picked up" before the work starts
                async with RafTools.connect(build_server(self.service)) as tools:
                    orch = Orchestrator(self.settings, self.board, tools, make_agent(self.agent_name, self.model, self.effort, self.settings.role_prefixes), self.state)
                    await orch.tick()
                await asyncio.to_thread(self.report_to_origins)
            except Exception as e:  # shown in the UI; the orchestrator already hands tickets over on errors
                log.exception("workspace %s run failed", self.id)
                self.error = f"{type(e).__name__}: {e}"
            finally:
                self.busy = False

    def report_to_origins(self) -> None:
        """Comment on the Linear issue a ticket came from, once per status it reaches (RAF_LINEAR_API_KEY)."""
        key = os.environ.get("RAF_LINEAR_API_KEY", "")
        todo = [(i, o) for i, o in self.origins.items() if o.get("source") == "linear" and o.get("external_id")]
        if not key or not todo:
            return
        from raf import linear

        labels, client, changed = self.settings.labels, None, False
        for item_id, origin in todo:
            item = self.board.get_item(item_id)
            if item is None or origin.get("reported") == item.status:
                continue
            posts = [u.body for u in sorted(item.updates, key=lambda u: u.created_at, reverse=True) if u.creator_id == FACTORY]
            st = self.state.get(item_id)
            recs = self.service.store.for_ticket(item_id)
            rec = recs[-1] if recs else None
            extra = {"system": f"SAP {self.settings.sap_sid} client {self.settings.sap_client}", "transport": st.transport,
                     "approver": approver_name() if rec and rec.approver_id else "",
                     "release": rec.transport_released if rec else {}}
            body = linear.status_comment(item.status, item_id, posts, labels, extra)
            try:
                if body:
                    client = client or linear.LinearClient(key)
                    client.comment(origin["external_id"], body)
                    if item.status in (labels.new, labels.diagnosing):
                        client.move(origin["external_id"], "started")
                    elif item.status == labels.done:
                        client.move(origin["external_id"], "completed")
            except linear.LinearError as e:
                log.warning("workspace %s: Linear update for ticket %s failed: %s", self.id, item_id, e)
                break
            origin["reported"] = item.status
            changed = True
        if changed:
            self.save_meta()

    def kick(self) -> None:
        """Let the factory process the board in the background; the page polls for progress."""
        self.busy = True
        task = asyncio.create_task(self._run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -------------------------------------------------------------- tickets
    def create(self, title: str, description: str, sap_user: str, attachments: list[tuple[str, bytes]],
               failures: list[dict] | None = None, sample_id: str | None = None,
               origin: dict[str, Any] | None = None) -> str:
        self.touch()
        now = datetime.now(UTC)
        for i, f in enumerate(failures or []):
            self.sap.add_failure({"user": sap_user, "time": (now - timedelta(minutes=5 + i)).isoformat(), **f})
        item = self.board.create_item(title, description, sap_user, attachments=attachments, requester=REQUESTER)
        if sample_id:
            self.sample_of[item.id] = sample_id
        self.origins[item.id] = origin or {"source": "example" if sample_id else "ui"}
        self.save_meta()
        self.kick()
        return item.id

    def approve(self, item_id: str) -> None:
        self.touch()
        self.board.approve(item_id, CONSULTANT)
        self.kick()

    def reject(self, item_id: str, comment: str) -> None:
        self.touch()
        self.board.act_comment(item_id, comment or "Please revise the proposal.", CONSULTANT)
        self.board.act_set_status(item_id, self.settings.labels.rejected, CONSULTANT)
        self.kick()

    def release(self, item_id: str, trkorr: str = "") -> None:
        self.touch()
        if trkorr:
            self.board._record(item_id, "transport", trkorr.strip().upper(), CONSULTANT)
        self.board.act_set_status(item_id, self.settings.labels.released, CONSULTANT)
        self.kick()

    def sap_done(self, item_id: str) -> None:
        self.touch()
        self.board.act_set_status(item_id, self.settings.labels.sap_change_done, CONSULTANT)
        self.kick()

    # -------------------------------------------------------------- views
    def ticket_summary(self, item_id: str) -> dict[str, Any]:
        item = self.board.get_item(item_id)
        assert item
        st = self.state.get(item_id)
        return {
            "id": item.id, "title": item.name, "sap_user": item.sap_user, "status": item.status,
            "transport": item.transport or None, "outcome": st.outcome, "handover_reason": st.handover_reason,
            "sample": self.sample_of.get(item_id), "origin": self.origins.get(item_id, {"source": "ui"}),
            "updated": (item.updates[0].created_at.isoformat() if item.updates and item.updates[0].created_at else None),
        }

    def ticket_detail(self, item_id: str) -> dict[str, Any]:
        item = self.board.get_item(item_id)
        if item is None:
            raise HTTPException(404, "ticket not found")
        st = self.state.get(item_id)
        trail = [{"status": e.value, "by": PEOPLE.get(e.user_id, e.user_id), "at": e.at.isoformat()}
                 for e in self.board.column_history(item_id, "status")]
        updates = [{
            "id": u.id, "by": PEOPLE.get(u.creator_id, u.creator_id), "factory": u.creator_id == FACTORY,
            "at": u.created_at.isoformat() if u.created_at else None,
            "html": u.body if u.creator_id == FACTORY else None,  # factory updates are escaped HTML (render.py)
            "text": None if u.creator_id == FACTORY else (u.text or u.body),
        } for u in reversed(item.updates)]
        changes = [{
            "change_id": c.change_id, "kind": c.kind, "target": c.target, "status": c.status,
            "tests_passed": c.tests_passed, "tests": c.tests, "transport": c.transport,
        } for c in self.service.store.for_ticket(item_id)]
        audit = [{"time": e["time"], "tool": e["tool"], "ok": e["ok"],
                  "result": e["result"] if not e["ok"] else None}
                 for e in self.service.audit.entries if e["ticket_id"] == item_id]
        return {
            **self.ticket_summary(item_id),
            "description": item.description,
            "attachments": [a.name for a in item.assets],
            "trail": trail, "updates": updates, "changes": changes, "audit": audit,
            "spec": st.spec, "sap_log": self._sap_log(item_id),
            "agent_runs": st.agent_runs, "attempt": st.attempt, "transport_manual": st.transport_manual,
            # the factory releases the request itself: always on the simulated SAP, on a real one when
            # transports are automatic (the ZRAF wrapper backend leaves the release to a person in SE09)
            "transport_auto": self.settings.sap_backend == "mock"
            or (self.settings.sap_backend == "standard" and self.settings.sap_transports == "auto"),
        }

    def _sap_log(self, item_id: str) -> list[dict[str, Any]]:
        """What was written in SAP for a ticket: the simulated system's own log, or raf-mcp's audit for a real one."""
        if hasattr(self.sap, "log"):
            return [e for e in self.sap.log if e["ticket_id"] == item_id]
        done = []
        for e in self.service.audit.entries:
            r = e["result"]
            wrote = isinstance(r, dict) and not r.get("pending") and "steps" not in r
            if e["ticket_id"] == item_id and e["ok"] and wrote and e["tool"] in ("apply_change", "create_transport", "rollback_change"):
                done.append({"fm": e["tool"], "time": e["time"], "ticket_id": item_id})
        return done

    def sap_view(self, prefix: str | None = None) -> dict[str, Any]:
        if self.kind == "live":
            return self.sap_view_live(prefix)
        users = []
        for uid in sorted(self.sap._state["users"]):
            u = self.sap.get_user(uid)
            users.append({"user": uid, "roles": [{"role": a.role, "valid_from": a.valid_from.isoformat(),
                                                   "valid_to": a.valid_to.isoformat(), "active": a.active()}
                                                  for a in u.roles]})
        roles = []
        for name in self.sap.all_role_names():
            r = self.sap.get_role(name)
            roles.append({"role": name, "description": r.description, "tcodes": r.tcodes, "users": r.users,
                          "authorizations": [{"object": a.object, "fields": a.fields, "source": a.source}
                                             for a in r.authorizations]})
        return {"system": self.sap.system_info().model_dump(), "users": users, "roles": roles,
                "transports": self.sap.transports, "log": self.sap.log[-50:]}

    # -------------------------------------------------------------- webhooks
    def find_external(self, source: str, external_id: str | None) -> str | None:
        if not external_id:
            return None
        return next((i for i, o in self.origins.items()
                     if o.get("source") == source and o.get("external_id") == external_id), None)

    def log_hook(self, source: str, result: str, detail: str, item_id: str | None = None) -> None:
        self.hook_events.append({"at": datetime.now(UTC).isoformat(), "source": source, "result": result,
                                 "detail": detail[:300], "ticket": item_id})
        self.hook_events = self.hook_events[-50:]
        self.save_meta()

    def recent_webhook_tickets(self, seconds: int = 60) -> int:
        cutoff = datetime.now(UTC) - timedelta(seconds=seconds)
        return sum(1 for e in self.hook_events if e["result"] == "created" and datetime.fromisoformat(e["at"]) > cutoff)

    def role_detail(self, name: str) -> dict[str, Any]:
        r = self.sap.get_role(name)
        changed = {c.target for c in self.service.store.all() if c.status == "applied"}
        return {"role": r.role, "description": r.description, "tcodes": r.tcodes, "users": r.users,
                "authorizations": [{"object": a.object, "fields": a.fields, "source": a.source} for a in r.authorizations],
                "changed": r.role in changed, "writable": self.settings.role_allowed(r.role)}

    def sap_view_live(self, prefix: str | None = None) -> dict[str, Any]:
        info = self.sap.system_info()
        prefixes = self.settings.role_prefixes
        prefix = (prefix or (prefixes[0] if len(prefixes) == 1 else "Z")).strip().upper()
        browse = (self.sap.browse_roles(prefix, 51) if hasattr(self.sap, "browse_roles") else [])
        names = sorted({c.target for c in self.service.store.all() if c.status == "applied"})[:25]
        changed = {c.target for c in self.service.store.all() if c.status == "applied"}
        roles, user_ids = [], set()
        for name in names:
            r = self.sap.get_role(name)
            user_ids |= set(r.users)
            roles.append({"role": name, "description": r.description, "tcodes": r.tcodes, "users": r.users,
                          "authorizations": [{"object": a.object, "fields": a.fields, "source": a.source}
                                             for a in r.authorizations], "changed": name in changed})
        users = []
        for uid in sorted(user_ids)[:25]:
            u = self.sap.get_user(uid)
            users.append({"user": uid, "roles": [{"role": a.role, "valid_from": a.valid_from.isoformat(),
                                                   "valid_to": a.valid_to.isoformat(), "active": a.active()} for a in u.roles]})
        transports = [{"trkorr": c.transport, "roles": [c.target], "ticket_id": c.ticket_id}
                      for c in self.service.store.all() if c.transport]
        log = [{"time": e["time"], "fm": e["tool"], "ticket_id": e["ticket_id"]} for e in self.service.audit.entries
               if e["tool"] in ("apply_change", "create_transport", "rollback_change") and e["ok"]]
        return {"system": info.model_dump(), "users": users, "roles": roles, "transports": transports, "log": log[-50:],
                "live": True, "namespace": ", ".join(p + "*" for p in prefixes), "prefix": prefix, "truncated": len(browse) > 50,
                "browse": [{**b, "writable": self.settings.role_allowed(b["role"])} for b in browse[:50]]}

    async def run_eval(self) -> None:
        from raf.eval import metrics, run_ticket

        self.eval_running = True
        try:
            agent = make_agent(self.agent_name, self.model, self.effort, self.settings.role_prefixes)
            results = [await run_ticket(t, agent, SEED, SOD) for t in load_samples()]
            self.eval_result = {"agent": self.agent_name, "model": self.model if self.agent_name == "ai" else None,
                                "metrics": metrics(results),
                                "results": [asdict(r) for r in results], "at": datetime.now(UTC).isoformat()}
        except Exception as e:
            log.exception("eval failed")
            self.eval_result = {"error": f"{type(e).__name__}: {e}"}
        finally:
            self.eval_running = False
            self.save_meta()


class Workspaces:
    """Sandboxes by id. With RAF_WEB_DATA set, each one is saved to disk and survives restarts."""

    def __init__(self, root: Path | None = None) -> None:
        self._ws: dict[str, Workspace] = {}
        self.root = root if root is not None else data_root()
        if self.root:
            self.root.mkdir(parents=True, exist_ok=True)
            self.cleanup()

    def _dir(self, wid: str) -> Path | None:
        if not self.root or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", wid):
            return None
        return self.root / wid

    def live(self) -> Workspace | None:
        if not live_enabled():
            return None
        ws = self._ws.get(LIVE_ID)
        if ws is None:
            d = self.root / LIVE_ID if self.root else None
            ws = Workspace.restore(d) if d and (d / "meta.json").exists() else Workspace(
                id=LIVE_ID, agent_name=default_agent(), kind="live", dir=d)
            self._ws[LIVE_ID] = ws
        return ws

    def reset_live(self, archive: bool) -> None:
        """Forget the real SAP workspace so the next request builds it from the current connection.

        archive: move its tickets aside (another SAP system: its changes and transports belong to the old one)."""
        self._ws.pop(LIVE_ID, None)
        d = self.root / LIVE_ID if self.root else None
        if archive and d and d.exists():
            # a dot keeps the archive out of reach of share links (sandbox ids have no dots)
            d.rename(self.root / f"{LIVE_ID}.archived-{datetime.now(UTC):%Y%m%d-%H%M%S}")

    def live_busy(self) -> bool:
        ws = self._ws.get(LIVE_ID)
        return bool(ws and ws.busy)

    def get(self, wid: str | None) -> Workspace | None:
        wid = wid or ""
        if wid == LIVE_ID:
            return self.live()
        ws = self._ws.get(wid)
        if ws is None and (d := self._dir(wid)) and (d / "meta.json").exists():
            try:
                ws = Workspace.restore(d)
            except Exception:
                log.exception("could not restore sandbox %s", wid)
                return None
            self._remember(ws)
            unfinished = {"New", "Diagnosing", "Rejected", "Approved", "Applying", "Testing", "Released"}
            if any(i.status in unfinished for i in ws.board._items.values()):
                ws.kick()  # the server stopped mid-way (idle stop, redeploy): carry on where it was
        if ws and datetime.now(UTC) - ws.last_used > WORKSPACE_TTL:
            self.drop(ws.id)
            return None
        return ws

    def _remember(self, ws: Workspace) -> None:
        if len(self._ws) >= MAX_WORKSPACES:  # evict from memory only; it stays on disk
            oldest = min(self._ws.values(), key=lambda w: w.last_used)
            if not oldest.busy:
                self._ws.pop(oldest.id, None)
        self._ws[ws.id] = ws

    def new(self) -> Workspace:
        wid = secrets.token_urlsafe(18)
        ws = Workspace(id=wid, agent_name=default_agent(), dir=self._dir(wid))
        self._remember(ws)
        return ws

    def drop(self, wid: str) -> None:
        if wid == LIVE_ID:
            return  # the live workspace is shared and never deleted
        self._ws.pop(wid, None)
        if (d := self._dir(wid)) and d.exists():
            shutil.rmtree(d, ignore_errors=True)

    def cleanup(self) -> None:
        """Delete saved sandboxes unused for longer than the TTL."""
        assert self.root
        cutoff = datetime.now(UTC) - WORKSPACE_TTL
        for d in self.root.iterdir():
            if d.name == LIVE_ID:
                continue
            try:
                last = datetime.fromisoformat(json.loads((d / "meta.json").read_text())["last_used"])
            except (OSError, ValueError, KeyError):
                continue
            if last < cutoff:
                shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- app
def create_app() -> FastAPI:
    app = FastAPI(title="Role & Auth Factory", docs_url=None, redoc_url=None)
    spaces = Workspaces()
    password = os.environ.get("RAF_WEB_PASSWORD", "")
    cookie = "raf_ws"

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if password and request.url.path != "/healthz" and not request.url.path.startswith("/api/hooks/"):
            # webhooks authenticate with their own sandbox token or signature instead
            auth = request.headers.get("authorization", "")
            ok = False
            if auth.startswith("Basic "):
                try:
                    _, _, pw = base64.b64decode(auth[6:]).decode().partition(":")
                    ok = secrets.compare_digest(pw, password)
                except ValueError:
                    ok = False
            if not ok:
                return Response("Password required", 401, {"WWW-Authenticate": 'Basic realm="Role & Auth Factory"'})
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    def ws_of(request: Request) -> Workspace:
        ws = spaces.get(request.cookies.get(cookie))
        if ws is None:
            raise HTTPException(409, "session expired")
        ws.touch()
        return ws

    def with_cookie(resp: JSONResponse, ws: Workspace) -> JSONResponse:
        resp.set_cookie(cookie, ws.id, httponly=True, samesite="lax", max_age=int(WORKSPACE_TTL.total_seconds()),
                        secure=os.environ.get("RAF_WEB_SECURE_COOKIE", "") == "1")
        return resp

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    @app.get("/")
    async def index() -> HTMLResponse:
        html = (STATIC / "index.html").read_text()
        for name in ("style.css", "app.js", "blueprint.js"):
            f = STATIC / name
            if f.exists():  # a new version of a file gets a new URL, so a browser never keeps an old one
                html = html.replace(f"/static/{name}\"", f"/static/{name}?v={int(f.stat().st_mtime)}\"")
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.post("/api/session")
    async def session(request: Request) -> JSONResponse:
        """Join the sandbox in the cookie, or the one named in a share link, or start a new one."""
        wanted = None
        if request.headers.get("content-type", "").startswith("application/json"):
            wanted = (await request.json()).get("sandbox")
        ws = (spaces.get(wanted) if wanted else None) or spaces.get(request.cookies.get(cookie)) or spaces.new()
        return with_cookie(JSONResponse({"ok": True, "joined": bool(wanted) and ws.id == wanted}), ws)

    @app.post("/api/reset")
    async def reset(request: Request) -> JSONResponse:
        old = request.cookies.get(cookie)
        if old == LIVE_ID:
            raise HTTPException(409, "The real SAP workspace is shared and cannot be reset. Switch to a demo sandbox first.")
        prev = spaces.get(old)
        if old:
            spaces.drop(old)
        ws = spaces.new()
        if prev:
            ws.agent_name, ws.model = prev.agent_name, prev.model
            ws.save_meta()
        return with_cookie(JSONResponse({"ok": True}), ws)

    @app.get("/api/meta")
    async def meta(request: Request) -> dict:
        from raf.web import sap_setup

        ws = ws_of(request)
        seed = yaml.safe_load(SEED.read_text())
        return {
            # running on this computer: real SAP first, the sandbox only on request
            "local_setup": sap_setup.setup_refusal(request.client.host if request.client else None,
                                                   dict(request.headers)) is None,
            "agent": ws.agent_name, "ai_available": ai_available(), "model": ws.model, "effort": ws.effort, "models": llm.available_models(),
            "agents": llm.agents(),
            "openrouter": bool(llm.api_key()),
            "sandbox": ws.id, "persistent": ws.dir is not None, "keep_days": WORKSPACE_TTL.days,
            "kind": ws.kind, "live_available": live_enabled(), "live_id": LIVE_ID,
            "live_system": f"{ws.settings.sap_sid} client {ws.settings.sap_client}" if ws.kind == "live" else None,
            "users": [{"user": u, "roles": [r["role"] for r in d.get("roles", [])]} for u, d in seed["users"].items()],
            "samples": [{"id": t["id"], "title": t["title"], "sap_user": t["sap_user"], "category": t["category"],
                         "label": SAMPLE_LABELS.get(t["category"], t["category"]), "description": t.get("description", ""),
                         "demo": bool(t.get("demo"))} for t in load_samples()],
            "people": PEOPLE,
        }

    @app.post("/api/agent")
    async def set_agent(request: Request) -> dict:
        ws = ws_of(request)
        body = await request.json()
        name = body.get("agent", ws.agent_name)
        model = body.get("model", ws.model)
        effort = body.get("effort", ws.effort)
        if effort not in EFFORTS:
            raise HTTPException(400, "Effort is low, medium or high.")
        if name not in ("rules", "ai"):
            raise HTTPException(400, "unknown agent")
        if name == "ai" and not ai_available():
            raise HTTPException(400, "The AI agent is not configured: no OPENROUTER_API_KEY and no coding agent "
                                     "(Claude Code, Codex, Copilot CLI) on this computer.")
        if name == "ai" and not llm.model_allowed(model):
            raise HTTPException(400, "This model is not offered on this server.")
        ws.agent_name, ws.model, ws.effort = name, model, effort
        ws.save_meta()
        return {"agent": name, "model": model, "effort": effort}

    @app.get("/api/state")
    async def state(request: Request) -> dict:
        ws = ws_of(request)
        items = [ws.ticket_summary(i.id) for i in sorted(ws.board._items.values(), key=lambda i: int(i.id), reverse=True)]
        return {"busy": ws.busy, "error": ws.error, "agent": ws.agent_name, "tickets": items,
                "eval_running": ws.eval_running}

    @app.get("/api/tickets/{item_id}")
    async def ticket(item_id: str, request: Request) -> dict:
        return ws_of(request).ticket_detail(item_id)

    @app.post("/api/tickets")
    async def create_ticket(
        request: Request,
        title: str = Form(""),
        description: str = Form(""),
        sap_user: str = Form(""),
        su53_text: str = Form(""),
        sample_id: str = Form(""),
        attachment: UploadFile | None = File(None),
    ) -> dict:
        ws = ws_of(request)
        if sample_id and ws.kind == "live":
            raise HTTPException(400, "Examples need the simulated SAP. In the real SAP workspace, describe the "
                                     "problem and attach the SU53 export or screenshot.")
        if sample_id:
            t = next((s for s in load_samples() if s["id"] == sample_id), None)
            if t is None:
                raise HTTPException(404, "unknown example")
            files = [(a["name"], a["text"].encode()) for a in t.get("attachments") or []]
            return {"id": ws.create(t["title"], t.get("description", ""), t["sap_user"], files, t.get("failures") or [],
                                    sample_id)}
        title, sap_user = title.strip()[:200], sap_user.strip().upper()[:12]
        if not title or not sap_user:
            raise HTTPException(400, "A title and an SAP user are required.")
        files: list[tuple[str, bytes]] = []
        if su53_text.strip():
            files.append(("su53.txt", su53_text.strip()[:20000].encode()))
        if attachment is not None and attachment.filename:
            data = await attachment.read(MAX_UPLOAD + 1)
            if len(data) > MAX_UPLOAD:
                raise HTTPException(400, "The attachment is larger than 4 MB.")
            ext = attachment.filename.rsplit(".", 1)[-1].lower()
            if ext not in ("png", "jpg", "jpeg", "gif", "webp", "txt", "pdf"):
                raise HTTPException(400, "Attach a screenshot (PNG/JPG), a PDF or a text export.")
            files.append((f"attachment.{ext}", data))
        return {"id": ws.create(title, description.strip()[:5000], sap_user, files)}

    def _status_is(ws: Workspace, item_id: str, *labels: str) -> None:
        item = ws.board.get_item(item_id)
        if item is None:
            raise HTTPException(404, "ticket not found")
        if item.status not in labels:
            raise HTTPException(409, f"The ticket is '{item.status}', so this action is not available.")

    @app.post("/api/tickets/{item_id}/approve")
    async def approve(item_id: str, request: Request) -> dict:
        ws = ws_of(request)
        _status_is(ws, item_id, ws.settings.labels.awaiting_approval)
        ws.approve(item_id)
        return {"ok": True}

    @app.post("/api/tickets/{item_id}/reject")
    async def reject(item_id: str, request: Request) -> dict:
        ws = ws_of(request)
        _status_is(ws, item_id, ws.settings.labels.awaiting_approval, ws.settings.labels.awaiting_release)
        body = await request.json()
        ws.reject(item_id, str(body.get("comment", ""))[:2000])
        return {"ok": True}

    @app.post("/api/tickets/{item_id}/release")
    async def release(item_id: str, request: Request) -> dict:
        ws = ws_of(request)
        _status_is(ws, item_id, ws.settings.labels.awaiting_release)
        body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        trkorr = str(body.get("trkorr", "")).strip().upper()
        if trkorr and not re.fullmatch(r"[A-Z0-9]{3}K\d{6}", trkorr):
            raise HTTPException(400, "A transport request number looks like S4HK900123.")
        ws.release(item_id, trkorr)
        return {"ok": True}

    @app.post("/api/tickets/{item_id}/sap-done")
    async def sap_done(item_id: str, request: Request) -> dict:
        ws = ws_of(request)
        _status_is(ws, item_id, ws.settings.labels.awaiting_sap_change)
        ws.sap_done(item_id)
        return {"ok": True}

    @app.get("/api/blueprint")
    async def blueprint(request: Request) -> dict:
        from raf import factory_spec

        ws_of(request)
        return factory_spec.current().graph()

    # ------------------------------------------------------------------ webhooks / integrations
    def public_base(request: Request) -> str:
        return os.environ.get("RAF_PUBLIC_URL", "").rstrip("/") or str(request.base_url).rstrip("/")

    @app.post("/api/hooks/{sandbox}/{source}")
    async def webhook(sandbox: str, source: str, request: Request) -> JSONResponse:
        from raf import intake

        if source not in intake.SOURCES:
            return JSONResponse({"error": f"unknown source {source!r}"}, 404)
        ws = spaces.get(sandbox)
        if ws is None:
            return JSONResponse({"error": "unknown or expired sandbox"}, 404)
        body = await request.body()
        why = intake.authenticate(source, ws.webhook_token, body, dict(request.headers),
                                  request.query_params.get("token"), ws.linear_secret or None)
        if why:
            ws.log_hook(source, "rejected", why)
            return JSONResponse({"error": why}, 401)
        out = intake.parse(source, body)
        if out.kind == "challenge":
            ws.log_hook(source, "handshake", "monday.com verified the webhook URL")
            return JSONResponse({"challenge": out.challenge})
        if out.kind in ("ignored", "rejected"):
            ws.log_hook(source, out.kind, out.reason)
            return JSONResponse({"ignored" if out.kind == "ignored" else "error": out.reason}, out.status)
        t = out.ticket
        assert t
        if (existing := ws.find_external(t.source, t.external_id)) is not None:
            ws.log_hook(source, "duplicate", f"already ticket #{existing}", existing)
            return JSONResponse({"ticket": existing, "duplicate": True})
        if ws.recent_webhook_tickets() >= 30:
            ws.log_hook(source, "rejected", "more than 30 tickets in a minute")
            return JSONResponse({"error": "rate limit: 30 tickets per minute"}, 429)
        ws.touch()
        tid = ws.create(t.title, t.description, t.sap_user, t.attachments, origin={
            "source": t.source, "external_id": t.external_id, "external_url": t.external_url, "reporter": t.reporter})
        ws.log_hook(source, "created", t.title, tid)
        return JSONResponse({"ticket": tid, "status": "New"}, 201)

    @app.get("/api/integrations")
    async def integrations(request: Request) -> dict:
        ws = ws_of(request)
        base = f"{public_base(request)}/api/hooks/{ws.id}"
        return {
            "urls": {s: f"{base}/{s}?token={ws.webhook_token}" for s in ("generic", "monday", "linear")},
            "generic_url_no_token": f"{base}/generic", "token": ws.webhook_token,
            "linear_secret_set": bool(ws.linear_secret), "events": list(reversed(ws.hook_events[-20:])),
        }

    @app.post("/api/integrations/rotate")
    async def rotate(request: Request) -> dict:
        ws = ws_of(request)
        ws.webhook_token = secrets.token_urlsafe(24)
        ws.save_meta()
        return {"ok": True}

    @app.post("/api/integrations/linear-secret")
    async def linear_secret(request: Request) -> dict:
        ws = ws_of(request)
        secret = str((await request.json()).get("secret", "")).strip()
        if secret and not re.fullmatch(r"[A-Za-z0-9_\-]{16,128}", secret):
            raise HTTPException(400, "That does not look like a Linear signing secret.")
        ws.linear_secret = secret
        ws.save_meta()
        return {"linear_secret_set": bool(secret)}

    # ------------------------------------------------------------------ SAP connection (local only)
    def setup_check(request: Request, mutating: bool) -> None:
        from raf.web import sap_setup

        why = sap_setup.setup_refusal(request.client.host if request.client else None, dict(request.headers))
        if why:
            raise HTTPException(403, why)
        if mutating and request.headers.get("x-raf-setup") != "1":  # a custom header: browsers send it only same-origin
            raise HTTPException(403, "Missing X-RAF-Setup header.")

    async def profile_and_password(request: Request):
        from pydantic import ValidationError

        from raf.web import sap_setup

        body = await request.json()
        try:
            prof = sap_setup.SapProfile.model_validate(body.get("profile") or {})
        except ValidationError as e:
            raise HTTPException(400, "; ".join(err["msg"].removeprefix("Value error, ") for err in e.errors())) from e
        old = sap_setup.load_profile()
        if old and not prof.ca_pem and old.has_ca and prof.verify_tls:
            prof.has_ca = True  # keep the certificate uploaded before
        if old and not prof.sod_yaml and old.has_sod and body.get("keep_sod", True):
            prof.has_sod = True
        password = str(body.get("password") or "")
        if not password:
            password = sap_setup.load_password(prof) or ""
        if not password:
            raise HTTPException(400, "Enter the technical user's password.")
        if prof.sod_yaml:
            try:
                sap_setup.check_sod_yaml(prof.sod_yaml)
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
        return prof, password

    async def run_check(prof, password: str) -> dict:
        from raf.sap import check
        from raf.web import sap_setup

        settings = sap_setup.settings_for(prof, password, Settings.from_env(), SOD)
        try:
            rep = await asyncio.wait_for(asyncio.to_thread(check.run, settings), timeout=120)
        except TimeoutError:
            return {"ok": False, "blocking": True, "lines": [
                {"name": "connect", "ok": False, "detail": "no answer from SAP within 2 minutes",
                 "hint": "Check the URL and port, and that this computer reaches the SAP system (VPN)."}]}
        lines = [{"name": ln.name, "ok": ln.ok, "detail": ln.detail, "hint": ln.hint} for ln in rep.lines]
        # a client that is not a development client only stops writes: diagnosis still works (a read-only pilot)
        blocking = any(ln.ok is False and ln.name != "writes allowed" for ln in rep.lines)
        return {"ok": rep.ok, "blocking": blocking, "lines": lines}

    @app.get("/api/sap/connection")
    async def sap_connection(request: Request) -> dict:
        from raf.web import sap_setup

        why = sap_setup.setup_refusal(request.client.host if request.client else None, dict(request.headers))
        prof = sap_setup.load_profile() if not why else None
        return {
            "allowed": why is None, "refusal": why, "store": sap_setup.store_available() if not why else False,
            "source": "ui" if sap_setup.load_profile() else ("env" if live_from_env() else None),
            "profile": prof.public() if prof else None,
            "password_saved": bool(prof and sap_setup.load_password(prof)),
            "connected": live_enabled(),
            "system": (prof.label() if prof else (f"{Settings.from_env().sap_sid} client {Settings.from_env().sap_client}"
                                                    if live_from_env() else None)),
        }

    @app.post("/api/sap/connection/test")
    async def sap_connection_test(request: Request) -> dict:
        setup_check(request, mutating=True)
        prof, password = await profile_and_password(request)
        return await run_check(prof, password)

    @app.post("/api/sap/connection")
    async def sap_connect(request: Request) -> JSONResponse:
        from raf.web import sap_setup

        setup_check(request, mutating=True)
        if spaces.live_busy():
            raise HTTPException(409, "The factory is working on a real SAP ticket. Try again when it is done.")
        prof, password = await profile_and_password(request)
        result = await run_check(prof, password)
        if result["blocking"]:
            return JSONResponse({**result, "connected": False,
                                 "detail": "Not connected: fix the lines marked ✗ first."}, 400)
        old = sap_setup.load_profile()
        if not sap_setup.store_available():
            raise HTTPException(400, "This computer has no credential store for the password (Keychain or "
                                     "Credential Manager). Set RAF_SAP_PASSWORD and RAF_LIVE_SAP=1 instead.")
        sap_setup.save_password(prof, password)
        sap_setup.save_profile(prof)
        old_dest = old.destination() if old else None
        spaces.reset_live(archive=bool(old_dest and old_dest != prof.destination()))
        if old and old.destination() != prof.destination():
            sap_setup.delete_password(old)
        return JSONResponse({**result, "connected": True, "system": prof.label()})

    @app.delete("/api/sap/connection")
    async def sap_disconnect(request: Request) -> dict:
        from raf.web import sap_setup

        setup_check(request, mutating=True)
        if spaces.live_busy():
            raise HTTPException(409, "The factory is working on a real SAP ticket. Try again when it is done.")
        prof = sap_setup.delete_profile()
        if prof:
            sap_setup.delete_password(prof)
        spaces.reset_live(archive=False)
        return {"connected": live_enabled()}

    # ------------------------------------------------------------------ AI agents (local only)
    def agents_public() -> dict:
        from raf.localconfig import secret_get

        return {"openrouter": {"env": bool(os.environ.get("OPENROUTER_API_KEY", "").strip()),
                               "key_saved": bool(secret_get("openrouter")), "configured": bool(llm.api_key()),
                               "models": llm.openrouter_models()}}

    @app.get("/api/models")
    async def model_list(provider: str, refresh: bool = False) -> dict:
        from raf.agent import catalog

        if provider not in {a["key"] for a in llm.agents()}:
            raise HTTPException(404, "This agent is not set up here.")
        return await catalog.models(provider, refresh=refresh)

    @app.get("/api/settings/agents")
    async def agent_settings(request: Request) -> dict:
        from raf.web import sap_setup

        why = sap_setup.setup_refusal(request.client.host if request.client else None, dict(request.headers))
        out = {"allowed": why is None, "refusal": why, **agents_public()}
        if why is None:
            out["providers"] = await asyncio.gather(*(local_agents.status(p) for p in local_agents.PROVIDERS.values()))
            out["store"] = sap_setup.store_available()
        return out

    @app.post("/api/settings/agents/{key}")
    async def save_agent_settings(key: str, request: Request) -> dict:
        from raf.localconfig import secret_delete, secret_set

        setup_check(request, mutating=True)
        body = await request.json()
        account = "openrouter" if key == "openrouter" else f"agent:{key}"
        if key != "openrouter" and key not in local_agents.PROVIDERS:
            raise HTTPException(404, "unknown agent")
        if "api_key" in body:
            value = str(body.get("api_key") or "").strip()
            if value and (len(value) > 400 or not re.fullmatch(r"[\x21-\x7e]+", value)):
                raise HTTPException(400, "That does not look like an API key.")
            if value:
                secret_set(account, value)
            else:
                secret_delete(account)
        if key in local_agents.PROVIDERS:
            changes = {}
            if body.get("auth") in ("cli", "api_key"):
                changes["auth"] = body["auth"]
            if "path" in body:
                path = str(body.get("path") or "").strip()
                if path and not (os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK)):
                    raise HTTPException(400, "No executable file at that path.")
                changes["path"] = path
            if changes:
                local_agents.save_config(key, **changes)
            return await local_agents.status(local_agents.PROVIDERS[key])
        return agents_public()["openrouter"]

    @app.get("/api/sap")
    async def sap(request: Request, prefix: str | None = None) -> dict:
        if prefix is not None and not re.fullmatch(r"[A-Za-z0-9_/]{1,30}", prefix.strip()):
            raise HTTPException(400, "A role prefix has letters, digits, _ or /, like Z_ or ZFI_")
        try:
            return ws_of(request).sap_view(prefix)
        except SapError as e:
            raise HTTPException(502, f"SAP: {e}") from e

    @app.get("/api/sap/roles/{name}")
    async def sap_role(request: Request, name: str) -> dict:
        ws = ws_of(request)
        if ws.kind != "live":
            raise HTTPException(404, "Role details are read live from a connected SAP system.")
        if not re.fullmatch(r"[A-Za-z0-9_/]{1,30}", name):
            raise HTTPException(400, "invalid role name")
        try:
            return ws.role_detail(name.upper())
        except NotFound as e:
            raise HTTPException(404, str(e)) from e
        except SapError as e:
            raise HTTPException(502, f"SAP: {e}") from e

    @app.post("/api/eval")
    async def start_eval(request: Request) -> dict:
        ws = ws_of(request)
        if ws.kind == "live":
            raise HTTPException(400, "The test set runs on the simulated SAP only; switch to a demo sandbox.")
        if not ws.eval_running:
            ws.eval_running = True
            task = asyncio.create_task(ws.run_eval())
            ws._tasks.add(task)
            task.add_done_callback(ws._tasks.discard)
        return {"running": True}

    @app.get("/api/eval")
    async def get_eval(request: Request) -> dict:
        ws = ws_of(request)
        return {"running": ws.eval_running, "result": ws.eval_result}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


app = create_app()
