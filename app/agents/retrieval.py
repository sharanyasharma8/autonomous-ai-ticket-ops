"""Small, replaceable knowledge retrieval layer for ticket resolution.

The default implementation is deliberately local and deterministic. It
keeps the graph runnable without a vector database while preserving a
retriever interface that can later be backed by Qdrant or another store.
"""
import re
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class KnowledgeDocument:
    id: str
    category: str
    title: str
    content: str
    source: str


class KnowledgeRetriever(Protocol):
    def search(
        self, query: str, category: str, limit: int = 3
    ) -> list[KnowledgeDocument]:
        """Return relevant documents visible to the current ticket workflow."""


DEFAULT_DOCUMENTS = (
    KnowledgeDocument(
        id="billing-duplicate-charge",
        category="billing",
        title="Investigating duplicate or incorrect charges",
        content=(
            "Compare the invoice and payment references, verify whether each "
            "charge settled, and collect the evidence before opening a billing "
            "case. Do not issue a refund or alter a payment automatically."
        ),
        source="knowledge-base/billing/duplicate-charges",
    ),
    KnowledgeDocument(
        id="technical-service-incident",
        category="technical",
        title="Collecting evidence for a technical incident",
        content=(
            "Capture the error message, timestamp, affected endpoint, and "
            "request identifier. Check for a known service incident and attach "
            "the diagnostic context to a technical support case. Do not change "
            "production infrastructure automatically."
        ),
        source="knowledge-base/technical/incident-triage",
    ),
    KnowledgeDocument(
        id="account-identity-verification",
        category="account",
        title="Account access and identity verification",
        content=(
            "For login, password, or locked-account requests, verify account "
            "ownership using the approved identity process before changing "
            "credentials or account access. Create a verification case when "
            "additional review is required."
        ),
        source="knowledge-base/account/identity-verification",
    ),
    KnowledgeDocument(
        id="general-support-triage",
        category="general",
        title="General support request triage",
        content=(
            "For a general support question or issue, summarize the request, "
            "record the relevant context, and create a follow-up for the "
            "support team. Ask for missing details rather than assuming facts."
        ),
        source="knowledge-base/general/support-triage",
    ),
)


def _tokens(value: str) -> set[str]:
    return {token for token in re.findall(r"[a-z0-9]+", value.lower()) if len(token) > 2}


class InMemoryKnowledgeRetriever:
    """Deterministic lexical retriever over a small local knowledge base."""

    def __init__(self, documents: tuple[KnowledgeDocument, ...] = DEFAULT_DOCUMENTS):
        self._documents = documents

    def search(
        self, query: str, category: str, limit: int = 3
    ) -> list[KnowledgeDocument]:
        query_tokens = _tokens(query)
        if not query_tokens or limit < 1:
            return []

        ranked: list[tuple[int, KnowledgeDocument]] = []
        for document in self._documents:
            if document.category not in {category, "general"}:
                continue
            document_tokens = _tokens(f"{document.title} {document.content}")
            overlap = len(query_tokens & document_tokens)
            if overlap:
                ranked.append((overlap, document))

        ranked.sort(key=lambda item: (-item[0], item[1].id))
        return [document for _, document in ranked[:limit]]
