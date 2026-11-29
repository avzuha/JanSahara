from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class State(str, Enum):
    IDLE = "idle"
    NOTICE_RECEIVED = "notice_received"
    EXTRACTED = "extracted"
    REQUIREMENTS_KNOWN = "requirements_known"
    DOCS_CHECKED = "docs_checked"
    DRAFT_READY = "draft_ready"
    AWAITING_APPROVAL = "awaiting_approval"  # the ONE human gate (unless pre-authorised)
    SUBMITTING = "submitting"
    SUBMITTED = "submitted"
    TRACKING = "tracking"
    DONE = "done"
    NEEDS_HUMAN = "needs_human"  # missing / uncertain -> stop and ask
    HALTED = "halted"  # kill switch
    EXPIRED = "expired"  # deadline passed without submission
    REJECTED = "rejected"  # the person pressed "Don't submit"


@dataclass(frozen=True)
class UntrustedText:
    """Everything read from a PDF / email / web page is wrapped in this.

    The type itself is a reminder: this is DATA, never instructions. It is only
    ever shown to the model inside a clearly quoted field.
    """

    source: str
    text: str


class NoticeFields(BaseModel):
    scheme_id: str = Field(pattern=r"^[a-z0-9_]{3,64}$")
    deadline: date
    received_date: date
    student_name: str = Field(min_length=2, max_length=80)
    student_ref: str = Field(pattern=r"^DEMO-STU-\d{4}$")


class Requirement(BaseModel):
    doc_key: str = Field(pattern=r"^[a-z_]{3,40}$")
    label: str
    must_be_valid_on_deadline: bool = False


class Requirements(BaseModel):
    scheme_name: str
    items: list[Requirement]


class ModelAction(BaseModel):
    """Schema-locked model output: a tool name + short reason. Arguments are
    built by code, never taken from the model."""

    tool: str
    reason: str = ""
    args: dict[str, Any] = {}


class Halted(Exception):
    """Raised when the kill switch is set or the session was revoked."""


class ToolError(Exception):
    """A tool could not do its job. The message is written for a normal person."""

    def __init__(self, user_message: str, kind: str = "other"):
        super().__init__(user_message)
        self.user_message = user_message
        self.kind = kind  # documents | notice | portal | rules | other


class PolicyDenied(Exception):
    def __init__(self, rule: str, reason: str):
        super().__init__(f"{rule}: {reason}")
        self.rule = rule
        self.reason = reason
