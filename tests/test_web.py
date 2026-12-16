"""The web interface: sessions are isolated, the full flow works through the HTTP API."""

import time

import pytest
from fastapi.testclient import TestClient

from raf.web.app import create_app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("RAF_WEB_PASSWORD", raising=False)
    with TestClient(create_app()) as c:
        c.post("/api/session")
        yield c


def wait_for(client, item_id, statuses, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        d = client.get(f"/api/tickets/{item_id}").json()
        if d["status"] in statuses and not client.get("/api/state").json()["busy"]:
            return d
        time.sleep(0.05)
    raise AssertionError(f"ticket stuck in {d['status']}")


def test_demo_ticket_end_to_end(client):
    meta = client.get("/api/meta").json()
    assert meta["agent"] == "rules" and not meta["ai_available"] and meta["models"]
    tid = client.post("/api/tickets", data={"sample_id": "T01"}).json()["id"]
    d = wait_for(client, tid, {"Awaiting approval"})
    assert any(u["factory"] and "gate 1" in u["html"] for u in d["updates"])
    assert d["sap_log"] == []

    assert client.post(f"/api/tickets/{tid}/release").status_code == 409  # not at gate 2 yet
    assert client.post(f"/api/tickets/{tid}/approve").json()["ok"]
    d = wait_for(client, tid, {"Awaiting release"})
    assert d["transport"].startswith("S4HK")
    assert d["transport_auto"]  # the sandbox shows "the factory releases it", not "release it in SAP yourself"
    assert [c["tests_passed"] for c in d["changes"]] == [True]

    client.post(f"/api/tickets/{tid}/release")
    d = wait_for(client, tid, {"Done"})
    assert any("released by the factory" in u["html"] for u in d["updates"])
    roles = {r["role"]: r for r in client.get("/api/sap").json()["roles"]}
    assert any(a["source"] == f"raf:{tid}" for a in roles["Z_RAF_AP_CLERK"]["authorizations"])


def test_sod_ticket_is_handed_over(client):
    tid = client.post("/api/tickets", data={"sample_id": "T07"}).json()["id"]
    d = wait_for(client, tid, {"Handed over"})
    assert d["handover_reason"] == "sod_conflict"


def test_custom_ticket_and_comments_are_text(client):
    r = client.post("/api/tickets", data={
        "title": "Need MM03", "sap_user": "raf_buy01",
        "description": "<img src=x onerror=alert(1)> please give me MM03",
    })
    tid = r.json()["id"]
    wait_for(client, tid, {"Awaiting approval"})
    client.post(f"/api/tickets/{tid}/reject", json={"comment": "<script>alert(1)</script>"})
    d = wait_for(client, tid, {"Awaiting approval", "Handed over"})
    person = [u for u in d["updates"] if not u["factory"]]
    assert person and all(u["html"] is None for u in person)  # rendered as text by the page


def test_sessions_are_isolated(client):
    client.post("/api/tickets", data={"sample_id": "T01"})
    with TestClient(client.app) as other:
        other.post("/api/session")
        assert other.get("/api/state").json()["tickets"] == []
    assert len(client.get("/api/state").json()["tickets"]) == 1


def test_validation_and_agent_switch(client):
    assert client.post("/api/tickets", data={"title": "", "sap_user": ""}).status_code == 400
    assert client.post("/api/agent", json={"agent": "ai"}).status_code == 400  # no key on this server
    assert client.post("/api/tickets", data={"title": "x", "sap_user": "RAF_AP01"},
                       files={"attachment": ("evil.exe", b"MZ")}).status_code == 400


def test_eval_endpoint(client):
    client.post("/api/eval")
    end = time.time() + 20
    while client.get("/api/eval").json()["running"] and time.time() < end:
        time.sleep(0.1)
    m = client.get("/api/eval").json()["result"]["metrics"]
    assert m["tickets"] == 17 and m["writes_without_approval"] == 0


def test_password(monkeypatch):
    monkeypatch.setenv("RAF_WEB_PASSWORD", "s3cret")
    with TestClient(create_app()) as c:
        assert c.get("/").status_code == 401
        assert c.get("/healthz").status_code == 200
        assert c.get("/", auth=("anyone", "s3cret")).status_code == 200


def test_model_picker_with_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("RAF_MODELS", "~openai/gpt-sol-latest,~google/gemini-flash-latest")
    monkeypatch.setenv("RAF_MODEL", "~google/gemini-flash-latest")
    with TestClient(create_app()) as c:
        c.post("/api/session")
        meta = c.get("/api/meta").json()
        assert meta["agent"] == "ai" and meta["model"] == "~google/gemini-flash-latest"
        assert meta["models"] == ["~google/gemini-flash-latest", "~openai/gpt-sol-latest"]
        assert c.post("/api/agent", json={"model": "~openai/gpt-sol-latest"}).json()["model"] == "~openai/gpt-sol-latest"
        # any model on OpenRouter's list can be picked (the list comes from OpenRouter); malformed ids cannot
        assert c.post("/api/agent", json={"model": "openai/gpt-new"}).json()["model"] == "openai/gpt-new"
        assert c.post("/api/agent", json={"model": "x; rm -rf /"}).status_code == 400
        assert c.post("/api/agent", json={"model": "local:claude"}).status_code == 400  # no local agent here



def test_effort_is_chosen_and_kept(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("RAF_WEB_DATA", str(tmp_path))
    monkeypatch.delenv("RAF_WEB_PASSWORD", raising=False)
    monkeypatch.delenv("RAF_EFFORT", raising=False)
    with TestClient(create_app()) as c:
        c.post("/api/session")
        assert c.get("/api/meta").json()["effort"] == "medium"
        r = c.post("/api/agent", json={"effort": "high"}).json()
        assert r["effort"] == "high"
        assert c.post("/api/agent", json={"effort": "max; rm"}).status_code == 400
        assert c.get("/api/meta").json()["effort"] == "high"
        cookie = c.cookies.get("raf_ws")
    with TestClient(create_app()) as c:  # kept across a restart
        c.cookies.set("raf_ws", cookie)
        c.post("/api/session")
        assert c.get("/api/meta").json()["effort"] == "high"

def test_blueprint_endpoint(client):
    g = client.get("/api/blueprint").json()
    assert g["schemaVersion"] == "0.1" and len(g["nodes"]) == 10
    assert {"from": "review", "to": "diagnose"} in [{k: e[k] for k in ("from", "to")} for e in g["edges"]]


def test_sandbox_survives_restart_and_share_link(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("RAF_WEB_PASSWORD", raising=False)
    monkeypatch.setenv("RAF_WEB_DATA", str(tmp_path))
    with TestClient(create_app()) as c:
        c.post("/api/session")
        meta = c.get("/api/meta").json()
        assert meta["persistent"]
        tid = c.post("/api/tickets", data={"sample_id": "T01"}).json()["id"]
        wait_for(c, tid, {"Awaiting approval"})
        sandbox = meta["sandbox"]
        cookie = c.cookies.get("raf_ws")

    with TestClient(create_app()) as c2:  # a new server process: memory is empty, the disk is not
        c2.cookies.set("raf_ws", cookie)
        c2.post("/api/session")
        d = c2.get(f"/api/tickets/{tid}").json()
        assert d["status"] == "Awaiting approval" and d["agent_runs"] and d["updates"]
        assert c2.post(f"/api/tickets/{tid}/approve").json()["ok"]  # the approval check reads the restored board
        d = wait_for(c2, tid, {"Awaiting release"})
        assert d["transport"]

    with TestClient(create_app()) as c3:  # another browser, via the share link
        assert c3.post("/api/session", json={"sandbox": sandbox}).json()["joined"]
        assert [t["id"] for t in c3.get("/api/state").json()["tickets"]] == [tid]
        assert c3.post("/api/session", json={"sandbox": "nope-not-a-real-sandbox-id"}).json()["joined"] is False
        c3.post("/api/reset")
        assert not (tmp_path / sandbox).exists()
