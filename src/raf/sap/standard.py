"""SAP backend built only on standard SAP function modules: no custom ABAP needed.

| Need                      | Standard way                                                        |
|---------------------------|---------------------------------------------------------------------|
| system, client role       | RFC_SYSTEM_INFO; T000-CCCATEGORY (C = customizing/development)      |
| user and its roles        | BAPI_USER_GET_DETAIL                                                |
| role content              | RFC_READ_TABLE on AGR_DEFINE, AGR_TEXTS, AGR_TCODES, AGR_1251/1252, AGR_USERS |
| roles granting X          | RFC_READ_TABLE on AGR_TCODES, AGR_1251                              |
| SU24 defaults             | RFC_READ_TABLE on USOBX_C, USOBT_C                                  |
| authorization test        | the user's generated profiles: UST04 -> UST10C/UST10S -> UST12      |
|                           | (the values AUTHORITY-CHECK uses once the user comparison has run)  |
| assign a role to a user   | BAPI_USER_ACTGROUPS_ASSIGN (+ BAPI_TRANSACTION_COMMIT), verified by re-reading |
| change a role's content   | PRGN_RFC_DELETE_TRANSACTION, PRGN_AUTO_GENERATE_PROFILE_NEW,         |
|                           | PRGN_RFC_ADD_TRANSACTION (see "Role writes" below), then verified in |
|                           | AGR_1251/AGR_TCODES and in the generated profile (AGR_1016 -> UST12)  |
|                           | With RAF_SAP_ROLE_CHANGES=manual, or when a role cannot be written   |
|                           | safely: ManualStep with exact PFCG steps, verified the same way      |
| failed checks of a user   | RFC_READ_TABLE on SUAUTHVALTRC, the user trace (STUSERTRACE; needs  |
|                           | auth/auth_user_trace on), checked again against the user's profiles |
| transport                 | RAF_SAP_TRANSPORTS=auto: BAPI_CTREQUEST_CREATE, CTS_WBO_API_INSERT_OBJECTS_RFC |
|                           | (R3TR ACGR), verified in E070/E071; after gate 2 BAPI_CTREQUEST_RELEASE |
|                           | manual: ManualStep (PFCG -> Transport role); the factory verifies E070/E071 |

Role writes. A role is written whole: take its menu transactions off, regenerate the
authorization data from the complete intended content (REBUILD_AUTH_DATA, S_TCODE included),
then put the menu back. Generating with the menu in place makes SAP merge every SU24 default
of every menu transaction (often 150+ objects with open org levels), so the menu goes back
only afterwards. The profile keeps its name, so users keep it without a user comparison.
SAP has no remote function to set org-level values (AGR_1252), and it does not generate a
profile while a field is empty, so a write is refused up front (ManualStep) when the intended
content would need different values for one org level, would change an org level the role
already has, or would leave a field empty. Derived roles, roles with derived roles, and
menus with entries other than transactions also go to a person. After a write the factory
reads the role and its profile back; anything else than the intended content puts the prior
content back and fails the change.

Failed checks of another user (SU53) are not readable through standard remote functions. The
user trace is: with auth/auth_user_trace on, SAP keeps every distinct check of a user with its
return code in SUAUTHVALTRC, including checks that only hide a button. Without it the agent uses
the SU53 export attached to the ticket.
"""

from __future__ import annotations

import itertools
import re
from datetime import date, datetime
from typing import Any

from raf import authz
from raf.sap.base import (
    FOREVER,
    AuthFailure,
    AuthInstance,
    ManualStep,
    NotFound,
    RoleAssignment,
    RoleContent,
    RoleHit,
    SapError,
    Su24Proposal,
    SystemInfo,
    TestOutcome,
    UserDetail,
)
from raf.sap.rfc import RfcTransport, quote, read_table
from raf.spec import AuthCheck, Authorization

_VALUE_OK = re.compile(r"^[A-Z0-9_/$*.\- ]{1,40}$")
TRKORR = re.compile(r"^[A-Z0-9]{3}K\d{6}$")
_NAME = re.compile(r"^[A-Z0-9_/$.\-]{1,12}$")
# checks the launchpad, the ICF and the GUI make for themselves; they say nothing about a missing business authorization
TRACE_NOISE = frozenset({"S_SERVICE", "S_START", "S_DEVELOP", "S_WDR_DEV", "S_WEBGUI", "S_RFC", "S_ICF",
                         "/UI2/UIPC", "/UI2/CHIP", "/UIF/FLEX"})


def _timestamp(v: str) -> datetime:
    try:
        return datetime.strptime(v.strip(), "%Y%m%d%H%M%S")
    except ValueError:
        return datetime(1970, 1, 1)


def _date(v: Any) -> date:
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    if not s or set(s) <= {"0", "-"}:
        return FOREVER
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise SapError(f"unexpected date {v!r}")


def _rows(v: Any) -> list[dict[str, Any]]:
    if not v:
        return []
    return v if isinstance(v, list) else [v]


def _in(field: str, names: list[str]) -> str:
    return f"{field} IN ( " + " , ".join(quote(n) for n in names) + " )"  # spaced so lines can break


def _chunks(items: list[str], n: int = 8):
    it = iter(items)
    while chunk := list(itertools.islice(it, n)):
        yield chunk


def _check_errors(fm: str, ret: Any) -> None:
    for r in _rows(ret):
        if str(r.get("TYPE", "")) in ("E", "A"):
            msg = r.get("MESSAGE") or r.get("NUMBER") or "error"
            raise (NotFound if str(r.get("NUMBER")) == "124" else SapError)(f"{fm}: {msg}")


class StandardSapBackend:
    def __init__(self, transport: RfcTransport, client: str, language: str = "E",
                 development_categories: tuple[str, ...] = ("C",), role_changes: str = "auto",
                 transports: str = "manual", sandbox_client: str = ""):
        if role_changes not in ("auto", "manual"):
            raise ValueError(f"role_changes must be 'auto' or 'manual', not {role_changes!r}")
        if transports not in ("auto", "manual"):
            raise ValueError(f"transports must be 'auto' or 'manual', not {transports!r}")
        self.auto_transports = transports == "auto"
        self.t = transport
        self.client = client
        self.language = language
        self.dev_categories = development_categories
        self.sandbox_client = sandbox_client.strip().upper()  # "SID/client" declared a sandbox by a person
        self.auto_roles = role_changes == "auto"
        self._object_fields: dict[str, list[str]] = {}
        self._org_vars: dict[str, str] | None = None

    # -------------------------------------------------------------- helpers
    def _read(self, table: str, fields: list[str], where: list[str] | None = None, rowcount: int = 0) -> list[dict]:
        return read_table(self.t, table, fields, where, rowcount)

    def _instances(self, rows: list[dict], orgs: dict[str, list[str]], source: str = "pfcg") -> list[AuthInstance]:
        grouped: dict[tuple[str, str], dict[str, list[str]]] = {}
        for r in rows:
            if r.get("DELETED") == "X" or not r.get("FIELD"):
                continue
            key = (r["OBJECT"] if "OBJECT" in r else r["OBJCT"], r.get("AUTH", ""))
            fields = grouped.setdefault(key, {})
            low, high = (r.get("LOW", r.get("VON", "")) or "").upper(), (r.get("HIGH", r.get("BIS", "")) or "").upper()
            vals = orgs.get(low[1:], []) if low.startswith("$") else ([f"{low}..{high}"] if high else [low])
            fields.setdefault(r["FIELD"].upper(), []).extend(v for v in vals if v and _VALUE_OK.match(v))
        out = []
        for (obj, _auth), fields in grouped.items():
            fields = {f: v for f, v in fields.items() if v}
            if fields:
                out.append(AuthInstance(object=obj, fields=fields, source=source))
        return out

    # -------------------------------------------------------------- reads
    def system_info(self) -> SystemInfo:
        si = self.t.call("RFC_SYSTEM_INFO", {}).get("RFCSI_EXPORT") or {}
        rows = self._read("T000", ["MANDT", "CCCATEGORY"], [f"MANDT = {quote(self.client)}"], 1)
        cat = str(rows[0]["CCCATEGORY"]).strip() if rows else ""
        sid = str(si.get("RFCSYSID", "")).strip()
        if cat == "P":  # never, whatever a person declared
            role = "production"
        elif cat in self.dev_categories or (self.sandbox_client and self.sandbox_client == f"{sid}/{self.client}".upper()):
            role = "development"
        else:
            role = {"T": "quality"}.get(cat, "other")
        return SystemInfo(sid=sid, client=self.client, client_role=role, category=cat)

    def get_user(self, user: str) -> UserDetail:
        r = self.t.call("BAPI_USER_GET_DETAIL", {"USERNAME": user.upper()}, tables_out=("ACTIVITYGROUPS", "RETURN"))
        _check_errors("BAPI_USER_GET_DETAIL", r.get("RETURN"))
        lock = r.get("ISLOCKED") or {}
        locked = any(str(lock.get(k, "")).upper() == "L" for k in ("WRNG_LOGON", "LOCAL_LOCK", "GLOB_LOCK"))
        roles = [RoleAssignment(role=g["AGR_NAME"].strip(), valid_from=_date(g.get("FROM_DAT")), valid_to=_date(g.get("TO_DAT")))
                 for g in _rows(r.get("ACTIVITYGROUPS")) if g.get("AGR_NAME")]
        return UserDetail(user=user.upper(), locked=locked, user_type=str((r.get("LOGONDATA") or {}).get("USTYP", "A")),
                          roles=roles)

    def get_auth_failures(self, user: str, since: datetime | None = None) -> list[AuthFailure]:
        """Failed checks in a transaction from the user trace, newest first, that the user still fails.

        The trace keeps one row per distinct check (FIRSTCALL is when it first ran), so a check fixed
        since then is still listed with its old return code: each one is tested again here."""
        if not _NAME.match(user.upper()):
            raise SapError("invalid user name")
        where = [f"USERNAME = {quote(user.upper())}", "RC <> '0'", "TYPE = 'TR'"]
        if since is not None:
            where.append(f"FIRSTCALL >= '{since.strftime('%Y%m%d%H%M%S')}'")
        cols = ["OBJECT", "NAME", "FIRSTCALL", *(f"FIELD{i}" for i in (1, 2, 3, 4, 5, 6, 7, 8, 9, 0))]
        try:
            rows = sorted(self._read("SUAUTHVALTRC", cols, where), key=lambda r: r["FIRSTCALL"], reverse=True)
        except NotFound:
            return []  # releases without the user trace; the ticket's SU53 export is used instead
        seen: set[tuple] = set()
        found: list[AuthFailure] = []
        for r in rows:
            if not r["NAME"] or r["OBJECT"] in TRACE_NOISE:
                continue  # checks outside a transaction, and the launchpad's own checks
            names = self._fields_of(r["OBJECT"])
            fields = {n: r[f"FIELD{(i + 1) % 10}"] for i, n in enumerate(names)}  # FIELD0 is the tenth
            if not names or not all(fields.values()):
                continue  # a check with an empty field is an existence or DCL check, not a missing value
            key = (r["OBJECT"], r["NAME"], tuple(sorted(fields.items())))
            if key in seen:
                continue
            seen.add(key)
            found.append(AuthFailure(user=user.upper(), object=r["OBJECT"], fields=fields, tcode=r["NAME"],
                                     time=_timestamp(r["FIRSTCALL"]), source="user trace (SUAUTHVALTRC)"))
        if not found:
            return []
        still = self.auth_test(user, [f.as_check() for f in found], "trace")
        return [f for f, t in zip(found, still, strict=True) if not t.granted]

    def get_role(self, role: str) -> RoleContent:
        q = quote(role)
        if not self._read("AGR_DEFINE", ["AGR_NAME"], [f"AGR_NAME = {q}"], 1):
            raise NotFound(f"role {role} does not exist")
        texts = self._read("AGR_TEXTS", ["TEXT"], [f"AGR_NAME = {q}", f"SPRAS = {quote(self.language)}", "LINE = '00000'"], 1)
        tcodes = sorted({r["TCODE"] for r in self._read("AGR_TCODES", ["TCODE"], [f"AGR_NAME = {q}", "TYPE = 'TR'"]) if r["TCODE"]})
        orgs: dict[str, list[str]] = {}
        for r in self._read("AGR_1252", ["VARBL", "LOW", "HIGH"], [f"AGR_NAME = {q}"]):
            v = r["LOW"] + (f"..{r['HIGH']}" if r.get("HIGH") else "")
            if v and _VALUE_OK.match(v.upper()):
                orgs.setdefault(r["VARBL"].lstrip("$"), []).append(v.upper())
        rows = self._read("AGR_1251", ["OBJECT", "AUTH", "FIELD", "LOW", "HIGH", "DELETED"], [f"AGR_NAME = {q}"])
        today = date.today()
        users = sorted({u["UNAME"] for u in self._read("AGR_USERS", ["UNAME", "FROM_DAT", "TO_DAT"], [f"AGR_NAME = {q}"])
                        if _date(u.get("TO_DAT")) >= today})
        return RoleContent(role=role.upper(), description=texts[0]["TEXT"] if texts else "", tcodes=tcodes,
                           authorizations=[a for a in self._instances(rows, orgs) if a.object != "S_TCODE"],
                           org_levels=orgs, users=users)

    def find_roles(self, tcode: str | None = None, object: str | None = None,
                   fields: dict[str, str] | None = None) -> list[RoleHit]:
        if not tcode and not object:
            raise SapError("find_roles needs a transaction or an object")
        names: set[str] = set()
        if tcode:
            names |= {r["AGR_NAME"] for r in self._read("AGR_TCODES", ["AGR_NAME"],
                                                        [_in("TCODE", [tcode, "*"]), "TYPE = 'TR'"], 500)}
            for r in self._read("AGR_1251", ["AGR_NAME", "LOW", "HIGH", "DELETED"],
                                ["OBJECT = 'S_TCODE'", "FIELD = 'TCD'"], 20000):
                low = r["LOW"].upper()
                if r.get("DELETED") != "X" and authz.value_matches(low + (f"..{r['HIGH'].upper()}" if r.get("HIGH") else ""),
                                                                   tcode.upper()):
                    names.add(r["AGR_NAME"])
        if object:
            rows = self._read("AGR_1251", ["AGR_NAME", "AUTH", "FIELD", "LOW", "HIGH", "DELETED"],
                              [f"OBJECT = {quote(object)}"], 20000)
            by_role: dict[str, list[dict]] = {}
            for r in rows:
                by_role.setdefault(r["AGR_NAME"], []).append({**r, "OBJECT": object})
            check = AuthCheck(object=object, fields=fields) if fields else None
            hits = set()
            for role, rr in by_role.items():
                if check is None or authz.roles_grant(
                        [RoleContent(role=role, authorizations=self._instances(rr, {}))], check):
                    hits.add(role)
            names = names & hits if tcode else hits
        result = []
        for chunk in _chunks(sorted(names)):
            users: dict[str, int] = {}
            for u in self._read("AGR_USERS", ["AGR_NAME", "UNAME"], [_in("AGR_NAME", chunk)]):
                users[u["AGR_NAME"]] = users.get(u["AGR_NAME"], 0) + 1
            counts: dict[str, int] = {}
            for t in self._read("AGR_TCODES", ["AGR_NAME", "TCODE"], [_in("AGR_NAME", chunk), "TYPE = 'TR'"]):
                counts[t["AGR_NAME"]] = counts.get(t["AGR_NAME"], 0) + 1
            for n in chunk:
                result.append(RoleHit(role=n, user_count=users.get(n, 0), tcode_count=counts.get(n, 0)))
        return result

    def get_tcode_proposals(self, tcode: str) -> list[Su24Proposal]:
        q = quote(tcode)
        objs = {r["OBJECT"] for r in self._read("USOBX_C", ["OBJECT", "OKFLAG"], [f"NAME = {q}", "TYPE = 'TR'", "OKFLAG = 'Y'"])}
        fields: dict[str, dict[str, list[str]]] = {}
        for r in self._read("USOBT_C", ["OBJECT", "FIELD", "LOW", "HIGH"], [f"NAME = {q}", "TYPE = 'TR'"]):
            if r["OBJECT"] in objs and r["FIELD"]:
                v = r["LOW"].upper() + (f"..{r['HIGH'].upper()}" if r.get("HIGH") else "")
                if v and _VALUE_OK.match(v):
                    fields.setdefault(r["OBJECT"], {}).setdefault(r["FIELD"].upper(), []).append(v)
        props = [Su24Proposal(object=o, fields=f) for o, f in fields.items() if f]
        if self.auto_roles:  # what an automatic write keeps (see add_tcode_to_role), so previews match it
            props = [p for p in props if all(p.fields.get(f) for f in self._fields_of(p.object))]
        return props

    def _expand_profiles(self, profiles: set[str]) -> set[str]:
        frontier = set(profiles)
        for _ in range(3):  # composite profiles
            if not frontier:
                break
            subs = set()
            for chunk in _chunks(sorted(frontier)):
                subs |= {r["SUBPROF"] for r in self._read("UST10C", ["SUBPROF"], [_in("PROFN", chunk), "AKTPS = 'A'"])}
            frontier = subs - profiles
            profiles |= subs
        return profiles

    def _profile_instances(self, profiles: set[str], objects: list[str] | None = None) -> list[AuthInstance]:
        """The authorization values in generated profiles: what AUTHORITY-CHECK reads."""
        by_obj: dict[str, set[str]] = {}
        for chunk in _chunks(sorted(profiles)):
            for obj in objects or [None]:
                where = [_in("PROFN", chunk), "AKTPS = 'A'"] + ([f"OBJCT = {quote(obj)}"] if obj else [])
                for r in self._read("UST10S", ["OBJCT", "AUTH"], where):
                    by_obj.setdefault(r["OBJCT"], set()).add(r["AUTH"])
        out: list[AuthInstance] = []
        for obj, auths in sorted(by_obj.items()):
            for chunk in _chunks(sorted(auths)):
                rows = self._read("UST12", ["AUTH", "FIELD", "VON", "BIS"],
                                  [f"OBJCT = {quote(obj)}", "AKTPS = 'A'", _in("AUTH", chunk)])
                out += self._instances([{**r, "OBJCT": obj} for r in rows], {}, "profile")
        return out

    def auth_test(self, user: str, checks: list[AuthCheck], ticket_id: str) -> list[TestOutcome]:
        """Evaluate checks against the user's generated profiles (what AUTHORITY-CHECK reads)."""
        profiles = self._expand_profiles({r["PROFILE"] for r in self._read("UST04", ["PROFILE"], [f"BNAME = {quote(user)}"])})
        instances = self._profile_instances(profiles, sorted({c.object for c in checks})) if profiles else []
        return [TestOutcome(check=c, granted=any(authz.instance_grants(i, c) for i in instances)) for c in checks]

    # -------------------------------------------------------------- writes
    def assign_roles(self, user: str, roles: list[RoleAssignment], ticket_id: str) -> None:
        r = self.t.call("BAPI_USER_ACTGROUPS_ASSIGN", {
            "USERNAME": user.upper(),
            "ACTIVITYGROUPS": [{"AGR_NAME": a.role, "FROM_DAT": a.valid_from, "TO_DAT": a.valid_to} for a in roles],
        }, tables_out=("RETURN",))
        _check_errors("BAPI_USER_ACTGROUPS_ASSIGN", r.get("RETURN"))
        self.t.call("BAPI_TRANSACTION_COMMIT", {"WAIT": "X"}, tables_out=())

    @staticmethod
    def _pfcg_steps(role: str, what: list[str]) -> list[str]:
        return [f"In the development client, open transaction PFCG and change role {role}.",
                *what,
                "Generate the profile (Generate button), save, and run the user comparison (User tab → User Comparison).",
                "Come back here and confirm. The factory then checks the role in SAP before running the tests."]

    def _manual_tcode(self, role: str, tcode: str) -> ManualStep:
        return ManualStep(f"Add transaction {tcode} to role {role} in PFCG", self._pfcg_steps(role, [
            f"Menu tab: add transaction {tcode}.",
            "Authorizations tab → Change Authorization Data → choose “Read old status and merge with new data”, "
            "fill any open (yellow) fields with the values shown in the proposal."]))

    def _manual_auth(self, role: str, auth: Authorization) -> ManualStep:
        vals = "; ".join(f"{f} = {', '.join(v)}" for f, v in auth.fields.items())
        return ManualStep(f"Add {auth.object} values to role {role} in PFCG", self._pfcg_steps(role, [
            f"Authorizations tab → Change Authorization Data → Edit → Insert authorization(s) → Manual entry: "
            f"object {auth.object}.",
            f"In the new authorization, enter exactly: {vals}. Do not change other authorizations."]))

    def _manual_restore(self, role: str) -> ManualStep:
        return ManualStep(f"Undo the change to role {role} in PFCG", self._pfcg_steps(role, [
            "Remove the authorization values or transaction the factory added (see the evidence on the ticket)."]))

    def add_tcode_to_role(self, role: str, tcode: str, ticket_id: str) -> RoleContent:
        if not self.auto_roles:
            raise self._manual_tcode(role, tcode)
        before = self.get_role(role)
        desired = authz.apply_tcode(before, tcode.upper(), self.get_tcode_proposals(tcode), f"raf:{ticket_id}")
        # SU24 defaults with a field left open (yellow in PFCG) grant nothing until someone fills them,
        # and SAP generates no profile while a field is open: those stay out.
        n = len(before.authorizations)
        desired.authorizations = desired.authorizations[:n] + [
            a for a in desired.authorizations[n:] if all(a.fields.get(f) for f in self._fields_of(a.object))]
        return self._write_role(before, desired, self._manual_tcode(role, tcode))

    def add_auth_to_role(self, role: str, auth: Authorization, ticket_id: str) -> RoleContent:
        if not self.auto_roles:
            raise self._manual_auth(role, auth)
        before = self.get_role(role)
        desired = authz.apply_auth(before, auth, f"raf:{ticket_id}")
        return self._write_role(before, desired, self._manual_auth(role, auth))

    def restore_role(self, before: RoleContent, ticket_id: str) -> RoleContent:
        if not self.auto_roles:
            raise self._manual_restore(before.role)
        return self._write_role(self.get_role(before.role), before, self._manual_restore(before.role))

    # -------------------------------------------------------------- role writes
    def _fields_of(self, obj: str) -> list[str]:
        if obj not in self._object_fields:
            cols = [f"FIEL{i}" for i in (1, 2, 3, 4, 5, 6, 7, 8, 9, 0)]  # FIEL0 is the tenth
            rows = self._read("TOBJ", cols, [f"OBJCT = {quote(obj)}"], 1)
            if not rows:
                raise SapError(f"authorization object {obj} does not exist")
            self._object_fields[obj] = [rows[0][c] for c in cols if rows[0].get(c)]
        return self._object_fields[obj]

    def _org_variables(self) -> dict[str, str]:
        """Org-level fields and the role variable that holds them (BUKRS -> $BUKRS)."""
        if self._org_vars is None:
            self._org_vars = {r["FIELD"]: r["VARBL"] for r in self._read("USORG", ["FIELD", "VARBL"]) if r["FIELD"]}
        return self._org_vars

    def _blockers(self, role: str, desired: RoleContent) -> tuple[list[str], list[str]]:
        """Reasons the role cannot be written safely over RFC, and S_TCODE values outside the menu to keep."""
        q = quote(role)
        why: list[str] = []
        define = self._read("AGR_DEFINE", ["AGR_NAME", "PARENT_AGR"], [f"AGR_NAME = {q}"], 1)
        if define and define[0].get("PARENT_AGR"):
            why.append(f"it is derived from {define[0]['PARENT_AGR']}")
        if self._read("AGR_DEFINE", ["AGR_NAME"], [f"PARENT_AGR = {q}"], 1):
            why.append("other roles are derived from it")
        menu = self._read("AGR_TCODES", ["TYPE", "TCODE"], [f"AGR_NAME = {q}"])
        if other := sorted({m["TYPE"] for m in menu if m["TYPE"] != "TR"}):
            why.append(f"its menu has entries other than transactions ({', '.join(other)})")
        rows = [r for r in self._read("AGR_1251", ["OBJECT", "FIELD", "LOW", "HIGH", "DELETED"], [f"AGR_NAME = {q}"])
                if r.get("DELETED") != "X"]
        org_rows = self._read("AGR_1252", ["VARBL", "LOW", "HIGH"], [f"AGR_NAME = {q}"])
        odd = sorted({v for r in rows + org_rows for v in (r["LOW"], r.get("HIGH", ""))
                      if v and not v.startswith("$") and (v != v.upper() or not _VALUE_OK.match(v))})
        if odd:
            why.append(f"it holds values the factory cannot copy exactly ({', '.join(odd[:3])})")
        menu_tcodes = {m["TCODE"] for m in menu if m["TYPE"] == "TR"}
        extra_tcd = sorted({r["LOW"] + (f"..{r['HIGH']}" if r.get("HIGH") else "") for r in rows
                            if r["OBJECT"] == "S_TCODE" and r["FIELD"] == "TCD" and r["LOW"]} - menu_tcodes - set(desired.tcodes))

        current: dict[str, set[str]] = {}
        for r in org_rows:
            if r["LOW"]:
                current.setdefault(r["VARBL"], set()).add(r["LOW"] + (f"..{r['HIGH']}" if r.get("HIGH") else ""))
        org = self._org_variables()
        need: dict[str, set[frozenset[str]]] = {}
        for inst in desired.authorizations:
            missing = [f for f in self._fields_of(inst.object) if not inst.fields.get(f)]
            if missing:
                why.append(f"{inst.object} would leave {', '.join(missing)} empty, and SAP generates no profile then")
            for f, vals in inst.fields.items():
                if f in org:
                    need.setdefault(org[f], set()).add(frozenset(vals))
        for var, sets in sorted(need.items()):
            if len(sets) > 1:
                why.append(f"org level {var} would need different values in one role "
                           f"({' / '.join(','.join(sorted(s)) for s in sets)}); an org level holds one set per role")
            elif current.get(var) and current[var] != set(next(iter(sets))):
                why.append(f"org level {var} is {','.join(sorted(current[var]))} in the role; the change needs "
                           f"{','.join(sorted(next(iter(sets))))}, which changes every authorization that uses it")
        return why, extra_tcd

    def _manual_rows(self, content: RoleContent, extra_tcd: list[str]) -> list[dict[str, str]]:
        def row(obj: str, n: int, field: str, value: str) -> dict[str, str]:
            low, _, high = value.partition("..")
            return {"OBJECT": obj, "LFDNR": f"{n:03d}", "FIELD": field, "LOW": low, "HIGH": high}

        rows = [row("S_TCODE", 1, "TCD", tc) for tc in sorted(set(content.tcodes) | set(extra_tcd))]
        for n, inst in enumerate(content.authorizations, start=2):
            rows += [row(inst.object, n, f, v) for f, vals in inst.fields.items() for v in vals]
        return rows

    def _rewrite(self, role: str, content: RoleContent, extra_tcd: list[str]) -> None:
        for m in self._read("AGR_TCODES", ["TCODE"], [f"AGR_NAME = {quote(role)}", "TYPE = 'TR'"]):
            r = self.t.call("PRGN_RFC_DELETE_TRANSACTION", {"ACTIVITY_GROUP": role, "TCODE": m["TCODE"], "NO_DIALOG": "X"},
                            tables_out=("RETURN",))
            _check_errors("PRGN_RFC_DELETE_TRANSACTION", r.get("RETURN"))
        try:
            r = self.t.call("PRGN_AUTO_GENERATE_PROFILE_NEW", {
                "ACTIVITY_GROUP": role, "MANUAL_AUTHS": self._manual_rows(content, extra_tcd),
                "REBUILD_AUTH_DATA": "X", "GENERATE_PROFILE": "X", "NO_DIALOG": "X"}, tables_out=("RETURN",))
            _check_errors("PRGN_AUTO_GENERATE_PROFILE_NEW", r.get("RETURN"))
        finally:  # the menu goes back even when generation failed, so the role is never left without it
            for tc in content.tcodes:
                r = self.t.call("PRGN_RFC_ADD_TRANSACTION", {"ACTIVITY_GROUP": role, "TCODE": tc, "NO_DIALOG": "X"},
                                tables_out=("RETURN",))
                _check_errors("PRGN_RFC_ADD_TRANSACTION", r.get("RETURN"))

    def _differences(self, role: str, content: RoleContent, extra_tcd: list[str]) -> list[str]:
        """How the role and its generated profile differ from ``content`` (empty when they match)."""
        out: list[str] = []
        actual = self.get_role(role)
        d = authz.role_diff(content, actual)
        out += [f"transaction {t} added" for t in d["tcodes_added"]] + [f"transaction {t} missing" for t in d["tcodes_removed"]]
        out += [f"{authz.auth_key(Authorization(**a))} added" for a in d["authorizations_added"]]
        out += [f"{authz.auth_key(Authorization(**a))} missing" for a in d["authorizations_removed"]]
        profiles = {r["PROFILE"] for r in self._read("AGR_1016", ["PROFILE"], [f"AGR_NAME = {quote(role)}"])}
        if not profiles:
            return [*out, "the role has no generated profile"]
        prof = self._profile_instances(profiles)
        want: list[Authorization] = list(content.authorizations)
        if tcd := sorted(set(content.tcodes) | set(extra_tcd)):
            want.append(Authorization(object="S_TCODE", fields={"TCD": tcd}))

        def covers(big: Authorization, small: Authorization) -> bool:
            return big.object == small.object and all(
                set(v) <= set(big.fields.get(f, [])) or "*" in big.fields.get(f, []) for f, v in small.fields.items())

        out += [f"profile lacks {authz.auth_key(w)}" for w in want if not any(covers(p, w) for p in prof)]
        out += [f"profile grants {authz.auth_key(p)}" for p in prof if not any(covers(w, p) for w in want)]
        return out

    def _write_role(self, before: RoleContent, desired: RoleContent, manual: ManualStep) -> RoleContent:
        role = before.role
        if authz.same_role_content(before, desired):
            return before
        why, extra_tcd = self._blockers(role, desired)
        if why:
            raise ManualStep(manual.title, [f"The factory does not change this role itself: {'; '.join(why)}.",
                                            *manual.steps])
        try:
            self._rewrite(role, desired, extra_tcd)
            problems = self._differences(role, desired, extra_tcd)
        except SapError as e:
            problems = [str(e)]
        if not problems:
            return self.get_role(role)
        try:
            self._rewrite(role, before, extra_tcd)
            restored = not self._differences(role, before, extra_tcd)
        except SapError:
            restored = False
        raise SapError(f"SAP did not store the change to role {role} as approved ({'; '.join(problems[:5])}). "
                       + ("The role was put back as it was." if restored else
                          f"Putting the role back failed too: check role {role} in PFCG."))

    def create_transport(self, roles: list[str], description: str, ticket_id: str) -> str:
        if self.auto_transports:
            return self._create_transport(roles, description)
        raise ManualStep(f"Put role {', '.join(roles)} on a transport request", [
            f"In PFCG, open role {roles[0]} and press Transport Role (the truck), or use Utilities → Mass Transport.",
            f"Create or choose a customizing request; description suggestion: {description}.",
            "Do not release it yet. Enter the request number here; the factory checks that it contains the role."])

    def _create_transport(self, roles: list[str], description: str) -> str:
        """A customizing request with the roles on it (R3TR ACGR: the role and its authorization data)."""
        params = {"REQUEST_TYPE": "W", "TEXT": description[:60], "AUTHOR": getattr(self.t, "user", "")}
        r = self.t.call("BAPI_CTREQUEST_CREATE", params, tables_out=("TASK_LIST",))  # SAP needs the owner named
        _check_errors("BAPI_CTREQUEST_CREATE", r.get("RETURN"))
        trkorr = str(r.get("REQUESTID") or "").strip()
        if not TRKORR.match(trkorr):
            raise SapError(f"BAPI_CTREQUEST_CREATE returned no request number ({trkorr!r})")
        objects = [{"PGMID": "R3TR", "OBJECT": "ACGR", "OBJ_NAME": role.upper()} for role in roles]
        r = self.t.call("CTS_WBO_API_INSERT_OBJECTS_RFC", {"TRKORR": trkorr, "CT_KO200": objects})
        bad = [m.get("TEXT", "") for m in _rows(r.get("MESSAGES")) if m.get("SEVERITY") in ("E", "A")]
        if bad:
            raise SapError(f"SAP did not put role {', '.join(roles)} on request {trkorr}: {'; '.join(bad)}")
        self.verify_transport(trkorr, roles)  # the request exists, holds every role and is still open
        return trkorr

    def release_transport(self, trkorr: str, ticket_id: str) -> dict[str, Any]:
        """Release the request and its task (after gate 2). Verified in E070: released means status R."""
        if not self.auto_transports:
            raise ManualStep(f"Release transport request {trkorr}", [
                f"In SE09, select request {trkorr} (and its task) and press Release Directly (the truck).",
                "Then confirm the release here; the factory checks the request's status in SAP."])
        trkorr = trkorr.strip().upper()
        if not TRKORR.match(trkorr):
            raise SapError(f"{trkorr!r} is not a transport request number (like S4HK900123)")
        ret = self.t.call("BAPI_CTREQUEST_RELEASE", {"REQUESTID": trkorr, "COMPLETE": "X", "BATCH_MODE": "X"}).get("RETURN")
        head = self._read("E070", ["TRKORR", "TRSTATUS", "AS4USER", "AS4DATE", "AS4TIME"], [f"TRKORR = {quote(trkorr)}"], 1)
        if not head:
            raise NotFound(f"transport request {trkorr} does not exist")
        msgs = [m for m in _rows(ret) if m.get("TYPE") in ("E", "A")]
        if head[0]["TRSTATUS"] != "R":
            raise SapError(f"SAP did not release {trkorr}: " + ("; ".join(m.get("MESSAGE", "") for m in msgs) or
                                                               f"status is {head[0]['TRSTATUS']}"))
        tasks = self._read("E070", ["TRKORR", "TRSTATUS"], [f"STRKORR = {quote(trkorr)}"])
        export = "; ".join(m.get("MESSAGE", "") for m in msgs)  # e.g. tp not configured: released, not exported
        return {"trkorr": trkorr, "status": "R", "released_by": head[0]["AS4USER"],
                "released_at": f"{head[0]['AS4DATE']} {head[0]['AS4TIME']}",
                "tasks": [t["TRKORR"] for t in tasks], "export": export or "ok"}

    def verify_transport(self, trkorr: str, roles: list[str]) -> dict[str, Any]:
        trkorr = trkorr.strip().upper()
        if not TRKORR.match(trkorr):
            raise SapError(f"{trkorr!r} is not a transport request number (like S4HK900123)")
        head = self._read("E070", ["TRKORR", "TRSTATUS", "AS4USER"], [f"TRKORR = {quote(trkorr)}"], 1)
        if not head:
            raise NotFound(f"transport request {trkorr} does not exist")
        tasks = [r["TRKORR"] for r in self._read("E070", ["TRKORR"], [f"STRKORR = {quote(trkorr)}"])]
        objs: set[str] = set()
        for chunk in _chunks([trkorr, *tasks]):
            objs |= {r["OBJ_NAME"] for r in self._read("E071", ["OBJ_NAME"], [_in("TRKORR", chunk), "PGMID = 'R3TR'",
                                                                                "OBJECT = 'ACGR'"])}
        missing = [r for r in roles if r.upper() not in objs]
        if missing:
            raise SapError(f"transport {trkorr} does not contain role {', '.join(missing)}")
        status = head[0]["TRSTATUS"]
        if status == "R":
            raise SapError(f"transport {trkorr} is already released")
        return {"trkorr": trkorr, "status": status, "owner": head[0]["AS4USER"], "roles": roles}

    # -------------------------------------------------------------- for the web interface's SAP page
    def list_roles(self, prefix: str, limit: int = 15) -> list[str]:
        if not re.fullmatch(r"[A-Z0-9_/]{1,30}", prefix.upper()):
            raise SapError("invalid role prefix")
        return [r["AGR_NAME"] for r in self._read("AGR_DEFINE", ["AGR_NAME"], [f"AGR_NAME LIKE '{prefix.upper()}%'"], limit)]

    def browse_roles(self, prefix: str, limit: int = 50) -> list[dict[str, str]]:
        """Role names starting with ``prefix`` and their short texts: a cheap list, no authorization data."""
        names = self.list_roles(prefix, limit)
        texts: dict[str, str] = {}
        for chunk in _chunks(names):
            for r in self._read("AGR_TEXTS", ["AGR_NAME", "TEXT"],
                                [_in("AGR_NAME", chunk), f"SPRAS = {quote(self.language)}", "LINE = '00000'"]):
                texts[r["AGR_NAME"]] = r["TEXT"]
        return [{"role": n, "description": texts.get(n, "")} for n in names]
