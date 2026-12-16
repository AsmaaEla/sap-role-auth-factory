"""`raf sap-check`: connect to a real SAP system and report what the factory can do there.

Read-only: it never writes. Each line says what was tried, whether it worked, and how to fix it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from raf.config import Settings
from raf.sap.base import NotFound, SapError
from raf.sap.rfc import ALLOWED_TABLES
from raf.spec import AuthCheck

HINTS = {
    "not active": "Activate the ICF service /sap/bc/soap/rfc in SICF (or use RAF_SAP_TRANSPORT=rfc).",
    "refused the user": "Check user, password and client; the user must be allowed to log on (type B or S).",
    "cannot reach": "Check the URL and port (HTTPS port is often 443<NN>), and the network path from this host.",
    "not authorized": "Give the technical user S_RFC for this function's function group (see docs/connect-real-sap.md).",
    "TABLE_WITHOUT_DATA": "Table is empty or not readable.",
    "NOT_AUTHORIZED": "Give the technical user S_TABU_NAM (ACTVT 03) for this table, or S_TABU_DIS for its group.",
}


@dataclass
class Line:
    name: str
    ok: bool | None
    detail: str
    hint: str = ""


@dataclass
class Report:
    lines: list[Line] = field(default_factory=list)

    def add(self, name: str, fn, ok_detail=lambda r: "ok") -> object | None:
        try:
            r = fn()
        except (SapError, NotFound) as e:
            msg = str(e)
            hint = next((h for k, h in HINTS.items() if k.lower() in msg.lower()), "")
            self.lines.append(Line(name, False, msg, hint))
            return None
        self.lines.append(Line(name, True, ok_detail(r)))
        return r

    def note(self, name: str, detail: str) -> None:
        self.lines.append(Line(name, None, detail))

    def render(self) -> str:
        out = []
        for ln in self.lines:
            mark = {True: "✓", False: "✗", None: "·"}[ln.ok]
            out.append(f"{mark} {ln.name}: {ln.detail}")
            if ln.hint:
                out.append(f"    → {ln.hint}")
        return "\n".join(out)

    @property
    def ok(self) -> bool:
        return all(ln.ok is not False for ln in self.lines)


def run(settings: Settings, user: str | None = None, role: str | None = None) -> Report:
    from raf.sap.rfc import read_table
    from raf.server import make_sap

    rep = Report()
    if settings.sap_backend != "standard":
        settings = Settings(**{**settings.__dict__, "sap_backend": "standard"})
    sap = rep.add(f"connect ({settings.sap_transport})", lambda: make_sap(settings), lambda _: "settings complete")
    if sap is None:
        return rep
    info = rep.add("system and client", sap.system_info,
                   lambda i: f"{i.sid} client {i.client}, category {i.category or '(blank)'} → {i.client_role}")
    if info is None:  # the first call is the real logon: nothing else can work
        return rep
    if (info.sid, info.client) != (settings.sap_sid, settings.sap_client):
        rep.lines.append(Line("configured destination", False,
                              f"configured {settings.sap_sid}/{settings.sap_client}, connected to {info.sid}/{info.client}",
                              "Set RAF_SAP_SID and RAF_SAP_CLIENT to the system you connect to."))
    if info.client_role != "development":
        cat = info.category or "(blank)"
        fix = ("Never: this is a production client." if info.category == "P" else
               f"If client {info.client} is a sandbox the factory may change, tick “This client is a sandbox” under "
               "Factory behaviour (or set RAF_SAP_SANDBOX_CLIENT=SID/client); otherwise use a development client (category C).")
        rep.lines.append(Line("writes allowed", False,
                              f"client {info.client} has T000 category {cat} ('{info.client_role}'): the factory will refuse to write", fix))
    else:
        rep.note("writes allowed", "development client: role assignments and role changes allowed, each verified in SAP"
                 + (" (role changes by a person: RAF_SAP_ROLE_CHANGES=manual)" if settings.sap_role_changes == "manual" else ""))
    for table in sorted(ALLOWED_TABLES - {"SUAUTHVALTRC"}):
        rep.add(f"read {table}", lambda t=table: read_table(sap.t, t, ["MANDT"] if t == "T000" else [_first_field(t)], None, 1),
                lambda rows: f"{len(rows)} row(s)")
    who = (user or settings.sap_user).upper()
    if who:
        u = rep.add(f"user {who} (BAPI_USER_GET_DETAIL)", lambda: sap.get_user(who),
                    lambda d: f"{len(d.roles)} role(s): {', '.join(r.role for r in d.roles[:5])}")
        if u is not None:
            rep.add(f"authorization test for {who} (generated profiles)",
                    lambda: sap.auth_test(who, [AuthCheck(object="S_TCODE", fields={"TCD": "SU01"})], "check"),
                    lambda o: f"S_TCODE TCD=SU01 granted={o[0].granted}")
    if role:
        rep.add(f"role {role.upper()}", lambda: sap.get_role(role.upper()),
                lambda r: f"{len(r.tcodes)} transaction(s), {len(r.authorizations)} authorization(s), {len(r.users)} user(s)")
    rep.add("SU24 defaults for SU01", lambda: sap.get_tcode_proposals("SU01"), lambda p: f"{len(p)} object(s)")
    rep.note("role assignment", "uses BAPI_USER_ACTGROUPS_ASSIGN; not called here (read-only check)")
    rep.note("role content changes",
             "PRGN functions, verified in AGR_1251 and the profile" if settings.sap_role_changes == "auto"
             else "a person follows PFCG steps; the factory verifies the result (RAF_SAP_ROLE_CHANGES=manual)")
    rep.note("transports",
             "the factory creates the request (BAPI_CTREQUEST_CREATE) and releases it after gate 2 (BAPI_CTREQUEST_RELEASE)"
             if settings.sap_transports == "auto" else
             "a person creates and releases the request; the factory verifies it in E070/E071 (RAF_SAP_TRANSPORTS=manual)")
    try:
        trace = read_table(sap.t, "SUAUTHVALTRC", ["USERNAME"], None, 1)
        rep.note("failed checks", "read from the user trace (SUAUTHVALTRC)" if trace else
                 "the user trace is empty: turn it on (auth/auth_user_trace) or attach the SU53 export to the ticket")
    except SapError:  # NotFound included: releases without the user trace, or no read access
        rep.note("failed checks", "the user trace (SUAUTHVALTRC) is not readable: attach the SU53 export to the ticket")
    return rep


def _first_field(table: str) -> str:
    return {"AGR_DEFINE": "AGR_NAME", "AGR_TEXTS": "AGR_NAME", "AGR_TCODES": "AGR_NAME", "AGR_1251": "AGR_NAME",
            "AGR_1252": "AGR_NAME", "AGR_USERS": "AGR_NAME", "USOBT_C": "NAME", "USOBX_C": "NAME", "UST04": "BNAME",
            "UST10C": "PROFN", "UST10S": "PROFN", "UST12": "OBJCT", "E070": "TRKORR", "E071": "TRKORR",
            "AGR_1016": "AGR_NAME", "TOBJ": "OBJCT", "USORG": "VARBL"}[table]
