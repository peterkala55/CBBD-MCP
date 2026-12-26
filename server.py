import os
import httpx
from mcp.server import MCPServer

mcp = MCPServer("CBBD")

API_KEY = os.environ.get("CBBD_API_KEY")
BASE = "https://api.collegebasketballdata.com"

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
            timeout=30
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

if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))