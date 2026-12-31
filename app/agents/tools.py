"""Allowlisted, side-effect-free ticket tools used by the graph.

These tools return simulated operation receipts. They do not connect to
payment systems, identity providers, monitoring platforms, or other live
services. A real integration must replace this executor and keep the
human-approval gate in front of side-effecting operations.
"""
from hashlib import sha256
from typing import Mapping, Protocol


SUPPORTED_TOOLS = frozenset(
    {
        "create_billing_case",
        "run_technical_diagnostics",
        "create_account_verification_case",
        "create_general_followup",
    }
)


class TicketToolExecutor(Protocol):
    def execute(
        self, tool_name: str, ticket_id: str, arguments: Mapping[str, object]
    ) -> dict[str, object]:
        """Execute one explicitly allowlisted ticket operation."""


class SimulatedTicketToolExecutor:
    """Return deterministic receipts without performing external actions."""

    def execute(
        self, tool_name: str, ticket_id: str, arguments: Mapping[str, object]
    ) -> dict[str, object]:
        if tool_name not in SUPPORTED_TOOLS:
            raise ValueError(f"Unsupported ticket tool: {tool_name}")

        material = f"{ticket_id}:{tool_name}".encode("utf-8")
        reference = f"SIM-{sha256(material).hexdigest()[:12].upper()}"
        return {
            "tool_name": tool_name,
            "status": "simulated",
            "reference": reference,
            "external_side_effects": False,
            "arguments": dict(arguments),
        }
