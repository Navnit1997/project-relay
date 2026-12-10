"""Typer CLI for Project Relay."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from relay.approval import ApprovalError, ApprovalService
from relay.config import Settings
from relay.eval_runner import run_evaluation
from relay.gateway import ModelGateway
from relay.queue_worker import run_inboxes, seed_all_kbs
from relay.report import build_client_report, build_internal_report
from relay.store import PostgresStore

app = typer.Typer(help="Project Relay multi-agent support desk CLI.")
queue_app = typer.Typer(help="Human-in-the-loop approval queue commands.")
app.add_typer(queue_app, name="queue")


def _build_runtime() -> tuple[Settings, PostgresStore, ModelGateway]:
    settings = Settings.from_env()
    store = PostgresStore(settings.database_url, settings.app_database_url)
    gateway = ModelGateway(settings=settings, store=store)
    return settings, store, gateway


@app.command()
def migrate(
    sql_path: Path = typer.Option(Path("migrations/001_init.sql"), help="Migration SQL file."),
) -> None:
    """Apply PostgreSQL schema, pgvector extension, and RLS policies."""
    settings = Settings.from_env()
    store = PostgresStore(settings.database_url, settings.app_database_url)
    store.migrate(sql_path)
    typer.echo(f"Applied migrations from {sql_path}")


@app.command()
def seed() -> None:
    """Embed and seed both tenant knowledge bases into PostgreSQL."""
    settings, store, gateway = _build_runtime()
    total = seed_all_kbs(settings, store, gateway)
    typer.echo(f"Seeded {total} KB articles with embeddings.")


@app.command()
def run(
    inbox: list[Path] = typer.Option(..., "--inbox", help="Path(s) to ticket JSONL file(s)."),
) -> None:
    """Enqueue and process ticket inbox(es) via durable worker queue."""
    settings, store, gateway = _build_runtime()
    summary = run_inboxes(inbox_paths=inbox, settings=settings, store=store, gateway=gateway)
    typer.echo(json.dumps(summary, indent=2))


@app.command("eval")
def eval_cmd(
    runs: int = typer.Option(5, "--runs", help="Number of evaluation passes over golden set."),
) -> None:
    """Run repeatable evaluation over golden.jsonl and generate docs/EVAL.md."""
    settings, store, gateway = _build_runtime()
    result = run_evaluation(runs=runs, settings=settings, store=store, gateway=gateway)
    typer.echo(
        f"Completed {result['runs']} eval runs. Action stability: {result['stability']:.1%}"
    )


@app.command()
def report(
    view: str = typer.Option("internal", "--view", help="'internal' or 'client'."),
    tenant: Optional[str] = typer.Option(None, "--tenant", help="Tenant for client view."),
) -> None:
    """Print internal operator metrics or client-safe outcome summary."""
    settings = Settings.from_env()
    store = PostgresStore(settings.database_url, settings.app_database_url)
    if view == "internal":
        payload = build_internal_report(store)
    elif view == "client":
        if not tenant:
            raise typer.BadParameter("--tenant is required for --view client")
        payload = build_client_report(store, tenant=tenant)
    else:
        raise typer.BadParameter("--view must be 'internal' or 'client'")
    typer.echo(json.dumps(payload, indent=2))


@queue_app.command("list")
def queue_list(
    status: str = typer.Option("pending_approval", "--status", help="Filter by decision status."),
) -> None:
    """List tickets in the approval queue."""
    settings = Settings.from_env()
    store = PostgresStore(settings.database_url, settings.app_database_url)
    svc = ApprovalService(store=store, out_dir=settings.out_dir)
    rows = svc.list_queue(status=status)
    if not rows:
        typer.echo(f"No tickets with status '{status}'.")
        return
    for r in rows:
        typer.echo(
            f"[{r['tenant']}] {r['ticket_id']} | {r['action']} | {r['priority']} | refs={r['kb_refs']}"
        )


@queue_app.command("show")
def queue_show(ticket_id: str = typer.Argument(..., help="Ticket ID to inspect.")) -> None:
    """Show full draft, metadata, and audit trail for one ticket."""
    settings = Settings.from_env()
    store = PostgresStore(settings.database_url, settings.app_database_url)
    svc = ApprovalService(store=store, out_dir=settings.out_dir)
    try:
        info = svc.show_ticket(ticket_id)
    except ApprovalError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    typer.echo(json.dumps(info, indent=2, default=str))


@queue_app.command("approve")
def queue_approve(
    ticket_id: str = typer.Argument(..., help="Ticket ID to approve."),
    by: str = typer.Option("human-operator", "--by", help="Approver identifier."),
) -> None:
    """Approve a pending draft and write it once to out/outbox.jsonl."""
    settings = Settings.from_env()
    store = PostgresStore(settings.database_url, settings.app_database_url)
    svc = ApprovalService(store=store, out_dir=settings.out_dir)
    try:
        rec = svc.approve(ticket_id, approved_by=by)
    except ApprovalError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    typer.echo(f"Approved {rec.ticket_id} ({rec.tenant}) -> outbox written by {rec.approved_by}")


@queue_app.command("reject")
def queue_reject(
    ticket_id: str = typer.Argument(..., help="Ticket ID to reject."),
    reason: str = typer.Option(..., "--reason", help="Reason for rejection."),
    by: str = typer.Option("human-operator", "--by", help="Reviewer identifier."),
) -> None:
    """Reject a pending draft with a reason and trigger up to one re-draft."""
    settings, store, gateway = _build_runtime()
    svc = ApprovalService(store=store, gateway=gateway, out_dir=settings.out_dir)
    try:
        updated = svc.reject(ticket_id, reason=reason, rejected_by=by)
    except ApprovalError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    typer.echo(
        f"Rejected {ticket_id}. New status: {updated['status']} (rejections={updated['rejection_count']})"
    )


if __name__ == "__main__":
    app()
