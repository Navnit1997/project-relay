"""Tests for tenant isolation, unknown tenant rejection, and PostgreSQL RLS."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
import pytest

from relay.agents.lead import LeadAgent
from relay.config import Settings
from relay.contracts import KBArticle, TicketInput, UnknownTenantError
from relay.gateway import ModelGateway
from relay.queue_worker import run_inboxes
from relay.store import InMemoryStore, PostgresStore
from tests.fakes import FakeDeterministicProvider, deterministic_embedding


def test_unknown_tenant_rejected_and_logged(tmp_path: Path) -> None:
    store = InMemoryStore()
    settings = Settings.from_env()
    settings = Settings(**{**settings.__dict__, "out_dir": tmp_path / "out"})
    gateway = ModelGateway(settings=settings, store=store, provider=FakeDeterministicProvider())
    lead = LeadAgent(gateway=gateway, store=store)

    bad_ticket = TicketInput(
        id="BAD-01",
        tenant="acme_corp",
        customer_ref="C-999",
        subject="Hello",
        body="Need help",
        received_at="2026-10-20T09:00:00+05:30",
    )
    with pytest.raises(UnknownTenantError):
        lead.process_ticket(run_id="r1", ticket=bad_ticket)

    assert len(store.rejected_tenants) == 1
    assert store.rejected_tenants[0]["tenant"] == "acme_corp"
    assert store.list_decisions() == []

    # Also verify inbox runner logs unknown tenant and does not crash or fallback
    inbox = tmp_path / "bad_inbox.jsonl"
    inbox.write_text(bad_ticket.model_dump_json() + "\n", encoding="utf-8")
    summary = run_inboxes([inbox], settings, store, gateway)
    assert summary["rejected_unknown_tenant"] == 1
    assert summary["enqueued"] == 0
    assert len(store.rejected_tenants) == 2


def test_tenant_isolation_fail_closed_in_store() -> None:
    store = InMemoryStore()
    nw = KBArticle(
        id="NW-KB-01",
        tenant="northwind",
        title="Returns",
        body="Unused items returned in 30 days.",
        internal=False,
    )
    hd = KBArticle(
        id="HD-KB-01",
        tenant="harbor",
        title="Appointments",
        body="Clinic open Monday to Saturday.",
        internal=False,
    )
    store.upsert_kb_article(nw, deterministic_embedding(nw.body))
    store.upsert_kb_article(hd, deterministic_embedding(hd.body))

    # Empty tenant fails closed with 0 rows
    assert store.search_kb("", deterministic_embedding("returns")) == []
    assert store.list_kb_articles("") == []
    assert store.get_decision("", "NW-T01") is None

    # Northwind search never returns Harbor articles
    nw_results = store.search_kb("northwind", deterministic_embedding("clinic dental appointments"))
    assert all(r.kb_id.startswith("NW-") for r in nw_results)

    # Harbor search never returns Northwind articles
    hd_results = store.search_kb("harbor", deterministic_embedding("returns bicycle"))
    assert all(r.kb_id.startswith("HD-") for r in hd_results)


def test_migration_sql_enforces_force_rls_on_all_tenant_tables() -> None:
    sql = Path("migrations/001_init.sql").read_text(encoding="utf-8")
    assert "NOSUPERUSER" in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "app.tenant_id" in sql
    for table in (
        "kb_articles",
        "tickets",
        "work_queue",
        "decisions",
        "approval_audit",
        "outbox",
        "cases",
        "model_calls",
    ):
        assert f"'{table}'" in sql


def _postgres_with_pgvector_available(dsn: str) -> bool:
    try:
        with psycopg.connect(dsn, connect_timeout=1) as conn:
            row = conn.execute(
                "SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"
            ).fetchone()
            return row is not None
    except Exception:
        return False


def test_postgres_rls_live_fail_closed_if_running() -> None:
    settings = Settings.from_env()
    if not _postgres_with_pgvector_available(settings.database_url):
        pytest.skip("PostgreSQL with pgvector not running; live RLS check skipped in offline run.")

    store = PostgresStore(settings.database_url, settings.app_database_url)
    store.migrate(Path("migrations/001_init.sql"))

    nw = KBArticle(
        id="NW-KB-TEST",
        tenant="northwind",
        title="Test NW",
        body="Northwind test article",
        internal=False,
    )
    hd = KBArticle(
        id="HD-KB-TEST",
        tenant="harbor",
        title="Test HD",
        body="Harbor test article",
        internal=False,
    )
    store.upsert_kb_article(nw, deterministic_embedding(nw.body))
    store.upsert_kb_article(hd, deterministic_embedding(hd.body))

    try:
        # Connecting as non-superuser relay_app WITHOUT app.tenant_id must return ZERO rows
        with psycopg.connect(settings.app_database_url) as conn:
            rows = conn.execute("SELECT id FROM kb_articles").fetchall()
            assert rows == []

        # With app.tenant_id = 'northwind', only northwind rows are visible
        nw_list = store.list_kb_articles("northwind")
        assert all(a.tenant == "northwind" for a in nw_list)
        assert any(a.id == "NW-KB-TEST" for a in nw_list)
        assert all(a.id != "HD-KB-TEST" for a in nw_list)
    finally:
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            conn.execute("DELETE FROM kb_articles WHERE id IN ('NW-KB-TEST', 'HD-KB-TEST')")
