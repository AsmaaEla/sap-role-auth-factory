"""The interface raf-mcp needs from SAP, and the data it exchanges.

Two implementations exist: ``HttpSapBackend`` talks JSON over HTTPS to the ZRAF ICF
handler (see docs/sap-http-contract.md), and ``MockSapBackend`` keeps an invented
system in a JSON file for development, tests and the no-SAP fallback.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from raf.spec import AuthCheck, Authorization

FOREVER = date(9999, 12, 31)


class RoleAssignment(BaseModel):
    role: str
    valid_from: date = Field(default_factory=date.today)
    valid_to: date = FOREVER

    def active(self, on: date | None = None) -> bool:
        on = on or date.today()
        return self.valid_from <= on <= self.valid_to


class UserDetail(BaseModel):
    user: str
    locked: bool = False
    user_type: str = "A"
    roles: list[RoleAssignment] = Field(default_factory=list)


class AuthFailure(BaseModel):
    """A failed authorization check, as SU53 or the authorization trace shows it."""

    user: str
    object: str
    fields: dict[str, str]
    tcode: str | None = None
    time: datetime
    source: str = "SU53"

    def as_check(self) -> AuthCheck:
        return AuthCheck(object=self.object, fields=self.fields)


class AuthInstance(Authorization):
    """An authorization inside a role. ``source`` is informational (manual, su24:<tcode>, raf:<ticket>)."""

    source: str = "manual"


class RoleContent(BaseModel):
    role: str
    description: str = ""
    tcodes: list[str] = Field(default_factory=list)
    authorizations: list[AuthInstance] = Field(default_factory=list)
    org_levels: dict[str, list[str]] = Field(default_factory=dict)
    users: list[str] = Field(default_factory=list)

    @property
    def user_count(self) -> int:
        return len(self.users)

    def summary(self) -> dict:
        return {
            "role": self.role,
            "description": self.description,
            "tcodes": self.tcodes,
            "authorization_count": len(self.authorizations),
            "user_count": self.user_count,
        }


class RoleHit(BaseModel):
    role: str
    description: str = ""
    user_count: int = 0
    tcode_count: int = 0


class Su24Proposal(BaseModel):
    """SU24 default for a transaction. Values like ``$BUKRS`` refer to the role's org levels."""

    object: str
    fields: dict[str, list[str]]


class SystemInfo(BaseModel):
    sid: str
    client: str
    client_role: Literal["development", "quality", "production", "other"] = "other"
    category: str = ""  # T000-CCCATEGORY as SAP returns it (C, T, P, D, E, S or blank)


class TestOutcome(BaseModel):
    __test__ = False

    check: AuthCheck
    granted: bool


class SapBackend(Protocol):
    """Everything raf-mcp may ask of SAP. No generic function-module call exists on purpose."""

    def system_info(self) -> SystemInfo: ...

    # read
    def get_user(self, user: str) -> UserDetail: ...
    def get_auth_failures(self, user: str, since: datetime | None = None) -> list[AuthFailure]: ...
    def find_roles(
        self, tcode: str | None = None, object: str | None = None, fields: dict[str, str] | None = None
    ) -> list[RoleHit]: ...
    def get_role(self, role: str) -> RoleContent: ...
    def get_tcode_proposals(self, tcode: str) -> list[Su24Proposal]: ...

    # write (development client only; the server enforces when these may run)
    def assign_roles(self, user: str, roles: list[RoleAssignment], ticket_id: str) -> None:
        """Write the user's *complete* role list (BAPI_USER_ACTGROUPS_ASSIGN semantics)."""
        ...

    def add_tcode_to_role(self, role: str, tcode: str, ticket_id: str) -> RoleContent: ...
    def add_auth_to_role(self, role: str, auth: Authorization, ticket_id: str) -> RoleContent: ...
    def restore_role(self, before: RoleContent, ticket_id: str) -> RoleContent: ...
    def auth_test(self, user: str, checks: list[AuthCheck], ticket_id: str) -> list[TestOutcome]: ...
    def create_transport(self, roles: list[str], description: str, ticket_id: str) -> str: ...
    def release_transport(self, trkorr: str, ticket_id: str) -> dict:
        """Release the request (gate 2 passed). Returns at least trkorr and status 'R', or raises ManualStep."""
        ...


class SapError(RuntimeError):
    """SAP refused or failed a call."""


class NotFound(SapError):
    pass


class ManualStep(SapError):
    """The connection cannot make this change itself; a person makes it, then the factory verifies it in SAP."""

    def __init__(self, title: str, steps: list[str]):
        super().__init__(title)
        self.title = title
        self.steps = steps
