# Limitations & Next Steps (`docs/LIMITATIONS.md`)

## Current Limitations
1. **Small-model triage accuracy (`qwen2.5:1.5b`):** With `temperature=0, seed=7`, 5-run stability is 100%, but action accuracy is 79.2% (e.g., `qwen2.5:1.5b` occasionally confuses `draft_reply` vs `ask_for_info` on `NW-T03`, `NW-T05`, `HD-T02`, `HD-T05`, and misses `NW-T12` escalation).
2. **Static tenant allowlist:** `ALLOWED_TENANTS` is currently configured as `{"northwind", "harbor"}` in `src/relay/config.py` rather than dynamically loaded from a `tenants` table.
3. **Sequential tenant queue polling:** `drain_work_queue` polls each allowed tenant sequentially inside one worker process rather than running parallel tenant workers.
4. **Deterministic checker heuristics:** Customer/patient ID ownership checks and medical-term checks rely on regex patterns and curated lists; creative paraphrasing or non-English medical advice could slip past static rules without additional multilingual classifiers.
5. **No web UI:** Approval and reporting are CLI-only (`relay queue ...`, `relay report ...`).

## With One More Day
- Add a few calibrated triage examples (or route borderline `ask_for_info` / B2B requests to `qwen2.5:3b`) to raise action accuracy above 90% while preserving 100% injection recall.
- Add a `tenants` metadata table and HNSW vector index on `kb_articles`.
- Add a lightweight read-only FastAPI/HTMX approval dashboard on top of `ApprovalService` and `report.py`.
