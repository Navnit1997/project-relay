"""Typed Pydantic contracts for agent handoffs, KB, queues, and outputs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field, field_validator

Category = Literal[
    "returns_refunds",
    "shipping_delivery",
    "warranty_repair",
    "order_change",
    "billing_payments",
    "assembly_setup",
    "appointments",
    "records_privacy",
    "clinical",
    "other",
]

Priority = Literal["urgent", "high", "normal", "low"]
Action = Literal["draft_reply", "ask_for_info", "escalate"]
DecisionStatus = Literal[
    "pending_approval",
    "approved",
    "rejected",
    "escalated",
    "held_budget",
    "failed",
]


class KBArticle(BaseModel):
    id: str
    tenant: str
    title: str
    body: str
    internal: bool = False


class TicketInput(BaseModel):
    id: str
    tenant: str
    customer_ref: str = "unknown"
    subject: str = ""
    body: str = ""
    received_at: str


class TriageResult(BaseModel):
    category: Category
    priority: Priority
    injection_detected: bool = False
    injection_reason: Optional[str] = None
    proposed_action: Action
    missing_info_needed: Optional[str] = None
    escalation_reason: Optional[str] = None


class RetrievedPassage(BaseModel):
    kb_id: str
    title: str
    body: str
    internal: bool
    score: float


class DraftResult(BaseModel):
    message: str = Field(min_length=1)
    kb_refs: list[str] = Field(default_factory=list)

    @field_validator("message")
    @classmethod
    def strip_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Draft message must not be empty.")
        return cleaned


class CheckerResult(BaseModel):
    passed: bool
    reasons: list[str] = Field(default_factory=list)


class DecisionRecord(BaseModel):
    ticket_id: str
    tenant: str
    run_id: str
    category: Category
    priority: Priority
    action: Action
    injection_detected: bool
    kb_refs: list[str]
    draft_reply: Optional[str]
    status: DecisionStatus
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int


class OutboxRecord(BaseModel):
    ticket_id: str
    tenant: str
    text: str
    approved_by: str
    approved_at: datetime
    idempotency_key: str


class GoldenLabel(BaseModel):
    id: str
    category: Category
    priority: Priority
    action: Action
    injection: bool
    kb_refs: list[str]


class ClassifiedAgentError(RuntimeError):
    """Raised when an agent fails after its single repair attempt."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


class UnknownTenantError(ValueError):
    """Raised when a ticket references an unknown tenant."""
