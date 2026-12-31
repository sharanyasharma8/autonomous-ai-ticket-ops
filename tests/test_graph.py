import uuid
from dataclasses import dataclass

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from app.agents.classifier import ClassificationResult
from app.agents.graph import build_graph
from app.agents.retrieval import KnowledgeDocument


@dataclass
class FakeClassifier:
    category: str
    confidence: float

    def classify(self, title: str, description: str) -> ClassificationResult:
        return ClassificationResult(category=self.category, confidence=self.confidence)


class MatchingRetriever:
    def search(self, query: str, category: str, limit: int = 3):
        return [
            KnowledgeDocument(
                id=f"{category}-test-guidance",
                category=category,
                title=f"{category.title()} guidance",
                content="Test guidance for the requested ticket category.",
                source=f"tests/fixtures/{category}",
            )
        ]



class FailingRetriever:
    def search(self, query: str, category: str, limit: int = 3):
        raise RuntimeError("MCP server timed out")


class EmptyRetriever:
    def search(self, query: str, category: str, limit: int = 3):
        return []


class RecordingExecutor:
    def __init__(self):
        self.calls = []

    def execute(self, tool_name, ticket_id, arguments):
        self.calls.append((tool_name, ticket_id, dict(arguments)))
        return {
            "tool_name": tool_name,
            "status": "simulated",
            "external_side_effects": False,
        }


class FailingExecutor:
    def execute(self, tool_name, ticket_id, arguments):
        raise RuntimeError("temporary upstream failure")


def make_graph(
    category="billing",
    confidence=0.9,
    retriever=None,
    executor=None,
    checkpointer=None,
):
    return build_graph(
        classifier=FakeClassifier(category=category, confidence=confidence),
        retriever=retriever or MatchingRetriever(),
        tool_executor=executor or RecordingExecutor(),
        checkpointer=checkpointer,
    )


def invoke(graph, ticket_id="test-ticket"):
    config = {"configurable": {"thread_id": ticket_id}}
    result = graph.invoke(
        {
            "ticket_id": ticket_id,
            "title": "A support request",
            "description": "Please investigate this request.",
            "category": "",
            "confidence": 0.0,
            "decision": "",
        },
        config=config,
    )
    return result, config


def resume(graph, config, approved, reason="reviewed"):
    return graph.invoke(
        Command(
            resume={
                "approved": approved,
                "reviewer": "test-reviewer",
                "reason": reason,
                "approval_id": str(uuid.uuid4()),
            }
        ),
        config=config,
    )


def test_high_confidence_routes_to_category_resolution_and_pauses_before_tool():
    graph = make_graph()
    result, _ = invoke(graph)

    assert result["category"] == "billing"
    assert result["confidence"] == 0.9
    assert result["resolution_type"] == "billing"
    assert result["tool_name"] == "create_support_case"
    assert result["approval_stage"] == "tool_execution"
    assert result["__interrupt__"][0].value["stage"] == "tool_execution"
    assert result["__interrupt__"][0].value["approval_nonce"]


def test_low_confidence_requires_human_review_before_retrieval():
    graph = make_graph(confidence=0.2)
    result, config = invoke(graph)

    assert result["approval_stage"] == "confidence_review"
    assert result["__interrupt__"][0].value["stage"] == "confidence_review"

    rejected = resume(graph, config, approved=False, reason="Insufficient confidence")
    assert rejected["decision"] == "escalate"
    assert rejected.get("tool_result") is None


def test_approved_low_confidence_review_continues_to_separate_action_approval():
    graph = make_graph(confidence=0.2)
    result, config = invoke(graph)

    resumed = resume(graph, config, approved=True)
    assert resumed["category"] == "billing"
    assert resumed["approval_stage"] == "tool_execution"
    assert resumed["__interrupt__"][0].value["stage"] == "tool_execution"


@pytest.mark.parametrize(
    ("category", "tool_name"),
    [
        ("billing", "create_support_case"),
        ("technical", "run_ticket_diagnostics"),
        ("account", "create_support_case"),
        ("general", "create_support_case"),
    ],
)
def test_retrieval_routes_to_distinct_resolution_and_tool_nodes(category, tool_name):
    graph = make_graph(category=category)
    result, _ = invoke(graph, ticket_id=f"ticket-{category}")

    assert result["resolution_type"] == category
    assert result["tool_name"] == tool_name


def test_missing_retrieval_evidence_escalates_without_tool_execution():
    executor = RecordingExecutor()
    graph = make_graph(retriever=EmptyRetriever(), executor=executor)
    result, _ = invoke(graph)

    assert result["decision"] == "escalate"
    assert result["escalation_reason"] == "The ticket requires manual handling."
    assert result.get("tool_result") is None
    assert executor.calls == []


def test_rejected_tool_approval_never_executes_tool():
    executor = RecordingExecutor()
    graph = make_graph(executor=executor)
    result, config = invoke(graph)

    rejected = resume(graph, config, approved=False, reason="Needs more evidence")
    assert rejected["decision"] == "escalate"
    assert rejected.get("tool_result") is None
    assert executor.calls == []


def test_approved_tool_runs_only_the_allowlisted_executor():
    executor = RecordingExecutor()
    graph = make_graph(executor=executor)
    result, config = invoke(graph)

    completed = resume(graph, config, approved=True)
    assert completed["decision"] == "resolved"
    assert completed["tool_result"]["status"] == "simulated"
    assert completed["tool_result"]["external_side_effects"] is False
    assert [call[0] for call in executor.calls] == ["create_support_case"]
    assert executor.calls[0][2]["approval_id"]


def test_tool_failure_escalates_instead_of_marking_ticket_resolved():
    graph = make_graph(executor=FailingExecutor())
    _, config = invoke(graph)

    failed = resume(graph, config, approved=True)
    assert failed["decision"] == "escalate"
    assert failed["tool_result"]["status"] == "failed"
    assert "approved tool operation failed" in failed["escalation_reason"]


def test_sqlite_checkpoint_resumes_after_graph_is_rebuilt(tmp_path):
    checkpoint_file = tmp_path / "graph-checkpoints.sqlite3"
    config = {"configurable": {"thread_id": "durable-ticket"}}

    with SqliteSaver.from_conn_string(str(checkpoint_file)) as checkpointer:
        graph = make_graph(checkpointer=checkpointer)
        result = graph.invoke(
            {
                "ticket_id": "durable-ticket",
                "title": "Invoice duplicate charge",
                "description": "Please investigate the duplicate payment.",
                "category": "",
                "confidence": 0.0,
                "decision": "",
            },
            config=config,
        )
        assert result["approval_stage"] == "tool_execution"

    with SqliteSaver.from_conn_string(str(checkpoint_file)) as checkpointer:
        rebuilt_graph = make_graph(checkpointer=checkpointer)
        completed = resume(rebuilt_graph, config, approved=True)

    assert completed["decision"] == "resolved"
    assert completed["tool_result"]["status"] == "simulated"


def test_retrieval_failure_escalates_without_running_any_write_tool():
    executor = RecordingExecutor()
    graph = make_graph(retriever=FailingRetriever(), executor=executor)
    result, _ = invoke(graph)

    assert result["decision"] == "escalate"
    assert result["retrieval_error_code"] == "KNOWLEDGE_RETRIEVAL_FAILED"
    assert result["escalation_reason"] == (
        "Knowledge retrieval failed. The ticket requires manual handling."
    )
    assert executor.calls == []
