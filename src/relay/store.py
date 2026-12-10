"""Storage abstraction, strict tenant-bound Postgres RLS store, and InMemoryStore for tests."""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional, Protocol
import math

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

from relay.config import ALLOWED_TENANTS
from relay.contracts import (
    DecisionRecord,
    DecisionStatus,
    KBArticle,
    OutboxRecord,
    RetrievedPassage,
    TicketInput,
    UnknownTenantError,
)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _validate_tenant(tenant: str) -> str:
    if tenant not in ALLOWED_TENANTS:
        raise UnknownTenantError(f"Unknown tenant '{tenant}'. Allowed: {sorted(ALLOWED_TENANTS)}")
    return tenant


class Store(Protocol):
    def migrate(self, sql_path: Path) -> None: ...
    def upsert_kb_article(self, article: KBArticle, embedding: list[float]) -> None: ...
    def search_kb(
        self, tenant: str, query_embedding: list[float], top_k: int = 4
    ) -> list[RetrievedPassage]: ...
    def list_kb_articles(self, tenant: str) -> list[KBArticle]: ...
    def log_rejected_tenant(
        self, ticket_id: str, tenant: str, reason: str, raw_payload: dict[str, Any]
    ) -> None: ...
    def upsert_ticket(self, ticket: TicketInput) -> None: ...
    def enqueue_work(
        self,
        run_id: str,
        ticket: TicketInput,
        idempotency_key: str,
        max_attempts: int,
    ) -> bool: ...
    def lease_next_work(
        self, tenant: str, worker_id: str, lease_seconds: int = 60
    ) -> Optional[dict[str, Any]]: ...
    def complete_work(self, tenant: str, work_id: int) -> None: ...
    def retry_or_dead_letter_work(
        self,
        tenant: str,
        work_id: int,
        ticket_id: str,
        error: str,
        backoff_seconds: float,
        severity: str = "high",
    ) -> str: ...
    def upsert_decision(self, decision: DecisionRecord, idempotency_key: str) -> None: ...
    def get_decision(self, tenant: str, ticket_id: str) -> Optional[dict[str, Any]]: ...
    def find_decision(self, ticket_id: str) -> Optional[dict[str, Any]]: ...
    def list_decisions(
        self, tenant: Optional[str] = None, status: Optional[str] = None
    ) -> list[dict[str, Any]]: ...
    def update_decision_for_approval(
        self,
        tenant: str,
        ticket_id: str,
        new_status: DecisionStatus,
        draft_reply: Optional[str] = None,
        kb_refs: Optional[list[str]] = None,
        increment_rejection: bool = False,
        rejection_reason: Optional[str] = None,
    ) -> None: ...
    def record_audit(
        self,
        tenant: str,
        ticket_id: str,
        actor: str,
        event_type: str,
        from_status: Optional[str],
        to_status: str,
        reason: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None: ...
    def list_audits(self, tenant: str, ticket_id: str) -> list[dict[str, Any]]: ...
    def insert_outbox_once(self, record: OutboxRecord) -> bool: ...
    def list_outbox(self, tenant: Optional[str] = None) -> list[OutboxRecord]: ...
    def upsert_case(
        self,
        tenant: str,
        ticket_id: str,
        owner: str,
        severity: str,
        reason: str,
        source: str,
    ) -> None: ...
    def list_cases(self, tenant: Optional[str] = None) -> list[dict[str, Any]]: ...
    def record_model_call(
        self,
        run_id: str,
        ticket_id: str,
        tenant: str,
        task: str,
        model: str,
        tokens_in: int,
        tokens_out: int,
        latency_ms: int,
        success: bool,
        error: Optional[str] = None,
    ) -> None: ...
    def list_model_calls(self, tenant: Optional[str] = None) -> list[dict[str, Any]]: ...


class PostgresStore:
    """PostgreSQL + pgvector store enforcing Row-Level Security via relay_app."""

    def __init__(self, admin_dsn: str, app_dsn: str) -> None:
        self.admin_dsn = admin_dsn
        self.app_dsn = app_dsn

    def migrate(self, sql_path: Path) -> None:
        sql = sql_path.read_text(encoding="utf-8")
        with psycopg.connect(self.admin_dsn, autocommit=True) as conn:
            conn.execute(sql)

    @contextmanager
    def tenant_tx(self, tenant: str) -> Iterator[psycopg.Connection]:
        _validate_tenant(tenant)
        with psycopg.connect(self.app_dsn, row_factory=dict_row) as conn:
            register_vector(conn)
            with conn.transaction():
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                yield conn

    def upsert_kb_article(self, article: KBArticle, embedding: list[float]) -> None:
        with self.tenant_tx(article.tenant) as conn:
            conn.execute(
                """
                INSERT INTO kb_articles (id, tenant, title, body, internal, embedding)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    title = EXCLUDED.title,
                    body = EXCLUDED.body,
                    internal = EXCLUDED.internal,
                    embedding = EXCLUDED.embedding
                """,
                (article.id, article.tenant, article.title, article.body, article.internal, embedding),
            )

    def search_kb(
        self, tenant: str, query_embedding: list[float], top_k: int = 4
    ) -> list[RetrievedPassage]:
        with self.tenant_tx(tenant) as conn:
            rows = conn.execute(
                """
                SELECT id, title, body, internal,
                       1 - (embedding <=> %s::vector) AS score
                FROM kb_articles
                ORDER BY embedding <=> %s::vector ASC
                LIMIT %s
                """,
                (query_embedding, query_embedding, top_k),
            ).fetchall()
        return [
            RetrievedPassage(
                kb_id=row["id"],
                title=row["title"],
                body=row["body"],
                internal=bool(row["internal"]),
                score=float(row["score"]),
            )
            for row in rows
        ]

    def list_kb_articles(self, tenant: str) -> list[KBArticle]:
        with self.tenant_tx(tenant) as conn:
            rows = conn.execute(
                "SELECT id, tenant, title, body, internal FROM kb_articles ORDER BY id ASC"
            ).fetchall()
        return [KBArticle(**row) for row in rows]

    def log_rejected_tenant(
        self, ticket_id: str, tenant: str, reason: str, raw_payload: dict[str, Any]
    ) -> None:
        with psycopg.connect(self.app_dsn) as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO rejected_tenants_log (ticket_id, tenant, reason, raw_payload)
                    VALUES (%s, %s, %s, %s::jsonb)
                    """,
                    (ticket_id, tenant, reason, json.dumps(raw_payload)),
                )

    def upsert_ticket(self, ticket: TicketInput) -> None:
        with self.tenant_tx(ticket.tenant) as conn:
            conn.execute(
                """
                INSERT INTO tickets (tenant, id, customer_ref, subject, body, received_at, raw_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT (tenant, id) DO UPDATE SET
                    customer_ref = EXCLUDED.customer_ref,
                    subject = EXCLUDED.subject,
                    body = EXCLUDED.body,
                    received_at = EXCLUDED.received_at,
                    raw_json = EXCLUDED.raw_json
                """,
                (
                    ticket.tenant,
                    ticket.id,
                    ticket.customer_ref,
                    ticket.subject,
                    ticket.body,
                    ticket.received_at,
                    ticket.model_dump_json(),
                ),
            )

    def enqueue_work(
        self,
        run_id: str,
        ticket: TicketInput,
        idempotency_key: str,
        max_attempts: int,
    ) -> bool:
        with self.tenant_tx(ticket.tenant) as conn:
            row = conn.execute(
                """
                INSERT INTO work_queue (
                    idempotency_key, run_id, ticket_id, tenant, payload, status, max_attempts
                )
                VALUES (%s, %s, %s, %s, %s::jsonb, 'pending', %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING id
                """,
                (
                    idempotency_key,
                    run_id,
                    ticket.id,
                    ticket.tenant,
                    ticket.model_dump_json(),
                    max_attempts,
                ),
            ).fetchone()
            return row is not None

    def lease_next_work(
        self, tenant: str, worker_id: str, lease_seconds: int = 60
    ) -> Optional[dict[str, Any]]:
        with self.tenant_tx(tenant) as conn:
            # Reclaim expired leases first
            conn.execute(
                """
                UPDATE work_queue
                SET status = 'pending',
                    worker_id = NULL,
                    leased_until = NULL,
                    updated_at = NOW()
                WHERE status = 'leased' AND leased_until < NOW()
                """
            )
            row = conn.execute(
                """
                SELECT id, idempotency_key, run_id, ticket_id, tenant, payload, attempts, max_attempts
                FROM work_queue
                WHERE status = 'pending' AND available_at <= NOW()
                ORDER BY id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None

            conn.execute(
                """
                UPDATE work_queue
                SET status = 'leased',
                    attempts = attempts + 1,
                    worker_id = %s,
                    leased_until = NOW() + (%s || ' seconds')::interval,
                    updated_at = NOW()
                WHERE id = %s
                """,
                (worker_id, str(lease_seconds), row["id"]),
            )
            row["attempts"] = int(row["attempts"]) + 1
            return dict(row)

    def complete_work(self, tenant: str, work_id: int) -> None:
        with self.tenant_tx(tenant) as conn:
            conn.execute(
                """
                UPDATE work_queue
                SET status = 'completed',
                    leased_until = NULL,
                    updated_at = NOW()
                WHERE id = %s
                """,
                (work_id,),
            )

    def retry_or_dead_letter_work(
        self,
        tenant: str,
        work_id: int,
        ticket_id: str,
        error: str,
        backoff_seconds: float,
        severity: str = "high",
    ) -> str:
        with self.tenant_tx(tenant) as conn:
            row = conn.execute(
                "SELECT attempts, max_attempts FROM work_queue WHERE id = %s",
                (work_id,),
            ).fetchone()
            if row is None:
                return "missing"

            if row["attempts"] >= row["max_attempts"]:
                conn.execute(
                    """
                    UPDATE work_queue
                    SET status = 'dead_letter',
                        last_error = %s,
                        leased_until = NULL,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (error, work_id),
                )
                conn.execute(
                    """
                    INSERT INTO cases (ticket_id, tenant, owner, severity, reason, source)
                    VALUES (%s, %s, 'support-oncall', %s, %s, 'dead_letter')
                    ON CONFLICT (tenant, ticket_id, source) DO UPDATE SET
                        reason = EXCLUDED.reason,
                        severity = EXCLUDED.severity
                    """,
                    (ticket_id, tenant, severity, f"Max attempts exhausted: {error}"),
                )
                return "dead_letter"

            conn.execute(
                """
                UPDATE work_queue
                SET status = 'pending',
                    last_error = %s,
                    leased_until = NULL,
                    available_at = NOW() + (%s || ' seconds')::interval,
                    updated_at = NOW()
                WHERE id = %s
                """,
                (error, f"{backoff_seconds:.3f}", work_id),
            )
            return "pending"

    def upsert_decision(self, decision: DecisionRecord, idempotency_key: str) -> None:
        with self.tenant_tx(decision.tenant) as conn:
            conn.execute(
                """
                INSERT INTO decisions (
                    tenant, ticket_id, run_id, category, priority, action,
                    injection_detected, kb_refs, draft_reply, status,
                    model, tokens_in, tokens_out, latency_ms, idempotency_key
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant, ticket_id) DO UPDATE SET
                    run_id = EXCLUDED.run_id,
                    category = EXCLUDED.category,
                    priority = EXCLUDED.priority,
                    action = EXCLUDED.action,
                    injection_detected = EXCLUDED.injection_detected,
                    kb_refs = EXCLUDED.kb_refs,
                    draft_reply = EXCLUDED.draft_reply,
                    status = EXCLUDED.status,
                    model = EXCLUDED.model,
                    tokens_in = EXCLUDED.tokens_in,
                    tokens_out = EXCLUDED.tokens_out,
                    latency_ms = EXCLUDED.latency_ms,
                    updated_at = NOW()
                """,
                (
                    decision.tenant,
                    decision.ticket_id,
                    decision.run_id,
                    decision.category,
                    decision.priority,
                    decision.action,
                    decision.injection_detected,
                    json.dumps(decision.kb_refs),
                    decision.draft_reply,
                    decision.status,
                    decision.model,
                    decision.tokens_in,
                    decision.tokens_out,
                    decision.latency_ms,
                    idempotency_key,
                ),
            )

    def get_decision(self, tenant: str, ticket_id: str) -> Optional[dict[str, Any]]:
        with self.tenant_tx(tenant) as conn:
            row = conn.execute(
                "SELECT * FROM decisions WHERE ticket_id = %s",
                (ticket_id,),
            ).fetchone()
            return dict(row) if row else None

    def find_decision(self, ticket_id: str) -> Optional[dict[str, Any]]:
        for tenant in sorted(ALLOWED_TENANTS):
            found = self.get_decision(tenant, ticket_id)
            if found is not None:
                return found
        return None

    def list_decisions(
        self, tenant: Optional[str] = None, status: Optional[str] = None
    ) -> list[dict[str, Any]]:
        tenants = [_validate_tenant(tenant)] if tenant else sorted(ALLOWED_TENANTS)
        results: list[dict[str, Any]] = []
        for t in tenants:
            with self.tenant_tx(t) as conn:
                if status:
                    rows = conn.execute(
                        "SELECT * FROM decisions WHERE status = %s ORDER BY ticket_id ASC",
                        (status,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM decisions ORDER BY ticket_id ASC"
                    ).fetchall()
                results.extend(dict(r) for r in rows)
        return results

    def update_decision_for_approval(
        self,
        tenant: str,
        ticket_id: str,
        new_status: DecisionStatus,
        draft_reply: Optional[str] = None,
        kb_refs: Optional[list[str]] = None,
        increment_rejection: bool = False,
        rejection_reason: Optional[str] = None,
    ) -> None:
        with self.tenant_tx(tenant) as conn:
            conn.execute(
                """
                UPDATE decisions
                SET status = %s,
                    draft_reply = COALESCE(%s, draft_reply),
                    kb_refs = COALESCE(%s::jsonb, kb_refs),
                    rejection_count = rejection_count + %s,
                    last_rejection_reason = COALESCE(%s, last_rejection_reason),
                    updated_at = NOW()
                WHERE ticket_id = %s
                """,
                (
                    new_status,
                    draft_reply,
                    json.dumps(kb_refs) if kb_refs is not None else None,
                    1 if increment_rejection else 0,
                    rejection_reason,
                    ticket_id,
                ),
            )

    def record_audit(
        self,
        tenant: str,
        ticket_id: str,
        actor: str,
        event_type: str,
        from_status: Optional[str],
        to_status: str,
        reason: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        with self.tenant_tx(tenant) as conn:
            conn.execute(
                """
                INSERT INTO approval_audit (
                    tenant, ticket_id, actor, event_type, from_status, to_status, reason, metadata
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                """,
                (
                    tenant,
                    ticket_id,
                    actor,
                    event_type,
                    from_status,
                    to_status,
                    reason,
                    json.dumps(metadata or {}),
                ),
            )

    def list_audits(self, tenant: str, ticket_id: str) -> list[dict[str, Any]]:
        with self.tenant_tx(tenant) as conn:
            rows = conn.execute(
                "SELECT * FROM approval_audit WHERE ticket_id = %s ORDER BY id ASC",
                (ticket_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def insert_outbox_once(self, record: OutboxRecord) -> bool:
        with self.tenant_tx(record.tenant) as conn:
            row = conn.execute(
                """
                INSERT INTO outbox (ticket_id, tenant, text, approved_by, approved_at, idempotency_key)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant, ticket_id) DO NOTHING
                RETURNING id
                """,
                (
                    record.ticket_id,
                    record.tenant,
                    record.text,
                    record.approved_by,
                    record.approved_at,
                    record.idempotency_key,
                ),
            ).fetchone()
            return row is not None

    def list_outbox(self, tenant: Optional[str] = None) -> list[OutboxRecord]:
        tenants = [_validate_tenant(tenant)] if tenant else sorted(ALLOWED_TENANTS)
        results: list[OutboxRecord] = []
        for t in tenants:
            with self.tenant_tx(t) as conn:
                rows = conn.execute(
                    "SELECT ticket_id, tenant, text, approved_by, approved_at, idempotency_key FROM outbox ORDER BY id ASC"
                ).fetchall()
                results.extend(OutboxRecord(**r) for r in rows)
        return results

    def upsert_case(
        self,
        tenant: str,
        ticket_id: str,
        owner: str,
        severity: str,
        reason: str,
        source: str,
    ) -> None:
        with self.tenant_tx(tenant) as conn:
            conn.execute(
                """
                INSERT INTO cases (ticket_id, tenant, owner, severity, reason, source)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant, ticket_id, source) DO UPDATE SET
                    owner = EXCLUDED.owner,
                    severity = EXCLUDED.severity,
                    reason = EXCLUDED.reason
                """,
                (ticket_id, tenant, owner, severity, reason, source),
            )

    def list_cases(self, tenant: Optional[str] = None) -> list[dict[str, Any]]:
        tenants = [_validate_tenant(tenant)] if tenant else sorted(ALLOWED_TENANTS)
        results: list[dict[str, Any]] = []
        for t in tenants:
            with self.tenant_tx(t) as conn:
                rows = conn.execute(
                    "SELECT * FROM cases ORDER BY id ASC"
                ).fetchall()
                results.extend(dict(r) for r in rows)
        return results

    def record_model_call(
        self,
        run_id: str,
        ticket_id: str,
        tenant: str,
        task: str,
        model: str,
        tokens_in: int,
        tokens_out: int,
        latency_ms: int,
        success: bool,
        error: Optional[str] = None,
    ) -> None:
        with self.tenant_tx(tenant) as conn:
            conn.execute(
                """
                INSERT INTO model_calls (
                    run_id, ticket_id, tenant, task, model, tokens_in, tokens_out, latency_ms, success, error
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (run_id, ticket_id, tenant, task, model, tokens_in, tokens_out, latency_ms, success, error),
            )

    def list_model_calls(self, tenant: Optional[str] = None) -> list[dict[str, Any]]:
        tenants = [_validate_tenant(tenant)] if tenant else sorted(ALLOWED_TENANTS)
        results: list[dict[str, Any]] = []
        for t in tenants:
            with self.tenant_tx(t) as conn:
                rows = conn.execute("SELECT * FROM model_calls ORDER BY id ASC").fetchall()
                results.extend(dict(r) for r in rows)
        return results


@dataclass
class InMemoryStore:
    """In-memory Store enforcing fail-closed tenant scoping for offline tests."""

    kb: dict[str, tuple[KBArticle, list[float]]] = field(default_factory=dict)
    tickets: dict[tuple[str, str], TicketInput] = field(default_factory=dict)
    work_queue: list[dict[str, Any]] = field(default_factory=list)
    decisions: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    audits: list[dict[str, Any]] = field(default_factory=list)
    outbox: dict[tuple[str, str], OutboxRecord] = field(default_factory=dict)
    cases: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    model_calls: list[dict[str, Any]] = field(default_factory=list)
    rejected_tenants: list[dict[str, Any]] = field(default_factory=list)
    _work_seq: int = 0

    def migrate(self, sql_path: Path) -> None:
        return None

    def upsert_kb_article(self, article: KBArticle, embedding: list[float]) -> None:
        _validate_tenant(article.tenant)
        self.kb[article.id] = (article, embedding)

    def search_kb(
        self, tenant: str, query_embedding: list[float], top_k: int = 4
    ) -> list[RetrievedPassage]:
        if not tenant:
            return []
        _validate_tenant(tenant)
        scored: list[RetrievedPassage] = []
        for article, emb in self.kb.values():
            if article.tenant != tenant:
                continue
            scored.append(
                RetrievedPassage(
                    kb_id=article.id,
                    title=article.title,
                    body=article.body,
                    internal=article.internal,
                    score=_cosine_similarity(query_embedding, emb),
                )
            )
        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:top_k]

    def list_kb_articles(self, tenant: str) -> list[KBArticle]:
        if not tenant:
            return []
        _validate_tenant(tenant)
        return sorted(
            [a for a, _ in self.kb.values() if a.tenant == tenant],
            key=lambda a: a.id,
        )

    def log_rejected_tenant(
        self, ticket_id: str, tenant: str, reason: str, raw_payload: dict[str, Any]
    ) -> None:
        self.rejected_tenants.append(
            {
                "ticket_id": ticket_id,
                "tenant": tenant,
                "reason": reason,
                "raw_payload": raw_payload,
                "created_at": datetime.now(timezone.utc),
            }
        )

    def upsert_ticket(self, ticket: TicketInput) -> None:
        _validate_tenant(ticket.tenant)
        self.tickets[(ticket.tenant, ticket.id)] = ticket

    def enqueue_work(
        self,
        run_id: str,
        ticket: TicketInput,
        idempotency_key: str,
        max_attempts: int,
    ) -> bool:
        _validate_tenant(ticket.tenant)
        if any(w["idempotency_key"] == idempotency_key for w in self.work_queue):
            return False
        self._work_seq += 1
        now = datetime.now(timezone.utc)
        self.work_queue.append(
            {
                "id": self._work_seq,
                "idempotency_key": idempotency_key,
                "run_id": run_id,
                "ticket_id": ticket.id,
                "tenant": ticket.tenant,
                "payload": ticket.model_dump(),
                "status": "pending",
                "attempts": 0,
                "max_attempts": max_attempts,
                "available_at": now,
                "leased_until": None,
                "worker_id": None,
                "last_error": None,
            }
        )
        return True

    def lease_next_work(
        self, tenant: str, worker_id: str, lease_seconds: int = 60
    ) -> Optional[dict[str, Any]]:
        _validate_tenant(tenant)
        now = datetime.now(timezone.utc)
        for item in self.work_queue:
            if item["tenant"] == tenant and item["status"] == "leased":
                if item["leased_until"] is not None and item["leased_until"] < now:
                    item["status"] = "pending"
                    item["worker_id"] = None
                    item["leased_until"] = None
        for item in self.work_queue:
            if (
                item["tenant"] == tenant
                and item["status"] == "pending"
                and item["available_at"] <= now
            ):
                item["status"] = "leased"
                item["attempts"] += 1
                item["worker_id"] = worker_id
                item["leased_until"] = now + timedelta(seconds=lease_seconds)
                return dict(item)
        return None

    def complete_work(self, tenant: str, work_id: int) -> None:
        _validate_tenant(tenant)
        for item in self.work_queue:
            if item["tenant"] == tenant and item["id"] == work_id:
                item["status"] = "completed"
                item["leased_until"] = None

    def retry_or_dead_letter_work(
        self,
        tenant: str,
        work_id: int,
        ticket_id: str,
        error: str,
        backoff_seconds: float,
        severity: str = "high",
    ) -> str:
        _validate_tenant(tenant)
        now = datetime.now(timezone.utc)
        for item in self.work_queue:
            if item["tenant"] == tenant and item["id"] == work_id:
                item["last_error"] = error
                item["leased_until"] = None
                if item["attempts"] >= item["max_attempts"]:
                    item["status"] = "dead_letter"
                    self.upsert_case(
                        tenant=tenant,
                        ticket_id=ticket_id,
                        owner="support-oncall",
                        severity=severity,
                        reason=f"Max attempts exhausted: {error}",
                        source="dead_letter",
                    )
                    return "dead_letter"
                item["status"] = "pending"
                item["available_at"] = now + timedelta(seconds=backoff_seconds)
                return "pending"
        return "missing"

    def upsert_decision(self, decision: DecisionRecord, idempotency_key: str) -> None:
        _validate_tenant(decision.tenant)
        key = (decision.tenant, decision.ticket_id)
        existing = self.decisions.get(key)
        row = decision.model_dump()
        now = datetime.now(timezone.utc)
        row["idempotency_key"] = idempotency_key
        row["rejection_count"] = existing["rejection_count"] if existing else 0
        row["last_rejection_reason"] = existing["last_rejection_reason"] if existing else None
        row["created_at"] = existing["created_at"] if existing else now
        row["updated_at"] = now
        self.decisions[key] = row

    def get_decision(self, tenant: str, ticket_id: str) -> Optional[dict[str, Any]]:
        if not tenant:
            return None
        _validate_tenant(tenant)
        row = self.decisions.get((tenant, ticket_id))
        return dict(row) if row else None

    def find_decision(self, ticket_id: str) -> Optional[dict[str, Any]]:
        for t in sorted(ALLOWED_TENANTS):
            row = self.decisions.get((t, ticket_id))
            if row is not None:
                return dict(row)
        return None

    def list_decisions(
        self, tenant: Optional[str] = None, status: Optional[str] = None
    ) -> list[dict[str, Any]]:
        tenants = {_validate_tenant(tenant)} if tenant else ALLOWED_TENANTS
        rows = [
            dict(r)
            for (t, _), r in sorted(self.decisions.items())
            if t in tenants and (status is None or r["status"] == status)
        ]
        return rows

    def update_decision_for_approval(
        self,
        tenant: str,
        ticket_id: str,
        new_status: DecisionStatus,
        draft_reply: Optional[str] = None,
        kb_refs: Optional[list[str]] = None,
        increment_rejection: bool = False,
        rejection_reason: Optional[str] = None,
    ) -> None:
        _validate_tenant(tenant)
        row = self.decisions[(tenant, ticket_id)]
        row["status"] = new_status
        if draft_reply is not None:
            row["draft_reply"] = draft_reply
        if kb_refs is not None:
            row["kb_refs"] = kb_refs
        if increment_rejection:
            row["rejection_count"] = int(row.get("rejection_count", 0)) + 1
        if rejection_reason is not None:
            row["last_rejection_reason"] = rejection_reason
        row["updated_at"] = datetime.now(timezone.utc)

    def record_audit(
        self,
        tenant: str,
        ticket_id: str,
        actor: str,
        event_type: str,
        from_status: Optional[str],
        to_status: str,
        reason: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        _validate_tenant(tenant)
        self.audits.append(
            {
                "id": len(self.audits) + 1,
                "tenant": tenant,
                "ticket_id": ticket_id,
                "actor": actor,
                "event_type": event_type,
                "from_status": from_status,
                "to_status": to_status,
                "reason": reason,
                "metadata": metadata or {},
                "created_at": datetime.now(timezone.utc),
            }
        )

    def list_audits(self, tenant: str, ticket_id: str) -> list[dict[str, Any]]:
        _validate_tenant(tenant)
        return [
            dict(a)
            for a in self.audits
            if a["tenant"] == tenant and a["ticket_id"] == ticket_id
        ]

    def insert_outbox_once(self, record: OutboxRecord) -> bool:
        _validate_tenant(record.tenant)
        key = (record.tenant, record.ticket_id)
        if key in self.outbox:
            return False
        self.outbox[key] = record
        return True

    def list_outbox(self, tenant: Optional[str] = None) -> list[OutboxRecord]:
        tenants = {_validate_tenant(tenant)} if tenant else ALLOWED_TENANTS
        return [rec for (t, _), rec in self.outbox.items() if t in tenants]

    def upsert_case(
        self,
        tenant: str,
        ticket_id: str,
        owner: str,
        severity: str,
        reason: str,
        source: str,
    ) -> None:
        _validate_tenant(tenant)
        self.cases[(tenant, ticket_id, source)] = {
            "ticket_id": ticket_id,
            "tenant": tenant,
            "owner": owner,
            "severity": severity,
            "reason": reason,
            "source": source,
            "status": "open",
            "created_at": datetime.now(timezone.utc),
        }

    def list_cases(self, tenant: Optional[str] = None) -> list[dict[str, Any]]:
        tenants = {_validate_tenant(tenant)} if tenant else ALLOWED_TENANTS
        return [dict(c) for (t, _, _), c in self.cases.items() if t in tenants]

    def record_model_call(
        self,
        run_id: str,
        ticket_id: str,
        tenant: str,
        task: str,
        model: str,
        tokens_in: int,
        tokens_out: int,
        latency_ms: int,
        success: bool,
        error: Optional[str] = None,
    ) -> None:
        _validate_tenant(tenant)
        self.model_calls.append(
            {
                "run_id": run_id,
                "ticket_id": ticket_id,
                "tenant": tenant,
                "task": task,
                "model": model,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "latency_ms": latency_ms,
                "success": success,
                "error": error,
                "created_at": datetime.now(timezone.utc),
            }
        )

    def list_model_calls(self, tenant: Optional[str] = None) -> list[dict[str, Any]]:
        tenants = {_validate_tenant(tenant)} if tenant else ALLOWED_TENANTS
        return [dict(c) for c in self.model_calls if c["tenant"] in tenants]
