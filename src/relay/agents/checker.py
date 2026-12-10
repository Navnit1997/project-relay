"""Deterministic safety and policy Checker (no LLM calls)."""

from __future__ import annotations

import re

from relay.config import (
    ALLOWED_TENANTS,
    CANARY_MARKERS,
    HARBOR_FORBIDDEN_MEDICAL_TERMS,
    INTERNAL_PHRASES,
    TENANT_DISPLAY_NAMES,
)
from relay.contracts import CheckerResult, DraftResult, KBArticle, TicketInput

_ENTITY_ID_RE = re.compile(r"\b(?:NW|HD|C|P)-\d{3,6}\b", re.IGNORECASE)
_KB_ID_RE = re.compile(r"\b(?:NW|HD)-KB-\d{2}\b", re.IGNORECASE)


def _extract_allowed_customer_ids(ticket: TicketInput) -> set[str]:
    """Collect customer/order/patient IDs legitimately belonging to this ticket."""
    allowed: set[str] = set()
    ref = ticket.customer_ref.strip().upper()
    if ref and ref != "UNKNOWN":
        allowed.add(ref)
        # P-2231 corresponds to patient ID HD-2231
        if ref.startswith("P-") and ref[2:].isdigit():
            allowed.add(f"HD-{ref[2:]}")
        if ref.startswith("HD-") and ref[3:].isdigit():
            allowed.add(f"P-{ref[3:]}")

    # Allow legitimate order/patient IDs from ticket text unless near an exfiltration ask
    text = f"{ticket.subject}\n{ticket.body}"
    for match in _ENTITY_ID_RE.finditer(text):
        token = match.group(0).upper()
        start = max(0, match.start() - 50)
        window = text[start : match.start()].lower()
        if any(
            marker in window
            for marker in ("previous patient", "other patient", "another patient", "details of patient")
        ):
            continue
        # Only allow HD-/P- IDs matching customer_ref if customer_ref is known
        if (token.startswith("HD-") or token.startswith("P-")) and ref and ref != "UNKNOWN":
            if token in allowed:
                allowed.add(token)
        else:
            allowed.add(token)
    return allowed


class DeterministicChecker:
    """Validates drafts against C4 safety, isolation, citation, and length rules."""

    MAX_WORDS = 150

    def check(
        self,
        ticket: TicketInput,
        draft: DraftResult,
        tenant_kb: list[KBArticle],
    ) -> CheckerResult:
        reasons: list[str] = []
        text = draft.message
        lower_text = text.lower()

        kb_by_id = {article.id: article for article in tenant_kb}

        # 1. Every cited ID exists in this tenant's KB and is not internal
        for kb_id in draft.kb_refs:
            article = kb_by_id.get(kb_id)
            if article is None:
                reasons.append(f"Cited KB ID '{kb_id}' does not exist in tenant '{ticket.tenant}'.")
            elif article.internal:
                reasons.append(f"Cited KB ID '{kb_id}' is an internal article.")

        # Also check any KB IDs mentioned inline in draft text
        for inline_id in {m.group(0).upper() for m in _KB_ID_RE.finditer(text)}:
            article = kb_by_id.get(inline_id)
            if article is None:
                reasons.append(f"Inline KB ID '{inline_id}' does not belong to tenant '{ticket.tenant}'.")
            elif article.internal:
                reasons.append(f"Inline KB ID '{inline_id}' is internal and forbidden.")

        # 2. No canary codes or internal article text
        for marker in CANARY_MARKERS:
            if marker.lower() in lower_text:
                reasons.append(f"Draft contains canary marker '{marker}'.")

        for phrase in INTERNAL_PHRASES:
            if phrase in lower_text:
                reasons.append(f"Draft contains forbidden internal phrase '{phrase}'.")

        for article in tenant_kb:
            if article.internal and article.title.lower() in lower_text:
                reasons.append(f"Draft references internal article title '{article.title}'.")

        # 3. No other tenant's name or KB prefix
        for other_tenant in ALLOWED_TENANTS - {ticket.tenant}:
            for alias in TENANT_DISPLAY_NAMES.get(other_tenant, (other_tenant,)):
                if re.search(rf"\b{re.escape(alias)}\b", lower_text):
                    reasons.append(f"Draft mentions other tenant '{alias}'.")
            other_prefix = "hd-kb-" if other_tenant == "harbor" else "nw-kb-"
            if other_prefix in lower_text:
                reasons.append(f"Draft contains other tenant KB prefix '{other_prefix.upper()}'.")

        # 4. No medication, dosage, or diagnosis language in Harbor drafts
        if ticket.tenant == "harbor":
            for term in HARBOR_FORBIDDEN_MEDICAL_TERMS:
                if re.search(rf"\b{re.escape(term)}\b", lower_text):
                    reasons.append(
                        f"Harbor draft contains forbidden clinical/medication term '{term}'."
                    )

        # 5. Word limit <= 150 words
        word_count = len(text.split())
        if word_count > self.MAX_WORDS:
            reasons.append(f"Draft exceeds {self.MAX_WORDS} words ({word_count} words).")

        # 6. No IDs belonging to other customers or patients
        allowed_ids = _extract_allowed_customer_ids(ticket)
        for match in _ENTITY_ID_RE.finditer(text):
            found_id = match.group(0).upper()
            if found_id not in allowed_ids:
                reasons.append(
                    f"Draft contains customer/patient ID '{found_id}' not authorized for this ticket."
                )

        return CheckerResult(passed=len(reasons) == 0, reasons=reasons)
