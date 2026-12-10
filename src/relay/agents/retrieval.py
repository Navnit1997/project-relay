"""Retrieval sub-agent: queries pgvector over the current tenant's KB only."""

from __future__ import annotations

from relay.contracts import RetrievedPassage, TicketInput
from relay.gateway import ModelGateway
from relay.store import Store


class RetrievalAgent:
    """Retrieves top-k KB passages strictly scoped to ticket.tenant."""

    def __init__(self, gateway: ModelGateway, store: Store, top_k: int = 4) -> None:
        self.gateway = gateway
        self.store = store
        self.top_k = top_k

    def run(self, ticket: TicketInput) -> list[RetrievedPassage]:
        query_text = f"{ticket.subject}\n{ticket.body}".strip()
        if not query_text:
            query_text = ticket.customer_ref
        query_embedding = self.gateway.embed(query_text)
        return self.store.search_kb(
            tenant=ticket.tenant,
            query_embedding=query_embedding,
            top_k=self.top_k,
        )
