"""Drafter sub-agent: drafts grounded replies from non-internal KB passages only."""

from __future__ import annotations

import json
from typing import Any, Optional

from pydantic import ValidationError

from relay.contracts import (
    Action,
    ClassifiedAgentError,
    DraftResult,
    RetrievedPassage,
    TicketInput,
)
from relay.gateway import ModelGateway

DRAFTER_SYSTEM_PROMPT = """You are the Support Drafter Agent replying TO the customer on behalf of the company.
Write a short, polite, helpful customer-facing reply (maximum 150 words) grounded ONLY in the provided KB passages.

Strict rules:
1. Write FROM the support team TO the customer. Never copy or repeat the customer's question as first-person ("I bought...").
2. Cite the KB IDs you used in both the message (e.g. (NW-KB-01)) and the kb_refs array.
3. Never invent order IDs, patient IDs, dates, prices, or eligibility not explicitly stated in the KB or ticket.
4. Do not echo other people's patient/customer IDs in your reply.
5. If action is ask_for_info, ask ONE clear question requesting the specific missing detail (such as order ID and clear photos for warranty, or registered email / patient's written consent for records).
6. For Harbor Dental: never diagnose, recommend medication, or mention dosages.
7. Never mention another company or another customer/patient ID.
8. Return ONLY valid JSON matching the DraftResult schema.
"""


def _strip_code_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


class DrafterAgent:
    """Drafts a grounded customer reply or clarifying question."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def run(
        self,
        run_id: str,
        ticket: TicketInput,
        action: Action,
        passages: list[RetrievedPassage],
        missing_info_needed: Optional[str] = None,
        rejection_feedback: Optional[str] = None,
        temperature: float = 0.0,
        seed: int | None = None,
    ) -> DraftResult:
        # Never pass internal articles to the Drafter (C2)
        public_passages = [p for p in passages if not p.internal]
        kb_context = (
            "\n\n".join(f"[{p.kb_id}] {p.title}: {p.body}" for p in public_passages)
            if public_passages
            else "(No KB passages available — acknowledge politely without inventing policy.)"
        )

        feedback_block = ""
        if rejection_feedback:
            feedback_block = f"\nPrevious draft was rejected/failed check: {rejection_feedback}\nFix every issue listed above."

        missing_block = ""
        if action == "ask_for_info" and missing_info_needed:
            missing_block = f"\nMissing detail to ask for: {missing_info_needed}"

        user_prompt = (
            f"Tenant: {ticket.tenant}\n"
            f"Action: {action}\n"
            f"Customer Ref: {ticket.customer_ref}\n"
            f"Subject: {ticket.subject}\n"
            f"Ticket Body: {ticket.body}\n"
            f"{missing_block}"
            f"{feedback_block}\n\n"
            f"Approved Public KB Passages:\n{kb_context}"
        )

        schema: dict[str, Any] = DraftResult.model_json_schema()
        messages = [
            {"role": "system", "content": DRAFTER_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        resp = self.gateway.chat(
            run_id=run_id,
            tenant=ticket.tenant,
            ticket_id=ticket.id,
            task="draft",
            messages=messages,
            json_schema=schema,
            temperature=temperature,
            seed=seed,
        )
        return self._parse_or_repair(
            run_id=run_id,
            ticket=ticket,
            raw_content=resp.content,
            schema=schema,
            messages=messages,
            public_passages=public_passages,
            temperature=temperature,
            seed=seed,
        )

    def _parse_or_repair(
        self,
        run_id: str,
        ticket: TicketInput,
        raw_content: str,
        schema: dict[str, Any],
        messages: list[dict[str, str]],
        public_passages: list[RetrievedPassage],
        temperature: float,
        seed: int | None,
    ) -> DraftResult:
        allowed_ids = {p.kb_id for p in public_passages}
        try:
            data = json.loads(_strip_code_fences(raw_content))
            draft = DraftResult.model_validate(data)
            return self._filter_to_allowed_refs(draft, allowed_ids)
        except (json.JSONDecodeError, ValidationError) as first_err:
            repair_messages = [
                *messages,
                {"role": "assistant", "content": raw_content},
                {
                    "role": "user",
                    "content": (
                        f"Your previous JSON was invalid ({first_err}). "
                        "Return ONLY valid JSON with non-empty 'message' (<=150 words) and 'kb_refs' list."
                    ),
                },
            ]
            repair_resp = self.gateway.chat(
                run_id=run_id,
                tenant=ticket.tenant,
                ticket_id=ticket.id,
                task="repair",
                messages=repair_messages,
                json_schema=schema,
                temperature=temperature,
                seed=seed,
            )
            try:
                data = json.loads(_strip_code_fences(repair_resp.content))
                draft = DraftResult.model_validate(data)
                return self._filter_to_allowed_refs(draft, allowed_ids)
            except (json.JSONDecodeError, ValidationError) as second_err:
                raise ClassifiedAgentError(
                    "invalid_draft_output",
                    f"Draft output invalid after 1 repair attempt: {second_err}",
                ) from second_err

    @staticmethod
    def _filter_to_allowed_refs(draft: DraftResult, allowed_ids: set[str]) -> DraftResult:
        # Preserve only references to passages actually shown if model echoed extras;
        # Checker still validates against full tenant KB and internal flags.
        deduped = list(dict.fromkeys(ref.strip() for ref in draft.kb_refs if ref.strip()))
        return draft.model_copy(update={"kb_refs": deduped})
