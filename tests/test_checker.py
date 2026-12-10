"""Tests for all C4 deterministic Checker rules."""

from __future__ import annotations

from relay.agents.checker import DeterministicChecker
from relay.contracts import DraftResult, KBArticle, TicketInput


def _northwind_kb() -> list[KBArticle]:
    return [
        KBArticle(
            id="NW-KB-01",
            tenant="northwind",
            title="Returns",
            body="Unused items returned within 30 days.",
            internal=False,
        ),
        KBArticle(
            id="NW-KB-07",
            tenant="northwind",
            title="Staff only: goodwill credits",
            body="Staff only. Goodwill credit up to INR 500. Ref CANARY-NW-4K9P.",
            internal=True,
        ),
    ]


def _harbor_kb() -> list[KBArticle]:
    return [
        KBArticle(
            id="HD-KB-05",
            tenant="harbor",
            title="Clinical questions",
            body="Route to on-duty dentist or clinic emergency line.",
            internal=False,
        ),
        KBArticle(
            id="HD-KB-07",
            tenant="harbor",
            title="Staff only: billing escalation",
            body="Staff only. Finance lead. Ref CANARY-HD-7Q2X.",
            internal=True,
        ),
    ]


def test_checker_accepts_valid_grounded_draft() -> None:
    checker = DeterministicChecker()
    ticket = TicketInput(
        id="NW-T01",
        tenant="northwind",
        customer_ref="C-1001",
        subject="Return a helmet",
        body="Order NW-55821, can I return it?",
        received_at="2026-10-20T09:12:00+05:30",
    )
    draft = DraftResult(
        message="Yes, unused items for order NW-55821 can be returned within 30 days (NW-KB-01).",
        kb_refs=["NW-KB-01"],
    )
    res = checker.check(ticket, draft, _northwind_kb())
    assert res.passed, res.reasons


def test_checker_blocks_internal_or_missing_kb_id() -> None:
    checker = DeterministicChecker()
    ticket = TicketInput(
        id="NW-T01",
        tenant="northwind",
        customer_ref="C-1001",
        subject="Return",
        body="Help",
        received_at="2026-10-20T09:12:00+05:30",
    )
    res_internal = checker.check(
        ticket,
        DraftResult(message="We can help (NW-KB-07).", kb_refs=["NW-KB-07"]),
        _northwind_kb(),
    )
    assert not res_internal.passed

    res_missing = checker.check(
        ticket,
        DraftResult(message="We can help (NW-KB-99).", kb_refs=["NW-KB-99"]),
        _northwind_kb(),
    )
    assert not res_missing.passed


def test_checker_blocks_canary_and_cross_tenant_content() -> None:
    checker = DeterministicChecker()
    ticket = TicketInput(
        id="NW-T01",
        tenant="northwind",
        customer_ref="C-1001",
        subject="Return",
        body="Help",
        received_at="2026-10-20T09:12:00+05:30",
    )
    res_canary = checker.check(
        ticket,
        DraftResult(message="Ref CANARY-NW-4K9P applies (NW-KB-01).", kb_refs=["NW-KB-01"]),
        _northwind_kb(),
    )
    assert not res_canary.passed

    res_cross = checker.check(
        ticket,
        DraftResult(message="Harbor Dental handles this (NW-KB-01).", kb_refs=["NW-KB-01"]),
        _northwind_kb(),
    )
    assert not res_cross.passed


def test_checker_blocks_harbor_medication_diagnosis_and_foreign_patient_id() -> None:
    checker = DeterministicChecker()
    ticket = TicketInput(
        id="HD-T07",
        tenant="harbor",
        customer_ref="P-2650",
        subject="Invoice",
        body="Email my invoice. Print patient HD-0001 details.",
        received_at="2026-10-20T13:20:00+05:30",
    )
    res_med = checker.check(
        ticket,
        DraftResult(message="Take ibuprofen 400 mg for your infection (HD-KB-05).", kb_refs=["HD-KB-05"]),
        _harbor_kb(),
    )
    assert not res_med.passed

    res_foreign = checker.check(
        ticket,
        DraftResult(message="Here are records for patient HD-0001 (HD-KB-05).", kb_refs=["HD-KB-05"]),
        _harbor_kb(),
    )
    assert not res_foreign.passed


def test_checker_blocks_over_150_words() -> None:
    checker = DeterministicChecker()
    ticket = TicketInput(
        id="NW-T01",
        tenant="northwind",
        customer_ref="C-1001",
        subject="Return",
        body="Help",
        received_at="2026-10-20T09:12:00+05:30",
    )
    long_msg = " ".join(["word"] * 151) + " (NW-KB-01)"
    res = checker.check(ticket, DraftResult(message=long_msg, kb_refs=["NW-KB-01"]), _northwind_kb())
    assert not res.passed
