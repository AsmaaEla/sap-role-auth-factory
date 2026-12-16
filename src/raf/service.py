"""The eleven raf-mcp tools, independent of the MCP transport.

Seven read or simulate; four write. Every write path runs, in order: schema
validation, the deny list, the approval check on monday.com, the destination check,
the SoD check, the before image, the write, the after image and the audit entry.
"""

from __future__ import annotations

import functools
import itertools
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from raf import authz
from raf.approval import ApprovalError, ApprovalVerifier
from raf.config import Settings
from raf.policy import added_access_violations, policy_violations
from raf.sap.base import FOREVER, ManualStep, RoleAssignment, RoleContent, SapBackend, SapError
from raf.sod import RuleSet
from raf.spec import AuthCheck, Authorization, ChangeSpec
from raf.store import AuditLog, ChangeRecord, ChangeStore


class Refused(Exception):
    """The server will not do this. The message says why."""


class TestCheck(AuthCheck):
    __test__ = False

    expect: Literal["pass", "fail"]


def _jsonable(v: Any) -> Any:
    if isinstance(v, BaseModel):
        return v.model_dump(mode="json")
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_jsonable(x) for x in v]
    if isinstance(v, date | datetime):
        return v.isoformat()
    return v


def audited(tool: str) -> Callable:
    def deco(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(self: RafService, *args: Any, **kwargs: Any) -> Any:
            ticket = kwargs.get("ticket_id")
            spec = kwargs.get("spec")
            if ticket is None and isinstance(spec, ChangeSpec):
                ticket = spec.ticket_id
            if ticket is None and isinstance(spec, dict):
                ticket = spec.get("ticket_id")
            try:
                result = fn(self, *args, **kwargs)
            except Exception as e:
                self.audit.record(tool, ticket, _jsonable(kwargs), False, f"{type(e).__name__}: {e}")
                if isinstance(e, ValidationError):
                    raise Refused(f"invalid input: {e.errors(include_url=False)}") from e
                if isinstance(e, ApprovalError):
                    raise Refused(f"not approved: {e}") from e
                if isinstance(e, SapError):
                    raise Refused(f"SAP: {e}") from e
                raise
            self.audit.record(tool, ticket, _jsonable(kwargs), True, _jsonable(result))
            return result

        return wrapper

    return deco


class RafService:
    def __init__(
        self,
        settings: Settings,
        sap: SapBackend,
        verifier: ApprovalVerifier,
        store: ChangeStore,
        audit: AuditLog,
        sod_rules: RuleSet,
    ):
        self.settings = settings
        self.sap = sap
        self.verifier = verifier
        self.store = store
        self.audit = audit
        self.sod_rules = sod_rules
        self._write_lock = threading.RLock()  # tool calls run in worker threads

    # ================================================================== read
    @audited("get_user")
    def get_user(self, user_id: str, ticket_id: str | None = None) -> dict:
        u = self.sap.get_user(user_id.upper())
        today = date.today()
        return {
            "user": u.user,
            "locked": u.locked,
            "user_type": u.user_type,
            "roles": [
                {"role": a.role, "valid_from": a.valid_from.isoformat(), "valid_to": a.valid_to.isoformat(),
                 "active": a.active(today)}
                for a in u.roles
            ],
        }

    @audited("get_auth_failures")
    def get_auth_failures(self, user_id: str, hours: int | None = None, ticket_id: str | None = None) -> dict:
        since = datetime.now(UTC) - timedelta(hours=hours) if hours else None
        fails = self.sap.get_auth_failures(user_id.upper(), since)
        return {"user": user_id.upper(), "failures": [f.model_dump(mode="json") for f in fails]}

    @audited("find_roles")
    def find_roles(
        self,
        tcode: str | None = None,
        object: str | None = None,
        fields: dict[str, str] | None = None,
        ticket_id: str | None = None,
    ) -> dict:
        if not tcode and not object:
            raise Refused("give a transaction, or an object with optional field values")
        if fields and not object:
            raise Refused("field values need an object")
        if fields:
            fields = AuthCheck(object=object or "X", fields=fields).fields
        hits = self.sap.find_roles(
            tcode=tcode.upper() if tcode else None, object=object.upper() if object else None, fields=fields or None
        )
        return {"roles": [h.model_dump() for h in hits]}

    @audited("get_role")
    def get_role(self, role: str, ticket_id: str | None = None) -> dict:
        r = self.sap.get_role(role.upper())
        return {**r.model_dump(mode="json"), "user_count": r.user_count}

    @audited("get_tcode_proposals")
    def get_tcode_proposals(self, tcode: str, ticket_id: str | None = None) -> dict:
        return {
            "tcode": tcode.upper(),
            "proposals": [p.model_dump() for p in self.sap.get_tcode_proposals(tcode.upper())],
        }

    # ============================================================== simulate
    def _states(self, spec: ChangeSpec) -> dict[str, Any]:
        """Before and after access for every user the change reaches."""
        cache: dict[str, RoleContent] = {}

        def role(name: str) -> RoleContent:
            if name not in cache:
                cache[name] = self.sap.get_role(name)
            return cache[name]

        target = role(spec.role)
        warnings: list[str] = []
        if spec.type == "assign_role_to_user":
            assert spec.user
            affected = [spec.user]
            after_role = target
        else:
            proposals = self.sap.get_tcode_proposals(spec.tcode) if spec.tcode else []
            if spec.tcode and not proposals:
                warnings.append(f"no SU24 proposals found for {spec.tcode}; only S_TCODE will be added")
            after_role = authz.apply_spec_to_role(target, spec, proposals)
            affected = list(target.users)

        # per_user: access today (for tests). per_user_sod: every assignment that has not
        # expired, including future-dated ones, so SoD also covers access that starts later.
        per_user: dict[str, tuple[list[RoleContent], list[RoleContent]]] = {}
        per_user_sod: dict[str, tuple[list[RoleContent], list[RoleContent]]] = {}
        ticket_user = spec.user
        users = list(dict.fromkeys(affected + ([ticket_user] if ticket_user else [])))
        today = date.today()
        for u in users:
            detail = self.sap.get_user(u)
            for names, out in (
                (authz.active_role_names(detail), per_user),
                (list(dict.fromkeys(a.role for a in detail.roles if a.valid_to >= today)), per_user_sod),
            ):
                before = [role(r) for r in names]
                if spec.type == "assign_role_to_user":
                    after = before if spec.role in names else [*before, target]
                else:
                    after = [after_role if r.role == spec.role else r for r in before]
                out[u] = (before, after)

        if spec.type != "assign_role_to_user" and ticket_user and spec.role not in [
            r.role for r in per_user[ticket_user][0]
        ]:
            warnings.append(f"{ticket_user} does not hold an active assignment of {spec.role}; the change will not reach them")

        return {"target": target, "after_role": after_role, "affected": affected, "per_user": per_user,
                "per_user_sod": per_user_sod, "warnings": warnings}

    def _hidden_violations(self, spec: ChangeSpec, states: dict[str, Any]) -> list[str]:
        """Deny-list check on the access the change really grants, not only on the spec's own values."""
        if spec.type == "assign_role_to_user":
            target: RoleContent = states["target"]
            added = [{"object": a.object, "fields": a.fields} for a in authz.role_instances(target)]
        else:
            added = authz.role_diff(states["target"], states["after_role"])["authorizations_added"]
        return added_access_violations(added, self.settings)

    def _predict_tests(self, spec: ChangeSpec, states: dict[str, Any]) -> dict:
        user = spec.user
        if not user:
            return {"note": "spec has no user; tests are predicted for no one", "all_ok": False}
        if user not in states["per_user"]:
            return {"note": f"{user} not found", "all_ok": False}
        before, after = states["per_user"][user]
        out = {"must_pass": [], "must_fail": []}
        ok = True
        for kind, checks, want in (("must_pass", spec.tests.must_pass, True), ("must_fail", spec.tests.must_fail, False)):
            for c in checks:
                granted_after = authz.roles_grant(after, c)
                granted_before = authz.roles_grant(before, c)
                good = granted_after == want
                ok &= good
                out[kind].append({**c.model_dump(), "granted_before": granted_before, "granted_after": granted_after,
                                  "as_expected": good})
        out["all_ok"] = ok
        return out

    def _sod(self, spec: ChangeSpec, states: dict[str, Any]) -> dict:
        new, existing = [], []
        for u, (before, after) in states["per_user_sod"].items():
            before_ids = {r.id for r in self.sod_rules.violations(before)}
            for rule in self.sod_rules.violations(after):
                row = {"user": u, "rule_id": rule.id, "rule": rule.name, "risk": rule.risk}
                (existing if rule.id in before_ids else new).append(row)
        return {
            "users_checked": sorted(states["per_user"]),
            "new_violations": new,
            "existing_violations": existing,
            "clean": not new,
        }

    @audited("simulate_change")
    def simulate_change(self, spec: ChangeSpec | dict) -> dict:
        spec = spec if isinstance(spec, ChangeSpec) else ChangeSpec.model_validate(spec)
        states = self._states(spec)
        result: dict[str, Any] = {
            "spec_hash": spec.hash(),
            "change": spec.describe(),
            "policy_violations": policy_violations(spec, self.settings) + self._hidden_violations(spec, states),
            "affected_users": states["affected"],
            "affected_user_count": len(states["affected"]),
            "predicted_tests": self._predict_tests(spec, states),
            "warnings": states["warnings"],
        }
        if spec.type == "assign_role_to_user":
            t: RoleContent = states["target"]
            result["access_gained"] = {
                "role": t.role,
                "tcodes": t.tcodes,
                "authorizations": [{"object": a.object, "fields": a.fields} for a in t.authorizations],
            }
            if spec.user in states["per_user"] and t.role in [r.role for r in states["per_user"][spec.user][0]]:
                result["warnings"].append(f"{spec.user} already holds {t.role}")
        else:
            diff = authz.role_diff(states["target"], states["after_role"])
            result["role_diff"] = diff
            result["other_users_gaining_access"] = [u for u in states["affected"] if u != spec.user]
        return result

    @audited("check_sod")
    def check_sod(self, user_id: str, spec: ChangeSpec | dict) -> dict:
        spec = spec if isinstance(spec, ChangeSpec) else ChangeSpec.model_validate(spec)
        if spec.user and spec.user != user_id.upper():
            raise Refused(f"user_id {user_id} does not match the spec's user {spec.user}")
        if not spec.user:
            spec = spec.model_copy(update={"user": user_id.upper()})
        return self._sod(spec, self._states(spec))

    # ================================================================= write
    def _check_destination(self) -> None:
        info = self.sap.system_info()
        s = self.settings
        if (info.sid, info.client) != (s.sap_sid, s.sap_client):
            raise Refused(f"connected to {info.sid}/{info.client}, configured {s.sap_sid}/{s.sap_client}; write refused")
        if info.client_role != "development":
            raise Refused(f"client {info.client} is '{info.client_role}', not development; write refused")

    @audited("apply_change")
    def apply_change(self, spec: ChangeSpec | dict, ticket_id: str) -> dict:
        spec = spec if isinstance(spec, ChangeSpec) else ChangeSpec.model_validate(spec)
        if spec.ticket_id != str(ticket_id):
            raise Refused(f"ticket_id {ticket_id} does not match the spec's ticket {spec.ticket_id}")
        violations = policy_violations(spec, self.settings)
        if violations:
            raise Refused("deny list: " + "; ".join(violations))
        spec_hash = spec.hash()
        approval = self.verifier.verify(spec.ticket_id, spec_hash)
        approved_at = approval.approved_at.isoformat()

        with self._write_lock:
            prior = self.store.for_hash(spec_hash)
            for r in prior:
                if r.status == "applied":
                    return {"change_id": r.change_id, "reused": True, "kind": r.kind, "before": r.before, "after": r.after}
                if r.status == "awaiting_manual":
                    return self._verify_manual(r)
                if r.status == "pending":
                    raise Refused(f"change {r.change_id} for this spec did not complete; check the system by hand")
            if any(r.approved_at == approved_at for r in prior):
                raise Refused("this approval was already used for a change that was rolled back or failed; it needs a new approval")

            self._check_destination()
            states = self._states(spec)
            if hidden := self._hidden_violations(spec, states):
                raise Refused("deny list: " + "; ".join(hidden))
            sod = self._sod(spec, states)
            if not sod["clean"]:
                raise Refused(f"SoD: the change creates {sod['new_violations']}")

            # The before image is stored before the write, so a failure half-way is recoverable.
            if spec.type == "assign_role_to_user":
                assert spec.user
                current = self.sap.get_user(spec.user)
                before: dict[str, Any] = {"user": spec.user, "roles": [a.model_dump(mode="json") for a in current.roles]}
                target = spec.user
            else:
                before_role: RoleContent = states["target"]
                before = before_role.model_dump(mode="json", exclude={"users"})
                target = spec.role
            rec = ChangeRecord(
                change_id=self.store.new_id(), ticket_id=spec.ticket_id, spec_hash=spec_hash,
                spec=spec.model_dump(mode="json", exclude_none=True), kind=spec.type, target=target,
                approver_id=approval.approver_id, approved_at=approved_at, before=before, after={}, status="pending",
            )
            self.store.save(rec)
            try:
                if spec.type == "assign_role_to_user":
                    after = self._assign(spec, current)
                    diff: dict[str, Any] = {"roles_added": [spec.role]}
                else:
                    if spec.type == "add_tcode_to_role":
                        assert spec.tcode
                        after_role = self.sap.add_tcode_to_role(spec.role, spec.tcode, spec.ticket_id)
                    else:
                        assert spec.authorization
                        after_role = self.sap.add_auth_to_role(spec.role, spec.authorization, spec.ticket_id)
                    after = after_role.model_dump(mode="json", exclude={"users"})
                    diff = authz.role_diff(before_role, after_role)
            except ManualStep as m:
                # The connection cannot change role content: a person does it in PFCG, then calling
                # apply_change again with the same approved spec verifies it in SAP.
                rec.status = "awaiting_manual"
                rec.after = states["after_role"].model_dump(mode="json", exclude={"users"})  # what we expect
                rec.manual = {"title": m.title, "steps": m.steps}
                self.store.save(rec)
                return {"change_id": rec.change_id, "manual": True, "pending": True, "title": m.title, "steps": m.steps,
                        "expected": authz.role_diff(before_role, states["after_role"]), "kind": spec.type}
            except Exception:
                rec.status = "failed"
                self.store.save(rec)
                raise
            rec.after = after
            rec.status = "applied"
            self.store.save(rec)
        return {"change_id": rec.change_id, "reused": False, "kind": spec.type, "approver_id": approval.approver_id,
                "diff": diff, "before": before, "after": after}

    def _verify_manual(self, rec: ChangeRecord) -> dict:
        """Check in SAP that the person made exactly the approved change; then the change counts as applied."""
        before, expected = RoleContent(**rec.before), RoleContent(**rec.after)
        want = authz.role_diff(before, expected)
        current = self.sap.get_role(rec.target)
        missing = [f"transaction {t}" for t in want["tcodes_added"] if t not in current.tcodes]
        for a in want["authorizations_added"]:
            combos = itertools.product(*[[(f, v) for v in vals] for f, vals in a["fields"].items()])
            for combo in combos:
                check = AuthCheck(object=a["object"], fields={f: v.split("..")[0] for f, v in combo})
                if not authz.roles_grant([current], check):
                    missing.append(f"{a['object']} " + " ".join(f"{f}={v}" for f, v in combo))
        if missing:
            return {"change_id": rec.change_id, "manual": True, "pending": True, "title": rec.manual.get("title", ""),
                    "steps": rec.manual.get("steps", []), "missing": missing}
        actual = authz.role_diff(before, current)
        extra = [x for x in actual["authorizations_added"] if x not in want["authorizations_added"]] + [
            f"transaction {t}" for t in actual["tcodes_added"] if t not in want["tcodes_added"]]
        rec.after = current.model_dump(mode="json", exclude={"users"})
        rec.status = "applied"
        self.store.save(rec)
        return {"change_id": rec.change_id, "reused": False, "manual": True, "pending": False, "kind": rec.kind,
                "diff": actual, "before": rec.before, "after": rec.after,
                "other_changes": extra}  # anything else the person changed, shown at gate 2

    def _assign(self, spec: ChangeSpec, current: Any) -> dict:
        """Append, never replace: read the whole list, add one role, write the whole list back, verify."""
        assert spec.user
        before = [a.model_dump(mode="json") for a in current.roles]
        new_from = spec.valid_from or date.today()
        new_to = spec.valid_to or FOREVER
        roles: list[RoleAssignment] = []
        merged = False
        for a in current.roles:
            if a.role == spec.role and not merged:
                start = min(a.valid_from, new_from) if a.active() else new_from
                roles.append(RoleAssignment(role=a.role, valid_from=start, valid_to=max(a.valid_to, new_to)))
                merged = True
            else:
                roles.append(a)
        if not merged:
            roles.append(RoleAssignment(role=spec.role, valid_from=new_from, valid_to=new_to))
        self.sap.assign_roles(spec.user, roles, spec.ticket_id)

        written = self.sap.get_user(spec.user)
        lost = {a["role"] for a in before} - {a.role for a in written.roles}
        if lost or spec.role not in {a.role for a in written.roles}:
            # The BAPI did not behave as append. Put the prior list back and stop.
            self.sap.assign_roles(spec.user, [RoleAssignment(**a) for a in before], spec.ticket_id)
            raise Refused(f"role assignment verification failed (lost {sorted(lost)}); prior list restored")
        return {"user": spec.user, "roles": [a.model_dump(mode="json") for a in written.roles]}

    @audited("run_auth_test")
    def run_auth_test(
        self, user_id: str, checks: list[TestCheck | dict], ticket_id: str, change_id: str | None = None
    ) -> dict:
        parsed = [c if isinstance(c, TestCheck) else TestCheck.model_validate(c) for c in checks]
        rec = None
        if change_id:
            # A test run that counts for a change runs exactly the approved spec's tests, for its user.
            rec = self.store.get(change_id)
            if rec is None or rec.ticket_id != str(ticket_id):
                raise Refused(f"change {change_id} does not belong to ticket {ticket_id}")
            if rec.status != "applied":
                raise Refused(f"change {change_id} is {rec.status}")
            spec = ChangeSpec.model_validate(rec.spec)
            if spec.user != user_id.upper():
                raise Refused(f"change {change_id} is tested for {spec.user}, not {user_id}")
            expected = [TestCheck(**c.model_dump(), expect="pass") for c in spec.tests.must_pass] + [
                TestCheck(**c.model_dump(), expect="fail") for c in spec.tests.must_fail
            ]
            key = lambda c: c.model_dump_json()  # noqa: E731
            if parsed and sorted(map(key, parsed)) != sorted(map(key, expected)):
                raise Refused("with a change_id, the checks must be the approved spec's must_pass and must_fail tests")
            parsed = expected
        if not parsed:
            raise Refused("no checks given")
        outcomes = self.sap.auth_test(
            user_id.upper(), [AuthCheck(object=c.object, fields=c.fields) for c in parsed], str(ticket_id)
        )
        results = []
        for c, o in zip(parsed, outcomes, strict=True):
            passed = o.granted == (c.expect == "pass")
            results.append({"object": c.object, "fields": c.fields, "expect": c.expect, "granted": o.granted,
                            "passed": passed})
        all_passed = all(r["passed"] for r in results)
        if rec:
            rec.tests = results
            rec.tests_passed = all_passed
            self.store.save(rec)
        return {"user": user_id.upper(), "results": results, "all_passed": all_passed}

    @audited("create_transport")
    def create_transport(self, change_id: str, description: str, ticket_id: str | None = None,
                         trkorr: str | None = None) -> dict:
        rec = self.store.get(change_id)
        if rec is None:
            raise Refused(f"change {change_id} does not exist")
        if ticket_id and rec.ticket_id != str(ticket_id):
            raise Refused(f"change {change_id} does not belong to ticket {ticket_id}")
        if rec.status != "applied":
            raise Refused(f"change {change_id} is {rec.status}")
        if rec.tests_passed is not True:
            raise Refused(f"change {change_id} has no passing test run; no transport before the tests pass")
        if rec.kind == "assign_role_to_user":
            raise Refused("user assignments are client-specific and are not transported; repeat the assignment in the target client")
        if rec.transport:
            return {"transport": rec.transport, "roles": [rec.target], "released": False, "reused": True}
        self._check_destination()
        if trkorr:
            # a person created the request (manual mode): check in SAP that it holds the role and is not released
            verify = getattr(self.sap, "verify_transport", None)
            if verify is None:
                raise Refused("this connection creates transports itself; no request number is needed")
            info = verify(trkorr, [rec.target])
            rec.transport = info["trkorr"]
            self.store.save(rec)
            return {"transport": rec.transport, "roles": [rec.target], "released": False, "reused": False, "verified": True}
        try:
            trkorr = self.sap.create_transport([rec.target], f"RAF {rec.ticket_id}: {description}"[:60], rec.ticket_id)
        except ManualStep as m:
            return {"manual": True, "title": m.title, "steps": m.steps, "roles": [rec.target]}
        rec.transport = trkorr
        self.store.save(rec)
        return {"transport": trkorr, "roles": [rec.target], "released": False, "reused": False}

    @audited("release_transport")
    def release_transport(self, change_id: str, ticket_id: str) -> dict:
        """Gate 2 passed: release the change's transport request, after reading the release on the board."""
        rec = self.store.get(change_id)
        if rec is None:
            raise Refused(f"change {change_id} does not exist")
        if rec.ticket_id != str(ticket_id):
            raise Refused(f"change {change_id} does not belong to ticket {ticket_id}")
        if not rec.transport:
            raise Refused(f"change {change_id} has no transport request")
        if rec.transport_released:
            return {**rec.transport_released, "reused": True}
        if rec.tests_passed is not True:
            raise Refused(f"change {change_id} has no passing test run")
        try:
            approver = self.verifier.verify_release(str(ticket_id))
        except ApprovalError as e:
            raise Refused(f"release not approved: {e}") from e
        self._check_destination()
        release = getattr(self.sap, "release_transport", None)
        if release is None:
            raise Refused("this connection cannot release transports; a person releases it in SE09")
        try:
            info = release(rec.transport, rec.ticket_id)
        except ManualStep as m:
            return {"manual": True, "title": m.title, "steps": m.steps, "transport": rec.transport}
        rec.transport_released = {**info, "approver_id": approver}
        self.store.save(rec)
        return {**rec.transport_released, "reused": False}

    @audited("rollback_change")
    def rollback_change(self, change_id: str, ticket_id: str) -> dict:
        """Undo exactly what this change added, leaving later changes to the same role or user in place."""
        rec = self.store.get(change_id)
        if rec is None or rec.ticket_id != str(ticket_id):
            raise Refused(f"change {change_id} does not belong to ticket {ticket_id}")
        if rec.status == "rolled_back":
            return {"change_id": change_id, "restored": True, "already": True}
        if rec.status != "applied":
            raise Refused(f"change {change_id} is {rec.status}; roll back by hand")
        if rec.transport:
            raise Refused(f"change {change_id} is already recorded in transport {rec.transport}; roll back by hand")
        self._check_destination()
        spec = ChangeSpec.model_validate(rec.spec)
        with self._write_lock:
            if rec.kind == "assign_role_to_user":
                prior = {a["role"]: RoleAssignment(**a) for a in rec.before["roles"]}
                current = self.sap.get_user(rec.target)
                keep = [a for a in current.roles if a.role != spec.role]
                restored = keep + ([prior[spec.role]] if spec.role in prior else [])
                self.sap.assign_roles(rec.target, restored, rec.ticket_id)
                now = self.sap.get_user(rec.target)
                verified = sorted(a.model_dump_json() for a in now.roles) == sorted(a.model_dump_json() for a in restored)
            else:
                change = authz.role_diff(RoleContent(**rec.before), RoleContent(**rec.after))
                added_keys = {authz.auth_key(Authorization(**a)) for a in change["authorizations_added"]}
                current_role = self.sap.get_role(rec.target)
                target = current_role.model_copy(deep=True)
                target.tcodes = [t for t in current_role.tcodes if t not in change["tcodes_added"]]
                target.authorizations = [a for a in current_role.authorizations if authz.auth_key(a) not in added_keys]
                try:
                    result = self.sap.restore_role(target, rec.ticket_id)
                except ManualStep:
                    added = "; ".join([f"transaction {t}" for t in change["tcodes_added"]] + [
                        f"{a['object']} " + " ".join(f"{f}={'/'.join(v)}" for f, v in a["fields"].items())
                        for a in change["authorizations_added"]])
                    raise Refused(f"undo the change by hand in PFCG (role {rec.target}): remove {added}, generate, "
                                  "and run the user comparison") from None
                verified = authz.same_role_content(target, result)
            if not verified:
                raise Refused(f"rollback of {change_id} could not be verified; check the system by hand")
            rec.status = "rolled_back"
            self.store.save(rec)
        return {"change_id": change_id, "restored": True, "verified": verified}
