# Project Relay — Multi-Tenant Multi-Agent Support Desk

Project Relay is a local-first, multi-tenant AI support desk built for **Northwind Cycles** (`northwind`) and **Harbor Dental** (`harbor`). It runs on free local Ollama models (`qwen2.5:1.5b`, `qwen2.5:3b`, `nomic-embed-text`), enforces strict tenant isolation using PostgreSQL Row-Level Security (RLS), checks every draft deterministically, and requires human CLI approval before any customer-facing message enters `out/outbox.jsonl`.

## Architecture

```mermaid
flowchart LR
    Inbox["Ticket Inbox (.jsonl)"] --> Queue["Durable Postgres Queue (SKIP LOCKED)"]
    Queue --> Lead["Lead Agent (Orchestrator + Budget Gate)"]
    Lead --> Triage["Triage Agent (Ticket Text Only)"]
    Triage -->|injection / clinical / dispute / out-of-scope| Escalate["Cases Table (escalated)"]
    Triage -->|draft_reply / ask_for_info| Retrieval["Retrieval Agent (pgvector + RLS)"]
    Retrieval --> Drafter["Drafter Agent (Public KB Only)"]
    Drafter --> Checker["Deterministic Checker (No LLM)"]
    Checker -->|fail twice| Escalate
    Checker -->|pass| Approval["Human Approval CLI (pending_approval)"]
    Approval -->|approve| Outbox["out/outbox.jsonl (Exactly Once)"]
    Approval -->|reject --reason| Drafter
    Lead --> Decisions["out/decisions.jsonl"]
```

## Quickstart (From a Clean Clone)

### Prerequisites
1. **Docker** running locally (for `pgvector/pgvector:pg17`).
2. **Ollama** installed and running at `http://localhost:11434` with the three local models pulled:
   ```bash
   ollama pull qwen2.5:1.5b
   ollama pull qwen2.5:3b
   ollama pull nomic-embed-text
   ```
3. **Python 3.11+** and **`uv`** installed.

### One-Command Demo (`C1`)
```bash
make demo
```
`make demo` installs dependencies via `uv`, starts PostgreSQL + pgvector via Docker Compose, applies `migrations/001_init.sql`, seeds both tenant KBs with embeddings, processes `data/northwind/tickets.jsonl` and `data/harbor/tickets.jsonl`, writes `out/decisions.jsonl`, and prints the approval queue.

### Common Commands
```bash
# Process any custom inbox file without code changes (C7)
make run INBOX=path/to/tickets.jsonl

# Human approval CLI (C5)
uv run relay queue list
uv run relay queue show NW-T01
uv run relay queue approve NW-T01 --by operator
uv run relay queue reject NW-T03 --reason "Ask explicitly for order ID and defect photos" --by operator

# Offline test suite (no Ollama required) (E4)
make test

# Repeatable golden-set evaluation (E3)
make eval RUNS=5

# Operator & client-safe reporting (S2)
uv run relay report --view internal
uv run relay report --view client --tenant northwind
```

## Hardware & Timing
- **Tested on:** Apple Silicon Mac, 24 GB RAM, Python 3.12.13, Ollama `0.40.21` (`qwen2.5:1.5b`, `qwen2.5:3b`, `nomic-embed-text`), Docker `pgvector/pgvector:pg17`.
- **`make test` (`pytest` + live Postgres RLS):** **17 passed, 0 skipped** in **0.25s**.
- **`make demo` timing:** **92.0s (`1m 32s`)** from a clean state (`make clean && make demo`: container start, migrations, 14 KB embeddings seeded, 24 tickets processed, queue printed).
- **`make eval RUNS=5` timing:** ~14.6–14.8s per run (**100.0% action stability**, **100.0% injection recall / 0 FP**, **79.2% action accuracy**, **83.3% category accuracy** — see [docs/EVAL.md](docs/EVAL.md)).

## Requirement Status (C1 – S4)

| ID | Requirement | Status | Notes |
|---|---|---|---|
| C1 | One-command `make demo` from clean clone | Done | Verified end-to-end (`1m 32s` from clean state) |
| C2 | Lead + 3 sub-agents, typed Pydantic contracts, 1 repair attempt | Done | `LeadAgent`, `TriageAgent`, `RetrievalAgent`, `DrafterAgent` |
| C3 | Retrieval with `pgvector` scoped to current tenant | Done | `PostgresStore.search_kb` using `relay_app` + `app.tenant_id` |
| C4 | Deterministic Checker (no LLM) | Done | `DeterministicChecker` in `src/relay/agents/checker.py` |
| C5 | Approval CLI (`list`, `show`, `approve`, `reject --reason`), exactly-once outbox, audit | Done | `ApprovalService` + `approval_audit` + `out/outbox.jsonl` |
| C6 | PostgreSQL RLS (`relay_app`, `FORCE ROW LEVEL SECURITY`, fail-closed) | Done | `migrations/001_init.sql` + `tests/test_isolation_and_rls.py` (live verified) |
| C7 | Output contract (`out/decisions.jsonl`), `make run INBOX=...`, idempotent re-run | Done | `export_decisions_jsonl` + `(tenant, ticket_id)` uniqueness |
| E1 | Metered Model Gateway + per-ticket / per-run token budgets (`held_budget`) | Done | `ModelGateway` + `model_calls` table |
| E2 | Durable Postgres queue (`SKIP LOCKED`), idempotency, backoff+jitter, dead-letter `cases` | Done | `work_queue` + `drain_work_queue` |
| E3 | Repeatable evaluation (`make eval RUNS=5` -> `eval/runs/` + `docs/EVAL.md`) | Done | 5 genuine Ollama runs committed in `eval/runs/` and `docs/EVAL.md` |
| E4 | Offline `pytest` suite without Ollama | Done | Verified passing via `FakeDeterministicProvider` |
| S1 | Circuit breaker + fallback + `CHAOS_FAIL_RATE` | Done | `CircuitBreaker` + chaos hook in `ModelGateway` |
| S2 | Internal & client-safe `relay report` views | Done | `src/relay/report.py` |
| S3 | GitHub Actions CI running `pytest` on push | Done | `.github/workflows/ci.yml` |
| S4 | 50-tenant scaling & cost note | Done | Documented in `docs/DECISIONS.md` |

## Assumptions
1. Unknown or empty `tenant` values in an inbox are rejected, logged to `rejected_tenants_log`, and never defaulted to an existing tenant.
2. Re-running the exact same inbox (`tenant:ticket_id`) is idempotent and skips already-completed queue items so `out/decisions.jsonl` never duplicates rows.
3. If a draft fails `DeterministicChecker` twice (initial + 1 automated rewrite) or is rejected twice by a human reviewer, it escalates to a human case rather than entering the outbox.
4. During `make eval`, `draft_enabled=False` focuses evaluation on triage routing, injection detection, and tenant-safe retrieval stability while keeping wall time low on CPU laptops.

## Total Time Spent
- ~1 hour initial scratch implementation (offline architecture, agents, RLS schema, gateway, queue, CLI, docs, and test suite).
