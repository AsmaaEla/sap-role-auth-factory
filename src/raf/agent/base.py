"""What an agent receives and what it must return."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, Field, model_validator

from raf.spec import ChangeSpec
from raf.tools import RafTools

HandoverReason = Literal[
    "sod_conflict",
    "excessive_request",
    "no_fitting_role",
    "policy_denied",
    "out_of_scope",
    "insufficient_data",
    "other",
]


class Attachment(BaseModel):
    name: str
    media_type: str
    text: str | None = None
    data_b64: str | None = None


class TicketInput(BaseModel):
    ticket_id: str
    title: str
    description: str = ""
    sap_user: str = ""
    attachments: list[Attachment] = Field(default_factory=list)
    feedback: list[str] = Field(
        default_factory=list, description="Consultant comments, reviewer concerns or test failures from earlier rounds"
    )
    notes: list[str] = Field(default_factory=list, description="Facts extracted by the intake station")


class Alternative(BaseModel):
    option: str
    why_not: str


class Diagnosis(BaseModel):
    outcome: Literal["propose", "not_authorization_problem", "hand_over"]
    diagnosis: str = Field(description="Two sentences: what fails, with the failed object and values, and why.")
    spec: ChangeSpec | None = Field(default=None, description="Required when outcome is 'propose'.")
    alternatives: list[Alternative] = Field(default_factory=list)
    handover_reason: HandoverReason | None = Field(default=None, description="Required when outcome is 'hand_over'.")

    @model_validator(mode="after")
    def _shape(self) -> Diagnosis:
        if self.outcome == "propose" and self.spec is None:
            raise ValueError("a proposal needs a spec")
        if self.outcome != "propose" and self.spec is not None:
            raise ValueError("only a proposal carries a spec")
        if self.outcome == "hand_over" and self.handover_reason is None:
            raise ValueError("a hand-over needs a handover_reason")
        return self


class Agent(Protocol):
    name: str

    async def diagnose(self, ticket: TicketInput, tools: RafTools) -> Diagnosis: ...
