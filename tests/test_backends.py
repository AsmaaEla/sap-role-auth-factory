"""HTTP SAP backend and monday.com client against recorded-shape fake transports."""

import json

import httpx
import pytest

from raf.config import MondayColumns
from raf.monday.client import MondayBoard, parse_17_digit
from raf.sap.base import NotFound, SapError
from raf.sap.http import HttpSapBackend
from raf.spec import AuthCheck


def test_http_backend_calls_zraf_handler():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        body = json.loads(req.content)
        if req.url.path.endswith("/z_raf_role_read"):
            return httpx.Response(200, json={"ok": True, "result": {
                "role": body["params"]["role"], "tcodes": ["FB60"], "authorizations": [], "users": ["A", "B"]}})
        if req.url.path.endswith("/z_raf_auth_test"):
            return httpx.Response(200, json={"ok": True, "result": {"granted": [True, False]}})
        return httpx.Response(200, json={"ok": False, "error": {"type": "not_found", "message": "no such user"}})

    sap = HttpSapBackend("https://s4h.example:44300/sap/bc/zraf", "100", "RAF_TECH", "pw",
                         transport=httpx.MockTransport(handler))
    role = sap.get_role("Z_RAF_AP_CLERK")
    assert role.user_count == 2
    assert seen[0].url.params["sap-client"] == "100"
    assert seen[0].headers["authorization"].startswith("Basic ")
    out = sap.auth_test("U", [AuthCheck(object="S_TCODE", fields={"TCD": "FB60"}),
                              AuthCheck(object="S_TCODE", fields={"TCD": "SU01"})], "T1")
    assert [o.granted for o in out] == [True, False]
    assert json.loads(seen[1].content)["ticket_id"] == "T1"
    with pytest.raises(NotFound):
        sap.get_user("NOPE")
    with pytest.raises(SapError):
        sap._call("RFC_READ_TABLE", {})  # not part of the interface


def _monday(handler) -> MondayBoard:
    return MondayBoard("tok", "123", MondayColumns(), transport=httpx.MockTransport(handler))


def test_monday_item_parsing_and_activity_log():
    def handler(req: httpx.Request) -> httpx.Response:
        q = json.loads(req.content)["query"]
        assert req.headers["Authorization"] == "tok"
        if "items(ids" in q:
            return httpx.Response(200, json={"data": {"items": [{
                "id": "555", "name": "FB60 fails", "board": {"id": "123"},
                "column_values": [
                    {"id": "status", "type": "status", "text": "Approved", "value": None},
                    {"id": "text_sap_user", "type": "text", "text": "raf_ap01", "value": None},
                    {"id": "text_proposal_hash", "type": "text", "text": "sha256:abc", "value": None},
                    {"id": "people_approver", "type": "people", "text": "Asmaa",
                     "value": json.dumps({"personsAndTeams": [{"id": 42, "kind": "person"}, {"id": 7, "kind": "team"}]})},
                ],
                "updates": [{"id": "1", "body": "<p>hi</p>", "text_body": "hi", "creator_id": "9", "created_at": "2026-12-14T09:00:00Z"}],
                "assets": [{"id": "77", "name": "su53.png", "public_url": "https://x/y", "file_extension": ".png"}],
            }]}})
        if "activity_logs" in q:
            assert 'column_ids: ["status"]' in q
            return httpx.Response(200, json={"data": {"boards": [{"activity_logs": [
                {"id": "a", "event": "update_column_value", "user_id": "42", "created_at": "17657023200000000",
                 "data": json.dumps({"column_id": "status", "value": {"label": {"index": 1, "text": "Approved"}}})},
                {"id": "b", "event": "update_column_value", "user_id": "9", "created_at": "17657020000000000",
                 "data": json.dumps({"column_id": "status", "value": {"label": {"index": 0, "text": "Awaiting approval"}}})},
            ]}]}})
        return httpx.Response(200, json={"data": {}})

    b = _monday(handler)
    item = b.get_item("555")
    assert item.sap_user == "RAF_AP01" and item.status == "Approved" and item.approver_ids == ["42"]
    assert item.assets[0].extension == "png"
    hist = b.column_history("555", "status")
    assert [e.value for e in hist] == ["Awaiting approval", "Approved"]
    assert hist[1].user_id == "42"


def test_monday_rejects_items_from_other_boards_and_bad_ids():
    def handler(req):
        return httpx.Response(200, json={"data": {"items": [{"id": "1", "name": "x", "board": {"id": "999"},
                                                              "column_values": [], "updates": [], "assets": []}]}})

    b = _monday(handler)
    with pytest.raises(Exception, match="not on board"):
        b.get_item("1")
    with pytest.raises(Exception, match="invalid monday id"):
        b.get_item("1 OR 1=1")


def test_status_mutation_payload():
    sent = {}

    def handler(req):
        sent.update(json.loads(req.content))
        return httpx.Response(200, json={"data": {"change_multiple_column_values": {"id": "1"}}})

    _monday(handler).set_status("555", "Awaiting approval")
    assert json.loads(sent["variables"]["v"]) == {"status": {"label": "Awaiting approval"}}


def test_17_digit_timestamp():
    assert parse_17_digit("17657023200000000").year == 2025
