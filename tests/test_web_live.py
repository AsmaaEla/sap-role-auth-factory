"""The web interface's real-SAP workspace, against the stand-in SAP (SOAP-RFC over SAP's tables)."""

import pytest
from fastapi.testclient import TestClient

from raf.web.app import LIVE_ID, create_app

from .conftest import SEED
from .fake_sap import FakeSap
from .test_web import wait_for


@pytest.fixture
def live(monkeypatch):
    fake = FakeSap(SEED)
    from raf.sap.rfc import SoapRfcTransport as Real

    monkeypatch.setattr("raf.sap.rfc.SoapRfcTransport", lambda *a, **k: Real(*a, **{**k, "transport": fake.transport()}))
    for k, v in {"RAF_LIVE_SAP": "1", "RAF_SAP_BACKEND": "standard", "RAF_SAP_BASE_URL": "https://s4h.example:44300",
                 "RAF_SAP_SID": "S4H", "RAF_SAP_CLIENT": "100", "RAF_SAP_USER": "RAF_TECH", "RAF_SAP_PASSWORD": "pw"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("RAF_WEB_PASSWORD", raising=False)
    with TestClient(create_app()) as c:
        c.post("/api/session")
        yield c, fake


def test_live_workspace_manual_change_flow(live):
    c, fake = live
    assert c.get("/api/meta").json()["live_available"]
    assert c.post("/api/session", json={"sandbox": LIVE_ID}).json()["joined"]
    meta = c.get("/api/meta").json()
    assert meta["kind"] == "live" and meta["live_system"] == "S4H client 100"
    assert c.post("/api/tickets", data={"sample_id": "T01"}).status_code == 400  # examples need the simulated SAP
    assert c.post("/api/reset").status_code == 409

    su53 = "Transaction: FB60\nAuthorization object: F_BKPF_BUK\nField BUKRS value 1710\nField ACTVT value 01"
    tid = c.post("/api/tickets", data={"title": "FB60 in 1710", "sap_user": "RAF_AP01", "su53_text": su53}).json()["id"]
    wait_for(c, tid, {"Awaiting approval"})
    c.post(f"/api/tickets/{tid}/approve")
    d = wait_for(c, tid, {"Awaiting SAP change"})
    assert "PFCG" in d["updates"][-1]["html"]

    auth = d["spec"]["authorization"]
    fake.add_auth("Z_RAF_AP_CLERK", auth["object"], auth["fields"])
    fake.generate()
    c.post(f"/api/tickets/{tid}/sap-done")
    d = wait_for(c, tid, {"Awaiting release"})
    assert d["transport_manual"] and not d["transport"]

    assert c.post(f"/api/tickets/{tid}/release", json={"trkorr": "nope"}).status_code == 400
    fake.add_transport("S4HK900555", ["Z_RAF_AP_CLERK"])
    c.post(f"/api/tickets/{tid}/release", json={"trkorr": "S4HK900555"})
    d = wait_for(c, tid, {"Done"})
    assert d["transport"] == "S4HK900555"

    sap = c.get("/api/sap").json()
    assert sap["live"] and sap["system"]["client_role"] == "development"
    clerk = next(r for r in sap["roles"] if r["role"] == "Z_RAF_AP_CLERK")
    assert clerk["changed"] and any(a["fields"].get("BUKRS") == ["1710"] for a in clerk["authorizations"])


def test_live_hidden_when_not_configured(monkeypatch):
    monkeypatch.delenv("RAF_LIVE_SAP", raising=False)
    monkeypatch.delenv("RAF_WEB_PASSWORD", raising=False)
    with TestClient(create_app()) as c:
        c.post("/api/session")
        assert not c.get("/api/meta").json()["live_available"]
        assert not c.post("/api/session", json={"sandbox": LIVE_ID}).json()["joined"]


def test_live_role_browser(live):
    c, fake = live
    assert c.post("/api/session", json={"sandbox": LIVE_ID}).json()["joined"]
    sap = c.get("/api/sap").json()  # by default: every customer role (Z*, Y*)
    assert sap["prefix"] == "Z" and sap["namespace"] == "Z*, Y*"
    clerk = next(r for r in sap["browse"] if r["role"] == "Z_RAF_AP_CLERK")
    assert clerk["writable"] and clerk["description"]
    assert c.get("/api/sap?prefix=ZZ_NONE").json()["browse"] == []  # the page explains instead of showing nothing
    assert c.get("/api/sap?prefix=Z' OR '1").status_code == 400
    d = c.get("/api/sap/roles/Z_RAF_AP_CLERK").json()
    assert d["role"] == "Z_RAF_AP_CLERK" and d["writable"] and d["authorizations"]
    assert c.get("/api/sap/roles/Z_RAF_NOPE").status_code == 404


def test_index_links_versioned_assets(live):
    c, _ = live
    html = c.get("/").text
    assert "/static/style.css?v=" in html and "/static/app.js?v=" in html
