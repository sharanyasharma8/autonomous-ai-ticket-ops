"""Checkpointed LangGraph workflow for classifying and resolving support tickets.

The graph deliberately separates classification, evidence retrieval,
resolution planning, human approval, and tool execution. Its default tools
are simulated and side-effect-free; production integrations must preserve
the approval node and use the allowlisted tool interface.
"""
import os
from typing import Any, TypedDict

# Ticket state contains JSON-compatible data only; keep checkpoint deserialization strict.
os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.agents.classifier import (
    VALID_CATEGORIES,
    ClassificationResult,
    Classifier,
    HeuristicClassifier,
)
from app.agents.retrieval import InMemoryKnowledgeRetriever, KnowledgeRetriever
from app.agents.tools import SimulatedTicketToolExecutor, TicketToolExecutor
from app.config import Settings, get_settings


class TicketState(TypedDict, total=False):
    ticket_id: str
    title: str
    description: str
    category: str
    confidence: float
    decision: str
    approval_stage: str | None
    confidence_review_approved: bool
    action_approved: bool
    approval_reviewer: str | None
    approval_reason: str | None
    escalation_reason: str | None
    retrieved_documents: list[dict[str, str]]
    evidence_found: bool
    resolution_type: str
    resolution_summary: str
    response_draft: str
    tool_name: str
    tool_input: dict[str, object]
    tool_result: dict[str, object]


def make_classify_node(classifier: Classifier, confidence_threshold: float):
    def classify_node(state: TicketState) -> dict[str, Any]:
        result: ClassificationResult = classifier.classify(
            state["title"], state["description"]
        )
        needs_review = result.confidence < confidence_threshold
        return {
            "category": result.category,
            "confidence": result.confidence,
            "decision": "escalate" if needs_review else "continue",
            "approval_stage": "confidence_review" if needs_review else None,
            "escalation_reason": (
                "Classification confidence is below the configured threshold."
                if needs_review
                else None
            ),
        }

    return classify_node


def default_classifier(settings_override: Settings | None = None) -> Classifier:
    """Use the configured LLM classifier or the deterministic local fallback."""
    active_settings = settings_override or get_settings()
    if active_settings.openai_api_key:
        from app.agents.openai_classifier import OpenAIClassifier

        return OpenAIClassifier(
            api_key=active_settings.openai_api_key,
            model=active_settings.openai_model,
        )
    return HeuristicClassifier()


def _confidence_review_node(state: TicketState) -> dict[str, Any]:
    """Pause low-confidence tickets until a human explicitly authorizes review."""
    response = interrupt(
        {
            "stage": "confidence_review",
            "ticket_id": state["ticket_id"],
            "category": state.get("category"),
            "confidence": state.get("confidence"),
            "reason": state.get("escalation_reason"),
            "message": (
                "Classification confidence is below threshold. Approve to "
                "continue to evidence retrieval, or reject to keep the ticket escalated."
            ),
        }
    )
    approval = response if isinstance(response, dict) else {}
    approved = approval.get("approved") is True
    reason = approval.get("reason")
    return {
        "confidence_review_approved": approved,
        "approval_reviewer": approval.get("reviewer"),
        "approval_reason": reason,
        "approval_stage": None,
        "decision": "continue" if approved else "escalate",
        "escalation_reason": (
            None
            if approved
            else str(reason or "Human reviewer did not approve low-confidence processing.")
        ),
    }


def make_retrieval_node(retriever: KnowledgeRetriever):
    def retrieve_node(state: TicketState) -> dict[str, Any]:
        query = f"{state['title']} {state['description']}"
        documents = retriever.search(
            query=query,
            category=state.get("category", "general"),
            limit=3,
        )
        retrieved = [
            {
                "id": document.id,
                "category": document.category,
                "title": document.title,
                "content": document.content,
                "source": document.source,
            }
            for document in documents
        ]
        return {
            "retrieved_documents": retrieved,
            "evidence_found": bool(retrieved),
        }

    return retrieve_node


def make_resolution_node(tool_name: str, resolution_type: str, summary: str):
    def resolution_node(state: TicketState) -> dict[str, Any]:
        documents = state.get("retrieved_documents", [])
        evidence_titles = ", ".join(document["title"] for document in documents)
        response_draft = (
            f"{summary} Guidance reviewed: {evidence_titles}. "
            "This is a draft for human review, not a completed external action."
        )
        return {
            "resolution_type": resolution_type,
            "resolution_summary": summary,
            "response_draft": response_draft,
            "tool_name": tool_name,
            "tool_input": {
                "ticket_id": state["ticket_id"],
                "category": state.get("category", "general"),
                "evidence_ids": [document["id"] for document in documents],
            },
            "approval_stage": "tool_execution",
        }

    return resolution_node


def _human_approval_node(state: TicketState) -> dict[str, Any]:
    """Interrupt before every tool call; resume data is treated as untrusted."""
    response = interrupt(
        {
            "stage": "tool_execution",
            "ticket_id": state["ticket_id"],
            "category": state.get("category"),
            "tool_name": state.get("tool_name"),
            "tool_input": state.get("tool_input", {}),
            "resolution_summary": state.get("resolution_summary"),
            "response_draft": state.get("response_draft"),
            "evidence": [
                {"id": document["id"], "title": document["title"], "source": document["source"]}
                for document in state.get("retrieved_documents", [])
            ],
            "message": "Approve this proposed operation before the tool is executed.",
        }
    )
    approval = response if isinstance(response, dict) else {}
    approved = approval.get("approved") is True
    reason = approval.get("reason")
    return {
        "action_approved": approved,
        "approval_reviewer": approval.get("reviewer"),
        "approval_reason": reason,
        "approval_stage": None,
        "decision": "continue" if approved else "escalate",
        "escalation_reason": (
            None
            if approved
            else str(reason or "Human reviewer did not approve the proposed tool action.")
        ),
    }


def make_tool_node(executor: TicketToolExecutor, tool_name: str):
    def execute_node(state: TicketState) -> dict[str, Any]:
        receipt = executor.execute(
            tool_name=tool_name,
            ticket_id=state["ticket_id"],
            arguments=state.get("tool_input", {}),
        )
        return {"tool_result": receipt}

    return execute_node


def _escalate_node(state: TicketState) -> dict[str, Any]:
    return {
        "decision": "escalate",
        "approval_stage": None,
        "escalation_reason": state.get("escalation_reason")
        or "The ticket requires manual handling.",
    }


def _finalize_node(state: TicketState) -> dict[str, Any]:
    return {
        "decision": "resolved",
        "approval_stage": None,
        "escalation_reason": None,
        "resolution_summary": state.get("resolution_summary")
        or "The approved ticket operation completed.",
    }


def _route_after_retrieval(state: TicketState) -> str:
    if not state.get("evidence_found"):
        return "no_evidence"
    category = state.get("category", "general")
    return category if category in VALID_CATEGORIES else "general"


def _route_after_action_approval(state: TicketState) -> str:
    if state.get("action_approved") is not True:
        return "reject"
    return {
        "create_billing_case": "billing",
        "run_technical_diagnostics": "technical",
        "create_account_verification_case": "account",
        "create_general_followup": "general",
    }.get(state.get("tool_name", ""), "reject")


def build_graph(
    classifier: Classifier | None = None,
    retriever: KnowledgeRetriever | None = None,
    tool_executor: TicketToolExecutor | None = None,
    checkpointer: object | None = None,
    settings_override: Settings | None = None,
):
    """Build the workflow with injectable dependencies and a durable saver.

    When no checkpointer is passed, an in-memory saver is used for examples
    and isolated tests. Worker tasks use open_ticket_graph(), which selects
    a persistent SQLite or PostgreSQL checkpointer from application config.
    """
    active_settings = settings_override or get_settings()
    active_classifier = classifier or default_classifier(active_settings)
    active_retriever = retriever or InMemoryKnowledgeRetriever()
    active_executor = tool_executor or SimulatedTicketToolExecutor()

    graph = StateGraph(TicketState)
    graph.add_node(
        "classify",
        make_classify_node(
            active_classifier,
            active_settings.classification_confidence_threshold,
        ),
    )
    graph.add_node("confidence_review", _confidence_review_node)
    graph.add_node("retrieve_knowledge", make_retrieval_node(active_retriever))
    graph.add_node(
        "billing_resolution",
        make_resolution_node(
            "create_billing_case",
            "billing",
            "Prepare a billing support case using the retrieved payment guidance.",
        ),
    )
    graph.add_node(
        "technical_resolution",
        make_resolution_node(
            "run_technical_diagnostics",
            "technical",
            "Prepare a technical diagnostic case using the retrieved incident guidance.",
        ),
    )
    graph.add_node(
        "account_resolution",
        make_resolution_node(
            "create_account_verification_case",
            "account",
            "Prepare an account verification case; do not change credentials automatically.",
        ),
    )
    graph.add_node(
        "general_resolution",
        make_resolution_node(
            "create_general_followup",
            "general",
            "Prepare a general support follow-up using the retrieved triage guidance.",
        ),
    )
    graph.add_node("human_approval", _human_approval_node)
    graph.add_node(
        "execute_billing_tool",
        make_tool_node(active_executor, "create_billing_case"),
    )
    graph.add_node(
        "execute_technical_tool",
        make_tool_node(active_executor, "run_technical_diagnostics"),
    )
    graph.add_node(
        "execute_account_tool",
        make_tool_node(active_executor, "create_account_verification_case"),
    )
    graph.add_node(
        "execute_general_tool",
        make_tool_node(active_executor, "create_general_followup"),
    )
    graph.add_node("escalate", _escalate_node)
    graph.add_node("finalize", _finalize_node)

    graph.add_edge(START, "classify")
    graph.add_conditional_edges(
        "classify",
        lambda state: (
            "retrieve"
            if state.get("confidence", 0.0)
            >= active_settings.classification_confidence_threshold
            else "review"
        ),
        {"retrieve": "retrieve_knowledge", "review": "confidence_review"},
    )
    graph.add_conditional_edges(
        "confidence_review",
        lambda state: (
            "retrieve" if state.get("confidence_review_approved") is True else "reject"
        ),
        {"retrieve": "retrieve_knowledge", "reject": "escalate"},
    )
    graph.add_conditional_edges(
        "retrieve_knowledge",
        _route_after_retrieval,
        {
            "billing": "billing_resolution",
            "technical": "technical_resolution",
            "account": "account_resolution",
            "general": "general_resolution",
            "no_evidence": "escalate",
        },
    )

    for resolution_node in (
        "billing_resolution",
        "technical_resolution",
        "account_resolution",
        "general_resolution",
    ):
        graph.add_edge(resolution_node, "human_approval")

    graph.add_conditional_edges(
        "human_approval",
        _route_after_action_approval,
        {
            "billing": "execute_billing_tool",
            "technical": "execute_technical_tool",
            "account": "execute_account_tool",
            "general": "execute_general_tool",
            "reject": "escalate",
        },
    )
    for tool_node in (
        "execute_billing_tool",
        "execute_technical_tool",
        "execute_account_tool",
        "execute_general_tool",
    ):
        graph.add_edge(tool_node, "finalize")

    graph.add_edge("escalate", END)
    graph.add_edge("finalize", END)

    return graph.compile(checkpointer=checkpointer or InMemorySaver())


# Convenient in-memory graph for local inspection and isolated graph tests.
# Celery workers use the persistent graph factory in checkpointing.py.
ticket_graph = build_graph()
