"""
LangGraph orchestration for ticket processing.

Today's graph is deliberately linear: classify -> route -> END. There's
no branch to a Retrieval/Resolution node yet because that agent doesn't
exist (Phase 3). Building the graph now, even linear, means Phase 3 adds
a node and an edge rather than restructuring this into a graph for the
first time under time pressure.
"""
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.classifier import Classifier, HeuristicClassifier
from app.config import Settings, get_settings

settings = get_settings()


class TicketState(TypedDict):
    ticket_id: str
    title: str
    description: str
    category: str | None
    confidence: float | None
    decision: str | None  # "escalate" | "continue"


def make_classify_node(classifier: Classifier):
    def classify_node(state: TicketState) -> TicketState:
        result = classifier.classify(state["title"], state["description"])
        return {**state, "category": result.category, "confidence": result.confidence}

    return classify_node


def route_node(state: TicketState) -> TicketState:
    confidence = state["confidence"] or 0.0
    decision = (
        "continue"
        if confidence >= settings.classification_confidence_threshold
        else "escalate"
    )
    return {**state, "decision": decision}


def default_classifier(settings_override: Settings | None = None) -> Classifier:
    """Real classifier if an API key is configured, heuristic placeholder
    otherwise. Accepts an explicit settings override for testing without
    depending on environment variables."""
    s = settings_override or settings
    if s.openai_api_key:
        from app.agents.openai_classifier import OpenAIClassifier

        return OpenAIClassifier(api_key=s.openai_api_key, model=s.openai_model)
    return HeuristicClassifier()


def build_graph(classifier: Classifier | None = None):
    """Build and compile the ticket-processing graph.

    Accepts an injected classifier (for tests / explicit override);
    defaults to `default_classifier()`.
    """
    classifier = classifier or default_classifier()

    graph = StateGraph(TicketState)
    graph.add_node("classify", make_classify_node(classifier))
    graph.add_node("route", route_node)
    graph.add_edge(START, "classify")
    graph.add_edge("classify", "route")
    graph.add_edge("route", END)

    return graph.compile()


# Module-level compiled graph using default_classifier() - what
# app/tasks.py actually runs against in the worker process. Falls back
# to HeuristicClassifier automatically if OPENAI_API_KEY isn't set.
ticket_graph = build_graph()
