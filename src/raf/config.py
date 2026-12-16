"""Configuration from environment variables (see .env.example).

The SAP destination lives here and nowhere else: no tool takes a system or client
parameter, so a write cannot be pointed at another system.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CRITICAL_OBJECTS = (
    "S_TCODE",
    "S_TABU_DIS",
    "S_TABU_NAM",
    "S_DEVELOP",
    "S_RFC",
    "S_ADMI_FCD",
    "S_USER_*",
)
DEFAULT_DENIED_TCODES = (
    "SE38", "SA38", "SE37", "SE80", "SE16N", "SM59", "SCC4", "SE06", "STMS", "SM49", "SM69", "SU10",
)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _list(name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return tuple(x.strip() for x in raw.split(",") if x.strip())


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in ("1", "true", "yes", "on")


def role_prefixes(value: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(p.strip().upper() for p in value.split(",") if p.strip()))


def check_role_prefixes(value: str) -> str | None:
    """None when ``value`` lists customer-namespace prefixes (Z or Y), else what is wrong.
    SAP-delivered roles (SAP_*) are never changed: upgrades overwrite them and SAP advises copying them."""
    prefixes = role_prefixes(value)
    if not prefixes:
        return "give at least one role prefix (Z, Y or a narrower one like Z_FI_), the customer namespace"
    for p in prefixes:
        if not p.startswith(("Z", "Y")) or not re.fullmatch(r"[A-Z0-9_/]{1,30}", p):
            return f"{p} is not a customer namespace: role prefixes start with Z or Y (SAP's own roles are never changed)"
    return None


@dataclass(frozen=True)
class StatusLabels:
    new: str = "New"
    diagnosing: str = "Diagnosing"
    awaiting_approval: str = "Awaiting approval"
    approved: str = "Approved"
    rejected: str = "Rejected"
    applying: str = "Applying"
    awaiting_sap_change: str = "Awaiting SAP change"   # manual mode: a person makes the change in PFCG
    sap_change_done: str = "SAP change done"
    testing: str = "Testing"
    awaiting_release: str = "Awaiting release"
    released: str = "Released"
    done: str = "Done"
    handed_over: str = "Handed over"


@dataclass(frozen=True)
class MondayColumns:
    status: str = "status"
    sap_user: str = "text_sap_user"
    description: str = "long_text"
    files: str = "files"
    proposal_hash: str = "text_proposal_hash"
    approver: str = "people_approver"
    transport: str = "text_transport"


@dataclass(frozen=True)
class Settings:
    # SAP destination: fixed, one system, one development client
    sap_backend: str = "mock"  # "standard" (standard SAP functions), "http" (ZRAF wrappers) or "mock"
    sap_transport: str = "soap"  # standard backend: "soap" (HTTPS /sap/bc/soap/rfc) or "rfc" (PyRFC + NW RFC SDK)
    sap_ashost: str = ""
    sap_sysnr: str = "00"
    sap_saprouter: str = ""
    sap_language: str = "EN"
    sap_dev_categories: tuple[str, ...] = ("C",)  # T000-CCCATEGORY values that count as a development client
    sap_sandbox_client: str = ""  # "SID/client" a person declared a sandbox: writable whatever its category, except P
    sap_role_changes: str = "auto"  # standard backend: "auto" (PRGN functions, verified) or "manual" (PFCG steps for a person)
    sap_transports: str = "manual"  # standard backend: "auto" (factory creates and, after gate 2, releases) or "manual"
    sap_sid: str = "S4H"
    sap_client: str = "100"
    sap_base_url: str = ""
    sap_user: str = ""
    sap_password: str = ""
    sap_verify_tls: bool | str = True
    mock_seed: Path = Path("seed/sap_seed.yaml")
    mock_state: Path = Path("var/mock_sap.json")

    # policy
    role_namespace: str = "Z,Y"  # role prefixes the factory may change, comma-separated; default: every customer role
    critical_objects: tuple[str, ...] = DEFAULT_CRITICAL_OBJECTS
    denied_tcodes: tuple[str, ...] = DEFAULT_DENIED_TCODES
    deny_all_wildcards: bool = True
    sod_rules: Path = Path("seed/sod_rules.yaml")

    # monday.com
    board_backend: str = "monday"  # "monday" or "fake"
    monday_token: str = ""
    monday_board_id: str = ""
    monday_api_url: str = "https://api.monday.com/v2"
    monday_api_version: str = "2026-10"
    columns: MondayColumns = field(default_factory=MondayColumns)
    labels: StatusLabels = field(default_factory=StatusLabels)
    integration_user_ids: tuple[str, ...] = ()
    approver_ids: tuple[str, ...] = ()  # optional allow-list; empty = any person who is not an integration account

    # server state
    data_dir: Path = Path("var")

    def __post_init__(self) -> None:
        bad = check_role_prefixes(self.role_namespace)
        if bad:
            raise ValueError(f"RAF_ROLE_NAMESPACE: {bad}, got {self.role_namespace!r}")

    @property
    def role_prefixes(self) -> tuple[str, ...]:
        return role_prefixes(self.role_namespace)

    def role_allowed(self, role: str) -> bool:
        """A role the factory may assign or change: a customer role under one of the configured prefixes."""
        return role.upper().startswith(self.role_prefixes)

    @property
    def audit_log(self) -> Path:
        return self.data_dir / "audit.jsonl"

    @property
    def change_db(self) -> Path:
        return self.data_dir / "changes.sqlite"

    @property
    def orchestrator_db(self) -> Path:
        return self.data_dir / "orchestrator.sqlite"

    @classmethod
    def from_env(cls) -> Settings:
        verify: bool | str = _env("RAF_SAP_CA_BUNDLE") or _bool("RAF_SAP_VERIFY_TLS", True)
        return cls(
            sap_backend=_env("RAF_SAP_BACKEND", "mock"),
            sap_transport=_env("RAF_SAP_TRANSPORT", "soap"),
            sap_ashost=_env("RAF_SAP_ASHOST"),
            sap_sysnr=_env("RAF_SAP_SYSNR", "00"),
            sap_saprouter=_env("RAF_SAP_SAPROUTER"),
            sap_language=_env("RAF_SAP_LANGUAGE", "EN"),
            sap_dev_categories=tuple(x.upper() for x in _list("RAF_SAP_DEV_CATEGORIES", ("C",))),
            sap_sandbox_client=_env("RAF_SAP_SANDBOX_CLIENT").upper(),
            sap_role_changes=_env("RAF_SAP_ROLE_CHANGES", "auto").lower(),
            sap_transports=_env("RAF_SAP_TRANSPORTS", "manual").lower(),
            sap_sid=_env("RAF_SAP_SID", "S4H"),
            sap_client=_env("RAF_SAP_CLIENT", "100"),
            sap_base_url=_env("RAF_SAP_BASE_URL"),
            sap_user=_env("RAF_SAP_USER"),
            sap_password=_env("RAF_SAP_PASSWORD"),
            sap_verify_tls=verify,
            mock_seed=Path(_env("RAF_MOCK_SEED", "seed/sap_seed.yaml")),
            mock_state=Path(_env("RAF_MOCK_STATE", "var/mock_sap.json")),
            role_namespace=_env("RAF_ROLE_NAMESPACE", "Z,Y").upper(),
            critical_objects=tuple(x.upper() for x in _list("RAF_CRITICAL_OBJECTS", DEFAULT_CRITICAL_OBJECTS)),
            denied_tcodes=tuple(x.upper() for x in _list("RAF_DENIED_TCODES", DEFAULT_DENIED_TCODES)),
            deny_all_wildcards=_bool("RAF_DENY_ALL_WILDCARDS", True),
            sod_rules=Path(_env("RAF_SOD_RULES", "seed/sod_rules.yaml")),
            board_backend=_env("RAF_BOARD_BACKEND", "monday"),
            monday_token=_env("RAF_MONDAY_TOKEN"),
            monday_board_id=_env("RAF_MONDAY_BOARD_ID"),
            monday_api_url=_env("RAF_MONDAY_API_URL", "https://api.monday.com/v2"),
            monday_api_version=_env("RAF_MONDAY_API_VERSION", "2026-10"),
            columns=MondayColumns(
                status=_env("RAF_COL_STATUS", "status"),
                sap_user=_env("RAF_COL_SAP_USER", "text_sap_user"),
                description=_env("RAF_COL_DESCRIPTION", "long_text"),
                files=_env("RAF_COL_FILES", "files"),
                proposal_hash=_env("RAF_COL_PROPOSAL_HASH", "text_proposal_hash"),
                approver=_env("RAF_COL_APPROVER", "people_approver"),
                transport=_env("RAF_COL_TRANSPORT", "text_transport"),
            ),
            integration_user_ids=_list("RAF_INTEGRATION_USER_IDS"),
            approver_ids=_list("RAF_APPROVER_IDS"),
            data_dir=Path(_env("RAF_DATA_DIR", "var")),
        )
