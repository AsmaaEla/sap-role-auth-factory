"""SAP backend over HTTPS: JSON to the ZRAF ICF handler, which calls the wrappers.

Contract: docs/sap-http-contract.md. The base URL, client and credentials come from
server configuration only. No method accepts a destination, and the handler on the
SAP side accepts only the function modules listed in ``ALLOWED``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

from raf.sap.base import (
    AuthFailure,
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
from raf.spec import AuthCheck, Authorization

ALLOWED = frozenset(
    {
        "Z_RAF_SYSTEM_INFO",
        "BAPI_USER_GET_DETAIL",
        "BAPI_USER_ACTGROUPS_ASSIGN",
        "Z_RAF_AUTH_FAILURES",
        "Z_RAF_ROLE_SEARCH",
        "Z_RAF_ROLE_READ",
        "Z_RAF_SU24_READ",
        "Z_RAF_ROLE_CHANGE",
        "Z_RAF_AUTH_TEST",
        "Z_RAF_TR_CREATE",
    }
)


class HttpSapBackend:
    def __init__(
        self,
        base_url: str,
        client: str,
        user: str,
        password: str,
        verify: bool | str = True,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self._client_no = client
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            auth=(user, password),
            params={"sap-client": client},
            verify=verify,
            timeout=timeout,
            transport=transport,
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        self._http.close()

    def _call(self, fm: str, params: dict[str, Any], ticket_id: str = "") -> Any:
        if fm not in ALLOWED:
            raise SapError(f"{fm} is not part of the ZRAF interface")
        try:
            resp = self._http.post(f"/{fm.lower()}", json={"ticket_id": ticket_id, "params": params})
        except httpx.HTTPError as e:
            raise SapError(f"{fm}: transport error: {e}") from e
        if resp.status_code in (401, 403):
            raise SapError(f"{fm}: SAP refused the technical user ({resp.status_code})")
        try:
            body = resp.json()
        except ValueError as e:
            raise SapError(f"{fm}: non-JSON response ({resp.status_code})") from e
        if not body.get("ok"):
            err = body.get("error") or {}
            msg = f"{fm}: {err.get('message', 'unknown error')}"
            raise (NotFound if err.get("type") == "not_found" else SapError)(msg)
        return body.get("result")

    # -------------------------------------------------------------- reads
    def system_info(self) -> SystemInfo:
        return SystemInfo(**self._call("Z_RAF_SYSTEM_INFO", {}))

    def get_user(self, user: str) -> UserDetail:
        r = self._call("BAPI_USER_GET_DETAIL", {"username": user})
        return UserDetail(
            user=user,
            locked=bool(r.get("locked")),
            user_type=r.get("user_type", "A"),
            roles=[RoleAssignment(**a) for a in r.get("roles", [])],
        )

    def get_auth_failures(self, user: str, since: datetime | None = None) -> list[AuthFailure]:
        r = self._call("Z_RAF_AUTH_FAILURES", {"user": user, "since": since.isoformat() if since else None})
        return [AuthFailure(user=user, **f) for f in r]

    def find_roles(
        self, tcode: str | None = None, object: str | None = None, fields: dict[str, str] | None = None
    ) -> list[RoleHit]:
        r = self._call("Z_RAF_ROLE_SEARCH", {"tcode": tcode, "object": object, "fields": fields or {}})
        return [RoleHit(**h) for h in r]

    def get_role(self, role: str) -> RoleContent:
        return RoleContent(**self._call("Z_RAF_ROLE_READ", {"role": role}))

    def get_tcode_proposals(self, tcode: str) -> list[Su24Proposal]:
        return [Su24Proposal(**p) for p in self._call("Z_RAF_SU24_READ", {"tcode": tcode})]

    # -------------------------------------------------------------- writes
    def assign_roles(self, user: str, roles: list[RoleAssignment], ticket_id: str) -> None:
        self._call(
            "BAPI_USER_ACTGROUPS_ASSIGN",
            {"username": user, "activitygroups": [a.model_dump(mode="json") for a in roles]},
            ticket_id,
        )

    def add_tcode_to_role(self, role: str, tcode: str, ticket_id: str) -> RoleContent:
        r = self._call("Z_RAF_ROLE_CHANGE", {"role": role, "op": "add_tcode", "tcode": tcode}, ticket_id)
        return RoleContent(**r)

    def add_auth_to_role(self, role: str, auth: Authorization, ticket_id: str) -> RoleContent:
        r = self._call(
            "Z_RAF_ROLE_CHANGE",
            {"role": role, "op": "add_auth", "authorization": auth.model_dump(mode="json")},
            ticket_id,
        )
        return RoleContent(**r)

    def restore_role(self, before: RoleContent, ticket_id: str) -> RoleContent:
        r = self._call(
            "Z_RAF_ROLE_CHANGE",
            {"role": before.role, "op": "restore", "image": before.model_dump(mode="json", exclude={"users"})},
            ticket_id,
        )
        return RoleContent(**r)

    def auth_test(self, user: str, checks: list[AuthCheck], ticket_id: str) -> list[TestOutcome]:
        r = self._call(
            "Z_RAF_AUTH_TEST", {"user": user, "checks": [c.model_dump(mode="json") for c in checks]}, ticket_id
        )
        return [TestOutcome(check=c, granted=bool(g)) for c, g in zip(checks, r["granted"], strict=True)]

    def create_transport(self, roles: list[str], description: str, ticket_id: str) -> str:
        return self._call("Z_RAF_TR_CREATE", {"roles": roles, "description": description[:60]}, ticket_id)["trkorr"]

    def release_transport(self, trkorr: str, ticket_id: str) -> dict:
        raise ManualStep(f"Release transport request {trkorr}", [
            f"In SE09, select request {trkorr} and press Release Directly; the ZRAF wrappers do not release."])
