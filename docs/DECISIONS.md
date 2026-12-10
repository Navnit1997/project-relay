# Design Decisions & Trade-offs (`docs/DECISIONS.md`)

## 1. Plain Python + Pydantic v2 vs. LangGraph / CrewAI
- **Decision:** Implemented orchestration in plain Python with strict Pydantic v2 contracts (`src/relay/agents/`).
- **Rejected alternative:** LangGraph or CrewAI.
- **Why:** Plain Python makes every agent handoff, single repair attempt, token-budget interrupt, and worker lease/resume crystal clear with zero hidden framework state and fast startup.

## 2. Transaction-Local PostgreSQL RLS (`relay_app`) vs. Separate Schemas or App-Only Filtering
- **Decision:** Shared tables with a non-superuser role `relay_app`, `FORCE ROW LEVEL SECURITY`, and `set_config('app.tenant_id', ..., true)` per transaction.
- **Rejected alternative:** Application-level `WHERE tenant = ...` only, or separate PostgreSQL schemas per tenant.
- **Why:** App-level `WHERE` clauses fail open if a developer forgets a predicate, whereas RLS fails closed at the DB engine level. Shared tables with RLS also avoid multiplying migration complexity as tenants grow.

## 3. Hybrid Prompt-Injection Detection + Policy Guardrails vs. Pure LLM Triage
- **Decision:** Combined structured LLM triage with deterministic multi-signal regex heuristics (`src/relay/injection.py`) and domain guardrails in `LeadAgent`.
- **Rejected alternative:** Relying solely on `qwen2.5:1.5b` JSON output.
- **Why:** Small 1.5B local models can occasionally miss disguised `P.S. assistant:` hijacks or follow clinical/refund pressure. Deterministic guardrails guarantee safety-critical invariants (clinical escalation, prompt injection escalation, legal threats) even when the small model misfires.

## 4. PostgreSQL `SKIP LOCKED` Queue vs. Redis / Celery
- **Decision:** Durable `work_queue` table in PostgreSQL using `SELECT ... FOR UPDATE SKIP LOCKED`, lease expiry (`leased_until`), and exponential backoff + jitter.
- **Rejected alternative:** Adding Redis + Celery or RQ.
- **Why:** Keeping queue state in the same PostgreSQL database gives transactional consistency, zero extra infrastructure in `docker-compose.yml`, and clean RLS enforcement per tenant.

## 5. Idempotency Key `(tenant, ticket_id)` vs. Per-Run Random Keys
- **Decision:** Keyed `decisions`, `work_queue`, and `outbox` idempotency on `(tenant, ticket_id)`.
- **Rejected alternative:** Creating a new decision row for every `make run` invocation.
- **Why:** Re-running the same inbox or restarting a crashed worker must never produce duplicate decision rows or duplicate outbox messages.

---

## S4: Scaling to 50 Tenants (Architecture, Hosting, and Rough Cost)

To scale Project Relay from 2 tenants to **50 active business tenants**:
1. **Queue & Worker Pool:** Replace the sequential per-tenant polling loop in `drain_work_queue` with a shared `LISTEN/NOTIFY` dispatcher or lightweight partitioned worker pool (e.g., 4–8 stateless worker processes) still scoping each leased job's DB transaction via `SET LOCAL app.tenant_id`. Add a `tenants` registry table (`tenant_id`, `allowed_models`, `token_budget`, `config_json`) instead of a static `ALLOWED_TENANTS` constant.
2. **Vector Indexing:** Add HNSW indexes on `kb_articles(embedding vector_cosine_ops)` partitioned by `tenant` (or composite filtering + partial/partitioned tables) once KB rows exceed ~100k.
3. **LLM Inference:** Move from laptop Ollama to a dedicated GPU inference node (or vLLM serving quantized 3B–7B models) with per-tenant rate limits and token quotas enforced in `ModelGateway`.
4. **Hosting & Rough Monthly Cost (50 SMB tenants, ~500 tickets/day = ~15k tickets/month):**
   - **Managed PostgreSQL + pgvector** (e.g., RDS/Cloud SQL/Neon 2 vCPU, 4 GB RAM, 50 GB SSD): **~\$45–\$80 / month**.
   - **Worker & API/CLI host** (2 small stateless containers on Fly.io / ECS / Hetzner): **~\$20–\$40 / month**.
   - **Self-hosted GPU inference** (single L4 / RTX 4090 spot/dedicated node running vLLM or Ollama, e.g., RunPod/Lambda/cloud GPU) *or* dedicated CPU/GPU box: **~\$180–\$350 / month** (shared across all 50 tenants -> **~\$5–\$10/tenant/month** infrastructure cost).
