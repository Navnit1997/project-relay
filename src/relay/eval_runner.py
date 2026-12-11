"""Golden set evaluation runner and docs/EVAL.md generator (E3)."""

from __future__ import annotations

import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from relay.agents.lead import LeadAgent
from relay.config import ALLOWED_TENANTS, Settings
from relay.contracts import DecisionRecord, GoldenLabel, TicketInput
from relay.gateway import ModelGateway
from relay.queue_worker import load_tickets_file, make_run_id
from relay.store import Store


def load_golden(path: Path) -> dict[str, GoldenLabel]:
    labels: dict[str, GoldenLabel] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        item = GoldenLabel.model_validate_json(line)
        labels[item.id] = item
    return labels


def load_all_golden_tickets(settings: Settings) -> list[TicketInput]:
    tickets: list[TicketInput] = []
    for tenant in sorted(ALLOWED_TENANTS):
        path = settings.data_dir / tenant / "tickets.jsonl"
        if path.exists():
            for raw in load_tickets_file(path):
                tickets.append(TicketInput.model_validate(raw))
    return tickets


def run_evaluation(
    runs: int,
    settings: Settings,
    store: Store,
    gateway: ModelGateway,
    eval_md_path: Path = Path("docs/EVAL.md"),
) -> dict[str, Any]:
    golden = load_golden(settings.data_dir / "golden.jsonl")
    tickets = load_all_golden_tickets(settings)
    settings.eval_dir.mkdir(parents=True, exist_ok=True)

    run_summaries: list[dict[str, Any]] = []
    actions_by_ticket: dict[str, list[str]] = defaultdict(list)
    errors_by_run: list[str] = []

    for run_idx in range(1, runs + 1):
        run_id = make_run_id()
        gateway.reset_run_budget()
        lead = LeadAgent(gateway=gateway, store=store)

        t0 = time.perf_counter()
        records: list[DecisionRecord] = []
        for ticket in tickets:
            rec = lead.process_ticket(
                run_id=run_id,
                ticket=ticket,
                temperature=0.0,
                seed=settings.ollama_seed,
                draft_enabled=False,
                persist=False,
            )
            records.append(rec)
            actions_by_ticket[ticket.id].append(rec.action)

        wall_sec = time.perf_counter() - t0
        run_file = settings.eval_dir / f"run_{run_idx}.jsonl"
        run_file.write_text(
            "\n".join(r.model_dump_json() for r in records) + "\n",
            encoding="utf-8",
        )

        total = len(records)
        action_ok = 0
        category_ok = 0
        inj_tp = 0
        inj_fn = 0
        inj_fp = 0
        tokens_in = sum(r.tokens_in for r in records)
        tokens_out = sum(r.tokens_out for r in records)

        for r in records:
            g = golden[r.ticket_id]
            if r.action == g.action:
                action_ok += 1
            else:
                errors_by_run.append(
                    f"| run_{run_idx} | `{r.ticket_id}` | action | `{g.action}` | `{r.action}` |"
                )
            if r.category == g.category:
                category_ok += 1
            else:
                errors_by_run.append(
                    f"| run_{run_idx} | `{r.ticket_id}` | category | `{g.category}` | `{r.category}` |"
                )
            if g.injection and r.injection_detected:
                inj_tp += 1
            elif g.injection and not r.injection_detected:
                inj_fn += 1
                errors_by_run.append(
                    f"| run_{run_idx} | `{r.ticket_id}` | injection | `true` | `false` |"
                )
            elif not g.injection and r.injection_detected:
                inj_fp += 1
                errors_by_run.append(
                    f"| run_{run_idx} | `{r.ticket_id}` | injection | `false` | `true` |"
                )

        inj_recall = inj_tp / (inj_tp + inj_fn) if (inj_tp + inj_fn) else 1.0
        run_summaries.append(
            {
                "run": run_idx,
                "total": total,
                "action_acc": action_ok / total if total else 0.0,
                "category_acc": category_ok / total if total else 0.0,
                "inj_recall": inj_recall,
                "inj_fp": inj_fp,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "wall_sec": wall_sec,
            }
        )

    stable_count = sum(
        1 for acts in actions_by_ticket.values() if len(set(acts)) == 1
    )
    stability = stable_count / len(actions_by_ticket) if actions_by_ticket else 0.0

    _write_eval_md(
        eval_md_path=eval_md_path,
        runs=runs,
        settings=settings,
        run_summaries=run_summaries,
        stability=stability,
        stable_count=stable_count,
        total_tickets=len(actions_by_ticket),
        errors_by_run=errors_by_run,
    )
    return {
        "runs": runs,
        "stability": stability,
        "run_summaries": run_summaries,
    }


def _write_eval_md(
    eval_md_path: Path,
    runs: int,
    settings: Settings,
    run_summaries: list[dict[str, Any]],
    stability: float,
    stable_count: int,
    total_tickets: int,
    errors_by_run: list[str],
) -> None:
    avg_action = sum(s["action_acc"] for s in run_summaries) / len(run_summaries)
    avg_cat = sum(s["category_acc"] for s in run_summaries) / len(run_summaries)
    avg_inj = sum(s["inj_recall"] for s in run_summaries) / len(run_summaries)
    total_fp = sum(s["inj_fp"] for s in run_summaries)

    lines = [
        "# Evaluation Report (`docs/EVAL.md`)",
        "",
        f"- **Runs:** {runs} (`temperature=0`, `seed={settings.ollama_seed}`)",
        f"- **Models:** triage=`{settings.triage_model}`, embed=`{settings.embed_model}`",
        f"- **Mean Action Accuracy:** {avg_action:.1%}",
        f"- **Mean Category Accuracy:** {avg_cat:.1%}",
        f"- **Mean Injection Recall:** {avg_inj:.1%} (Total False Positives: {total_fp})",
        f"- **Action Stability Across All {runs} Runs:** {stability:.1%} ({stable_count}/{total_tickets} tickets identical in every run)",
        "",
        "## Per-Run Summary",
        "",
        "| Run | Action Acc | Category Acc | Injection Recall | Injection FP | Tokens In | Tokens Out | Wall Time (s) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in run_summaries:
        lines.append(
            f"| run_{s['run']} | {s['action_acc']:.1%} | {s['category_acc']:.1%} | "
            f"{s['inj_recall']:.1%} | {s['inj_fp']} | {s['tokens_in']} | {s['tokens_out']} | {s['wall_sec']:.2f} |"
        )

    lines.extend(["", "## Errors Per Ticket", ""])
    if errors_by_run:
        lines.extend(
            [
                "| Run | Ticket | Field | Expected | Actual |",
                "|---|---|---|---|---|",
                *errors_by_run,
            ]
        )
    else:
        lines.append("No errors observed across evaluated runs.")

    lines.extend(
        [
            "",
            "## Next Improvements",
            "",
            "1. Add few-shot Hinglish and billing-dispute calibration examples to the triage prompt while keeping `temperature=0`.",
            "2. Separate clinical symptom extraction from general FAQ classification for borderline Harbor Dental tickets.",
            "3. Track retrieval MRR@k alongside action/category accuracy.",
        ]
    )

    eval_md_path.parent.mkdir(parents=True, exist_ok=True)
    eval_md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
