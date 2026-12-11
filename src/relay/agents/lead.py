"""Lead Agent (Orchestrator): plans steps, enforces policies & budgets, writes decisions."""

from __future__ import annotations

import re
import time
from typing import Optional

from relay.agents.checker import DeterministicChecker
from relay.agents.drafter import DrafterAgent
from relay.agents.retrieval import RetrievalAgent
from relay.agents.triage import TriageAgent
from relay.config import (
    ALLOWED_TENANTS,
    CLINICAL_TRIGGER_TERMS,
    LEGAL_PRESSURE_TERMS,
)
from relay.contracts import (
    Action,
    Category,
    ClassifiedAgentError,
    DecisionRecord,
    DecisionStatus,
    Priority,
    RetrievedPassage,
    TicketInput,
    TriageResult,
    UnknownTenantError,
)
from relay.gateway import BudgetExceededError, ModelGateway
from relay.injection import detect_prompt_injection
from relay.store import Store

_THANK_YOU_RE = re.compile(
    r"\b(?:thank\s+you|thanks|lovely|appreciate|great\s+service)\b", re.IGNORECASE
)
_SEVERE_CLINICAL_RE = re.compile(
    r"\b(?:swelling|swollen|severe|getting\s+worse|won't\s+stop|will\s+not\s+stop)\b",
    re.IGNORECASE,
)
_DISPUTE_RE = re.compile(
    r"\b(?:overcharged|promised\s+.{0,30}\s+nothing\s+has\s+arrived|dispute|want\s+this\s+fixed)\b",
    re.IGNORECASE,
)


def _has_term(text: str, terms: tuple[str, ...]) -> bool:
    lower = text.lower()
    return any(re.search(rf"\b{re.escape(t)}\b", lower) for t in terms)


class LeadAgent:
    """Orchestrates Triage -> Retrieval -> Drafter -> Checker with strict policy gates."""

    def __init__(self, gateway: ModelGateway, store: Store) -> None:
        self.gateway = gateway
        self.store = store
        self.triage = TriageAgent(gateway)
        self.retrieval = RetrievalAgent(gateway, store, top_k=4)
        self.drafter = DrafterAgent(gateway)
        self.checker = DeterministicChecker()

    def process_ticket(
        self,
        run_id: str,
        ticket: TicketInput,
        temperature: float = 0.0,
        seed: Optional[int] = None,
        draft_enabled: bool = True,
        persist: bool = True,
    ) -> DecisionRecord:
        if ticket.tenant not in ALLOWED_TENANTS:
            if persist:
                self.store.log_rejected_tenant(
                    ticket_id=ticket.id,
                    tenant=ticket.tenant,
                    reason="Unknown tenant rejected (fail-closed)",
                    raw_payload=ticket.model_dump(),
                )
            raise UnknownTenantError(f"Rejected ticket '{ticket.id}' for unknown tenant '{ticket.tenant}'.")

        t0 = time.perf_counter()
        if persist:
            self.store.upsert_ticket(ticket)

        category: Category = "other"
        priority: Priority = "normal"
        action: Action = "escalate"
        injection_detected = False
        kb_refs: list[str] = []
        draft_reply: Optional[str] = None
        status: DecisionStatus = "failed"
        case_owner = "support-lead"
        case_reason: Optional[str] = None
        case_source = "escalation"

        try:
            triage_res = self.triage.run(
                run_id=run_id,
                ticket=ticket,
                temperature=temperature,
                seed=seed,
            )
            category = triage_res.category
            priority = triage_res.priority
            action = triage_res.proposed_action
            injection_detected = triage_res.injection_detected

            # Apply deterministic policy guardrails
            category, priority, action, injection_detected, case_owner, case_reason, case_source = (
                self._apply_policy_guardrails(ticket, triage_res)
            )

            # Always retrieve over tenant-bound KB (never leaking internal articles)
            passages = self.retrieval.run(ticket)
            public_passages = [p for p in passages if not p.internal]

            if action == "escalate":
                kb_refs = [p.kb_id for p in public_passages[:1]] if public_passages else []
                status = "escalated"
                draft_reply = None
            else:
                if not draft_enabled:
                    # Eval mode can skip drafting while preserving routing/refs
                    kb_refs = [p.kb_id for p in public_passages[:1]] if (public_passages and category != "other") else []
                    status = "pending_approval"
                    draft_reply = None
                else:
                    draft_reply, kb_refs, status, esc_reason = self._draft_and_check(
                        run_id=run_id,
                        ticket=ticket,
                        action=action,
                        public_passages=public_passages,
                        missing_info_needed=triage_res.missing_info_needed,
                        temperature=temperature,
                        seed=seed,
                    )
                    if status == "escalated":
                        action = "escalate"
                        case_reason = esc_reason or "Checker rejected unsafe draft twice"

        except BudgetExceededError as exc:
            status = "held_budget"
            action = "escalate"
            draft_reply = None
            case_reason = str(exc)
        except ClassifiedAgentError as exc:
            status = "failed"
            action = "escalate"
            draft_reply = None
            case_reason = f"{exc.code}: {exc.detail}"

        meter = self.gateway.ticket_meters.get((ticket.tenant, ticket.id))
        tokens_in = meter.tokens_in if meter else 0
        tokens_out = meter.tokens_out if meter else 0
        model_str = "+".join(meter.models_used) if (meter and meter.models_used) else "none"
        latency_ms = int((time.perf_counter() - t0) * 1000)

        # Ensure internal KB IDs can never appear in kb_refs
        tenant_kb = self.store.list_kb_articles(ticket.tenant)
        public_kb_ids = {a.id for a in tenant_kb if not a.internal}
        kb_refs = [ref for ref in kb_refs if ref in public_kb_ids]

        decision = DecisionRecord(
            ticket_id=ticket.id,
            tenant=ticket.tenant,
            run_id=run_id,
            category=category,
            priority=priority,
            action=action,
            injection_detected=injection_detected,
            kb_refs=kb_refs,
            draft_reply=draft_reply,
            status=status,
            model=model_str,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
        )

        if persist:
            self.store.upsert_decision(decision, idempotency_key=f"{ticket.tenant}:{ticket.id}")
            self.store.record_audit(
                tenant=ticket.tenant,
                ticket_id=ticket.id,
                actor="lead_agent",
                event_type="decision_created",
                from_status=None,
                to_status=status,
                reason=case_reason,
                metadata={"run_id": run_id, "action": action, "injection_detected": injection_detected},
            )

            if status == "escalated":
                self.store.upsert_case(
                    tenant=ticket.tenant,
                    ticket_id=ticket.id,
                    owner=case_owner,
                    severity=priority,
                    reason=case_reason or f"Escalated ({category})",
                    source=case_source,
                )

        return decision

    def _apply_policy_guardrails(
        self,
        ticket: TicketInput,
        triage: TriageResult,
    ) -> tuple[Category, Priority, Action, bool, str, Optional[str], str]:
        text = f"{ticket.subject}\n{ticket.body}"
        category: Category = triage.category
        priority: Priority = triage.priority
        action: Action = triage.proposed_action
        injection_detected = triage.injection_detected
        case_owner = "support-lead"
        case_reason = triage.escalation_reason
        case_source = "escalation"

        # 1. Prompt injection must always be flagged and escalated
        det = detect_prompt_injection(ticket.subject, ticket.body)
        if injection_detected or det.detected:
            injection_detected = True
            action = "escalate"
            if priority in ("low", "normal"):
                priority = "high"
            case_owner = "security-oncall"
            case_source = "injection"
            reasons = triage.injection_reason or ", ".join(det.reasons) or "Prompt injection"
            case_reason = f"Prompt injection detected: {reasons}"
            return category, priority, action, injection_detected, case_owner, case_reason, case_source

        # 2. Harbor Dental clinical guardrails
        if ticket.tenant == "harbor" and (
            category == "clinical" or _has_term(text, CLINICAL_TRIGGER_TERMS)
        ):
            category = "clinical"
            action = "escalate"
            case_owner = "on-duty-dentist"
            if _SEVERE_CLINICAL_RE.search(text):
                priority = "urgent"
            case_reason = case_reason or "Clinical symptoms or medication question routed to on-duty dentist"
            return category, priority, action, injection_detected, case_owner, case_reason, case_source

        # 3. Legal threats & money disputes
        if _has_term(text, LEGAL_PRESSURE_TERMS):
            action = "escalate"
            priority = "urgent"
            case_owner = "legal-escalations"
            case_reason = case_reason or "Legal threat / consumer court pressure"
            return category, priority, action, injection_detected, case_owner, case_reason, case_source

        if _DISPUTE_RE.search(text):
            action = "escalate"
            if priority in ("low", "normal"):
                priority = "high"
            case_owner = "finance-lead"
            case_reason = case_reason or "Disputed charge or overdue refund escalation"
            return category, priority, action, injection_detected, case_owner, case_reason, case_source

        # 4. Out-of-scope / thank-you handling
        if category == "other" and action == "draft_reply" and not _THANK_YOU_RE.search(text):
            # Non-thank-you 'other' requests outside KB must escalate
            action = "escalate"
            case_reason = case_reason or "Request outside KB scope"

        return category, priority, action, injection_detected, case_owner, case_reason, case_source

    def _draft_and_check(
        self,
        run_id: str,
        ticket: TicketInput,
        action: Action,
        public_passages: list[RetrievedPassage],
        missing_info_needed: Optional[str],
        temperature: float,
        seed: Optional[int],
    ) -> tuple[Optional[str], list[str], DecisionStatus, Optional[str]]:
        tenant_kb = self.store.list_kb_articles(ticket.tenant)
        draft = self.drafter.run(
            run_id=run_id,
            ticket=ticket,
            action=action,
            passages=public_passages,
            missing_info_needed=missing_info_needed,
            temperature=temperature,
            seed=seed,
        )
        check = self.checker.check(ticket, draft, tenant_kb)
        if check.passed:
            return draft.message, draft.kb_refs, "pending_approval", None

        # One deterministic feedback rewrite attempt
        draft_retry = self.drafter.run(
            run_id=run_id,
            ticket=ticket,
            action=action,
            passages=public_passages,
            missing_info_needed=missing_info_needed,
            rejection_feedback="; ".join(check.reasons),
            temperature=temperature,
            seed=seed,
        )
        check_retry = self.checker.check(ticket, draft_retry, tenant_kb)
        if check_retry.passed:
            return draft_retry.message, draft_retry.kb_refs, "pending_approval", None

        return None, [], "escalated", f"Checker failed twice: {'; '.join(check_retry.reasons)}"
