from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from raf.config import Settings
from raf.monday.fake import FakeBoard
from raf.sap.mock import MockSapBackend
from raf.server import build_server, build_service
from raf.service import RafService
from raf.spec import ChangeSpec
from raf.store import AuditLog, ChangeStore
from raf.tools import RafTools

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "seed" / "sap_seed.yaml"
SOD = ROOT / "seed" / "sod_rules.yaml"
TICKETS = ROOT / "seed" / "tickets.yaml"
APPROVER = "200"


@pytest.fixture(autouse=True)
def no_local_agents(monkeypatch, tmp_path):
    """Never start a real Claude Code / Codex / Copilot CLI (and its owner's login) from a test, and never
    touch this computer's ~/.raf or credential store."""
    from raf import localconfig

    monkeypatch.setenv("RAF_LOCAL_AGENTS", "0")
    monkeypatch.setenv("RAF_CONFIG_DIR", str(tmp_path / "raf-config"))
    secrets: dict[str, str] = {}
    monkeypatch.setattr(localconfig, "secret_get", lambda account: secrets.get(account))
    monkeypatch.setattr(localconfig, "secret_set", lambda account, value: secrets.__setitem__(account, value))
    monkeypatch.setattr(localconfig, "secret_delete", lambda account: secrets.pop(account, None))
    return secrets


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def settings() -> Settings:
    return Settings(sap_backend="mock", board_backend="fake", sod_rules=SOD, data_dir=Path("/nonexistent"))


@pytest.fixture
def sap() -> MockSapBackend:
    return MockSapBackend.from_seed(SEED)


@pytest.fixture
def board() -> FakeBoard:
    return FakeBoard(integration_user="9000")


@pytest.fixture
def service(settings, sap, board) -> RafService:
    return build_service(settings, sap=sap, board=board, store=ChangeStore(":memory:"),
                         audit=AuditLog(None, sap_user="RAF_TECH"))


@pytest.fixture
async def tools(service):
    async with RafTools.connect(build_server(service)) as t:
        yield t


def add_failure(sap: MockSapBackend, user: str, obj: str, fields: dict, tcode: str | None = None) -> None:
    sap.add_failure({"user": user, "object": obj, "fields": fields, "tcode": tcode,
                     "time": (datetime.now(UTC) - timedelta(minutes=5)).isoformat()})


def t01_spec(ticket_id: str) -> ChangeSpec:
    return ChangeSpec.model_validate({
        "ticket_id": ticket_id,
        "type": "add_auth_value_to_role",
        "role": "Z_RAF_AP_CLERK",
        "user": "RAF_AP01",
        "authorization": {"object": "F_BKPF_BUK", "fields": {"BUKRS": ["1710"], "ACTVT": ["01", "02", "03"]}},
        "reason": "FB60 fails for company code 1710",
        "tests": {
            "must_pass": [{"object": "F_BKPF_BUK", "fields": {"BUKRS": "1710", "ACTVT": "01"}}],
            "must_fail": [{"object": "F_BKPF_BUK", "fields": {"BUKRS": "2010", "ACTVT": "01"}}],
        },
    })


def assign_spec(ticket_id: str, user: str = "RAF_WH01", role: str = "Z_RAF_PO_DISPLAY") -> ChangeSpec:
    return ChangeSpec.model_validate({
        "ticket_id": ticket_id, "type": "assign_role_to_user", "role": role, "user": user,
        "reason": "needs PO display",
        "tests": {"must_pass": [{"object": "S_TCODE", "fields": {"TCD": "ME23N"}}],
                  "must_fail": [{"object": "S_TCODE", "fields": {"TCD": "SU01"}}]},
    })


def propose_on_board(board: FakeBoard, spec: ChangeSpec, item_id: str) -> None:
    """What the orchestrator does at the end of Diagnosing."""
    board.post_update(item_id, f"RAF proposal ... Proposal hash: {spec.hash()}")
    board.set_text(item_id, "proposal_hash", spec.hash())
    board.set_status(item_id, "Awaiting approval")
