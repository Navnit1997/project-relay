# Operations Runbook (`docs/RUNBOOK.md`)

## 1. Ollama Is Down or Unreachable
- **Symptom:** `ProviderError: Ollama chat failed` in logs / `model_calls.error`, worker retries and eventually moves items to `cases` (`source='dead_letter'`).
- **Action:**
  1. Check Ollama health: `curl -s http://localhost:11434/api/tags`.
  2. Start Ollama (`ollama serve` or launch the Ollama app) and verify models (`ollama list`).
  3. Re-queue dead-lettered items if needed by resetting `work_queue.status = 'pending', attempts = 0` for the affected `run_id`, then re-run `make run INBOX=<file>`.
  4. For temporary degradation on the primary model, `ModelGateway` automatically opens its circuit breaker after `CIRCUIT_BREAKER_THRESHOLD` failures and falls back to `FALLBACK_MODEL`.

## 2. Worker Dies Mid-Run
- **Symptom:** Tickets remain in `work_queue` with `status = 'leased'` and an expired `leased_until`.
- **Action:**
  1. Simply start the worker again (`make run INBOX=<file>`).
  2. `PostgresStore.lease_next_work` automatically reclaims rows where `status = 'leased' AND leased_until < NOW()` back to `pending`.
  3. Already-completed tickets have `status = 'completed'` and matching `idempotency_key`, so re-running creates zero duplicates.

## 3. Token Budget Runs Out (`held_budget`)
- **Symptom:** `out/decisions.jsonl` contains rows with `"status": "held_budget"` and `relay report --view internal` shows elevated token spend.
- **Action:**
  1. Inspect per-call usage in `model_calls` or via `uv run relay report --view internal`.
  2. If the ticket is legitimate, raise `TICKET_TOKEN_BUDGET` or `RUN_TOKEN_BUDGET` in `.env` and re-process the affected ticket.
  3. Investigate unusually long ticket bodies or repair loops that triggered extra tokens.

## 4. Database Is Unreachable or Port 5432 Conflict
- **Symptom:** `psycopg.OperationalError` on `migrate`, `seed`, or `run`, OR `UndefinedFile: could not open extension control file ... vector.control` if a local Homebrew PostgreSQL instance is already listening on port `5432`.
- **Action:**
  1. Check if a local non-pgvector Postgres is running on `5432` (`lsof -i :5432`); if so, stop it (e.g., `brew services stop postgresql@14`) or map Docker Postgres to another port in `docker-compose.yml` and `.env`.
  2. Check container status: `docker compose ps` and `docker compose logs postgres`.
  3. Bring PostgreSQL back up: `make up` (`docker compose up -d --wait`).
  4. Re-run `make migrate` (idempotent) and resume `make run INBOX=<file>`.

## 5. A Draft Is Rejected Twice by a Human Operator
- **Symptom:** `uv run relay queue reject <TICKET_ID> --reason "..."` transitions the ticket to `status = 'escalated'` and opens a `cases` row (`source='double_rejection'`).
- **Action:**
  1. Inspect full history with `uv run relay queue show <TICKET_ID>`.
  2. A human support lead handles the case directly from the `cases` queue (`uv run relay report --view internal`) rather than looping the LLM drafter indefinitely.
