# Limitations & Next Steps (`docs/LIMITATIONS.md`)

## Current Limitations
1. **Live Ollama & Docker execution pending on host:** The local machine currently does not have `ollama` installed and Docker Desktop is not running, so `make test` (offline deterministic fake model) is verified, while `make demo` and `make eval RUNS=5` remain to be run against live Ollama + PostgreSQL.
2. **Static tenant allowlist:** `ALLOWED_TENANTS` is currently configured as `{"northwind", "harbor"}` in `src/relay/config.py` rather than dynamically loaded from a `tenants` table.
3. **Sequential tenant queue polling:** `drain_work_queue` polls each allowed tenant sequentially inside one worker process rather than running parallel tenant workers.
4. **Deterministic checker heuristics:** Customer/patient ID ownership checks and medical-term checks rely on regex patterns and curated lists; creative paraphrasing or non-English medical advice could slip past static rules without additional multilingual classifiers.
5. **No web UI:** Approval and reporting are CLI-only (`relay queue ...`, `relay report ...`).

## With One More Day
- Run `make demo` and `make eval RUNS=5` against live Ollama models, tune triage prompts for Hinglish (`NW-T11`) and edge cases, and commit genuine `out/` and `eval/runs/` artifacts.
- Run `test_postgres_rls_live_fail_closed_if_running` against live `pgvector/pgvector:pg17` to verify RLS integration tests end-to-end.
- Add a `tenants` metadata table and HNSW vector index on `kb_articles`.
- Add a lightweight read-only FastAPI/HTMX approval dashboard on top of `ApprovalService` and `report.py`.
