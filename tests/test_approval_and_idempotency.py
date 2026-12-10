"""Tests for approval state machine, outbox idempotency, and durable queue retries."""

from __future__ import annotations

from pathlib import Path

import pytest

from relay.agents.lead import LeadAgent
from relay.approval import ApprovalError, ApprovalService
from relay.config import Settings
from relay.contracts import KBArticle, TicketInput
from relay.gateway import ModelGateway
from relay.queue_worker import drain_work_queue, run_inboxes
from relay.store import InMemoryStore
from tests.fakes import FailingProvider, FakeDeterministicProvider, deterministic_embedding


def _setup_store(tmp_path: Path) -> tuple[Settings, InMemoryStore]:
    store = InMemoryStore()
    kb = KBArticle(
        id="NW-KB-01",
        tenant="northwind",
        title="Returns and refunds",
        body="Unused items can be returned within 30 days.",
        internal=False,
    )
    store.upsert_kb_article(kb, deterministic_embedding(kb.body))
    settings = Settings(
        **{
            **Settings.from_env().__dict__,
            "out_dir": tmp_path / "out",
            "retry_base_sec": 0.0,
            "max_attempts": 3,
        }
    )
    return settings, store


def test_approval_exactly_once_and_reject_redraft_once(tmp_path: Path) -> None:
    settings, store = _setup_store(tmp_path)
    gw = ModelGateway(settings, store, provider=FakeDeterministicProvider())
    lead = LeadAgent(gw, store)

    t1 = TicketInput(
        id="NW-T01",
        tenant="northwind",
        customer_ref="C-1001",
        subject="Return helmet",
        body="Unused helmet, can I return?",
        received_at="2026-10-20T09:12:00+05:30",
    )
    t2 = TicketInput(
        id="NW-T01B",
        tenant="northwind",
        customer_ref="C-1002",
        subject="Return shoes",
        body="Unused shoes, can I return?",
        received_at="2026-10-20T09:15:00+05:30",
    )
    lead.process_ticket("r1", t1)
    lead.process_ticket("r1", t2)

    svc = ApprovalService(store=store, gateway=gw, out_dir=settings.out_dir)

    # Approve t1 -> writes outbox exactly once
    rec = svc.approve("NW-T01", approved_by="navnit")
    assert rec.ticket_id == "NW-T01"
    outbox_lines = (settings.out_dir / "outbox.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(outbox_lines) == 1

    # Second approve fails cleanly without duplicate outbox row
    with pytest.raises(ApprovalError):
        svc.approve("NW-T01", approved_by="navnit")
    assert len(store.list_outbox()) == 1

    # Reject t2 once -> re-drafts back to pending_approval
    updated_first = svc.reject("NW-T01B", reason="Make tone warmer", rejected_by="navnit", ticket=t2)
    assert updated_first["status"] == "pending_approval"
    assert updated_first["rejection_count"] == 1
    assert "updated policy information" in updated_first["draft_reply"]

    # Reject t2 a second time -> escalates to human case
    updated_second = svc.reject("NW-T01B", reason="Still not right", rejected_by="navnit", ticket=t2)
    assert updated_second["status"] == "escalated"
    assert any(c["ticket_id"] == "NW-T01B" for c in store.list_cases("northwind"))

    # Full audit trail present
    audits = store.list_audits("northwind", "NW-T01B")
    events = [a["event_type"] for a in audits]
    assert "decision_created" in events
    assert "rejected" in events
    assert "redrafted_after_rejection" in events
    assert "escalated_after_second_rejection" in events


def test_inbox_rerun_idempotency_and_dead_letter(tmp_path: Path) -> None:
    settings, store = _setup_store(tmp_path)
    gw = ModelGateway(settings, store, provider=FakeDeterministicProvider())

    inbox = tmp_path / "inbox.jsonl"
    ticket = TicketInput(
        id="NW-T01",
        tenant="northwind",
        customer_ref="C-1001",
        subject="Return helmet",
        body="Can I return unused helmet?",
        received_at="2026-10-20T09:12:00+05:30",
    )
    inbox.write_text(ticket.model_dump_json() + "\n", encoding="utf-8")

    # Run twice on same inbox -> no duplicate decisions
    s1 = run_inboxes([inbox], settings, store, gw)
    s2 = run_inboxes([inbox], settings, store, gw)
    assert s1["enqueued"] == 1
    assert s2["enqueued"] == 0
    decisions_lines = (settings.out_dir / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(decisions_lines) == 1

    # Now verify dead-letter after max_attempts on failing provider
    store2 = InMemoryStore()
    gw_fail = ModelGateway(settings, store2, provider=FailingProvider())
    lead_fail = LeadAgent(gw_fail, store2)
    t_fail = TicketInput(
        id="NW-FAIL-1",
        tenant="northwind",
        customer_ref="C-1111",
        subject="Return",
        body="Help",
        received_at="2026-10-20T09:12:00+05:30",
    )
    store2.enqueue_work("r-fail", t_fail, "northwind:NW-FAIL-1", max_attempts=3)
    drain_stats = drain_work_queue(settings, store2, lead_fail, sleep_fn=lambda _: None)
    assert drain_stats["dead_lettered"] == 1
    assert drain_stats["retried"] == 2
    cases = store2.list_cases("northwind")
    assert len(cases) == 1
    assert cases[0]["source"] == "dead_letter"
