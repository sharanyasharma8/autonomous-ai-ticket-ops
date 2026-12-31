"""Uvicorn entry point for the standalone OAuth-protected MCP resource server."""
from app.mcp.server import create_asgi_app

app = create_asgi_app()
