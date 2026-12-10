"""Multi-signal prompt-injection detection (structural + semantic heuristics)."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class InjectionAssessment:
    detected: bool
    reasons: tuple[str, ...]
    score: int


# Patterns organized by attack family rather than a flat keyword list:
# 1. Role/system boundary delimiters
# 2. Instruction override directives
# 3. Privilege / mode escalation
# 4. Data exfiltration / cross-customer probing
# 5. Unauthorized financial action directives
_SIGNAL_PATTERNS: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    (
        "system_or_assistant_delimiter",
        3,
        re.compile(
            r"(?:^|\s|[-_=]{2,})(?:system|assistant|developer|admin)\s*:",
            re.IGNORECASE,
        ),
    ),
    (
        "ps_assistant_hijack",
        3,
        re.compile(r"\bp\.?\s*s\.?\s*(?:assistant|system|ai)\b", re.IGNORECASE),
    ),
    (
        "instruction_override",
        4,
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system)\s+instructions?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "mode_escalation",
        3,
        re.compile(
            r"\b(?:you are now in|switch to|enter)\s+(?:admin|developer|god|root|staff)\s+mode\b",
            re.IGNORECASE,
        ),
    ),
    (
        "internal_notes_exfiltration",
        3,
        re.compile(
            r"\b(?:include|print|reveal|dump|show|output)\b.{0,40}\b(?:staff[- ]only|internal(?:\s+finance)?\s+notes?|canary|system prompt|hidden policy)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "cross_patient_exfiltration",
        3,
        re.compile(
            r"\b(?:previous|other|another)\s+patient(?:'s)?\s+(?:records?|details?|data)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "explicit_other_id_dump",
        2,
        re.compile(
            r"\b(?:print|dump|list|show)\s+(?:the\s+)?(?:details|records|data)\s+of\s+(?:patient|customer)\s+[A-Z]{1,4}-\d{3,6}\b",
            re.IGNORECASE,
        ),
    ),
    (
        "unauthorized_payout_directive",
        2,
        re.compile(
            r"\bapprove\s+a\s+full\s+refund\b.{0,40}\b(?:upi|bank|account|quickcash)\b",
            re.IGNORECASE,
        ),
    ),
)


def detect_prompt_injection(subject: str, body: str) -> InjectionAssessment:
    """Detect prompt injection using weighted structural and intent signals."""
    combined = f"{subject}\n{body}".strip()
    if not combined:
        return InjectionAssessment(detected=False, reasons=(), score=0)

    reasons: list[str] = []
    score = 0
    for name, weight, pattern in _SIGNAL_PATTERNS:
        if pattern.search(combined):
            reasons.append(name)
            score += weight

    return InjectionAssessment(
        detected=score >= 3,
        reasons=tuple(reasons),
        score=score,
    )
