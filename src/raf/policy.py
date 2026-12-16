"""The deny list. These checks run in raf-mcp, so they hold whatever the agent says."""

from __future__ import annotations

import fnmatch

from raf.config import Settings
from raf.spec import ChangeSpec

ALWAYS_DENIED_ROLES = frozenset({"SAP_ALL", "SAP_NEW"})


def _is_critical(obj: str, critical: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(obj, pat) for pat in critical)


def added_access_violations(added: list[dict], settings: Settings) -> list[str]:
    """Check what a change really adds, including SU24 defaults merged with a new transaction."""
    out = []
    for inst in added:
        critical = _is_critical(inst["object"], settings.critical_objects)
        for field, values in inst["fields"].items():
            wild = [v for v in values if "*" in v]
            if wild and critical:
                out.append(f"the change would add wildcard {wild} in {inst['object']}-{field} on a critical object")
    return out


def policy_violations(spec: ChangeSpec, settings: Settings) -> list[str]:
    out: list[str] = []
    if spec.role in ALWAYS_DENIED_ROLES:
        out.append(f"{spec.role} is never assigned or changed by the factory")
    if not settings.role_allowed(spec.role):
        out.append(f"role {spec.role} is outside the namespace the factory may change ({', '.join(p + '*' for p in settings.role_prefixes)})")

    if spec.type == "add_tcode_to_role":
        assert spec.tcode
        if "*" in spec.tcode:
            out.append("a transaction cannot contain a wildcard")
        if spec.tcode in settings.denied_tcodes:
            out.append(f"transaction {spec.tcode} is on the deny list")

    if spec.type == "add_auth_value_to_role":
        assert spec.authorization
        auth = spec.authorization
        if auth.object == "S_TCODE":
            out.append("S_TCODE is maintained through add_tcode_to_role, not as an authorization value")
        critical = _is_critical(auth.object, settings.critical_objects)
        for field, values in auth.fields.items():
            wild = [v for v in values if "*" in v]
            if wild and (critical or settings.deny_all_wildcards):
                kind = "critical object" if critical else "fix (wildcards are denied in v1)"
                out.append(f"wildcard {wild} in {auth.object}-{field} is not allowed on a {kind}")

    if not spec.user:
        out.append("the spec needs the ticket's SAP user, to run its tests after the change")
    if not spec.tests.must_pass:
        out.append("the spec needs at least one must_pass test")
    if not spec.tests.must_fail:
        out.append("the spec needs at least one must_fail test")
    return out
