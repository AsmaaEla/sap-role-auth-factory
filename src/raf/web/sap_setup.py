"""Connect the web interface to a real SAP system from the SAP system page, without environment variables.

The connection profile (no password) is a JSON file in the config directory (``RAF_CONFIG_DIR``, default
``~/.raf``), next to an optional CA certificate and SoD rule set. The password goes to the operating
system's credential store (macOS Keychain, Windows Credential Manager) through ``keyring`` and is never
written to a file or sent back to the browser.

Setup is local only: it answers requests made on this computer to ``localhost``, never through a proxy or
tunnel, and never on a hosted server (Fly.io), so a shared site password does not let anyone point the
factory at an SAP system.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from raf.config import Settings

KEYRING_SERVICE = "Role & Auth Factory SAP"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
LOOPBACK = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
FORWARD_HEADERS = ("x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip", "cf-connecting-ip",
                   "true-client-ip", "fly-client-ip")


def config_dir() -> Path:
    from raf.localconfig import config_dir as base

    return base()


def _profile_path() -> Path:
    return config_dir() / "sap_connection.json"


# ----------------------------------------------------------------------------- the profile
class SapProfile(BaseModel):
    """Everything the factory needs to work on a real SAP system, except the password."""

    transport: Literal["soap", "rfc"] = "soap"
    base_url: str = ""          # soap: https://host:port
    ashost: str = ""            # rfc: application server
    sysnr: str = "00"
    saprouter: str = ""
    sid: str
    client: str
    language: str = "EN"
    user: str
    verify_tls: bool = True
    ca_pem: str = Field(default="", exclude=True)  # uploaded certificate, stored as a file, not in the JSON
    has_ca: bool = False
    dev_categories: list[str] = Field(default_factory=lambda: ["C"])
    sandbox: bool = False  # a person declares this exact client a sandbox: writable whatever its T000 category (never P)
    role_changes: Literal["auto", "manual"] = "manual"
    transports: Literal["auto", "manual"] = "manual"
    role_namespace: str = "Z,Y"
    approver_name: str = ""
    sod_yaml: str = Field(default="", exclude=True)  # uploaded rule set, stored as a file
    has_sod: bool = False

    @field_validator("sid")
    @classmethod
    def _sid(cls, v: str) -> str:
        v = v.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9]{2}", v):
            raise ValueError("the system ID has three characters, like S4H")
        return v

    @field_validator("client")
    @classmethod
    def _client(cls, v: str) -> str:
        v = v.strip()
        if not re.fullmatch(r"\d{3}", v):
            raise ValueError("the client has three digits, like 100")
        return v

    @field_validator("user")
    @classmethod
    def _user(cls, v: str) -> str:
        v = v.strip().upper()
        if not re.fullmatch(r"[A-Z0-9_./-]{1,12}", v):
            raise ValueError("an SAP user name has at most 12 characters")
        return v

    @field_validator("language")
    @classmethod
    def _lang(cls, v: str) -> str:
        v = v.strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", v):
            raise ValueError("the logon language has two letters, like EN")
        return v

    @field_validator("sysnr")
    @classmethod
    def _sysnr(cls, v: str) -> str:
        v = v.strip()
        if not re.fullmatch(r"\d{2}", v):
            raise ValueError("the system number has two digits, like 00")
        return v

    @field_validator("dev_categories")
    @classmethod
    def _cats(cls, v: list[str]) -> list[str]:
        out = sorted({c.strip().upper() for c in v if c.strip()})
        if "P" in out:
            raise ValueError("the factory never changes a production client (category P)")
        if not out or any(c not in "CDEST" or len(c) != 1 for c in out):
            raise ValueError("development client categories are T000 letters, usually C")
        return out

    @field_validator("role_namespace")
    @classmethod
    def _ns(cls, v: str) -> str:
        from raf.config import check_role_prefixes, role_prefixes

        bad = check_role_prefixes(v)
        if bad:
            raise ValueError(bad)
        return ",".join(role_prefixes(v))

    @field_validator("approver_name")
    @classmethod
    def _approver(cls, v: str) -> str:
        return v.strip()[:80]

    @model_validator(mode="after")
    def _where(self) -> SapProfile:
        if self.transport == "soap":
            self.base_url = self.base_url.strip().rstrip("/")
            if not re.fullmatch(r"https://[A-Za-z0-9.\-\[\]:]+(:\d{2,5})?", self.base_url):
                raise ValueError("the SAP URL is https://host:port, without a path (for example https://s4h.example:44300)")
        else:
            self.ashost = self.ashost.strip()
            if not re.fullmatch(r"[A-Za-z0-9.\-]+", self.ashost):
                raise ValueError("the application server is a host name or IP address")
        if self.ca_pem and "BEGIN CERTIFICATE" not in self.ca_pem:
            raise ValueError("the certificate must be a PEM file (-----BEGIN CERTIFICATE-----)")
        return self

    def destination(self) -> str:
        where = self.base_url if self.transport == "soap" else f"{self.ashost}/{self.sysnr}"
        return f"{where} {self.sid}/{self.client}"

    def label(self) -> str:
        return f"{self.sid} client {self.client}"

    def public(self) -> dict:
        return self.model_dump()


# ----------------------------------------------------------------------------- password
def _account(p: SapProfile) -> str:
    return f"{p.user}@{p.destination()}"


def save_password(p: SapProfile, password: str) -> None:
    import keyring

    keyring.set_password(KEYRING_SERVICE, _account(p), password)


def load_password(p: SapProfile) -> str | None:
    import keyring

    try:
        return keyring.get_password(KEYRING_SERVICE, _account(p))
    except Exception:  # no credential store on this computer
        return None


def delete_password(p: SapProfile) -> None:
    import keyring

    try:
        keyring.delete_password(KEYRING_SERVICE, _account(p))
    except Exception:
        pass


def store_available() -> bool:
    try:
        import keyring
        from keyring.backends.fail import Keyring as Fail

        return not isinstance(keyring.get_keyring(), Fail)
    except Exception:
        return False


# ----------------------------------------------------------------------------- profile files
def load_profile() -> SapProfile | None:
    try:
        return SapProfile.model_validate(json.loads(_profile_path().read_text()))
    except (OSError, ValueError):
        return None


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def save_profile(p: SapProfile) -> SapProfile:
    d = config_dir()
    if p.ca_pem:
        _write_private(d / "sap_ca.pem", p.ca_pem)
        p.has_ca = True
    if p.sod_yaml:
        _write_private(d / "sod_rules.yaml", p.sod_yaml)
        p.has_sod = True
    p.has_ca = p.has_ca and (d / "sap_ca.pem").exists()
    p.has_sod = p.has_sod and (d / "sod_rules.yaml").exists()
    _write_private(_profile_path(), json.dumps(p.model_dump(), indent=1))
    return p


def delete_profile() -> SapProfile | None:
    p = load_profile()
    for name in ("sap_connection.json", "sap_ca.pem", "sod_rules.yaml"):
        (config_dir() / name).unlink(missing_ok=True)
    return p


def check_sod_yaml(text: str) -> None:
    """Refuse a rule set the factory could not load."""
    import tempfile

    from raf.sod import RuleSet

    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        f.write(text)
    try:
        RuleSet.load(Path(f.name))
    except Exception as e:
        raise ValueError(f"the SoD rule set could not be read: {e}") from e
    finally:
        os.unlink(f.name)


def settings_for(p: SapProfile, password: str, base: Settings, default_sod: Path) -> Settings:
    """Settings for the real SAP workspace from a profile (the rest comes from the environment)."""
    d = config_dir()
    verify: bool | str = (str(d / "sap_ca.pem") if p.has_ca else True) if p.verify_tls else False
    if p.ca_pem and p.verify_tls:  # a test before saving: the certificate is not on disk yet
        import tempfile

        tmp = Path(tempfile.mkdtemp()) / "ca.pem"
        tmp.write_text(p.ca_pem)
        verify = str(tmp)
    sod = d / "sod_rules.yaml" if p.has_sod else default_sod
    if p.sod_yaml:
        check_sod_yaml(p.sod_yaml)
    return replace(
        base, sap_backend="standard", sap_transport=p.transport, sap_base_url=p.base_url, sap_ashost=p.ashost,
        sap_sysnr=p.sysnr, sap_saprouter=p.saprouter, sap_sid=p.sid, sap_client=p.client, sap_language=p.language,
        sap_user=p.user, sap_password=password, sap_verify_tls=verify, sap_dev_categories=tuple(p.dev_categories),
        sap_sandbox_client=f"{p.sid}/{p.client}" if p.sandbox else "",
        sap_role_changes=p.role_changes, sap_transports=p.transports, role_namespace=p.role_namespace, sod_rules=sod,
        board_backend="fake", data_dir=Path("/nonexistent"))


# ----------------------------------------------------------------------------- who may use setup
def setup_refusal(client_host: str | None, headers: dict[str, str]) -> str | None:
    """None when this request may configure the SAP connection, else why not."""
    if os.environ.get("RAF_SAP_SETUP", "").strip().lower() in ("0", "false", "no", "off"):
        return "SAP setup is switched off on this server (RAF_SAP_SETUP=0)."
    if os.environ.get("FLY_APP_NAME") or os.environ.get("RAF_HOSTED"):
        return "SAP setup is only available when the factory runs on your own computer, not on a hosted site."
    h = {k.lower(): v for k, v in headers.items()}
    if any(k in h for k in FORWARD_HEADERS):
        return "SAP setup is only available on this computer, not through a proxy or tunnel."
    host = h.get("host", "").rsplit(":", 1)[0] if not h.get("host", "").startswith("[") else h["host"].split("]")[0] + "]"
    if host.lower() not in LOCAL_HOSTS or (client_host or "") not in LOOPBACK:
        return "SAP setup is only available on the computer running the factory: open it at http://localhost."
    origin = h.get("origin")
    if origin and re.sub(r"^https?://", "", origin).rsplit(":", 1)[0].lower() not in LOCAL_HOSTS:
        return "Request from another site refused."
    return None
