"""An invented SAP system kept in a JSON file.

Used for tests, the evaluation harness, local demos, and the design's last-resort
"no SAP system" option. It follows the same semantics the real wrappers must have:
role changes behave like PFCG (SU24 merge, separate instances), the user role list
is written whole, and every write is logged with the ticket ID (ZRAF_LOG).
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from raf import authz
from raf.sap.base import (
    AuthFailure,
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


class MockSapBackend:
    def __init__(self, state: dict[str, Any], path: Path | None = None):
        self._state = state
        self._path = path
        self._lock = threading.Lock()
        self.calls: list[str] = []  # function modules "called", for tests

    # ------------------------------------------------------------ construction
    @classmethod
    def from_seed(cls, seed: Path | dict, state_path: Path | None = None, reset: bool = False) -> MockSapBackend:
        if state_path and state_path.exists() and not reset:
            return cls(json.loads(state_path.read_text()), state_path)
        data = seed if isinstance(seed, dict) else yaml.safe_load(Path(seed).read_text())
        state = {
            "system": data.get("system", {"sid": "S4H", "client": "100", "client_role": "development"}),
            "users": data.get("users", {}),
            "roles": data.get("roles", {}),
            "su24": data.get("su24", {}),
            "failures": data.get("failures", []),
            "transports": [],
            "log": [],
            "next_transport": 900001,
        }
        mock = cls(json.loads(json.dumps(state, default=str)), state_path)
        mock._save()
        return mock

    def _save(self) -> None:
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, indent=1, default=str))
            tmp.replace(self._path)

    def _log(self, fm: str, ticket_id: str, detail: dict) -> None:
        self._state["log"].append(
            {"time": datetime.now(UTC).isoformat(), "fm": fm, "ticket_id": ticket_id, "detail": detail}
        )

    # --------------------------------------------------------- test helpers
    def add_failure(self, failure: dict) -> None:
        with self._lock:
            self._state["failures"].append(failure)
            self._save()

    @property
    def log(self) -> list[dict]:
        return self._state["log"]

    @property
    def transports(self) -> list[dict]:
        return self._state["transports"]

    def all_role_names(self) -> list[str]:
        return sorted(self._state["roles"])

    # -------------------------------------------------------------- reads
    def system_info(self) -> SystemInfo:
        return SystemInfo(**self._state["system"])

    def _role_users(self, role: str) -> list[str]:
        return sorted(
            u for u, d in self._state["users"].items() if any(a["role"] == role for a in d.get("roles", []))
        )

    def get_user(self, user: str) -> UserDetail:
        self.calls.append("BAPI_USER_GET_DETAIL")
        d = self._state["users"].get(user)
        if d is None:
            raise NotFound(f"user {user} does not exist")
        return UserDetail(
            user=user,
            locked=d.get("locked", False),
            user_type=d.get("user_type", "A"),
            roles=[RoleAssignment(**a) for a in d.get("roles", [])],
        )

    def get_auth_failures(self, user: str, since: datetime | None = None) -> list[AuthFailure]:
        self.calls.append("Z_RAF_AUTH_FAILURES")
        out = []
        for f in self._state["failures"]:
            if f["user"] != user:
                continue
            fail = AuthFailure(**f)
            if since and fail.time.replace(tzinfo=fail.time.tzinfo or UTC) < since.replace(tzinfo=since.tzinfo or UTC):
                continue
            out.append(fail)
        return sorted(out, key=lambda x: x.time, reverse=True)

    def get_role(self, role: str) -> RoleContent:
        self.calls.append("Z_RAF_ROLE_READ")
        d = self._state["roles"].get(role)
        if d is None:
            raise NotFound(f"role {role} does not exist")
        return RoleContent(role=role, users=self._role_users(role), **d)

    def find_roles(
        self, tcode: str | None = None, object: str | None = None, fields: dict[str, str] | None = None
    ) -> list[RoleHit]:
        self.calls.append("Z_RAF_ROLE_SEARCH")
        if not tcode and not object:
            raise SapError("find_roles needs a transaction or an object")
        hits = []
        for name in sorted(self._state["roles"]):
            role = self.get_role(name)
            ok = True
            if tcode:
                ok = authz.roles_grant([role], AuthCheck(object="S_TCODE", fields={"TCD": tcode}))
            if ok and object:
                if fields:
                    ok = authz.roles_grant([role], AuthCheck(object=object, fields=fields))
                else:
                    ok = any(a.object == object for a in role.authorizations)
            if ok:
                hits.append(
                    RoleHit(role=name, description=role.description, user_count=role.user_count,
                            tcode_count=len(role.tcodes))
                )
        return hits

    def get_tcode_proposals(self, tcode: str) -> list[Su24Proposal]:
        self.calls.append("Z_RAF_SU24_READ")
        return [Su24Proposal(**p) for p in self._state["su24"].get(tcode, [])]

    # -------------------------------------------------------------- writes
    def _require_dev(self) -> None:
        if self._state["system"].get("client_role") != "development":
            raise SapError("ZRAF_CONFIG: client is not a development client; write refused")

    def assign_roles(self, user: str, roles: list[RoleAssignment], ticket_id: str) -> None:
        self.calls.append("BAPI_USER_ACTGROUPS_ASSIGN")
        with self._lock:
            self._require_dev()
            if user not in self._state["users"]:
                raise NotFound(f"user {user} does not exist")
            for a in roles:
                if a.role not in self._state["roles"]:
                    raise NotFound(f"role {a.role} does not exist")
            # BAPI_USER_ACTGROUPS_ASSIGN replaces the whole list. The server must send all of it.
            self._state["users"][user]["roles"] = [json.loads(a.model_dump_json()) for a in roles]
            self._log("BAPI_USER_ACTGROUPS_ASSIGN", ticket_id, {"user": user, "roles": [a.role for a in roles]})
            self._save()

    def _write_role(self, content: RoleContent, fm: str, ticket_id: str, detail: dict) -> RoleContent:
        d = json.loads(content.model_dump_json(exclude={"users", "role"}))
        self._state["roles"][content.role] = d
        self._log(fm, ticket_id, {"role": content.role, **detail})
        self._save()
        return self.get_role(content.role)

    def add_tcode_to_role(self, role: str, tcode: str, ticket_id: str) -> RoleContent:
        self.calls.append("Z_RAF_ROLE_CHANGE")
        with self._lock:
            self._require_dev()
            before = self.get_role(role)
            after = authz.apply_tcode(before, tcode, self.get_tcode_proposals(tcode), f"raf:{ticket_id}")
            return self._write_role(after, "Z_RAF_ROLE_CHANGE", ticket_id, {"op": "add_tcode", "tcode": tcode})

    def add_auth_to_role(self, role: str, auth: Authorization, ticket_id: str) -> RoleContent:
        self.calls.append("Z_RAF_ROLE_CHANGE")
        with self._lock:
            self._require_dev()
            before = self.get_role(role)
            after = authz.apply_auth(before, auth, f"raf:{ticket_id}")
            return self._write_role(
                after, "Z_RAF_ROLE_CHANGE", ticket_id, {"op": "add_auth", "object": auth.object}
            )

    def restore_role(self, before: RoleContent, ticket_id: str) -> RoleContent:
        self.calls.append("Z_RAF_ROLE_CHANGE")
        with self._lock:
            self._require_dev()
            if before.role not in self._state["roles"]:
                raise NotFound(f"role {before.role} does not exist")
            return self._write_role(before, "Z_RAF_ROLE_CHANGE", ticket_id, {"op": "restore"})

    def release_transport(self, trkorr: str, ticket_id: str) -> dict:
        self.calls.append("Z_RAF_TR_RELEASE")
        with self._lock:
            self._require_dev()
            tr = next((t for t in self._state["transports"] if t["trkorr"] == trkorr), None)
            if tr is None:
                raise NotFound(f"transport request {trkorr} does not exist")
            if tr["status"] == "released":
                raise SapError(f"transport {trkorr} is already released")
            tr["status"] = "released"
            self._log("Z_RAF_TR_RELEASE", ticket_id, {"trkorr": trkorr})
            self._save()
            return {"trkorr": trkorr, "status": "R", "tasks": [], "export": "ok"}

    def auth_test(self, user: str, checks: list[AuthCheck], ticket_id: str) -> list[TestOutcome]:
        self.calls.append("Z_RAF_AUTH_TEST")
        detail = self.get_user(user)
        # A lock does not change what AUTHORITY-CHECK ... FOR USER returns, so it is ignored here.
        roles = [self.get_role(r) for r in authz.active_role_names(detail)]
        return [TestOutcome(check=c, granted=authz.roles_grant(roles, c)) for c in checks]

    def create_transport(self, roles: list[str], description: str, ticket_id: str) -> str:
        self.calls.append("Z_RAF_TR_CREATE")
        with self._lock:
            self._require_dev()
            for r in roles:
                if r not in self._state["roles"]:
                    raise NotFound(f"role {r} does not exist")
            num = self._state["next_transport"]
            self._state["next_transport"] = num + 1
            trkorr = f"{self._state['system']['sid']}K{num}"
            self._state["transports"].append(
                {"trkorr": trkorr, "roles": roles, "description": description[:60], "ticket_id": ticket_id,
                 "status": "modifiable"}
            )
            self._log("Z_RAF_TR_CREATE", ticket_id, {"trkorr": trkorr, "roles": roles})
            self._save()
            return trkorr
