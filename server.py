import os

import httpx
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

mcp = MCPServer("CBBD")

API_KEY = os.environ.get("CBBD_API_KEY")
BASE = "https://api.collegebasketballdata.com"


@mcp.custom_route("/", methods=["GET"])
@mcp.custom_route("/health", methods=["GET"])
async def health_check(request: Request) -> JSONResponse:
    """Railway healthchecks and platform probes."""
    return JSONResponse({"status": "ok", "server": "CBBD"})


@mcp.tool()
async def team_ratings(season: int = 2027) -> str:
    """Get adjusted efficiency ratings. Season = ending year (2027 = 2026-27)."""
    if not API_KEY:
        return "Error: CBBD_API_KEY not set"
    headers = {"Authorization": f"Bearer {API_KEY}"}
    async with httpx.AsyncClient() as client:
        r = await client.get(
            f"{BASE}/ratings/adjusted",
            params={"season": season},
            headers=headers,
            timeout=30,
        )
        r.raise_for_status()
        return r.text


@mcp.tool()
async def teams() -> str:
    """List all Division I teams."""
    if not API_KEY:
        return "Error: CBBD_API_KEY not set"
    headers = {"Authorization": f"Bearer {API_KEY}"}
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{BASE}/teams", headers=headers, timeout=30)
        r.raise_for_status()
        return r.text


def run() -> None:
    port = int(os.environ.get("PORT") or "8000")
    # Railway terminates TLS and sets Host to the public domain. Binding
    # 0.0.0.0 already skips the SDK localhost allowlist; disable the check
    # explicitly so proxied healthchecks and MCP clients are accepted.
    mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=port,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False,
        ),
    )


if __name__ == "__main__":
    run()
