"""Internal and client-safe reporting views (S2)."""

from __future__ import annotations

from collections import Counter
from statistics import median
from typing import Any, Optional

from relay.config import ALLOWED_TENANTS
from relay.contracts import UnknownTenantError
from relay.store import Store


def build_internal_report(store: Store) -> dict[str, Any]:
    """Operator view: runs, models, tokens, latency, and escalated/dead-letter cases."""
    decisions = store.list_decisions()
    calls = store.list_model_calls()
    cases = store.list_cases()

    runs = sorted({d["run_id"] for d in decisions})
    by_model: dict[str, dict[str, Any]] = {}
    for c in calls:
        m = c["model"]
        bucket = by_model.setdefault(
            m, {"calls": 0, "failures": 0, "tokens_in": 0, "tokens_out": 0, "latencies": []}
        )
        bucket["calls"] += 1
        if not c["success"]:
            bucket["failures"] += 1
        bucket["tokens_in"] += int(c["tokens_in"])
        bucket["tokens_out"] += int(c["tokens_out"])
        bucket["latencies"].append(int(c["latency_ms"]))

    model_stats = {
        m: {
            "calls": b["calls"],
            "failures": b["failures"],
            "tokens_in": b["tokens_in"],
            "tokens_out": b["tokens_out"],
            "median_latency_ms": int(median(b["latencies"])) if b["latencies"] else 0,
        }
        for m, b in sorted(by_model.items())
    }

    return {
        "view": "internal",
        "runs": runs,
        "total_decisions": len(decisions),
        "status_counts": dict(Counter(d["status"] for d in decisions)),
        "models": model_stats,
        "cases": [
            {
                "tenant": c["tenant"],
                "ticket_id": c["ticket_id"],
                "owner": c["owner"],
                "severity": c["severity"],
                "source": c["source"],
                "reason": c["reason"],
            }
            for c in cases
        ],
    }


def build_client_report(store: Store, tenant: str) -> dict[str, Any]:
    """Client-safe view: outcomes only. Never includes models, prompts, tokens, or agent names."""
    if tenant not in ALLOWED_TENANTS:
        raise UnknownTenantError(f"Unknown tenant '{tenant}'.")

    decisions = store.list_decisions(tenant=tenant)
    outbox = store.list_outbox(tenant=tenant)
    draft_latencies = [
        int(d["latency_ms"])
        for d in decisions
        if d["action"] in ("draft_reply", "ask_for_info")
    ]

    return {
        "view": "client",
        "tenant": tenant,
        "total_tickets": len(decisions),
        "counts_by_category": dict(Counter(d["category"] for d in decisions)),
        "counts_by_action": dict(Counter(d["action"] for d in decisions)),
        "replies_approved": len(outbox),
        "median_time_to_draft_ms": int(median(draft_latencies)) if draft_latencies else 0,
    }
