"""Bridge from the Python CBBD MCP server to the Node cbb-mcp-server process.

cbb-mcp-server speaks MCP over stdio and reads CBB_DATA_API_KEY. This module
keeps one long-lived Node child, maps CBBD_API_KEY onto that env var, and
forwards analytics tool calls.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parent
NODE_ENTRY = ROOT / "node_modules" / "cbb-mcp-server" / "dist" / "index.js"
ANALYTICS_TIMEOUT_SECONDS = 600.0

# Distinct analytics tools from cbb-mcp-server 0.2.1. Passthrough CBD wrappers
# are omitted so they do not collide with or duplicate the existing Python tools.
ANALYTICS_TOOLS = (
    "get_player_on_off",
    "get_player_rapm",
    "get_team_play_style",
    "get_player_play_style",
    "get_shot_chart",
)

_PASSTHROUGH_ENV = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "NODE_PATH",
    "TMPDIR",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
)


def mapped_cbb_data_api_key() -> str | None:
    """Prefer CBB_DATA_API_KEY, otherwise reuse the Railway CBBD_API_KEY."""
    return os.environ.get("CBB_DATA_API_KEY") or os.environ.get("CBBD_API_KEY") or None


def child_env() -> dict[str, str]:
    """Build the Node child environment, including the mapped API key."""
    env: dict[str, str] = {}
    for key in _PASSTHROUGH_ENV:
        value = os.environ.get(key)
        if value:
            env[key] = value
    api_key = mapped_cbb_data_api_key()
    if api_key:
        env["CBB_DATA_API_KEY"] = api_key
    return env


def node_command() -> tuple[str, list[str]]:
    node = shutil.which("node")
    if not node:
        raise FileNotFoundError("Node.js is required to run cbb-mcp-server analytics tools")
    if not NODE_ENTRY.is_file():
        raise FileNotFoundError(
            f"cbb-mcp-server is not installed at {NODE_ENTRY}. Run npm install."
        )
    return node, [str(NODE_ENTRY)]


def _content_text(result: Any) -> str:
    chunks: list[str] = []
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if text:
            chunks.append(text)
    if chunks:
        return "\n".join(chunks)
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return str(structured)
    return ""


def format_tool_result(result: Any) -> str:
    """Turn an MCP CallToolResult into the string payload Python tools return."""
    text = _content_text(result).strip()
    is_error = bool(getattr(result, "is_error", False) or getattr(result, "isError", False))
    if is_error:
        if "CBB_DATA_API_KEY" in text and not mapped_cbb_data_api_key():
            return (
                "Error: CBBD_API_KEY not set. cbb-mcp-server reads CBB_DATA_API_KEY; "
                "this server maps CBBD_API_KEY to that variable automatically."
            )
        if text.startswith("Error:"):
            return text
        return f"Error: {text}" if text else "Error: cbb-mcp-server tool call failed"
    return text


class CbbMcpBridge:
    """Long-lived stdio MCP client for the installed cbb-mcp-server package.

    The MCP Python Client must enter and exit on the same task, so a dedicated
    worker owns the Node child and serves call requests from other tasks.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._worker: asyncio.Task[None] | None = None
        self._queue: asyncio.Queue[tuple[str, dict[str, Any], asyncio.Future[Any]] | None] | None = None
        self._ready: asyncio.Future[None] | None = None

    async def start(self) -> None:
        async with self._lock:
            if self._worker is not None and not self._worker.done():
                ready = self._ready
            else:
                loop = asyncio.get_running_loop()
                self._queue = asyncio.Queue()
                self._ready = loop.create_future()
                self._worker = loop.create_task(self._run_worker(), name="cbb-mcp-bridge")
                ready = self._ready
        if ready is not None:
            await ready

    async def close(self) -> None:
        async with self._lock:
            worker = self._worker
            queue = self._queue
            self._worker = None
            self._queue = None
            self._ready = None
        if queue is not None:
            await queue.put(None)
        if worker is not None:
            await worker

    async def _run_worker(self) -> None:
        ready = self._ready
        queue = self._queue
        assert queue is not None
        try:
            command, args = node_command()
            params = StdioServerParameters(
                command=command,
                args=args,
                env=child_env(),
                cwd=str(ROOT),
            )
            async with Client(params, read_timeout_seconds=ANALYTICS_TIMEOUT_SECONDS) as client:
                if ready is not None and not ready.done():
                    ready.set_result(None)
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    name, arguments, future = item
                    try:
                        result = await client.call_tool(
                            name,
                            arguments,
                            read_timeout_seconds=ANALYTICS_TIMEOUT_SECONDS,
                        )
                    except Exception as exc:  # noqa: BLE001
                        if not future.done():
                            future.set_exception(exc)
                    else:
                        if not future.done():
                            future.set_result(result)
        except Exception as exc:  # noqa: BLE001
            if ready is not None and not ready.done():
                ready.set_exception(exc)
            while True:
                try:
                    item = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if item is None:
                    continue
                _name, _arguments, future = item
                if not future.done():
                    future.set_exception(exc)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        if name not in ANALYTICS_TOOLS:
            return f"Error: {name} is not an exposed cbb-mcp-server analytics tool"
        try:
            await self.start()
            queue = self._queue
            if queue is None:
                return "Error: cbb-mcp-server bridge is not running"
            future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
            await queue.put((name, arguments or {}, future))
            result = await future
            return format_tool_result(result)
        except FileNotFoundError as exc:
            return f"Error: {exc}"
        except Exception as exc:  # noqa: BLE001 - tool handlers must not crash the HTTP server
            await self.close()
            return f"Error: cbb-mcp-server bridge failed for {name}: {exc}"


bridge = CbbMcpBridge()


async def call_analytics_tool(name: str, arguments: dict[str, Any] | None = None) -> str:
    """Public entry point used by the Python MCP tool wrappers."""
    cleaned = {key: value for key, value in (arguments or {}).items() if value is not None}
    return await bridge.call_tool(name, cleaned)
