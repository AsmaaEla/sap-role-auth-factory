"""A stand-in SAP system speaking SOAP-RFC (/sap/bc/soap/rfc) over standard tables.

Built from seed/sap_seed.yaml into SAP's own table layout (AGR_*, USOBT_C/USOBX_C, UST04/10S/12,
T000, E070/E071), so StandardSapBackend is tested against the shapes a real system returns.
``generate()`` plays PFCG's profile generation + user comparison.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date

import httpx
import yaml

RFC = "urn:sap-com:document:sap:rfc:functions"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
WIDTH = {"TEXT": 80, "OBJ_NAME": 60}


class FakeSap:
    def __init__(self, seed_path, category: str = "C", sid: str = "S4H"):
        seed = yaml.safe_load(open(seed_path))
        self.sid = sid
        self.users = {u: {"roles": [dict(r) for r in d.get("roles", [])], "locked": d.get("locked", False)}
                      for u, d in seed["users"].items()}
        self.t: dict[str, list[dict[str, str]]] = {k: [] for k in (
            "AGR_DEFINE", "AGR_TEXTS", "AGR_TCODES", "AGR_1251", "AGR_1252", "AGR_USERS", "USOBT_C", "USOBX_C",
            "UST04", "UST10C", "UST10S", "UST12", "E070", "E071", "AGR_1016", "TOBJ", "USORG")}
        self.t["T000"] = [{"MANDT": "100", "CCCATEGORY": category}]
        for role, d in seed["roles"].items():
            self.t["AGR_DEFINE"].append({"AGR_NAME": role})
            self.t["AGR_TEXTS"].append({"AGR_NAME": role, "SPRAS": "E", "LINE": "00000", "TEXT": d.get("description", "")})
            for tc in d.get("tcodes", []):
                self.t["AGR_TCODES"].append({"AGR_NAME": role, "TYPE": "TR", "TCODE": tc})
            for f, vals in (d.get("org_levels") or {}).items():
                for v in vals:
                    self.t["AGR_1252"].append({"AGR_NAME": role, "VARBL": f"${f}", "LOW": v, "HIGH": ""})
            for i, a in enumerate(d.get("authorizations", [])):
                self.add_auth(role, a["object"], a["fields"], f"T-{i:08d}")
        for tcode, props in seed.get("su24", {}).items():
            for p in props:
                self.t["USOBX_C"].append({"NAME": tcode, "TYPE": "TR", "OBJECT": p["object"], "OKFLAG": "Y"})
                for f, vals in p["fields"].items():
                    for v in vals:
                        self.t["USOBT_C"].append({"NAME": tcode, "TYPE": "TR", "OBJECT": p["object"], "FIELD": f,
                                                  "LOW": v, "HIGH": ""})
        fields: dict[str, list[str]] = {}
        for d in [*seed["roles"].values(), *({"authorizations": v} for v in seed.get("su24", {}).values())]:
            for a in d.get("authorizations", []):
                for f in a["fields"]:
                    if f not in fields.setdefault(a["object"], []):
                        fields[a["object"]].append(f)
        fields["S_TCODE"] = ["TCD"]
        for obj, fs in fields.items():
            self.t["TOBJ"].append({"OBJCT": obj, **{f"FIEL{(i + 1) % 10}": f for i, f in enumerate(fs)}})
        self.t["USORG"] = [{"FIELD": f, "VARBL": f"${f}"} for f in ("BUKRS", "EKORG", "WERKS")]
        self.calls: list[str] = []
        self.commits = 0
        self.generated_with_menu: list[str] = []
        self.generate()

    # -------------------------------------------------------------- what a person does in PFCG
    def add_auth(self, role: str, obj: str, fields: dict, auth: str | None = None) -> None:
        auth = auth or f"T-M{len(self.t['AGR_1251']):07d}"
        for f, vals in fields.items():
            for v in vals:
                self.t["AGR_1251"].append({"AGR_NAME": role, "OBJECT": obj, "AUTH": auth, "FIELD": f, "LOW": str(v),
                                           "HIGH": "", "DELETED": ""})

    def generate(self) -> None:
        """PFCG profile generation + user comparison: rebuild AGR_USERS and the UST tables."""
        self.t["AGR_USERS"] = [{"AGR_NAME": r["role"], "UNAME": u, "FROM_DAT": str(r["valid_from"]),
                                "TO_DAT": str(r["valid_to"])} for u, d in self.users.items() for r in d["roles"]]
        orgs: dict[str, dict[str, list[str]]] = {}
        for r in self.t["AGR_1252"]:
            orgs.setdefault(r["AGR_NAME"], {}).setdefault(r["VARBL"], []).append(r["LOW"])
        self.t["UST10S"], self.t["UST12"], self.t["UST04"] = [], [], []
        self.t["AGR_1016"] = [{"AGR_NAME": d["AGR_NAME"], "PROFILE": "P_" + d["AGR_NAME"][:10], "COUNTER": "000001"}
                              for d in self.t["AGR_DEFINE"]]
        for d in self.t["AGR_DEFINE"]:
            role, prof = d["AGR_NAME"], "P_" + d["AGR_NAME"][:10]
            rows = [r for r in self.t["AGR_1251"] if r["AGR_NAME"] == role and r["DELETED"] != "X"]
            tcodes = [r["TCODE"] for r in self.t["AGR_TCODES"] if r["AGR_NAME"] == role]
            if tcodes:
                rows += [{"OBJECT": "S_TCODE", "AUTH": f"{prof}TC", "FIELD": "TCD", "LOW": t, "HIGH": ""} for t in tcodes]
            for obj, auth in {(r["OBJECT"], r["AUTH"]) for r in rows}:
                self.t["UST10S"].append({"PROFN": prof, "AKTPS": "A", "OBJCT": obj, "AUTH": f"{prof}{auth[-4:]}"})
            for r in rows:
                low = r["LOW"]
                for v in (orgs.get(role, {}).get(low, [low]) if low.startswith("$") else [low]):
                    self.t["UST12"].append({"OBJCT": r["OBJECT"], "AUTH": f"{prof}{r['AUTH'][-4:]}", "AKTPS": "A",
                                            "FIELD": r["FIELD"], "VON": v, "BIS": r.get("HIGH", "")})
        today = date.today().isoformat()
        for u, d in self.users.items():
            for r in d["roles"]:
                if str(r["valid_from"]) <= today <= str(r["valid_to"]):
                    self.t["UST04"].append({"BNAME": u, "PROFILE": "P_" + r["role"][:10]})

    def add_transport(self, trkorr: str, roles: list[str], status: str = "D") -> None:
        self.t["E070"].append({"TRKORR": trkorr, "TRSTATUS": status, "AS4USER": "CONSULT", "STRKORR": ""})
        task = trkorr[:-1] + str((int(trkorr[-1]) + 1) % 10)
        self.t["E070"].append({"TRKORR": task, "TRSTATUS": status, "AS4USER": "CONSULT", "STRKORR": trkorr})
        for r in roles:
            self.t["E071"].append({"TRKORR": task, "PGMID": "R3TR", "OBJECT": "ACGR", "OBJ_NAME": r})

    # -------------------------------------------------------------- SOAP endpoint
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/sap/bc/soap/rfc" and req.url.params["sap-client"] == "100"
        call = ET.fromstring(req.content).find(f"{{{SOAP}}}Body")[0]
        fm = call.tag.split("}")[1]
        self.calls.append(fm)
        args = {c.tag: c for c in call}
        try:
            out = getattr(self, f"fm_{fm}")(args)
        except KeyError as e:
            return self._fault(fm, str(e).strip("'"))
        env = ET.Element(f"{{{SOAP}}}Envelope")
        resp = ET.SubElement(ET.SubElement(env, f"{{{SOAP}}}Body"), f"{{{RFC}}}{fm}.Response")
        for k, v in out.items():
            self._xml(resp, k, v)
        return httpx.Response(200, content=ET.tostring(env), headers={"content-type": "text/xml"})

    def _xml(self, parent, name, v):
        el = ET.SubElement(parent, name)
        if isinstance(v, list):
            for row in v:
                self._xml(el, "item", row)
        elif isinstance(v, dict):
            for k, x in v.items():
                self._xml(el, k, x)
        else:
            el.text = str(v)

    def _fault(self, fm, name):
        body = (f'<soap-env:Envelope xmlns:soap-env="{SOAP}"><soap-env:Body><soap-env:Fault>'
                f"<faultcode>soap-env:Client</faultcode><faultstring>{name}</faultstring><detail>"
                f'<rfc:{fm}.Exception xmlns:rfc="{RFC}"><Name>{name}</Name></rfc:{fm}.Exception>'
                "</detail></soap-env:Fault></soap-env:Body></soap-env:Envelope>")
        return httpx.Response(500, content=body.encode(), headers={"content-type": "text/xml"})

    @staticmethod
    def _rows(el):
        return [] if el is None else [{c.tag: (c.text or "") for c in item} for item in el]

    # -------------------------------------------------------------- function modules
    def fm_RFC_SYSTEM_INFO(self, a):
        return {"RFCSI_EXPORT": {"RFCSYSID": self.sid, "RFCHOST": "fake"}}

    def fm_BAPI_USER_GET_DETAIL(self, a):
        user = a["USERNAME"].text
        if user not in self.users:
            return {"RETURN": [{"TYPE": "E", "NUMBER": "124", "MESSAGE": f"User {user} does not exist"}],
                    "ACTIVITYGROUPS": []}
        u = self.users[user]
        return {"ISLOCKED": {"WRNG_LOGON": "U", "LOCAL_LOCK": "L" if u["locked"] else "U", "GLOB_LOCK": "U"},
                "LOGONDATA": {"USTYP": "A"}, "RETURN": [],
                "ACTIVITYGROUPS": [{"AGR_NAME": r["role"], "FROM_DAT": str(r["valid_from"]), "TO_DAT": str(r["valid_to"])}
                                   for r in u["roles"]]}

    def fm_BAPI_USER_ACTGROUPS_ASSIGN(self, a):
        user = a["USERNAME"].text
        rows = self._rows(a.get("ACTIVITYGROUPS"))
        self.users[user]["roles"] = [{"role": r["AGR_NAME"], "valid_from": r["FROM_DAT"], "valid_to": r["TO_DAT"]}
                                     for r in rows]
        self.generate()
        return {"RETURN": [{"TYPE": "S", "MESSAGE": "Roles assigned"}]}

    def fm_BAPI_CTREQUEST_CREATE(self, a):
        author = a["AUTHOR"].text.strip() if a.get("AUTHOR") is not None and a["AUTHOR"].text else ""
        if not author:  # what the trial answers when no owner is passed
            return {"RETURN": {"TYPE": "E", "MESSAGE": "User  does not exist in the system (or locked)"}}
        n = 900100 + sum(1 for r in self.t["E070"] if not r.get("STRKORR"))
        req = f"{self.sid}K{n}"
        self.t["E070"].append({"TRKORR": req, "TRSTATUS": "D", "AS4USER": "RAF_TECH", "STRKORR": "",
                               "AS4DATE": "20261213", "AS4TIME": "100000"})
        return {"REQUESTID": req, "RETURN": {"TYPE": "", "MESSAGE": ""}, "TASK_LIST": []}

    def fm_CTS_WBO_API_INSERT_OBJECTS_RFC(self, a):
        req = a["TRKORR"].text
        if not any(r["TRKORR"] == req and r["TRSTATUS"] == "D" for r in self.t["E070"]):
            return {"MESSAGES": [{"SEVERITY": "E", "TEXT": f"Request {req} cannot be changed"}]}
        task = req[:-1] + str((int(req[-1]) + 1) % 10)
        if not any(r["TRKORR"] == task for r in self.t["E070"]):
            self.t["E070"].append({"TRKORR": task, "TRSTATUS": "D", "AS4USER": "RAF_TECH", "STRKORR": req})
        for o in self._rows(a.get("CT_KO200")):
            self.t["E071"].append({"TRKORR": task, "PGMID": o["PGMID"], "OBJECT": o["OBJECT"], "OBJ_NAME": o["OBJ_NAME"]})
        return {"MESSAGES": [{"SEVERITY": "S", "TEXT": f"New task {task} created in request {req}"}]}

    def fm_BAPI_CTREQUEST_RELEASE(self, a):
        req = a["REQUESTID"].text
        for r in self.t["E070"]:
            if r["TRKORR"] == req or r.get("STRKORR") == req:
                r["TRSTATUS"] = "R"
        # like the trial: released, but tp (the export) is not configured
        return {"RETURN": {"TYPE": "E", "ID": "TP", "NUMBER": "608", "MESSAGE": "Could not start transport control program tp"}}

    def fm_BAPI_TRANSACTION_COMMIT(self, a):
        self.commits += 1
        return {"RETURN": {"TYPE": "", "MESSAGE": ""}}

    # role maintenance, as the real PRGN functions behave (see StandardSapBackend's "Role writes")
    def fm_PRGN_RFC_DELETE_TRANSACTION(self, a):
        role, tc = a["ACTIVITY_GROUP"].text, a["TCODE"].text
        self.t["AGR_TCODES"] = [r for r in self.t["AGR_TCODES"] if not (r["AGR_NAME"] == role and r["TCODE"] == tc)]
        return {"RETURN": []}

    def fm_PRGN_RFC_ADD_TRANSACTION(self, a):
        role, tc = a["ACTIVITY_GROUP"].text, a["TCODE"].text
        if not any(r["AGR_NAME"] == role and r["TCODE"] == tc for r in self.t["AGR_TCODES"]):
            self.t["AGR_TCODES"].append({"AGR_NAME": role, "TYPE": "TR", "TCODE": tc})
        return {"RETURN": []}

    def fm_PRGN_AUTO_GENERATE_PROFILE_NEW(self, a):
        role = a["ACTIVITY_GROUP"].text
        manual = self._rows(a.get("MANUAL_AUTHS"))
        menu = [r["TCODE"] for r in self.t["AGR_TCODES"] if r["AGR_NAME"] == role]
        if menu:  # SAP merges the SU24 defaults of every menu transaction
            self.generated_with_menu.append(role)
            n = 900
            for tc in menu:
                for x in self.t["USOBX_C"]:
                    if x["NAME"] == tc:
                        n += 1
                        manual += [{"OBJECT": x["OBJECT"], "LFDNR": str(n), "FIELD": t["FIELD"], "LOW": t["LOW"], "HIGH": ""}
                                   for t in self.t["USOBT_C"] if t["NAME"] == tc and t["OBJECT"] == x["OBJECT"]]
        org = {r["FIELD"]: r["VARBL"] for r in self.t["USORG"]}
        rows, have = [], {(r["VARBL"], r["LOW"]) for r in self.t["AGR_1252"] if r["AGR_NAME"] == role}
        for m in manual:
            low = m["LOW"]
            if m["FIELD"] in org and not low.startswith("$"):  # org levels are only ever added to, never cleared
                if (org[m["FIELD"]], low) not in have:
                    self.t["AGR_1252"].append({"AGR_NAME": role, "VARBL": org[m["FIELD"]], "LOW": low, "HIGH": ""})
                    have.add((org[m["FIELD"]], low))
                low = org[m["FIELD"]]
            row = {"AGR_NAME": role, "OBJECT": m["OBJECT"], "AUTH": f"__________{int(m['LFDNR']):02d}"[-12:],
                   "FIELD": m["FIELD"], "LOW": low, "HIGH": m.get("HIGH", ""), "DELETED": ""}
            if row not in rows:
                rows.append(row)
        self.t["AGR_1251"] = [r for r in self.t["AGR_1251"] if r["AGR_NAME"] != role] + rows
        for obj, auth in {(r["OBJECT"], r["AUTH"]) for r in rows}:
            given = {r["FIELD"] for r in rows if (r["OBJECT"], r["AUTH"]) == (obj, auth)}
            tobj = next(t for t in self.t["TOBJ"] if t["OBJCT"] == obj)
            if {v for k, v in tobj.items() if k.startswith("FIEL") and v} - given:
                raise KeyError("ERROR_WHEN_GENERATING_PROFILE")  # authorization data saved, profile not generated
        self.generate()
        return {"RETURN": [], "NEW_REQUEST": ""}

    def fm_RFC_READ_TABLE(self, a):
        table = a["QUERY_TABLE"].text
        if table not in self.t:
            raise KeyError("TABLE_NOT_AVAILABLE")
        fields = [r["FIELDNAME"] for r in self._rows(a.get("FIELDS"))]
        where = " ".join(r["TEXT"] for r in self._rows(a.get("OPTIONS")))
        rows = [r for r in self.t[table] if _match(r, where)]
        n = int(a["ROWCOUNT"].text or 0) if a.get("ROWCOUNT") is not None else 0
        rows = rows[:n] if n else rows
        layout, off = [], 0
        for f in fields:
            ln = WIDTH.get(f, 40)
            layout.append({"FIELDNAME": f, "OFFSET": f"{off:06d}", "LENGTH": f"{ln:06d}", "TYPE": "C", "FIELDTEXT": f})
            off += ln
        data = [{"WA": "".join(str(r.get(f, "")).ljust(WIDTH.get(f, 40))[:WIDTH.get(f, 40)] for f in fields)}
                for r in rows]
        return {"DATA": data, "FIELDS": layout, "OPTIONS": self._rows(a.get("OPTIONS"))}


_COND = re.compile(r"(\w+)\s*(=|<>|IN|LIKE)\s*(\([^)]*\)|'[^']*')")


def _match(row, where: str) -> bool:
    for f, op, val in _COND.findall(where):
        cur = str(row.get(f, ""))
        if op == "IN":
            ok = cur in re.findall(r"'([^']*)'", val)
        elif op == "LIKE":
            ok = re.fullmatch(val.strip("'").replace("%", ".*"), cur) is not None
        elif op == "<>":
            ok = cur != val.strip("'")
        else:
            ok = cur == val.strip("'")
        if not ok:
            return False
    return True
