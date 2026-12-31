"""Typed MCP tool output contracts.

Input schemas are generated from the annotated MCP tool function signatures.
These Pydantic output models become the advertised MCP outputSchema contracts.
"""
from typing import Any

from pydantic import BaseModel, Field


class ToolError(BaseModel):
    code: str
    message: str
    retryable: bool = False


class TicketSummary(BaseModel):
    ticket_id: str
    title: str
    category: str | None
    status: str
    priority: str
    confidence_score: float | None
    created_at: str


class SearchTicketsResponse(BaseModel):
    success: bool
    total: int = 0
    tickets: list[TicketSummary] = Field(default_factory=list)
    error: ToolError | None = None


class GetTicketResponse(BaseModel):
    success: bool
    ticket: TicketSummary | None = None
    error: ToolError | None = None


class KnowledgeDocumentResult(BaseModel):
    document_id: str
    category: str
    title: str
    content: str
    source: str


class SearchKnowledgeResponse(BaseModel):
    success: bool
    documents: list[KnowledgeDocumentResult] = Field(default_factory=list)
    error: ToolError | None = None


class CreateSupportCaseResponse(BaseModel):
    success: bool
    support_case_id: str | None = None
    ticket_id: str | None = None
    category: str | None = None
    status: str | None = None
    idempotent_replay: bool = False
    error: ToolError | None = None


class DiagnosticCheck(BaseModel):
    name: str
    passed: bool
    detail: str


class RunDiagnosticsResponse(BaseModel):
    success: bool
    ticket_id: str | None = None
    execution_mode: str | None = None
    checks: list[DiagnosticCheck] = Field(default_factory=list)
    idempotent_replay: bool = False
    error: ToolError | None = None


class ToolInvocationMetadata(BaseModel):
    """Stable, typed subset of invocation metadata returned to callers."""

    request_id: str | None = None
    client_id: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
