"""Authorization semantics shared by simulation, the SoD check and the mock system.

This mirrors what AUTHORITY-CHECK does closely enough for simulation:
a user passes a check when one authorization instance of the object, in one of
their active roles, allows the checked value of every checked field. A role's menu
transactions grant S_TCODE implicitly, as a generated PFCG profile does.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from raf.sap.base import AuthInstance, RoleContent, Su24Proposal, UserDetail
from raf.spec import AuthCheck, Authorization, ChangeSpec


def value_matches(allowed: str, value: str) -> bool:
    if allowed == "*":
        return True
    if ".." in allowed:  # an interval from PFCG (LOW..HIGH)
        lo, _, hi = allowed.partition("..")
        return lo <= value <= hi
    if allowed.endswith("*"):
        return value.startswith(allowed[:-1])
    return allowed == value


def instance_grants(inst: Authorization, check: AuthCheck) -> bool:
    if inst.object != check.object:
        return False
    for field, value in check.fields.items():
        allowed = inst.fields.get(field)
        if not allowed or not any(value_matches(a, value) for a in allowed):
            return False
    return True


def role_instances(role: RoleContent) -> list[Authorization]:
    """The role's authorizations plus the implicit S_TCODE from its menu."""
    out: list[Authorization] = list(role.authorizations)
    if role.tcodes:
        out.append(Authorization(object="S_TCODE", fields={"TCD": role.tcodes}))
    return out


def roles_grant(roles: Iterable[RoleContent], check: AuthCheck) -> bool:
    return any(instance_grants(inst, check) for r in roles for inst in role_instances(r))


def granting_roles(roles: Iterable[RoleContent], check: AuthCheck) -> list[str]:
    return [r.role for r in roles if any(instance_grants(i, check) for i in role_instances(r))]


def active_role_names(user: UserDetail, on: date | None = None) -> list[str]:
    return [a.role for a in user.roles if a.active(on)]


# --------------------------------------------------------------------- changes
def resolve_su24(proposals: list[Su24Proposal], org_levels: dict[str, list[str]], source: str) -> list[AuthInstance]:
    """Turn SU24 defaults into authorization instances, filling $ORG variables from the role.

    A proposal whose org level is not maintained in the role is left out: like an unmaintained
    (yellow) field in PFCG it would grant nothing, and SAP generates no profile with it open.
    """
    out: list[AuthInstance] = []
    for p in proposals:
        fields: dict[str, list[str]] = {}
        for f, vals in p.fields.items():
            resolved: list[str] = []
            for v in vals:
                if v.startswith("$"):
                    resolved.extend(org_levels.get(v[1:], []))
                else:
                    resolved.append(v)
            if not resolved:
                break
            fields[f] = resolved
        else:
            if fields:
                out.append(AuthInstance(object=p.object, fields=fields, source=source))
    return out


def _has_equivalent(role: RoleContent, inst: Authorization) -> bool:
    return any(a.object == inst.object and a.fields == inst.fields for a in role.authorizations)


def apply_tcode(role: RoleContent, tcode: str, proposals: list[Su24Proposal], source: str) -> RoleContent:
    new = role.model_copy(deep=True)
    if tcode not in new.tcodes:
        new.tcodes = sorted([*new.tcodes, tcode])
    for inst in resolve_su24(proposals, new.org_levels, source):
        if not _has_equivalent(new, inst):
            new.authorizations.append(inst)
    return new


def apply_auth(role: RoleContent, auth: Authorization, source: str) -> RoleContent:
    """Add the authorization as its own instance, so it grants exactly the requested combinations."""
    new = role.model_copy(deep=True)
    inst = AuthInstance(object=auth.object, fields=auth.fields, source=source)
    if not _has_equivalent(new, inst):
        new.authorizations.append(inst)
    return new


def apply_spec_to_role(role: RoleContent, spec: ChangeSpec, proposals: list[Su24Proposal]) -> RoleContent:
    src = f"raf:{spec.ticket_id}"
    if spec.type == "add_tcode_to_role":
        assert spec.tcode
        return apply_tcode(role, spec.tcode, proposals, src)
    if spec.type == "add_auth_value_to_role":
        assert spec.authorization
        return apply_auth(role, spec.authorization, src)
    raise ValueError(f"{spec.type} does not change a role")


def auth_key(a: Authorization) -> str:
    return a.object + "|" + "|".join(f"{k}={','.join(v)}" for k, v in sorted(a.fields.items()))


def role_diff(before: RoleContent, after: RoleContent) -> dict:
    """What the change adds or removes, in a form a consultant can read."""
    key = auth_key

    b = {key(a): a for a in before.authorizations}
    a_ = {key(a): a for a in after.authorizations}
    return {
        "tcodes_added": sorted(set(after.tcodes) - set(before.tcodes)),
        "tcodes_removed": sorted(set(before.tcodes) - set(after.tcodes)),
        "authorizations_added": [
            {"object": v.object, "fields": v.fields} for k, v in a_.items() if k not in b
        ],
        "authorizations_removed": [
            {"object": v.object, "fields": v.fields} for k, v in b.items() if k not in a_
        ],
    }


def same_role_content(a: RoleContent, b: RoleContent) -> bool:
    d = role_diff(a, b)
    return not any(d.values())
