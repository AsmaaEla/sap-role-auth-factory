"""Segregation-of-duties check against a small rule file that stands in for a GRC rule set.

A rule lists two or more functions. A function is met when the user passes every
check of at least one of its entries (a transaction plus optional authorization
checks). A rule is violated when the user meets all of its functions.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from raf import authz
from raf.sap.base import RoleContent
from raf.spec import AuthCheck


class FunctionEntry(BaseModel):
    tcode: str | None = None
    checks: list[AuthCheck] = Field(default_factory=list)

    def met(self, roles: list[RoleContent]) -> bool:
        checks = list(self.checks)
        if self.tcode:
            checks.append(AuthCheck(object="S_TCODE", fields={"TCD": self.tcode}))
        return bool(checks) and all(authz.roles_grant(roles, c) for c in checks)


class Function(BaseModel):
    name: str
    any_of: list[FunctionEntry]

    def met(self, roles: list[RoleContent]) -> bool:
        return any(e.met(roles) for e in self.any_of)


class Rule(BaseModel):
    id: str
    name: str
    risk: str = "high"
    functions: list[Function]

    def violated(self, roles: list[RoleContent]) -> bool:
        return all(f.met(roles) for f in self.functions)


class RuleSet(BaseModel):
    rules: list[Rule]

    @classmethod
    def load(cls, path: Path) -> RuleSet:
        return cls(**yaml.safe_load(path.read_text()))

    def violations(self, roles: list[RoleContent]) -> list[Rule]:
        return [r for r in self.rules if r.violated(roles)]
