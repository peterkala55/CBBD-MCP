# CBBD-MCP

Remote MCP server for College Basketball Data. It exposes two tools over Streamable HTTP at `/mcp`:

- `team_ratings(season)` — adjusted efficiency ratings
- `teams()` — Division I teams

## Environment

- `CBBD_API_KEY` — Bearer token for `https://api.collegebasketballdata.com`
- `PORT` — listen port (Railway sets this automatically)

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
PORT=8080 python server.py
```

The MCP endpoint is `http://127.0.0.1:8080/mcp`. Healthchecks can use `/health`.

## Railway

`railway.json` sets the builder to `DOCKERFILE` and `dockerfilePath` to `Dockerfile`. The image installs `requirements.txt` into the same Python that runs `server.py`, then listens on `0.0.0.0:$PORT`.
