"""Client side of raf-mcp, used by the orchestrator and the agents.

Every call goes through the MCP protocol, whether the server runs in-process (tests,
evaluation), as a subprocess over stdio, or as a separate service over HTTP.
"""

from __future__ import annotations

import json
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.server import MCPServer


class ToolRefused(Exception):
    """raf-mcp refused the call or it failed. The message is the server's reason."""


class RafTools:
    def __init__(self, client: Client):
        self._client = client
        self.calls: list[tuple[str, dict[str, Any], bool]] = []

    @classmethod
    def connect(cls, target: MCPServer | StdioServerParameters | str) -> RafToolsContext:
        return RafToolsContext(target)

    async def list_tools(self, names: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        res = await self._client.list_tools()
        tools = []
        for t in res.tools:
            if names is None or t.name in names:
                tools.append({"name": t.name, "description": t.description or "", "input_schema": t.input_schema})
        return tools

    async def call(self, name: str, **args: Any) -> dict[str, Any]:
        args = {k: v for k, v in args.items() if v is not None}
        res = await self._client.call_tool(name, args)
        text = "\n".join(getattr(c, "text", "") for c in res.content)
        self.calls.append((name, args, not res.is_error))
        if res.is_error:
            raise ToolRefused(text.removeprefix(f"Error executing tool {name}: "))
        if res.structured_content is not None:
            return res.structured_content
        try:
            return json.loads(text) if text else {}
        except ValueError:
            return {"text": text}

    async def call_raw(self, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        """For the LLM loop: returns (ok, text) and never raises on a refusal."""
        res = await self._client.call_tool(name, args)
        text = "\n".join(getattr(c, "text", "") for c in res.content)
        self.calls.append((name, args, not res.is_error))
        return (not res.is_error, text)


class RafToolsContext:
    def __init__(self, target: MCPServer | StdioServerParameters | str):
        self._client = Client(target, read_timeout_seconds=120)

    async def __aenter__(self) -> RafTools:
        await self._client.__aenter__()
        return RafTools(self._client)

    async def __aexit__(self, *exc: Any) -> None:
        await self._client.__aexit__(*exc)
