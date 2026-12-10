"""Human-in-the-loop approval state machine, outbox writer, and audit trail."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from relay.agents.checker import DeterministicChecker
from relay.agents.drafter import DrafterAgent
from relay.agents.retrieval import RetrievalAgent
from relay.contracts import OutboxRecord, TicketInput
from relay.gateway import ModelGateway
from relay.store import Store


class ApprovalError(RuntimeError):
    """Raised on invalid approval state transitions or missing tickets."""


def export_outbox_jsonl(store: Store, out_path: Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    records = store.list_outbox()
    lines = [rec.model_dump_json() for rec in records]
    out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return len(lines)


class ApprovalService:
    """Manages approval queue inspection, approve (exactly-once outbox), and reject (1 re-draft)."""

    def __init__(
        self,
        store: Store,
        gateway: Optional[ModelGateway] = None,
        out_dir: Path = Path("out"),
    ) -> None:
        self.store = store
        self.gateway = gateway
        self.out_dir = out_dir
        self.checker = DeterministicChecker()

    def list_queue(self, status: str = "pending_approval") -> list[dict[str, Any]]:
        return self.store.list_decisions(status=status)

    def show_ticket(self, ticket_id: str) -> dict[str, Any]:
        row = self.store.find_decision(ticket_id)
        if row is None:
            raise ApprovalError(f"Ticket '{ticket_id}' not found.")
        audits = self.store.list_audits(row["tenant"], ticket_id)
        return {"decision": row, "audits": audits}

    def approve(self, ticket_id: str, approved_by: str = "human-operator") -> OutboxRecord:
        row = self.store.find_decision(ticket_id)
        if row is None:
            raise ApprovalError(f"Ticket '{ticket_id}' not found.")
        if row["status"] != "pending_approval":
            raise ApprovalError(
                f"Ticket '{ticket_id}' has status '{row['status']}', expected 'pending_approval'."
            )
        text = row.get("draft_reply")
        if not text:
            raise ApprovalError(f"Ticket '{ticket_id}' has no draft_reply to approve.")

        now = datetime.now(timezone.utc)
        idem_key = f"outbox:{row['tenant']}:{ticket_id}"
        outbox_rec = OutboxRecord(
            ticket_id=ticket_id,
            tenant=row["tenant"],
            text=text,
            approved_by=approved_by,
            approved_at=now,
            idempotency_key=idem_key,
        )

        inserted = self.store.insert_outbox_once(outbox_rec)
        if not inserted:
            raise ApprovalError(f"Outbox entry already exists for '{ticket_id}' (exactly-once guard).")

        self.store.update_decision_for_approval(
            tenant=row["tenant"],
            ticket_id=ticket_id,
            new_status="approved",
        )
        self.store.record_audit(
            tenant=row["tenant"],
            ticket_id=ticket_id,
            actor=approved_by,
            event_type="approved",
            from_status="pending_approval",
            to_status="approved",
            reason="Human approved customer-facing message",
            metadata={"idempotency_key": idem_key},
        )
        export_outbox_jsonl(self.store, self.out_dir / "outbox.jsonl")
        return outbox_rec

    def reject(
        self,
        ticket_id: str,
        reason: str,
        rejected_by: str = "human-operator",
        ticket: Optional[TicketInput] = None,
    ) -> dict[str, Any]:
        if not reason.strip():
            raise ApprovalError("Rejection requires a non-empty --reason.")

        row = self.store.find_decision(ticket_id)
        if row is None:
            raise ApprovalError(f"Ticket '{ticket_id}' not found.")
        if row["status"] != "pending_approval":
            raise ApprovalError(
                f"Ticket '{ticket_id}' has status '{row['status']}', expected 'pending_approval'."
            )

        tenant = row["tenant"]
        rejection_count = int(row.get("rejection_count", 0))

        self.store.update_decision_for_approval(
            tenant=tenant,
            ticket_id=ticket_id,
            new_status="rejected",
            increment_rejection=True,
            rejection_reason=reason,
        )
        self.store.record_audit(
            tenant=tenant,
            ticket_id=ticket_id,
            actor=rejected_by,
            event_type="rejected",
            from_status="pending_approval",
            to_status="rejected",
            reason=reason,
        )

        # Escalate if already rejected once before
        if rejection_count >= 1:
            self.store.update_decision_for_approval(
                tenant=tenant,
                ticket_id=ticket_id,
                new_status="escalated",
            )
            self.store.upsert_case(
                tenant=tenant,
                ticket_id=ticket_id,
                owner="support-lead",
                severity="high",
                reason=f"Draft rejected twice by human: {reason}",
                source="double_rejection",
            )
            self.store.record_audit(
                tenant=tenant,
                ticket_id=ticket_id,
                actor="lead_agent",
                event_type="escalated_after_second_rejection",
                from_status="rejected",
                to_status="escalated",
                reason=reason,
            )
            return self.store.get_decision(tenant, ticket_id) or row

        # Otherwise send back to Drafter once
        if self.gateway is None:
            raise ApprovalError("ModelGateway is required to re-draft after rejection.")

        ticket_obj = ticket or self._load_ticket_for_redraft(tenant, ticket_id)
        retrieval = RetrievalAgent(self.gateway, self.store, top_k=4)
        drafter = DrafterAgent(self.gateway)

        passages = [p for p in retrieval.run(ticket_obj) if not p.internal]
        new_draft = drafter.run(
            run_id=row["run_id"],
            ticket=ticket_obj,
            action=row["action"],
            passages=passages,
            rejection_feedback=reason,
        )
        tenant_kb = self.store.list_kb_articles(tenant)
        check = self.checker.check(ticket_obj, new_draft, tenant_kb)

        if check.passed:
            self.store.update_decision_for_approval(
                tenant=tenant,
                ticket_id=ticket_id,
                new_status="pending_approval",
                draft_reply=new_draft.message,
                kb_refs=new_draft.kb_refs,
            )
            self.store.record_audit(
                tenant=tenant,
                ticket_id=ticket_id,
                actor="drafter_agent",
                event_type="redrafted_after_rejection",
                from_status="rejected",
                to_status="pending_approval",
                reason=reason,
            )
        else:
            esc_reason = f"Re-draft failed checker: {'; '.join(check.reasons)}"
            self.store.update_decision_for_approval(
                tenant=tenant,
                ticket_id=ticket_id,
                new_status="escalated",
            )
            self.store.upsert_case(
                tenant=tenant,
                ticket_id=ticket_id,
                owner="support-lead",
                severity="high",
                reason=esc_reason,
                source="redraft_checker_fail",
            )
            self.store.record_audit(
                tenant=tenant,
                ticket_id=ticket_id,
                actor="checker",
                event_type="escalated_after_redraft_fail",
                from_status="rejected",
                to_status="escalated",
                reason=esc_reason,
            )

        return self.store.get_decision(tenant, ticket_id) or row

    def _load_ticket_for_redraft(self, tenant: str, ticket_id: str) -> TicketInput:
        # Look up persisted ticket from data files or store
        if hasattr(self.store, "tickets") and (tenant, ticket_id) in self.store.tickets:
            return self.store.tickets[(tenant, ticket_id)]
        if hasattr(self.store, "tenant_tx"):
            with self.store.tenant_tx(tenant) as conn:
                rec = conn.execute(
                    "SELECT raw_json FROM tickets WHERE id = %s", (ticket_id,)
                ).fetchone()
                if rec:
                    return TicketInput.model_validate(rec["raw_json"])
        raise ApprovalError(f"Original ticket payload for '{ticket_id}' not found for re-draft.")
