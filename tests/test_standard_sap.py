"""The standard-functions SAP backend (SOAP-RFC), against a stand-in SAP built from SAP's own tables."""

import xml.etree.ElementTree as ET

import pytest

from raf.agent.rules import RuleBasedAgent
from raf.config import Settings
from raf.orchestrator.engine import Orchestrator
from raf.orchestrator.state import StateStore
from raf.sap.base import ManualStep, NotFound, SapError
from raf.sap.rfc import SoapRfcTransport, quote
from raf.sap.standard import StandardSapBackend
from raf.server import build_server, build_service
from raf.spec import AuthCheck, Authorization
from raf.store import AuditLog, ChangeStore
from raf.tools import RafTools

from .conftest import APPROVER, SEED, SOD
from .fake_sap import FakeSap

pytestmark = pytest.mark.anyio


def backend(fake, role_changes="auto", transports="manual"):
    t = SoapRfcTransport("https://s4h.example:44300", "100", "RAF_TECH", "pw", transport=fake.transport())
    return StandardSapBackend(t, "100", role_changes=role_changes, transports=transports)


@pytest.fixture
def fake():
    return FakeSap(SEED)


def test_envelope_passes_output_tables_empty(fake):
    t = SoapRfcTransport("https://x", "100", "u", "p", transport=fake.transport())
    env = ET.fromstring(t.envelope("RFC_READ_TABLE", {"QUERY_TABLE": "AGR_DEFINE", "FIELDS": [{"FIELDNAME": "AGR_NAME"}]},
                                   ("DATA", "FIELDS")))
    call = env[0][0]
    assert call.tag == "{urn:sap-com:document:sap:rfc:functions}RFC_READ_TABLE"
    assert call.find("DATA") is not None and len(call.find("DATA")) == 0
    assert call.find("FIELDS/item/FIELDNAME").text == "AGR_NAME"


def test_reads_match_the_seeded_system(fake, sap):
    std = backend(fake)
    info = std.system_info()
    assert (info.sid, info.client, info.client_role) == ("S4H", "100", "development")
    for role in ("Z_RAF_AP_CLERK", "Z_RAF_BUYER", "Z_RAF_PO_DISPLAY"):
        a, b = std.get_role(role), sap.get_role(role)
        current = [u for u in b.users if any(r.role == role and r.active() for r in sap.get_user(u).roles)]
        assert a.tcodes == b.tcodes and a.users == current and a.description == b.description  # expired ones excluded
        key = lambda r: sorted((x.object, sorted(x.fields.items())) for x in r.authorizations)  # noqa: E731
        assert key(a) == key(b)
    u = std.get_user("RAF_FIN01")
    assert [(r.role, r.active()) for r in u.roles] == [(r.role, r.active()) for r in sap.get_user("RAF_FIN01").roles]
    with pytest.raises(NotFound):
        std.get_user("NOBODY")
    with pytest.raises(NotFound):
        std.get_role("Z_RAF_NOPE")
    assert {h.role for h in std.find_roles(tcode="ME23N")} == {h.role for h in sap.find_roles(tcode="ME23N")}
    hits = std.find_roles(object="F_BKPF_BUK", fields={"BUKRS": "1710", "ACTVT": "03"})
    assert {h.role for h in hits} == {h.role for h in sap.find_roles(object="F_BKPF_BUK", fields={"BUKRS": "1710", "ACTVT": "03"})}
    assert {p.object for p in std.get_tcode_proposals("FB60")} == {"F_BKPF_BUK", "F_BKPF_KOA"}
    assert std.get_auth_failures("RAF_AP01") == []  # SU53 is not remotely readable: the attachment is used


def test_auth_test_reads_generated_profiles(fake):
    std = backend(fake)
    out = std.auth_test("RAF_AP01", [AuthCheck(object="F_BKPF_BUK", fields={"BUKRS": "1010", "ACTVT": "01"}),
                                     AuthCheck(object="F_BKPF_BUK", fields={"BUKRS": "1710", "ACTVT": "01"}),
                                     AuthCheck(object="S_TCODE", fields={"TCD": "FB60"})], "T")
    assert [o.granted for o in out] == [True, False, True]
    fake.add_auth("Z_RAF_AP_CLERK", "F_BKPF_BUK", {"BUKRS": ["1710"], "ACTVT": ["01"]})
    assert not std.auth_test("RAF_AP01", [AuthCheck(object="F_BKPF_BUK", fields={"BUKRS": "1710", "ACTVT": "01"})], "T")[0].granted
    fake.generate()  # only after PFCG generation + user comparison does AUTHORITY-CHECK see it
    assert std.auth_test("RAF_AP01", [AuthCheck(object="F_BKPF_BUK", fields={"BUKRS": "1710", "ACTVT": "01"})], "T")[0].granted


def test_safety(fake):
    std = backend(fake)
    with pytest.raises(SapError, match="unsafe"):
        quote("X' OR AGR_NAME <> '")
    assert quote("&_SAP_ALL_00") == "'&_SAP_ALL_00'"  # generated profile names
    from raf.sap.rfc import _where_lines
    from raf.sap.standard import _in
    lines = _where_lines([_in("PROFN", [f"&_SAP_ALL_{i:02d}" for i in range(8)]), "AKTPS = 'A'"])
    assert all(len(ln["TEXT"]) <= 72 for ln in lines) and len(lines) > 2  # SAP rejects longer lines
    with pytest.raises(SapError, match="not readable"):
        std.t.call("RFC_READ_TABLE", {"QUERY_TABLE": "USR02"})  # password hashes: never
    with pytest.raises(SapError, match="not one of the standard functions"):
        std.t.call("RFC_ABAP_INSTALL_AND_RUN", {})
    with pytest.raises(ManualStep):
        backend(fake, "manual").add_tcode_to_role("Z_RAF_AP_CLERK", "MIR4", "T")
    with pytest.raises(SapError, match="needs a role"):
        std.t.call("PRGN_AUTO_GENERATE_PROFILE_NEW", {"ACTIVITY_GROUP": " "})
    assert backend(FakeSap(SEED, category="P")).system_info().client_role == "production"


async def _run(fake, item_title, desc, user, sample_failure=None, role_changes="auto", transports="manual"):
    settings = Settings(sap_backend="standard", board_backend="fake", sod_rules=SOD, data_dir=__import__("pathlib").Path("/x"))
    from raf.monday.fake import FakeBoard

    board = FakeBoard()
    std = backend(fake, role_changes, transports)
    service = build_service(settings, sap=std, board=board, store=ChangeStore(":memory:"), audit=AuditLog(None, "T"))
    att = [("su53.txt", sample_failure.encode())] if sample_failure else None
    item = board.create_item(item_title, desc, user, attachments=att)
    state = StateStore(":memory:")
    return settings, board, service, item, state


async def test_manual_role_change_end_to_end(fake):
    su53 = "Transaction: FB60\nAuthorization object: F_BKPF_BUK\nField BUKRS value 1710\nField ACTVT value 01"
    settings, board, service, item, state = await _run(fake, "FB60 in 1710", "Cannot post", "RAF_AP01", su53,
                                                       role_changes="manual")
    async with RafTools.connect(build_server(service)) as tools:
        orch = Orchestrator(settings, board, tools, RuleBasedAgent(), state)
        await orch.tick()
        assert board.get_item(item.id).status == "Awaiting approval"  # diagnosed on the "real" tables via the SU53 export
        board.approve(item.id, APPROVER)
        await orch.tick()
        it = board.get_item(item.id)
        assert it.status == "Awaiting SAP change" and "PFCG" in it.updates[0].body

        board.act_set_status(item.id, "SAP change done", APPROVER)  # the person says done, but did nothing
        await orch.tick()
        it = board.get_item(item.id)
        assert it.status == "Awaiting SAP change" and "not found in SAP yet" in it.updates[0].body

        spec = state.get(item.id).spec["authorization"]
        fake.add_auth("Z_RAF_AP_CLERK", spec["object"], spec["fields"])  # the person makes the change in PFCG...
        fake.generate()  # ...generates the profile and runs the user comparison
        board.act_set_status(item.id, "SAP change done", APPROVER)
        await orch.tick()
        it = board.get_item(item.id)
        assert it.status == "Awaiting release", it.updates[0].body
        assert "transport request" in it.updates[0].body.lower()
        rec = service.store.for_ticket(item.id)[-1]
        assert rec.status == "applied" and rec.tests_passed

        board.act_set_status(item.id, "Released", APPROVER)  # closing without a request number is refused
        await orch.tick()
        assert board.get_item(item.id).status == "Awaiting release"

        fake.add_transport("S4HK900321", ["Z_RAF_AP_CLERK"])
        board._record(item.id, "transport", "S4HK900321", APPROVER)
        board.act_set_status(item.id, "Released", APPROVER)
        await orch.tick()
        assert board.get_item(item.id).status == "Done"
        assert service.store.for_ticket(item.id)[-1].transport == "S4HK900321"


def _grants(std, user, obj, **fields):
    return std.auth_test(user, [AuthCheck(object=obj, fields=fields)], "T")[0].granted


def test_add_tcode_writes_the_role_and_its_profile(fake):
    std = backend(fake)
    before = std.get_role("Z_RAF_AP_CLERK")
    assert not _grants(std, "RAF_AP01", "S_TCODE", TCD="MIR4")
    fake.t["USOBX_C"].append({"NAME": "MIR4", "TYPE": "TR", "OBJECT": "M_BEST_WRK", "OKFLAG": "Y"})  # SU24 leaves WERKS open
    fake.t["USOBT_C"].append({"NAME": "MIR4", "TYPE": "TR", "OBJECT": "M_BEST_WRK", "FIELD": "ACTVT", "LOW": "F4", "HIGH": ""})
    assert "M_BEST_WRK" not in {p.object for p in std.get_tcode_proposals("MIR4")}  # the gate-1 preview shows what is written
    assert "M_BEST_WRK" in {p.object for p in backend(fake, role_changes="manual").get_tcode_proposals("MIR4")}  # a person fills it in PFCG
    after = std.add_tcode_to_role("Z_RAF_AP_CLERK", "MIR4", "T03")
    assert "MIR4" in after.tcodes and "M_BEST_WRK" not in {a.object for a in after.authorizations}
    assert "Z_RAF_AP_CLERK" not in fake.generated_with_menu  # the menu was off while generating: no SU24 merge
    assert _grants(std, "RAF_AP01", "S_TCODE", TCD="MIR4") and _grants(std, "RAF_AP01", "M_RECH_BUK", BUKRS="1010", ACTVT="03")
    assert not _grants(std, "RAF_AP01", "M_RECH_BUK", BUKRS="1710", ACTVT="03")  # SU24's $BUKRS took the role's 1010
    from raf import authz
    assert authz.role_diff(before, after)["tcodes_added"] == ["MIR4"]

    restored = std.restore_role(before, "T03")  # rollback
    assert authz.same_role_content(before, restored)
    assert not _grants(std, "RAF_AP01", "S_TCODE", TCD="MIR4")
    assert _grants(std, "RAF_AP01", "S_TCODE", TCD="FB60") and _grants(std, "RAF_AP01", "F_BKPF_BUK", BUKRS="1010", ACTVT="01")


def test_add_auth_value_without_org_level(fake):
    std = backend(fake)
    auth = Authorization(object="M_MSEG_BWA", fields={"BWART": ["261"], "ACTVT": ["01"]})
    std.add_auth_to_role("Z_RAF_WAREHOUSE", auth, "T11")
    assert _grants(std, "RAF_WH01", "M_MSEG_BWA", BWART="261", ACTVT="01")
    assert not _grants(std, "RAF_WH01", "M_MSEG_BWA", BWART="261", ACTVT="02")  # its own instance, nothing wider


def test_unsafe_role_writes_go_to_a_person(fake):
    std = backend(fake)
    with pytest.raises(ManualStep) as e:  # company code is an org level: one set of values for the whole role
        std.add_auth_to_role("Z_RAF_AP_CLERK", Authorization(object="F_BKPF_BUK", fields={"BUKRS": ["1710"], "ACTVT": ["01"]}), "T01")
    assert "org level $BUKRS" in e.value.steps[0] and "PFCG" in e.value.steps[1]
    with pytest.raises(ManualStep) as e:
        std.add_auth_to_role("Z_RAF_WAREHOUSE", Authorization(object="M_MSEG_BWA", fields={"BWART": ["261"]}), "T11")
    assert "leave ACTVT empty" in e.value.steps[0]
    assert not {"PRGN_RFC_DELETE_TRANSACTION", "PRGN_AUTO_GENERATE_PROFILE_NEW"} & set(fake.calls)


def test_unexpected_result_is_put_back(fake):
    std = backend(fake)
    before = std.get_role("Z_RAF_WAREHOUSE")
    real = fake.fm_PRGN_AUTO_GENERATE_PROFILE_NEW
    calls = []

    def sloppy(a):  # the first generation stores one value too many
        out = real(a)
        if not calls:
            fake.add_auth("Z_RAF_WAREHOUSE", "M_MSEG_BWA", {"BWART": ["*"], "ACTVT": ["01"]})
            fake.generate()
        calls.append(1)
        return out

    fake.fm_PRGN_AUTO_GENERATE_PROFILE_NEW = sloppy
    with pytest.raises(SapError, match="put back as it was"):
        std.add_auth_to_role("Z_RAF_WAREHOUSE", Authorization(object="M_MSEG_BWA", fields={"BWART": ["261"], "ACTVT": ["01"]}), "T11")
    from raf import authz
    assert authz.same_role_content(before, std.get_role("Z_RAF_WAREHOUSE")) and len(calls) == 2
    assert not _grants(std, "RAF_WH01", "M_MSEG_BWA", BWART="999", ACTVT="01")


async def test_role_change_is_automatic_end_to_end(fake):
    settings, board, service, item, state = await _run(
        fake, "Need to display invoices with MIR4", "I need MIR4 to display logistics invoices; not authorized.", "RAF_AP01",
        "Transaction: MIR4\nAuthorization object: S_TCODE\nField TCD value MIR4")
    async with RafTools.connect(build_server(service)) as tools:
        orch = Orchestrator(settings, board, tools, RuleBasedAgent(), state)
        await orch.tick()
        assert board.get_item(item.id).status == "Awaiting approval"
        board.approve(item.id, APPROVER)
        await orch.tick()
        it = board.get_item(item.id)
        assert it.status == "Awaiting release", it.updates[0].body  # applied, verified and tested without PFCG steps
    rec = service.store.for_ticket(item.id)[-1]
    assert rec.status == "applied" and rec.tests_passed and "MIR4" in rec.after["tcodes"]
    assert "PRGN_AUTO_GENERATE_PROFILE_NEW" in fake.calls


async def test_role_assignment_is_automatic(fake):
    settings, board, service, item, state = await _run(fake, "Need ME23N", "Please give me ME23N", "RAF_WH01")
    async with RafTools.connect(build_server(service)) as tools:
        orch = Orchestrator(settings, board, tools, RuleBasedAgent(), state)
        await orch.tick()
        assert board.get_item(item.id).status == "Awaiting approval"
        board.approve(item.id, APPROVER)
        await orch.tick()
        assert board.get_item(item.id).status == "Awaiting release"
    assert {r["role"] for r in fake.users["RAF_WH01"]["roles"]} == {"Z_RAF_WAREHOUSE", "Z_RAF_PO_DISPLAY"}
    assert "BAPI_USER_ACTGROUPS_ASSIGN" in fake.calls and fake.commits == 1


async def test_writes_refused_outside_development(fake):
    prod = FakeSap(SEED, category="P")
    settings, board, service, item, state = await _run(prod, "Need ME23N", "Please give me ME23N", "RAF_WH01")
    async with RafTools.connect(build_server(service)) as tools:
        orch = Orchestrator(settings, board, tools, RuleBasedAgent(), state)
        await orch.tick()
        board.approve(item.id, APPROVER)
        await orch.tick()
    assert board.get_item(item.id).status == "Handed over"
    assert "BAPI_USER_ACTGROUPS_ASSIGN" not in prod.calls


def test_sap_check_report(fake, monkeypatch):
    from raf.sap import check
    from raf.sap.rfc import SoapRfcTransport as Real

    monkeypatch.setattr("raf.sap.rfc.SoapRfcTransport",
                        lambda *a, **k: Real(*a, **{**k, "transport": fake.transport()}))
    s = Settings(sap_backend="standard", sap_base_url="https://s4h.example:44300", sap_client="100", sap_sid="S4H",
                 sap_user="RAF_AP01", sap_password="pw", sod_rules=SOD)
    rep = check.run(s, role="Z_RAF_AP_CLERK")
    text = rep.render()
    assert rep.ok, text
    assert "✓ system and client: S4H client 100, category C → development" in text
    assert "✓ role Z_RAF_AP_CLERK" in text and "✓ read UST12" in text

    fake.t.pop("UST12")  # e.g. the technical user may not read it
    rep = check.run(s)
    assert not rep.ok and "✗ read UST12" in rep.render()


def test_su24_proposal_with_unmaintained_org_level_is_left_out():
    from raf import authz
    from raf.sap.base import Su24Proposal

    props = [Su24Proposal(object="F_BKPF_GSB", fields={"ACTVT": ["01"], "GSBER": ["$GSBER"]}),
             Su24Proposal(object="F_BKPF_BUK", fields={"ACTVT": ["01"], "BUKRS": ["$BUKRS"]})]
    out = authz.resolve_su24(props, {"BUKRS": ["1010"]}, "raf:T")
    assert [(i.object, i.fields) for i in out] == [("F_BKPF_BUK", {"ACTVT": ["01"], "BUKRS": ["1010"]})]


def _trace(fake, user, obj, values, tcode="FB60", rc="4", when="20261213134142"):
    fake.t.setdefault("SUAUTHVALTRC", []).append(
        {"USERNAME": user, "OBJECT": obj, "TYPE": "TR", "NAME": tcode, "RC": rc, "FIRSTCALL": when,
         **{f"FIELD{(i + 1) % 10}": v for i, v in enumerate(values)}})


def test_failed_checks_come_from_the_user_trace(fake):
    std = backend(fake)
    assert std.get_auth_failures("RAF_AP01") == []  # no trace table: the SU53 export is used
    _trace(fake, "RAF_AP01", "F_BKPF_BUK", ["1010", "77"])                     # hides FB60's Park button
    _trace(fake, "RAF_AP01", "F_BKPF_BUK", ["1010", "03"], when="20261213134500")  # failed once, granted now
    _trace(fake, "RAF_AP01", "S_SERVICE", ["4CC78858", "HT"], tcode="X")       # launchpad noise
    _trace(fake, "RAF_AP01", "K_CSKS", ["", "", "03"])                         # empty field: not a missing value
    _trace(fake, "RAF_AP01", "S_TCODE", ["FB01"], tcode="")                    # outside a transaction
    _trace(fake, "RAF_AP01", "F_BKPF_BUK", ["1010", "77"], rc="0", when="20261213134600")
    fake.t["TOBJ"].append({"OBJCT": "F_BKPF_BUK", "FIEL1": "BUKRS", "FIEL2": "ACTVT"})
    fake.t["TOBJ"].append({"OBJCT": "K_CSKS", "FIEL1": "KOKRS", "FIEL2": "KOSTL", "FIEL3": "ACTVT"})
    fails = std.get_auth_failures("RAF_AP01")
    assert [(f.object, f.fields, f.tcode) for f in fails] == [("F_BKPF_BUK", {"BUKRS": "1010", "ACTVT": "77"}, "FB60")]
    assert fails[0].source.startswith("user trace")


def test_factory_creates_and_releases_the_transport(fake):
    std = backend(fake, transports="auto")
    trkorr = std.create_transport(["Z_RAF_AP_CLERK"], "RAF 42: add park", "42")
    assert std.verify_transport(trkorr, ["Z_RAF_AP_CLERK"])["status"] == "D"
    out = std.release_transport(trkorr, "42")
    assert out["status"] == "R" and out["tasks"] and "tp" in out["export"]  # released; the trial has no tp
    with pytest.raises(ManualStep):
        backend(fake).release_transport(trkorr, "42")  # manual mode: a person releases in SE09


async def test_park_button_end_to_end_with_transport_release(fake):
    """The video's story: the trace names the check, the change is approved, tested, transported and released."""
    fake.t["TOBJ"].append({"OBJCT": "F_BKPF_BUK", "FIEL1": "BUKRS", "FIEL2": "ACTVT"})
    if not any(r["AGR_NAME"] == "Z_RAF_AP_CLERK" and r["OBJECT"] == "F_BKPF_BUK" for r in fake.t["AGR_1251"]):
        fake.add_auth("Z_RAF_AP_CLERK", "F_BKPF_BUK", {"BUKRS": ["1010"], "ACTVT": ["01", "02", "03"]})
        fake.generate()
    _trace(fake, "RAF_AP01", "F_BKPF_BUK", ["1010", "77"])
    settings, board, service, item, state = await _run(
        fake, "No Park button in Create Incoming Invoices", "I can enter invoices but the Park button is missing. "
        "SAP user: RAF_AP01", "RAF_AP01", transports="auto")
    async with RafTools.connect(build_server(service)) as tools:
        orch = Orchestrator(settings, board, tools, RuleBasedAgent(), state)
        await orch.tick()
        it = board.get_item(item.id)
        assert it.status == "Awaiting approval", it.updates[-1].body
        assert "user trace" in it.updates[-1].body and "ACTVT=77" in it.updates[-1].body
        board.approve(item.id, APPROVER)
        await orch.tick()
        it = board.get_item(item.id)
        assert it.status == "Awaiting release", it.updates[0].body
        trkorr = service.store.for_ticket(item.id)[-1].transport
        assert trkorr and any(r["OBJ_NAME"] == "Z_RAF_AP_CLERK" for r in fake.t["E071"])
        board.act_set_status(item.id, "Released", "9000")  # the integration account cannot release
        await orch.tick()
        assert board.get_item(item.id).status == "Awaiting release"
        board.act_set_status(item.id, "Released", APPROVER)
        await orch.tick()
        it = board.get_item(item.id)
        assert it.status == "Done", it.updates[0].body
    rec = service.store.for_ticket(item.id)[-1]
    assert rec.transport_released["status"] == "R" and rec.transport_released["approver_id"] == APPROVER
    assert next(r for r in fake.t["E070"] if r["TRKORR"] == trkorr)["TRSTATUS"] == "R"
    assert "released by the factory" in it.updates[0].body


def test_the_failure_matching_the_ticket_wins_over_unrelated_trace_rows():
    from raf.agent.rules import rank_failures

    trace = [  # newest first, as SAP returns them
        {"object": "C_AFKO_ACT", "fields": {"PS_ACTVT": "F4"}, "tcode": "FB60"},
        {"object": "F_BKPF_BUK", "fields": {"BUKRS": "1010", "ACTVT": "77"}, "tcode": "FB60"},
    ]
    text = "NO PARK BUTTON IN CREATE INCOMING INVOICES, COMPANY CODE 1010"
    assert rank_failures(trace, text)[0]["object"] == "F_BKPF_BUK"
    assert rank_failures(trace, "SOMETHING FAILS")[0]["object"] == "C_AFKO_ACT"  # no hint: SAP's order


@pytest.mark.parametrize("category, sandbox, expected", [
    ("", "S4H/100", "development"),     # no client role set in SCC4, declared a sandbox
    ("D", "S4H/100", "development"),
    ("D", "S4H/200", "other"),          # declared for another client: does not carry over
    ("", "", "other"),
    ("P", "S4H/100", "production"),     # production is never writable, whatever was declared
])
def test_sandbox_client_declared_by_a_person(category, sandbox, expected):
    sap = FakeSap(SEED, category=category)
    t = SoapRfcTransport("https://s4h.example:44300", "100", "RAF_TECH", "pw", transport=sap.transport())
    info = StandardSapBackend(t, "100", sandbox_client=sandbox).system_info()
    assert info.client_role == expected and info.category == category


def test_profile_sandbox_flag_reaches_settings():
    from raf.web import sap_setup
    p = sap_setup.SapProfile(transport="soap", base_url="https://s4h.example:44300", sid="s02", client="140",
                             user="raf_tech", sandbox=True)
    assert sap_setup.settings_for(p, "pw", Settings(), SOD).sap_sandbox_client == "S02/140"
    p.sandbox = False
    assert sap_setup.settings_for(p, "pw", Settings(), SOD).sap_sandbox_client == ""
