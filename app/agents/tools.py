"""Ticket tool-execution interfaces and the explicit local-development fallback."""
from hashlib import sha256
from typing import Mapping, Protocol


SUPPORTED_TOOLS = frozenset({"create_support_case", "run_ticket_diagnostics"})


class TicketToolExecutor(Protocol):
    def execute(
        self, tool_name: str, ticket_id: str, arguments: Mapping[str, object]
    ) -> dict[str, object]:
        """Execute one approved ticket operation."""


class SimulatedTicketToolExecutor:
    """Local-only fallback that never creates cases or calls external systems."""

    def execute(
        self, tool_name: str, ticket_id: str, arguments: Mapping[str, object]
    ) -> dict[str, object]:
        if tool_name not in SUPPORTED_TOOLS:
            raise ValueError(f"Unsupported ticket tool: {tool_name}")

        approval_id = str(arguments.get("approval_id", "local-unapproved"))
        material = f"{ticket_id}:{tool_name}:{approval_id}".encode("utf-8")
        reference = f"SIM-{sha256(material).hexdigest()[:12].upper()}"
        return {
            "tool_name": tool_name,
            "status": "simulated",
            "reference": reference,
            "execution_mode": "local_simulation",
            "external_side_effects": False,
        }
