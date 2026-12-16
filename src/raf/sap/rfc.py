"""Calling standard SAP function modules, over HTTPS (SOAP-RFC) or RFC (PyRFC).

Two transports, one interface:

- ``SoapRfcTransport``: SAP's standard ICF service ``/sap/bc/soap/rfc`` turns any RFC-enabled
  function module into a SOAP call over HTTPS. Nothing to install on our side, works from a
  Mac or a cloud host. Each call is its own session, so a separate BAPI_TRANSACTION_COMMIT
  does not commit an earlier call; writes are always verified by reading back.
- ``PyRfcTransport``: the SAP NetWeaver RFC SDK through PyRFC, on one stateful connection.
  Needs SAP's SDK (download with an S-user) and ``pip install pyrfc``.

Only the function modules in ``ALLOWED_FMS`` and the tables in ``ALLOWED_TABLES`` can be
reached; this is not a generic "call anything" gateway.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Protocol

import httpx

from raf.sap.base import NotFound, SapError

RFC_NS = "urn:sap-com:document:sap:rfc:functions"
SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"

ALLOWED_FMS = frozenset({
    "RFC_SYSTEM_INFO",
    "RFC_READ_TABLE",
    "BAPI_USER_GET_DETAIL",
    "BAPI_USER_ACTGROUPS_ASSIGN",
    "BAPI_TRANSACTION_COMMIT",
    # role maintenance (PFCG without the screens); the server only calls these for an approved change
    "PRGN_RFC_ADD_TRANSACTION",
    "PRGN_RFC_DELETE_TRANSACTION",
    "PRGN_AUTO_GENERATE_PROFILE_NEW",
    # transport requests (SE09 without the screens): create, record the role, release after gate 2
    "BAPI_CTREQUEST_CREATE",
    "CTS_WBO_API_INSERT_OBJECTS_RFC",
    "BAPI_CTREQUEST_RELEASE",
})
ROLE_WRITE_FMS = frozenset({"PRGN_RFC_ADD_TRANSACTION", "PRGN_RFC_DELETE_TRANSACTION", "PRGN_AUTO_GENERATE_PROFILE_NEW"})
ALLOWED_TABLES = frozenset({
    "T000",                                                       # clients and their role (dev / test / prod)
    "AGR_DEFINE", "AGR_TEXTS", "AGR_TCODES", "AGR_1251", "AGR_1252", "AGR_USERS",  # roles (PFCG)
    "AGR_1016",                                                   # a role's generated profile
    "TOBJ", "USORG",                                              # authorization objects' fields, org-level fields
    "USOBT_C", "USOBX_C",                                         # SU24 defaults
    "UST04", "UST10C", "UST10S", "UST12",                         # generated profiles of a user
    "E070", "E071",                                               # transport requests
    "SUAUTHVALTRC",                                               # failed checks from the user trace (STUSERTRACE)
})

_SAFE = re.compile(r"^[A-Z0-9_/$*.&%\- ]{0,40}$")  # & and % appear in generated profile names (&_SAP_ALL_00)


class RfcTransport(Protocol):
    def call(self, fm: str, params: dict[str, Any], tables_out: tuple[str, ...] = ()) -> dict[str, Any]:
        """Call ``fm``. ``tables_out`` names table parameters to return even when not passed in."""
        ...


def check_allowed(fm: str, params: dict[str, Any]) -> None:
    if fm not in ALLOWED_FMS:
        raise SapError(f"{fm} is not one of the standard functions the factory uses")
    if fm in ROLE_WRITE_FMS and not str(params.get("ACTIVITY_GROUP", "")).strip():
        raise SapError(f"{fm} needs a role")
    if fm == "RFC_READ_TABLE" and str(params.get("QUERY_TABLE", "")).upper() not in ALLOWED_TABLES:
        raise SapError(f"table {params.get('QUERY_TABLE')} is not readable by the factory")


def quote(value: str) -> str:
    """A literal for an RFC_READ_TABLE WHERE clause. Only plain SAP names and values are accepted."""
    v = str(value).upper()
    if not _SAFE.match(v) or "'" in v:
        raise SapError(f"refusing unsafe value in a table query: {value!r}")
    return f"'{v}'"


# ----------------------------------------------------------------------------- SOAP-RFC over HTTPS
def _to_xml(parent: ET.Element, name: str, value: Any) -> None:
    el = ET.SubElement(parent, name)
    if isinstance(value, list):
        for row in value:
            _to_xml(el, "item", row)
    elif isinstance(value, dict):
        for k, v in value.items():
            _to_xml(el, k, v)
    elif value is not None:
        el.text = str(value)


def _from_xml(el: ET.Element) -> Any:
    children = list(el)
    if not children:
        return el.text or ""
    if all(c.tag == "item" for c in children):
        return [_from_xml(c) for c in children]
    return {c.tag.split("}")[-1]: _from_xml(c) for c in children}


class SoapRfcTransport:
    def __init__(self, base_url: str, client: str, user: str, password: str, verify: bool | str = True,
                 timeout: float = 60.0, transport: httpx.BaseTransport | None = None, language: str = "EN"):
        self.url = base_url.rstrip("/") + "/sap/bc/soap/rfc"
        self.user = user.upper()
        self._http = httpx.Client(auth=(user, password), verify=verify, timeout=timeout, transport=transport,
                                  params={"sap-client": client, "sap-language": language})

    def envelope(self, fm: str, params: dict[str, Any], tables_out: tuple[str, ...]) -> bytes:
        env = ET.Element(f"{{{SOAP_NS}}}Envelope")
        body = ET.SubElement(env, f"{{{SOAP_NS}}}Body")
        call = ET.SubElement(body, f"{{{RFC_NS}}}{fm}")
        for k, v in params.items():
            _to_xml(call, k, v)
        for t in tables_out:
            if t not in params:
                ET.SubElement(call, t)  # SOAP-RFC returns a table only when it is passed, even empty
        ET.register_namespace("soapenv", SOAP_NS)
        ET.register_namespace("urn", RFC_NS)
        return ET.tostring(env, xml_declaration=True, encoding="utf-8")

    def call(self, fm: str, params: dict[str, Any], tables_out: tuple[str, ...] = ()) -> dict[str, Any]:
        check_allowed(fm, params)
        try:
            resp = self._http.post(self.url, content=self.envelope(fm, params, tables_out), headers={
                "Content-Type": "text/xml; charset=utf-8", "SOAPAction": RFC_NS})
        except httpx.HTTPError as e:
            raise SapError(f"{fm}: cannot reach SAP ({e})") from e
        if resp.status_code in (401, 403):
            raise SapError(f"{fm}: SAP refused the user ({resp.status_code})")
        if resp.status_code == 404:
            raise SapError("the SOAP-RFC service /sap/bc/soap/rfc is not active (SICF)")
        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError as e:
            raise SapError(f"{fm}: SAP returned {resp.status_code}, not XML") from e
        fault = root.find(f".//{{{SOAP_NS}}}Fault")
        if fault is not None:
            text = (fault.findtext("faultstring") or "").strip()
            name = next((el.text for el in fault.iter() if el.tag.split("}")[-1] == "Name" and el.text), "")
            msg = f"{fm}: {name or text or 'SOAP fault'}"
            raise (NotFound if name in ("TABLE_NOT_AVAILABLE", "NOT_FOUND") else SapError)(msg)
        out = next((el for el in root.iter() if el.tag.split("}")[-1] == f"{fm}.Response"), None)
        if out is None:
            raise SapError(f"{fm}: no response element (status {resp.status_code})")
        return {c.tag.split("}")[-1]: _from_xml(c) for c in out}


# ----------------------------------------------------------------------------- RFC (PyRFC)
class PyRfcTransport:
    def __init__(self, **conn: str):
        try:
            import pyrfc  # type: ignore[import-not-found]
        except ImportError as e:
            raise SapError("PyRFC is not installed: install SAP's NW RFC SDK and `pip install pyrfc`, "
                           "or use the HTTPS (SOAP-RFC) connection") from e
        self._pyrfc = pyrfc
        try:
            self._conn = pyrfc.Connection(**conn)
        except Exception as e:  # pyrfc raises its own exception hierarchy
            raise SapError(f"RFC logon failed: {e}") from e

    def call(self, fm: str, params: dict[str, Any], tables_out: tuple[str, ...] = ()) -> dict[str, Any]:
        check_allowed(fm, params)
        try:
            return self._conn.call(fm, **params)
        except self._pyrfc.ABAPApplicationError as e:
            key = getattr(e, "key", "")
            raise (NotFound if key in ("TABLE_NOT_AVAILABLE", "NOT_FOUND") else SapError)(f"{fm}: {key or e}") from e
        except Exception as e:
            raise SapError(f"{fm}: {e}") from e


# ----------------------------------------------------------------------------- RFC_READ_TABLE
def _where_lines(where: list[str]) -> list[dict[str, str]]:
    """OPTIONS lines are at most 72 characters (SAP rejects longer ones with OPTION_NOT_VALID);
    lines break between tokens, and conditions are joined with AND."""
    text = " AND ".join(f"( {w} )" for w in where)
    lines, cur = [], ""
    for tok in text.split(" "):
        if len(cur) + len(tok) + 1 > 72:
            lines.append({"TEXT": cur})
            cur = tok
        else:
            cur = f"{cur} {tok}".strip()
    if cur:
        lines.append({"TEXT": cur})
    if any(len(ln["TEXT"]) > 72 for ln in lines):
        raise SapError("a table query condition has a token longer than 72 characters")
    return lines


def read_table(t: RfcTransport, table: str, fields: list[str], where: list[str] | None = None,
               rowcount: int = 0) -> list[dict[str, str]]:
    """Rows of ``table`` as dicts, cut by the field offsets SAP returns (no delimiter guessing)."""
    params: dict[str, Any] = {
        "QUERY_TABLE": table, "DELIMITER": "", "NO_DATA": "", "ROWSKIPS": 0, "ROWCOUNT": rowcount,
        "FIELDS": [{"FIELDNAME": f} for f in fields],
    }
    if where:
        params["OPTIONS"] = _where_lines(where)
    res = t.call("RFC_READ_TABLE", params, tables_out=("DATA", "FIELDS", "OPTIONS"))
    layout = res.get("FIELDS") or []
    out = []
    for row in res.get("DATA") or []:
        wa = row.get("WA", "") if isinstance(row, dict) else str(row)
        rec = {}
        for f in layout:
            off, ln = int(f.get("OFFSET", 0) or 0), int(f.get("LENGTH", 0) or 0)
            rec[f["FIELDNAME"]] = wa[off:off + ln].strip()
        out.append(rec)
    return out
