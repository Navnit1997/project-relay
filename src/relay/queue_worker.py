"""Durable work queue, worker loop with leases/backoff/jitter, and inbox runner."""

from __future__ import annotations

import json
import random
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from relay.agents.lead import LeadAgent
from relay.config import ALLOWED_TENANTS, Settings
from relay.contracts import DecisionRecord, KBArticle, TicketInput, UnknownTenantError
from relay.gateway import ModelGateway, ProviderError
from relay.store import Store


def make_run_id() -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{ts}-{uuid.uuid4().hex[:4]}"


def load_kb_file(path: Path) -> list[KBArticle]:
    articles: list[KBArticle] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        articles.append(KBArticle.model_validate_json(line))
    return articles


def load_tickets_file(path: Path) -> list[dict[str, Any]]:
    raw_items: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        raw_items.append(json.loads(line))
    return raw_items


def seed_all_kbs(settings: Settings, store: Store, gateway: ModelGateway) -> int:
    count = 0
    for tenant in sorted(ALLOWED_TENANTS):
        kb_path = settings.data_dir / tenant / "kb.jsonl"
        if not kb_path.exists():
            continue
        for article in load_kb_file(kb_path):
            embed_text = f"{article.title}\n{article.body}"
            embedding = gateway.embed(embed_text)
            store.upsert_kb_article(article, embedding)
            count += 1
    return count


def export_decisions_jsonl(store: Store, out_path: Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = store.list_decisions()
    lines: list[str] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        key = (row["tenant"], row["ticket_id"])
        if key in seen:
            continue
        seen.add(key)
        # Keep Appendix B decision fields
        record = DecisionRecord(
            ticket_id=row["ticket_id"],
            tenant=row["tenant"],
            run_id=row["run_id"],
            category=row["category"],
            priority=row["priority"],
            action=row["action"],
            injection_detected=bool(row["injection_detected"]),
            kb_refs=list(row["kb_refs"]),
            draft_reply=row["draft_reply"],
            status=row["status"],
            model=row["model"],
            tokens_in=int(row["tokens_in"]),
            tokens_out=int(row["tokens_out"]),
            latency_ms=int(row["latency_ms"]),
        )
        lines.append(record.model_dump_json())
    out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return len(lines)


def enqueue_inboxes(
    inbox_paths: list[Path],
    run_id: str,
    store: Store,
    max_attempts: int,
) -> tuple[int, int]:
    """Validate and enqueue tickets idempotently. Returns (enqueued_count, rejected_count)."""
    enqueued = 0
    rejected = 0
    for path in inbox_paths:
        for raw in load_tickets_file(path):
            tenant = str(raw.get("tenant", ""))
            ticket_id = str(raw.get("id", "unknown"))
            if tenant not in ALLOWED_TENANTS:
                store.log_rejected_tenant(
                    ticket_id=ticket_id,
                    tenant=tenant,
                    reason="Unknown tenant in inbox (fail-closed)",
                    raw_payload=raw,
                )
                rejected += 1
                continue
            ticket = TicketInput.model_validate(raw)
            store.upsert_ticket(ticket)
            idem_key = f"{ticket.tenant}:{ticket.id}"
            if store.enqueue_work(run_id, ticket, idem_key, max_attempts=max_attempts):
                enqueued += 1
    return enqueued, rejected


def drain_work_queue(
    settings: Settings,
    store: Store,
    lead: LeadAgent,
    worker_id: Optional[str] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    rng: Optional[random.Random] = None,
) -> dict[str, int]:
    """Process all available leased jobs across tenants with backoff + dead-lettering."""
    wid = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    rand = rng or random.Random(settings.ollama_seed)
    processed = 0
    retried = 0
    dead_lettered = 0

    while True:
        did_work = False
        for tenant in sorted(ALLOWED_TENANTS):
            item = store.lease_next_work(tenant=tenant, worker_id=wid, lease_seconds=60)
            if item is None:
                continue
            did_work = True
            ticket = TicketInput.model_validate(item["payload"])
            try:
                lead.process_ticket(
                    run_id=item["run_id"],
                    ticket=ticket,
                    temperature=0.0,
                    seed=settings.ollama_seed,
                )
                store.complete_work(tenant=tenant, work_id=item["id"])
                processed += 1
            except (ProviderError, UnknownTenantError, Exception) as exc:
                attempt = int(item["attempts"])
                jitter = rand.uniform(0.0, settings.retry_base_sec)
                backoff = (settings.retry_base_sec * (2 ** max(0, attempt - 1))) + jitter
                outcome = store.retry_or_dead_letter_work(
                    tenant=tenant,
                    work_id=item["id"],
                    ticket_id=ticket.id,
                    error=str(exc),
                    backoff_seconds=backoff,
                )
                if outcome == "dead_letter":
                    dead_lettered += 1
                else:
                    retried += 1
                    sleep_fn(min(backoff, 1.0))
        if not did_work:
            break

    return {
        "processed": processed,
        "retried": retried,
        "dead_lettered": dead_lettered,
    }


def run_inboxes(
    inbox_paths: list[Path],
    settings: Settings,
    store: Store,
    gateway: ModelGateway,
) -> dict[str, Any]:
    run_id = make_run_id()
    gateway.reset_run_budget()
    lead = LeadAgent(gateway=gateway, store=store)
    enqueued, rejected = enqueue_inboxes(
        inbox_paths=inbox_paths,
        run_id=run_id,
        store=store,
        max_attempts=settings.max_attempts,
    )
    stats = drain_work_queue(settings=settings, store=store, lead=lead)
    exported = export_decisions_jsonl(store, settings.out_dir / "decisions.jsonl")
    return {
        "run_id": run_id,
        "enqueued": enqueued,
        "rejected_unknown_tenant": rejected,
        "decisions_exported": exported,
        **stats,
    }
