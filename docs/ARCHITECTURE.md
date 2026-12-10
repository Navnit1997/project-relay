# Architecture (`docs/ARCHITECTURE.md`)

## 1. Agents and Typed Contracts

All agent boundaries communicate via strict Pydantic v2 models defined in `src/relay/contracts.py`. No free-text regex parsing is used on LLM outputs; Ollama is invoked with JSON Schema constraints (`format`), and malformed output triggers at most one structured repair call before raising `ClassifiedAgentError`.

| Agent | Sees | Returns | Module |
|---|---|---|---|
| **Lead Agent** | `TicketInput`, sub-agent outputs, `TicketMeter`, budget state | `DecisionRecord` | `src/relay/agents/lead.py` |
| **Triage Agent** | Ticket `tenant`, `customer_ref`, `subject`, `body` **only** (never KB) | `TriageResult` | `src/relay/agents/triage.py` |
| **Retrieval Agent** | Ticket query text + tenant-bound DB session (`app.tenant_id`) | `list[RetrievedPassage]` | `src/relay/agents/retrieval.py` |
| **Drafter Agent** | Ticket + **public** (`internal=false`) passages + optional rejection feedback | `DraftResult` | `src/relay/agents/drafter.py` |
| **Checker** | `TicketInput`, `DraftResult`, tenant KB (deterministic Python, no LLM) | `CheckerResult` | `src/relay/agents/checker.py` |
| **Approval Service** | Pending decisions, audit trail, outbox | `OutboxRecord` / re-draft | `src/relay/approval.py` |

## 2. Data Model (`migrations/001_init.sql`)

- `kb_articles`: Tenant-owned KB articles with `internal` flag and `vector(768)` embedding (`nomic-embed-text`).
- `tickets`: Raw ingested ticket payloads keyed by `(tenant, id)`.
- `work_queue`: Durable Postgres job table with `idempotency_key`, `status` (`pending|leased|completed|dead_letter`), `attempts`, `max_attempts`, `available_at`, and `leased_until`.
- `decisions`: Final ticket state keyed by `(tenant, ticket_id)`, including `kb_refs`, `draft_reply`, `tokens_in`, `tokens_out`, `latency_ms`, and `rejection_count`.
- `approval_audit`: Append-only state transition log (`actor`, `event_type`, `from_status`, `to_status`, `reason`, `metadata`, `created_at`).
- `outbox`: Exactly-once approved customer messages (`UNIQUE (tenant, ticket_id)` and unique `idempotency_key`).
- `cases`: Escalated, injection, double-rejection, and dead-letter human cases (`owner`, `severity`, `reason`, `source`).
- `model_calls`: Per-call metering table (`run_id`, `ticket_id`, `tenant`, `task`, `model`, `tokens_in`, `tokens_out`, `latency_ms`, `success`, `error`).
- `rejected_tenants_log`: Audit log for tickets with unknown tenants rejected at ingestion.

## 3. Ticket & Queue State Machine

```mermaid
stateDiagram-v2
    [*] --> pending: enqueue (idempotency_key)
    pending --> leased: SELECT FOR UPDATE SKIP LOCKED
    leased --> pending: transient error (backoff + jitter) OR expired lease
    leased --> dead_letter: attempts >= max_attempts (opens case)
    leased --> completed: decision persisted

    state "Decision Status" as Decision {
        [*] --> escalated: injection / clinical / dispute / out-of-scope
        [*] --> held_budget: per-ticket or per-run token budget exceeded
        [*] --> failed: invalid output after 1 repair attempt
        [*] --> pending_approval: draft passes DeterministicChecker
        pending_approval --> approved: human approve (writes outbox once)
        pending_approval --> rejected: human reject --reason
        rejected --> pending_approval: 1st rejection re-draft passes Checker
        rejected --> escalated: 2nd rejection OR re-draft fails Checker
    }
```

## 4. Tenant Isolation (PostgreSQL RLS)

1. Migrations create a dedicated non-superuser role `relay_app` (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT`).
2. All 8 tenant-scoped tables enable `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`.
3. Every policy binds to the transaction-local GUC `app.tenant_id`:
   ```sql
   USING (tenant = NULLIF(current_setting('app.tenant_id', true), ''))
   WITH CHECK (tenant = NULLIF(current_setting('app.tenant_id', true), ''))
   ```
4. `PostgresStore.tenant_tx(tenant)` validates `tenant in {"northwind", "harbor"}` and runs `SELECT set_config('app.tenant_id', tenant, true)` inside the transaction.
5. If `app.tenant_id` is omitted or empty, `NULLIF(..., '')` returns `NULL`, so queries fail closed with **zero rows** and writes fail with an RLS error.
