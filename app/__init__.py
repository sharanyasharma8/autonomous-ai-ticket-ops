"""Autonomous AI Ticket Operations Platform.

The graph state contains JSON-compatible data only. Require strict
MessagePack deserialization before importing LangGraph components.
"""
import os

os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")
