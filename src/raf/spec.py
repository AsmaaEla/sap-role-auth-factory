"""The change spec: the one JSON object every proposal, simulation and write uses.

The spec is normalized on construction (upper-case names, sorted and de-duplicated
value lists) so that two specs that mean the same thing hash to the same value.
The hash is what the consultant approves at gate 1 and what raf-mcp checks before
any write.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ChangeType = Literal["assign_role_to_user", "add_tcode_to_role", "add_auth_value_to_role"]
CHANGE_TYPES: tuple[str, ...] = ("assign_role_to_user", "add_tcode_to_role", "add_auth_value_to_role")

_NAME = re.compile(r"^[A-Z0-9_/$.\-]{1,40}$")
_VALUE = re.compile(r"^[A-Z0-9_/$*.\- ]{0,40}$")


def _norm_name(v: str, what: str) -> str:
    v = (v or "").strip().upper()
    if not _NAME.match(v):
        raise ValueError(f"invalid {what}: {v!r}")
    return v


def _norm_value(v: str) -> str:
    v = str(v).strip().upper()
    if not _VALUE.match(v):
        raise ValueError(f"invalid authorization value: {v!r}")
    return v


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=False)


class AuthCheck(Strict):
    """One authorization check: an object and one value per checked field.

    Fields that are not listed are not checked (SAP's DUMMY).
    """

    object: str
    fields: dict[str, str]

    @field_validator("object")
    @classmethod
    def _obj(cls, v: str) -> str:
        return _norm_name(v, "authorization object")

    @field_validator("fields")
    @classmethod
    def _fields(cls, v: dict[str, str]) -> dict[str, str]:
        if not v:
            raise ValueError("a check needs at least one field")
        out = {_norm_name(k, "field"): _norm_value(val) for k, val in v.items()}
        return dict(sorted(out.items()))


class Authorization(Strict):
    """An authorization instance: an object and the allowed values per field."""

    object: str
    fields: dict[str, list[str]]

    @field_validator("object")
    @classmethod
    def _obj(cls, v: str) -> str:
        return _norm_name(v, "authorization object")

    @field_validator("fields", mode="before")
    @classmethod
    def _fields(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        if not v or not isinstance(v, dict):
            raise ValueError("an authorization needs at least one field")
        out: dict[str, list[str]] = {}
        for k, vals in v.items():
            if isinstance(vals, str):
                vals = [vals]
            normed = sorted({_norm_value(x) for x in vals})
            if not normed:
                raise ValueError(f"field {k} has no values")
            out[_norm_name(k, "field")] = normed
        return dict(sorted(out.items()))


class Tests(Strict):
    must_pass: list[AuthCheck] = Field(default_factory=list)
    must_fail: list[AuthCheck] = Field(default_factory=list)


class ChangeSpec(Strict):
    ticket_id: str
    type: ChangeType
    role: str
    user: str | None = Field(default=None, description="SAP user. Required for assign_role_to_user.")
    tcode: str | None = Field(default=None, description="Required for add_tcode_to_role.")
    authorization: Authorization | None = Field(default=None, description="Required for add_auth_value_to_role.")
    valid_from: date | None = Field(default=None, description="assign_role_to_user only; defaults to today.")
    valid_to: date | None = Field(default=None, description="assign_role_to_user only; defaults to 9999-12-31.")
    reason: str
    tests: Tests

    @field_validator("ticket_id")
    @classmethod
    def _ticket(cls, v: str) -> str:
        v = str(v).strip()
        if not re.match(r"^[0-9A-Za-z_\-]{1,32}$", v):
            raise ValueError(f"invalid ticket_id: {v!r}")
        return v

    @field_validator("role")
    @classmethod
    def _role(cls, v: str) -> str:
        return _norm_name(v, "role")

    @field_validator("user", "tcode")
    @classmethod
    def _opt_name(cls, v: str | None) -> str | None:
        return None if v is None else _norm_name(v, "name")

    @field_validator("reason")
    @classmethod
    def _reason(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("reason is required")
        return v

    @model_validator(mode="after")
    def _shape(self) -> ChangeSpec:
        t = self.type
        if t == "assign_role_to_user":
            if not self.user:
                raise ValueError("assign_role_to_user needs user")
            if self.tcode or self.authorization:
                raise ValueError("assign_role_to_user takes no tcode or authorization")
            if self.valid_from and self.valid_to and self.valid_from > self.valid_to:
                raise ValueError("valid_from is after valid_to")
        else:
            if self.valid_from or self.valid_to:
                raise ValueError("validity dates apply to assign_role_to_user only")
        if t == "add_tcode_to_role":
            if not self.tcode or self.authorization:
                raise ValueError("add_tcode_to_role needs tcode and no authorization")
        if t == "add_auth_value_to_role":
            if not self.authorization or self.tcode:
                raise ValueError("add_auth_value_to_role needs authorization and no tcode")
        return self

    # ------------------------------------------------------------------ hashing
    def canonical_json(self) -> str:
        data = self.model_dump(mode="json", exclude_none=True)
        return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    def hash(self) -> str:
        return "sha256:" + hashlib.sha256(self.canonical_json().encode()).hexdigest()

    @property
    def target_user(self) -> str | None:
        return self.user

    def describe(self) -> str:
        if self.type == "assign_role_to_user":
            return f"Assign role {self.role} to user {self.user}"
        if self.type == "add_tcode_to_role":
            return f"Add transaction {self.tcode} to role {self.role}"
        assert self.authorization
        vals = ", ".join(f"{k}={'/'.join(v)}" for k, v in self.authorization.fields.items())
        return f"Add {self.authorization.object} ({vals}) to role {self.role}"
