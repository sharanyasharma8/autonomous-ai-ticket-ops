from dataclasses import dataclass

from app.agents.classifier import ClassificationResult
from app.agents.graph import build_graph, ticket_graph


@dataclass
class FakeClassifier:
    """Fixed-output classifier so routing logic can be tested in
    isolation from the heuristic classifier's actual scoring."""

    category: str
    confidence: float

    def classify(self, title: str, description: str) -> ClassificationResult:
        return ClassificationResult(category=self.category, confidence=self.confidence)


def run_graph(classifier):
    graph = build_graph(classifier=classifier)
    return graph.invoke(
        {
            "ticket_id": "test-ticket",
            "title": "some title",
            "description": "some description",
            "category": None,
            "confidence": None,
            "decision": None,
        }
    )


def test_high_confidence_continues():
    result = run_graph(FakeClassifier(category="billing", confidence=0.9))
    assert result["category"] == "billing"
    assert result["confidence"] == 0.9
    assert result["decision"] == "continue"


def test_low_confidence_escalates():
    result = run_graph(FakeClassifier(category="general", confidence=0.2))
    assert result["decision"] == "escalate"


def test_confidence_exactly_at_threshold_continues():
    # route_node uses >=, so a result exactly at the configured
    # threshold (0.6 by default) should continue, not escalate.
    result = run_graph(FakeClassifier(category="technical", confidence=0.6))
    assert result["decision"] == "continue"


def test_default_ticket_graph_runs_end_to_end_with_heuristic_classifier():
    result = ticket_graph.invoke(
        {
            "ticket_id": "test-ticket",
            "title": "Double charged on my invoice",
            "description": "Please issue a refund for the duplicate payment.",
            "category": None,
            "confidence": None,
            "decision": None,
        }
    )
    assert result["category"] == "billing"
    assert result["decision"] in {"continue", "escalate"}
