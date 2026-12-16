"""Tickets from webhooks: generic JSON, monday.com and Linear, with their authentication."""

import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from raf import intake
from raf.web.app import create_app

from .test_web import wait_for


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("RAF_WEB_PASSWORD", "site-pw")  # webhooks must work without the site password
    with TestClient(create_app()) as c:
        c.auth = ("x", "site-pw")
        c.post("/api/session")
        info = c.get("/api/integrations").json()
        yield c, Outsider(c), info


class Outsider:
    """An outside caller: no site password, no sandbox cookie (same server event loop as the app)."""

    def __init__(self, client):
        self.c = client

    def post(self, url, **kw):
        jar = dict(self.c.cookies)
        self.c.cookies.clear()
        try:
            return self.c.post(url, auth=None, **kw)
        finally:
            for k, v in jar.items():
                self.c.cookies.set(k, v)


def path(info, source):
    return info["urls"][source].split("testserver", 1)[1]


def test_generic_auth_modes_and_full_pipeline(setup):
    c, hooks, info = setup
    url = info["generic_url_no_token"].split("testserver", 1)[1]
    body = {"title": "Cannot display purchase orders", "description": "ME23N please. SAP user: raf_wh01",
            "external_id": "SNOW-42", "external_url": "https://snow.example/INC42", "reporter": "Service desk"}
    raw = json.dumps(body).encode()

    assert hooks.post(url, content=raw).status_code == 401
    assert hooks.post(url, content=raw, headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = hooks.post(url, content=raw, headers={"Authorization": f"Bearer {info['token']}"})
    assert r.status_code == 201
    tid = r.json()["ticket"]

    # the same external_id again (a retry) does not create a second ticket, whatever the auth mode
    sig = "sha256=" + hmac.new(info["token"].encode(), raw, hashlib.sha256).hexdigest()
    again = hooks.post(url, content=raw, headers={"X-RAF-Signature": sig})
    assert again.json() == {"ticket": tid, "duplicate": True}
    assert hooks.post(path(info, "generic"), content=raw).json()["duplicate"]

    d = wait_for(c, tid, {"Awaiting approval", "Handed over"})
    assert d["sap_user"] == "RAF_WH01" and d["status"] == "Awaiting approval"
    assert d["origin"] == {"source": "generic", "external_id": "SNOW-42", "external_url": "https://snow.example/INC42",
                           "reporter": "Service desk"}
    results = [e["result"] for e in c.get("/api/integrations").json()["events"]]
    assert results.count("rejected") == 2 and results.count("duplicate") == 2 and "created" in results


def test_generic_validation(setup):
    _, hooks, info = setup
    p = path(info, "generic")
    assert hooks.post(p, content=b"not json").status_code == 400
    assert hooks.post(p, json={"description": "no title"}).status_code == 422
    assert hooks.post(p, json={"title": "x", "external_url": "javascript:alert(1)"}).status_code == 422
    r = hooks.post(p, json={"title": "x", "attachments": [{"name": "su53.txt", "text": "Transaction: FB60"}]})
    assert r.status_code == 201


def test_monday_challenge_and_item(setup):
    c, hooks, info = setup
    p = path(info, "monday")
    assert hooks.post(p.split("?")[0], json={"challenge": "abc"}).status_code == 401  # token is in the URL
    assert hooks.post(p, json={"challenge": "abc"}).json() == {"challenge": "abc"}
    ev = {"event": {"type": "create_pulse", "boardId": 111, "pulseId": 222, "pulseName": "Buyer needs to display materials",
                    "userId": 9, "columnValues": {"text_sap_user": {"value": "raf_buy01"},
                                                  "long_text": {"text": "Please give me MM03 to look up materials."}}}}
    r = hooks.post(p, json=ev)
    assert r.status_code == 201
    d = wait_for(c, r.json()["ticket"], {"Awaiting approval", "Handed over"})
    assert d["sap_user"] == "RAF_BUY01" and "MM03" in d["description"]
    assert d["origin"]["external_url"] == "https://monday.com/boards/111/pulses/222"
    assert hooks.post(p, json={"event": {"type": "update_column_value"}}).json()["ignored"]


def linear_body(desc, labels=(), ts=None):
    return json.dumps({"action": "create", "type": "Issue", "url": "https://linear.app/acme/issue/OPS-7",
                       "webhookTimestamp": ts or int(time.time() * 1000), "actor": {"name": "Ana"},
                       "data": {"id": "uuid-7", "identifier": "OPS-7", "title": "MIGO 261 fails", "description": desc,
                                "labels": [{"name": n} for n in labels]}}).encode()


def test_linear_filter_and_signature(setup):
    c, hooks, info = setup
    p = path(info, "linear")
    assert hooks.post(p, content=linear_body("Nothing about SAP here")).json()["ignored"]
    assert hooks.post(p, content=json.dumps({"type": "Comment", "action": "create"})).json()["ignored"]

    secret = "lin_wh_" + "s" * 30
    assert c.post("/api/integrations/linear-secret", json={"secret": secret}).json()["linear_secret_set"]
    raw = linear_body("Goods issue fails. SAP user: RAF_WH01", labels=["SAP access"])
    good = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    assert hooks.post(p, content=raw, headers={"Linear-Signature": "00" * 32}).status_code == 401
    old = linear_body("SAP user: RAF_WH01", ts=int(time.time() * 1000) - 3_600_000)
    assert hooks.post(p, content=old, headers={
        "Linear-Signature": hmac.new(secret.encode(), old, hashlib.sha256).hexdigest()}).status_code == 401
    r = hooks.post(p, content=raw, headers={"Linear-Signature": good})
    assert r.status_code == 201
    d = c.get(f"/api/tickets/{r.json()['ticket']}").json()
    assert d["title"] == "OPS-7 MIGO 261 fails" and d["sap_user"] == "RAF_WH01" and d["origin"]["reporter"] == "Ana"


def test_unknown_sandbox_and_source(setup):
    c, hooks, info = setup
    assert c.get("/", auth=None).status_code == 401  # the outsider really has no site password...
    assert hooks.post(path(info, "generic"), json={"title": "t"}).status_code == 201  # ...and webhooks still work
    assert hooks.post("/api/hooks/nope-nope-nope-nope-nope/generic?token=x", json={}).status_code == 404
    assert hooks.post(path(info, "generic").replace("/generic", "/jira"), json={}).status_code == 404


def test_find_sap_user():
    assert intake.find_sap_user("hello", "SAP user: raf_ap01 needs FB60") == "RAF_AP01"
    assert intake.find_sap_user("sap-user=RAF_X1") == "RAF_X1"
    assert intake.find_sap_user("no user here") == ""
