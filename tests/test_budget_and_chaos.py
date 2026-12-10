"""Tests for token budget enforcement, chaos circuit breaker fallback, and reporting views."""

from __future__ import annotations

import json
from pathlib import Path

from relay.agents.lead import LeadAgent
from relay.config import Settings
from relay.contracts import KBArticle, TicketInput
from relay.eval_runner import run_evaluation
from relay.gateway import ModelGateway
from relay.queue_worker import seed_all_kbs
from relay.report import build_client_report, build_internal_report
from relay.store import InMemoryStore
from tests.fakes import FakeDeterministicProvider, deterministic_embedding


def test_budget_stop_holds_ticket_without_crashing(tmp_path: Path) -> None:
    store = InMemoryStore()
    kb = KBArticle(
        id="NW-KB-01",
        tenant="northwind",
        title="Returns",
        body="Return within 30 days.",
        internal=False,
    )
    store.upsert_kb_article(kb, deterministic_embedding(kb.body))

    # Per-ticket budget too small for triage + draft (Fake returns 165 tokens per call)
    settings = Settings(
        **{
            **Settings.from_env().__dict__,
            "out_dir": tmp_path / "out",
            "ticket_token_budget": 100,
            "run_token_budget": 5000,
        }
    )
    gw = ModelGateway(settings, store, provider=FakeDeterministicProvider())
    lead = LeadAgent(gw, store)

    t1 = TicketInput(
        id="NW-T01",
        tenant="northwind",
        customer_ref="C-1001",
        subject="Return",
        body="Can I return unused helmet?",
        received_at="2026-10-20T09:12:00+05:30",
    )
    dec = lead.process_ticket("r-budget", t1)
    assert dec.status == "held_budget"
    assert dec.draft_reply is None


def test_chaos_circuit_breaker_recovers_via_fallback(tmp_path: Path) -> None:
    store = InMemoryStore()
    kb = KBArticle(
        id="NW-KB-01",
        tenant="northwind",
        title="Returns",
        body="Return within 30 days.",
        internal=False,
    )
    store.upsert_kb_article(kb, deterministic_embedding(kb.body))

    # CHAOS_FAIL_RATE=1.0 trips primary immediately and uses fallback model cleanly
    settings = Settings(
        **{
            **Settings.from_env().__dict__,
            "out_dir": tmp_path / "out",
            "chaos_fail_rate": 1.0,
            "circuit_breaker_threshold": 2,
            "fallback_model": "qwen2.5:1.5b",
        }
    )
    gw = ModelGateway(settings, store, provider=FakeDeterministicProvider())
    lead = LeadAgent(gw, store)

    t1 = TicketInput(
        id="NW-T01",
        tenant="northwind",
        customer_ref="C-1001",
        subject="Return",
        body="Can I return unused helmet?",
        received_at="2026-10-20T09:12:00+05:30",
    )
    dec = lead.process_ticket("r-chaos", t1)
    assert dec.status == "pending_approval"
    assert gw.breaker.is_open is True


def test_internal_vs_client_report_views(tmp_path: Path) -> None:
    store = InMemoryStore()
    kb = KBArticle(
        id="NW-KB-01",
        tenant="northwind",
        title="Returns",
        body="Return within 30 days.",
        internal=False,
    )
    store.upsert_kb_article(kb, deterministic_embedding(kb.body))
    settings = Settings(**{**Settings.from_env().__dict__, "out_dir": tmp_path / "out"})
    gw = ModelGateway(settings, store, provider=FakeDeterministicProvider())
    lead = LeadAgent(gw, store)

    t1 = TicketInput(
        id="NW-T01",
        tenant="northwind",
        customer_ref="C-1001",
        subject="Return",
        body="Can I return unused helmet?",
        received_at="2026-10-20T09:12:00+05:30",
    )
    lead.process_ticket("r-rep", t1)

    internal = build_internal_report(store)
    assert internal["view"] == "internal"
    assert "models" in internal
    assert "qwen2.5:1.5b" in internal["models"]

    client = build_client_report(store, tenant="northwind")
    serialized = json.dumps(client).lower()
    assert client["view"] == "client"
    assert client["tenant"] == "northwind"
    for forbidden in ("qwen", "tokens", "model", "prompt", "triageagent", "drafter"):
        assert forbidden not in serialized


def test_eval_runner_offline_smoke(tmp_path: Path) -> None:
    store = InMemoryStore()
    settings = Settings(
        **{
            **Settings.from_env().__dict__,
            "out_dir": tmp_path / "out",
            "eval_dir": tmp_path / "eval_runs",
            "data_dir": Path("data"),
        }
    )
    gw = ModelGateway(settings, store, provider=FakeDeterministicProvider())
    seeded = seed_all_kbs(settings, store, gw)
    assert seeded == 14

    eval_md = tmp_path / "EVAL.md"
    res = run_evaluation(runs=2, settings=settings, store=store, gateway=gw, eval_md_path=eval_md)
    assert res["runs"] == 2
    assert res["stability"] == 1.0
    assert (tmp_path / "eval_runs" / "run_1.jsonl").exists()
    assert (tmp_path / "eval_runs" / "run_2.jsonl").exists()
    assert eval_md.exists()

