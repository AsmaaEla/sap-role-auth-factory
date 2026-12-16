"""Connecting a real SAP system from the SAP system page: local only, password in the credential store."""

import json

import pytest
from fastapi.testclient import TestClient

from raf.sap.check import Line, Report
from raf.web import sap_setup
from raf.web.app import create_app

LOCAL = {"host": "localhost:8000"}
SETUP = {**LOCAL, "X-RAF-Setup": "1"}
PROFILE = {"transport": "soap", "base_url": "https://s4dev.example.corp:44300", "sid": "s4d", "client": "100", "user": "raf_tech"}


@pytest.fixture
def vault(monkeypatch, tmp_path):
    """An in-memory credential store and a private config dir."""
    store: dict[str, str] = {}
    monkeypatch.setenv("RAF_CONFIG_DIR", str(tmp_path / "cfg"))
    for var in ("RAF_LIVE_SAP", "FLY_APP_NAME", "RAF_HOSTED", "RAF_SAP_SETUP", "RAF_APPROVER_NAME", "OPENROUTER_API_KEY", "RAF_WEB_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(sap_setup, "LOOPBACK", sap_setup.LOOPBACK | {"testclient"})  # FastAPI's test client address
    monkeypatch.setattr(sap_setup, "store_available", lambda: True)
    monkeypatch.setattr(sap_setup, "save_password", lambda p, pw: store.__setitem__(sap_setup._account(p), pw))
    monkeypatch.setattr(sap_setup, "load_password", lambda p: store.get(sap_setup._account(p)))
    monkeypatch.setattr(sap_setup, "delete_password", lambda p: store.pop(sap_setup._account(p), None))
    return store


@pytest.fixture
def sap_answers(monkeypatch):
    """What the connection check reports; tests change .lines."""
    seen = []

    class Answers:
        lines = [Line("connect", True, "S4D 100"), Line("writes allowed", True, "client role C")]

    def run(settings, user=None, role=None):
        seen.append(settings)
        return Report(list(Answers.lines))

    monkeypatch.setattr("raf.sap.check.run", run)
    Answers.seen = seen
    return Answers


@pytest.fixture
def client(vault, monkeypatch, tmp_path):
    monkeypatch.setenv("RAF_WEB_DATA", str(tmp_path / "data"))
    with TestClient(create_app()) as c:
        c.post("/api/session", headers=LOCAL)
        yield c


# ------------------------------------------------------------------ who may configure
@pytest.mark.parametrize("host,client_ip,headers,allowed", [
    ("localhost:8000", "127.0.0.1", {}, True),
    ("127.0.0.1:8000", "::1", {}, True),
    ("raf.example.com", "127.0.0.1", {}, False),             # a tunnel or DNS name pointing here
    ("localhost:8000", "10.0.0.5", {}, False),               # another computer on the network
    ("localhost:8000", "127.0.0.1", {"cf-connecting-ip": "1.2.3.4"}, False),  # Cloudflare tunnel
    ("localhost:8000", "127.0.0.1", {"x-forwarded-for": "1.2.3.4"}, False),
    ("localhost:8000", "127.0.0.1", {"origin": "https://evil.example"}, False),
    ("localhost:8000", "127.0.0.1", {"origin": "http://localhost:8000"}, True),
])
def test_setup_is_refused_unless_local(vault, host, client_ip, headers, allowed):
    assert (sap_setup.setup_refusal(client_ip, {"host": host, **headers}) is None) is allowed


@pytest.mark.parametrize("env", ["FLY_APP_NAME", "RAF_HOSTED"])
def test_setup_is_refused_on_a_hosted_site(vault, monkeypatch, env):
    monkeypatch.setenv(env, "role-auth-factory")
    assert "hosted" in sap_setup.setup_refusal("127.0.0.1", {"host": "localhost"})


def test_setup_can_be_switched_off(vault, monkeypatch):
    monkeypatch.setenv("RAF_SAP_SETUP", "0")
    assert sap_setup.setup_refusal("127.0.0.1", {"host": "localhost"})


# ------------------------------------------------------------------ profile
def test_profile_is_normalised_and_validated():
    p = sap_setup.SapProfile.model_validate(PROFILE)
    assert (p.sid, p.user) == ("S4D", "RAF_TECH")
    for bad in ({"sid": "S4"}, {"client": "1000"}, {"base_url": "http://s4dev:8000"}, {"role_namespace": "RAF_"},
                {"dev_categories": ["P"]}, {"user": "A" * 13}):
        with pytest.raises(ValueError):
            sap_setup.SapProfile.model_validate({**PROFILE, **bad})


def test_settings_follow_the_profile(vault, tmp_path):
    p = sap_setup.SapProfile.model_validate({**PROFILE, "verify_tls": False, "transports": "auto", "dev_categories": ["C", "D"]})
    from raf.config import Settings

    s = sap_setup.settings_for(p, "pw", Settings.from_env(), tmp_path / "sod.yaml")
    assert (s.sap_backend, s.sap_sid, s.sap_user, s.sap_password) == ("standard", "S4D", "RAF_TECH", "pw")
    assert s.sap_verify_tls is False and s.sap_transports == "auto" and s.sap_dev_categories == ("C", "D")


# ------------------------------------------------------------------ endpoints
def test_hosted_server_offers_no_setup(client, monkeypatch):
    monkeypatch.setenv("FLY_APP_NAME", "role-auth-factory")
    c = client.get("/api/sap/connection", headers=LOCAL).json()
    assert not c["allowed"] and c["profile"] is None
    r = client.post("/api/sap/connection", headers=SETUP, json={"profile": PROFILE, "password": "pw"})
    assert r.status_code == 403
    assert sap_setup.load_profile() is None


def test_writes_need_the_setup_header(client, sap_answers):
    r = client.post("/api/sap/connection", headers=LOCAL, json={"profile": PROFILE, "password": "pw"})
    assert r.status_code == 403 and "X-RAF-Setup" in r.json()["detail"]
    assert client.delete("/api/sap/connection", headers=LOCAL).status_code == 403


def test_connect_saves_the_profile_and_keeps_the_password_out_of_files(client, vault, sap_answers, tmp_path):
    assert client.get("/api/meta", headers=LOCAL).json()["live_available"] is False
    r = client.post("/api/sap/connection", headers=SETUP, json={"profile": {**PROFILE, "approver_name": "Asmaa"}, "password": "s3cret!"})
    assert r.status_code == 200, r.text
    assert r.json()["connected"] and r.json()["system"] == "S4D client 100"
    assert list(vault.values()) == ["s3cret!"]
    saved = (tmp_path / "cfg" / "sap_connection.json").read_text()
    assert "s3cret!" not in saved and json.loads(saved)["sid"] == "S4D"
    assert oct((tmp_path / "cfg" / "sap_connection.json").stat().st_mode & 0o777) == "0o600"

    c = client.get("/api/sap/connection", headers=LOCAL).json()
    assert c["connected"] and c["source"] == "ui" and c["password_saved"] and "password" not in json.dumps(c["profile"])
    meta = client.get("/api/meta", headers=LOCAL).json()
    assert meta["live_available"]

    # saving again without typing the password reuses the stored one
    sap_answers.seen.clear()
    r = client.post("/api/sap/connection/test", headers=SETUP, json={"profile": PROFILE})
    assert r.json()["ok"] and sap_answers.seen[0].sap_password == "s3cret!"


def test_a_failed_check_saves_nothing(client, vault, sap_answers):
    sap_answers.lines = [Line("connect", False, "401 Unauthorized", "Check the user and password.")]
    r = client.post("/api/sap/connection", headers=SETUP, json={"profile": PROFILE, "password": "wrong"})
    assert r.status_code == 400 and r.json()["lines"][0]["hint"]
    assert sap_setup.load_profile() is None and vault == {}


def test_a_non_development_client_still_connects_read_only(client, sap_answers):
    sap_answers.lines = [Line("connect", True, "ok"), Line("writes allowed", False, "client role P", "Use a development client.")]
    r = client.post("/api/sap/connection", headers=SETUP, json={"profile": PROFILE, "password": "pw"})
    assert r.status_code == 200 and r.json()["connected"] and not r.json()["ok"]


def test_missing_password_is_asked_for(client, sap_answers):
    r = client.post("/api/sap/connection/test", headers=SETUP, json={"profile": PROFILE})
    assert r.status_code == 400 and "password" in r.json()["detail"]


def test_disconnect_removes_profile_and_password(client, vault, sap_answers):
    client.post("/api/sap/connection", headers=SETUP, json={"profile": PROFILE, "password": "pw"})
    assert client.delete("/api/sap/connection", headers=SETUP).json() == {"connected": False}
    assert sap_setup.load_profile() is None and vault == {}
    assert client.get("/api/meta", headers=LOCAL).json()["live_available"] is False


def test_another_system_archives_the_old_tickets(client, vault, sap_answers, tmp_path):
    client.post("/api/sap/connection", headers=SETUP, json={"profile": PROFILE, "password": "pw"})
    live_dir = tmp_path / "data" / "live-sap-connection"
    live_dir.mkdir(parents=True)
    (live_dir / "meta.json").write_text("{}")

    client.post("/api/sap/connection", headers=SETUP, json={"profile": {**PROFILE, "approver_name": "x"}, "password": "pw"})
    assert live_dir.exists()  # same system: tickets stay

    client.post("/api/sap/connection", headers=SETUP, json={"profile": {**PROFILE, "sid": "S4Q"}, "password": "pw2"})
    assert not live_dir.exists()
    assert len(list((tmp_path / "data").glob("live-sap-connection.archived-*"))) == 1
    assert list(vault.values()) == ["pw2"]  # the old system's password is removed


def test_meta_says_when_real_sap_comes_first(client, monkeypatch):
    assert client.get("/api/meta", headers=LOCAL).json()["local_setup"] is True
    assert client.get("/api/meta", headers={"host": "raf.example.com"}).json()["local_setup"] is False
    monkeypatch.setenv("FLY_APP_NAME", "role-auth-factory")
    assert client.get("/api/meta", headers=LOCAL).json()["local_setup"] is False
