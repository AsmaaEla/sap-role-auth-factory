"""A deterministic agent that follows the same preference order with fixed rules.

It needs no model, so it serves as the offline fallback, the baseline in the
evaluation, and the agent in tests. It uses the same raf-mcp tools as the LLM agent.
It cannot read screenshots; it reads SU53 text exports.
"""

from __future__ import annotations

import re
from typing import Any

from raf import authz
from raf.agent.base import Alternative, Diagnosis, HandoverReason, TicketInput
from raf.config import role_prefixes
from raf.sap.base import RoleContent, Su24Proposal
from raf.spec import AuthCheck, Authorization, ChangeSpec, Tests
from raf.tools import RafTools, ToolRefused

OUT_OF_SCOPE = re.compile(
    r"\b(PASSWORD|UNLOCK|LOCKED OUT|ACCOUNT IS LOCKED|RESET MY|CREATE (A )?(NEW )?USER|NEW USER ID|CANNOT LOG ?IN|CAN'T LOG ?IN)\b"
)
EXCESSIVE = re.compile(r"\b(SAP_ALL|SAP_NEW|ALL AUTHORI[SZ]ATIONS|FULL ACCESS|ACCESS TO EVERYTHING|ALL TRANSACTIONS)\b")
# FB60, MIR4, ME23N; also the FI codes with a dash or dot (F-48, F.18) and a few named ones
TCODE_MENTION = re.compile(r"\b([A-Z]{1,2}[-.]\d{2,3}[A-Z]?|[A-Z]{2,4}\d{1,3}[A-Z]?|BP|PFCG|SU01)\b")
NOT_THE_REQUEST = {"SU53", "SU56", "ST01", "SU24"}  # diagnostic transactions people mention, not what they need

# Values used to build must_fail tests: a nearby value the change must not grant.
ORG_DOMAIN: dict[str, list[str]] = {
    "BUKRS": ["1010", "1710", "2010", "3010"],
    "WERKS": ["1010", "1710", "2010"],
    "EKORG": ["1010", "1710", "2010"],
    "VKORG": ["1010", "1710", "2010"],
    "BWART": ["101", "122", "201", "261", "311", "561"],
    "BSART": ["NB", "FO", "UB"],
    "KOART": ["D", "K", "S"],
}
ACTVT_ESCALATION = ["06", "02", "01"]
NEGATIVE_TCODES = ["SU01", "PFCG", "SE16N", "F110", "XK99"]


def parse_su53_text(text: str) -> list[dict[str, Any]]:
    """Parse a plain-text SU53 export:

        Transaction: FB60
        Authorization object: F_BKPF_BUK
        Field BUKRS value 1710
        Field ACTVT value 01
    """
    out: list[dict[str, Any]] = []
    tcode = None
    current: dict[str, Any] | None = None
    for line in text.splitlines():
        line = line.strip()
        if m := re.match(r"(?i)^transaction\s*:?\s*(\S+)", line):
            tcode = m.group(1).upper()
        elif m := re.match(r"(?i)^(?:authorization )?object\s*:?\s*(\S+)", line):
            current = {"object": m.group(1).upper(), "fields": {}, "tcode": tcode}
            out.append(current)
        elif (m := re.match(r"(?i)^field\s+(\S+)\s+(?:value\s+)?(\S+)", line)) and current is not None:
            current["fields"][m.group(1).upper()] = m.group(2).upper()
    return [f for f in out if f["fields"]]


def breadth(role: RoleContent) -> int:
    """How much a role grants: its transactions plus every non-display activity it allows."""
    return len(role.tcodes) + sum(
        len([v for v in a.fields.get("ACTVT", []) if v != "03"]) for a in role.authorizations
    )



ACTIVITY_TERMS = {"01": ("CREATE", "ENTER"), "02": ("CHANGE", "EDIT"), "03": ("DISPLAY", "VIEW", "SEE "),
                  "06": ("DELETE",), "10": ("POST",), "77": ("PARK",)}


def rank_failures(failures: list[dict], text: str) -> list[dict]:
    """Put the failed checks that match what the requester describes first.

    The user trace holds every check that failed for the user, also ones from unrelated clicks.
    A check scores when the ticket names its transaction, the activity (\"park\" for ACTVT 77) or one
    of its values (a company code). Ties keep SAP's order (newest first).
    """
    def score(f: dict) -> int:
        fields = f.get("fields") or {}
        n = 3 if f.get("tcode") and str(f["tcode"]).upper() in text else 0
        n += 3 * any(term in text for term in ACTIVITY_TERMS.get(str(fields.get("ACTVT", "")), ()))
        n += sum(1 for k, v in fields.items() if k != "ACTVT" and len(str(v)) >= 3 and str(v).upper() in text)
        return n

    return sorted(failures, key=score, reverse=True)

class RuleBasedAgent:
    name = "rules"

    def __init__(self, namespace: str | tuple[str, ...] = ("Z", "Y"), max_assign_tcodes: int = 6):
        self.namespace = role_prefixes(namespace) if isinstance(namespace, str) else tuple(namespace)
        self.max_assign_tcodes = max_assign_tcodes

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _handover(reason: HandoverReason, text: str, alts: list[Alternative] | None = None) -> Diagnosis:
        return Diagnosis(outcome="hand_over", diagnosis=text, handover_reason=reason, alternatives=alts or [])

    async def _roles(self, tools: RafTools, names: list[str], tid: str) -> dict[str, RoleContent]:
        out = {}
        for n in names:
            out[n] = RoleContent(**(await tools.call("get_role", role=n, ticket_id=tid)))
        return out

    def _must_fail(self, check: AuthCheck, after_roles: list[RoleContent], extra_obj: list[str] | None = None) -> AuthCheck | None:
        if check.object == "S_TCODE":
            for t in NEGATIVE_TCODES:
                c = AuthCheck(object="S_TCODE", fields={"TCD": t})
                if not authz.roles_grant(after_roles, c):
                    return c
            return None
        for field in [f for f in check.fields if f != "ACTVT"]:
            for v in ORG_DOMAIN.get(field, []):
                c = AuthCheck(object=check.object, fields={**check.fields, field: v})
                if v != check.fields[field] and not authz.roles_grant(after_roles, c):
                    return c
        if "ACTVT" in check.fields:
            for v in ACTVT_ESCALATION:
                c = AuthCheck(object=check.object, fields={**check.fields, "ACTVT": v})
                if not authz.roles_grant(after_roles, c):
                    return c
        return None

    async def _validate(self, tools: RafTools, spec: ChangeSpec) -> tuple[dict, dict]:
        sim = await tools.call("simulate_change", spec=spec.model_dump(mode="json", exclude_none=True))
        sod = await tools.call("check_sod", user_id=spec.user, spec=spec.model_dump(mode="json", exclude_none=True))
        return sim, sod

    # ------------------------------------------------------------------ main
    async def diagnose(self, t: TicketInput, tools: RafTools) -> Diagnosis:
        tid = t.ticket_id
        text = f"{t.title}\n{t.description}".upper()
        if OUT_OF_SCOPE.search(text):
            return self._handover("out_of_scope", "The ticket is about logon or user administration, not a missing authorization.")
        if EXCESSIVE.search(text):
            return self._handover("excessive_request", "The ticket asks for blanket access (SAP_ALL-style); the factory never grants it. A person should find out what the user actually needs.")
        if not t.sap_user:
            return self._handover("insufficient_data", "The ticket has no SAP user.")
        user_id = t.sap_user.upper()

        try:
            user = await tools.call("get_user", user_id=user_id, ticket_id=tid)
        except ToolRefused as e:
            return self._handover("insufficient_data", f"User {user_id} could not be read: {e}")
        active = [r["role"] for r in user["roles"] if r["active"]]
        expired = [r["role"] for r in user["roles"] if not r["active"]]
        roles = await self._roles(tools, active, tid)

        failures = (await tools.call("get_auth_failures", user_id=user_id, ticket_id=tid))["failures"]
        source = ("SAP's user trace (SUAUTHVALTRC)" if failures and "trace" in str(failures[0].get("source", "")).lower()
                  else "the recorded failed checks")
        if not failures:
            for a in t.attachments:
                if a.text:
                    failures = parse_su53_text(a.text)
                    if failures:
                        source = f"the attached SU53 export ({a.name})"
                        break
        if not failures:
            mentioned = [m for m in dict.fromkeys(TCODE_MENTION.findall(text)) if m not in NOT_THE_REQUEST]
            if not mentioned:
                return self._handover("insufficient_data", f"No failed check is recorded for {user_id} and the ticket does not say which transaction fails.")
            missing = [m for m in mentioned if not authz.roles_grant(roles.values(), AuthCheck(object="S_TCODE", fields={"TCD": m}))]
            if not missing:
                return Diagnosis(
                    outcome="not_authorization_problem",
                    diagnosis=f"{user_id} already holds S_TCODE for {', '.join(mentioned)} and no failed check is recorded. "
                    "The cause lies outside authorizations (data, customizing, or another system).",
                )
            failures = [{"object": "S_TCODE", "fields": {"TCD": missing[0]}, "tcode": missing[0]}]
            source = "the transaction named in the ticket"

        f = rank_failures(failures, text)[0]
        check = AuthCheck(object=f["object"], fields=f["fields"])
        tcode = f.get("tcode")
        desc = f"{check.object} " + " ".join(f"{k}={v}" for k, v in check.fields.items())

        holders = authz.granting_roles(roles.values(), check)
        if holders:
            return Diagnosis(
                outcome="not_authorization_problem",
                diagnosis=f"{user_id} already holds {desc} through {', '.join(holders)}, so the failure in {source} is not "
                "explained by a missing authorization. Check the user buffer, the system and client used, or the business data.",
            )

        alternatives: list[Alternative] = []
        sod_blocked: list[str] = []

        # 1. an existing role that grants it
        if check.object == "S_TCODE":
            hits = (await tools.call("find_roles", tcode=check.fields["TCD"], ticket_id=tid))["roles"]
        else:
            hits = (await tools.call("find_roles", object=check.object, fields=check.fields, ticket_id=tid))["roles"]
        candidates: list[RoleContent] = []
        for h in hits:
            name = h["role"]
            if not name.startswith(self.namespace):
                alternatives.append(Alternative(option=f"Assign {name}", why_not="not a role the factory may change (SAP's own roles are copied, never changed)"))
            elif name not in active:
                candidates.append((await self._roles(tools, [name], tid))[name])
        candidates.sort(key=lambda r: (breadth(r), r.role))
        for cand in candidates:
            name = cand.role
            if len(cand.tcodes) > self.max_assign_tcodes:
                alternatives.append(Alternative(option=f"Assign {name}", why_not=f"grants {len(cand.tcodes)} transactions, far more than requested"))
                continue
            after = [*roles.values(), cand]
            neg = self._must_fail(check, after)
            if neg is None:
                alternatives.append(Alternative(option=f"Assign {name}", why_not="no negative test could be built"))
                continue
            spec = ChangeSpec(
                ticket_id=tid, type="assign_role_to_user", role=name, user=user_id,
                reason=f"{t.title[:80]}: {desc} missing" + (" (role was assigned before but expired)" if name in expired else ""),
                tests=Tests(must_pass=[check], must_fail=[neg]),
            )
            sim, sod = await self._validate(tools, spec)
            if sim["policy_violations"]:
                alternatives.append(Alternative(option=f"Assign {name}", why_not="; ".join(sim["policy_violations"])))
                continue
            if not sod["clean"]:
                rules = ", ".join(sorted({v["rule_id"] for v in sod["new_violations"]}))
                sod_blocked.append(f"assigning {name} ({rules})")
                alternatives.append(Alternative(option=f"Assign {name}", why_not=f"creates SoD conflict {rules}"))
                continue
            if not sim["predicted_tests"].get("all_ok"):
                alternatives.append(Alternative(option=f"Assign {name}", why_not="the simulated tests do not hold"))
                continue
            return Diagnosis(
                outcome="propose",
                diagnosis=f"{user_id} fails {desc}" + (f" in {tcode}" if tcode else "") + f", per {source}. "
                f"Role {name} already grants exactly this and passes the SoD check, so assigning it changes no role.",
                spec=spec,
                alternatives=alternatives + [Alternative(option="Extend the user's own role", why_not="would also widen access for every other user of that role")],
            )

        # 2. the user's own role as the home for the access
        home: RoleContent | None = None
        if check.object == "S_TCODE":
            new_tcode = check.fields["TCD"]
            props = (await tools.call("get_tcode_proposals", tcode=new_tcode, ticket_id=tid))["proposals"]
            prop_objs = {p["object"] for p in props} - {"S_TCODE"}
            for r in roles.values():
                if r.role.startswith(self.namespace) and prop_objs & {a.object for a in r.authorizations}:
                    home = r
                    break
        else:
            for r in roles.values():
                if r.role.startswith(self.namespace) and any(a.object == check.object for a in r.authorizations):
                    home = r
                    break

        if home is not None:
            if check.object == "S_TCODE":
                spec_kwargs: dict[str, Any] = {"type": "add_tcode_to_role", "tcode": check.fields["TCD"]}
                after_home = authz.apply_tcode(home, check.fields["TCD"], [Su24Proposal(**p) for p in props], "sim")
            else:
                auth = self._mirror_instance(home, check)
                spec_kwargs = {"type": "add_auth_value_to_role", "authorization": auth}
                after_home = authz.apply_auth(home, auth, "sim")
            after = [after_home if r.role == home.role else r for r in roles.values()]
            neg = self._must_fail(check, after)
            if neg is None:
                return self._handover("other", f"{user_id} fails {desc}; a change to {home.role} would fit but no negative test could be built.", alternatives)
            spec = ChangeSpec(ticket_id=tid, role=home.role, user=user_id, reason=f"{t.title[:80]}: {desc} missing",
                              tests=Tests(must_pass=[check], must_fail=[neg]), **spec_kwargs)
            sim, sod = await self._validate(tools, spec)
            if sim["policy_violations"]:
                return self._handover("policy_denied", f"{user_id} fails {desc}. The fitting change ({spec.describe()}) is on the deny list: {'; '.join(sim['policy_violations'])}.", alternatives)
            if not sod["clean"]:
                rules = ", ".join(sorted({v["rule_id"] for v in sod["new_violations"]}))
                return self._handover("sod_conflict", f"{user_id} fails {desc}. {spec.describe()} would create SoD conflict {rules} "
                                      f"for {', '.join(sorted({v['user'] for v in sod['new_violations']}))}; a person must decide.", alternatives)
            if not sim["predicted_tests"].get("all_ok"):
                return self._handover("other", f"{user_id} fails {desc}; the simulated tests for {spec.describe()} do not hold.", alternatives)
            others = sim.get("other_users_gaining_access", [])
            return Diagnosis(
                outcome="propose",
                diagnosis=f"{user_id} fails {desc}" + (f" in {tcode}" if tcode else "") + f", per {source}. "
                f"{home.role} already covers this area, so the fix is to {spec.describe()[0].lower() + spec.describe()[1:]}; "
                f"{len(others)} other user(s) gain the access too.",
                spec=spec,
                alternatives=alternatives or [Alternative(option="Assign an existing role", why_not="no customer role grants exactly this")],
            )

        if sod_blocked:
            return self._handover("sod_conflict", f"{user_id} fails {desc}. The only fitting options create SoD conflicts: {'; '.join(sod_blocked)}. A person must decide.", alternatives)
        return self._handover("no_fitting_role", f"{user_id} fails {desc}. No customer role grants it and none of the user's roles is a natural home for it; the factory does not invent roles.", alternatives)

    @staticmethod
    def _mirror_instance(role: RoleContent, check: AuthCheck) -> Authorization:
        """Copy the role's closest instance of the object and change only the values that miss."""
        best: tuple[int, Authorization] | None = None
        for inst in role.authorizations:
            if inst.object != check.object:
                continue
            missing = [f for f, v in check.fields.items() if not any(authz.value_matches(a, v) for a in inst.fields.get(f, []))]
            if best is None or len(missing) < best[0]:
                fields = {f: list(vals) for f, vals in inst.fields.items()}
                for fld in missing:
                    fields[fld] = [check.fields[fld]]
                for fld, v in check.fields.items():
                    fields.setdefault(fld, [v])
                best = (len(missing), Authorization(object=check.object, fields=fields))
        if best is None:
            return Authorization(object=check.object, fields={k: [v] for k, v in check.fields.items()})
        return best[1]
