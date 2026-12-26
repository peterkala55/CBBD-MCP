# CBBD-MCP

Remote MCP server for College Basketball Data. It exposes team-level metric tools over Streamable HTTP at `/mcp`. Season defaults to `2027` (the 2026-27 season) unless noted.

This server also installs the free npm package [`cbb-mcp-server`](https://www.npmjs.com/package/cbb-mcp-server) and re-exposes that package's distinct analytics tools on the same `/mcp` endpoint. The original 17 Python CBBD tools stay in place.

API base URL: `https://api.collegebasketballdata.com`  
OpenAPI spec: `https://api.collegebasketballdata.com/api-docs.json`

## Tools

| Tool | CBBD endpoint | Metrics / data |
| --- | --- | --- |
| `team_ratings(season=2027, team, conference)` | `GET /ratings/adjusted` | Adjusted offensive, defensive, and net efficiency plus rankings |
| `teams(conference, season)` | `GET /teams` | Division I team directory (id, school, conference, venue) |
| `team_srs_ratings(season=2027, team, conference)` | `GET /ratings/srs` | Simple Rating System |
| `team_elo_ratings(season=2027, team, conference)` | `GET /ratings/elo` | Elo ratings |
| `team_rating_history(season=2027, date, team, conference)` | `GET /ratings/history` | Daily adjusted efficiency and SRS snapshots (Tier 2+) |
| `team_season_stats(season=2027, seasonType, team, conference, startDateRange, endDateRange)` | `GET /stats/team/season` | Pace, FG%/2PT%/3PT%/FT%, eFG%, true shooting, raw ratings, four factors, rebounds, turnovers, assists, blocks, steals, opponent stats |
| `team_shooting_stats(season=2027, seasonType, team, conference, startDateRange, endDateRange)` | `GET /stats/team/shooting/season` | Dunks, layups, tip-ins, 2PT/3PT jumpers, assisted %, free throw rate. Requires `team` or `conference` |
| `team_leaderboard(season=2027, team, conference)` | `GET /stats/team/leaderboard` | Pace, raw/adjusted efficiency, shooting splits, four factors, at-rim / dunk / layup / tip-in / jumper / midrange / three-point shot profile (Tier 2+) |
| `team_season_overview(teamId, season=2027)` | `GET /teams/{teamId}/season/{season}/overview` | Record, SRS, Elo, adjusted ratings, pace, raw ratings, shooting buckets (`at_rim`, `two_point_jumper`, `three_point_jumper`) |
| `team_game_stats(season=2027, seasonType, team, conference, tournament, startDateRange, endDateRange)` | `GET /games/teams` | Per-game box scores: pace, shooting splits, four factors, rating, gameScore, opponent stats |
| `team_records(season=2027, team, conference, teamId)` | `GET /records` | Overall, conference, home, away, neutral, regular-season, and postseason records |
| `team_rankings(season=2027, seasonType, week, pollType, team, conference)` | `GET /rankings` | AP and Coaches poll rankings |
| `team_ats(season=2027, team, conference, teamId)` | `GET /teams/ats` | Against-the-spread wins, losses, pushes, and cover margin |
| `team_lineups(team, season=2027, startDateRange, endDateRange)` | `GET /lineups/team` | Lineup pace, ratings, shooting splits, four factors. `team` is required |
| `team_pregame_features(season=2027, gameId, teamId, date, cursor)` | `GET /games/pregame/features` | Pregame pace, four factors, adjusted ratings, SRS, Elo (Tier 2+) |
| `team_recruiting_rankings(year=2027, team, conference)` | `GET /recruiting/teams` | Composite team recruiting ranking and rating |
| `teams_directory(season=2027)` | `GET /teams/directory` | Season team ids and conference metadata |

The CBBD API does not publish separate close-range or long-range routes. Shot-location attempts and percentages are returned by `team_leaderboard` (`shotProfile.atRim`, dunks, layups, tip-ins, jumpers, `midrangeRate`, `threeRate`), `team_shooting_stats`, and `team_season_overview` (`shooting.buckets`).

Query parameter names match the CBBD OpenAPI spec (`seasonType`, `startDateRange`, `pollType`, `teamId`, and so on).

## cbb-mcp-server analytics tools

`cbb-mcp-server` is a local stdio MCP server. This image starts that package as a Node child process and forwards the analytics tools below through the Python `/mcp` server. `CBBD_API_KEY` is mapped to `CBB_DATA_API_KEY`, which is the env var `cbb-mcp-server` actually reads. No extra Railway variable is required.

The package also ships CBD passthrough tools (`get_games`, `get_teams`, `get_rankings`, and others). Those are **not** re-exported here, because the Python server already covers the team-level CBBD surface and the names would otherwise collide or duplicate.

| Tool | What it returns |
| --- | --- |
| `get_team_play_style(team, season=2027)` | Team shot-zone mix and heuristic style tags |
| `get_player_play_style(player, team, season=2027)` | Player shot-zone mix and heuristic style tags. `player` is a name or CBD player/athlete ID |
| `get_player_on_off(team, player, season=2027, seasonType)` | On/off offensive, defensive, and net rating plus four factors |
| `get_player_rapm(season=2027, team, conference)` | Approximate RAPM for a team or conference. Provide exactly one of `team` or `conference` |
| `get_shot_chart(season=2027, team, player)` | Hex-binned shot frequency/efficiency vs. the D1 average. Provide exactly one of `team` or `player` |

**Play-style tags are a heuristic, not Synergy.** `get_team_play_style` and `get_player_play_style` label teams and players as Perimeter Sniper, Rim Attacker, Mid-Range Shooter, or Gets to the Line when that shot zone is at least 30% of attempts. Those tags come from shot-zone mix (rim / mid-range / three-point / free throw). They are not real play-type tagging like Synergy. College Basketball Data does not tag possessions as Pick & Roll, Post-Up, Isolation, or similar actions.

`get_player_rapm` and player-only `get_shot_chart` can take from several seconds to several minutes on a cold cache. `cbb-mcp-server` waits 2–7 seconds between CBD requests and caches responses in memory.

## Environment

- `CBBD_API_KEY` — Bearer token for `https://api.collegebasketballdata.com`. Also forwarded to `cbb-mcp-server` as `CBB_DATA_API_KEY`.
- `CBB_DATA_API_KEY` — optional override used only by the Node analytics child. If unset, `CBBD_API_KEY` is used.
- `PORT` — listen port (Railway sets this automatically)

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
npm install
PORT=8080 python server.py
```

The MCP endpoint is `http://127.0.0.1:8080/mcp`. Healthchecks can use `/health`. Node.js 18+ is required for the analytics tools.

## Docker

The root `Dockerfile` starts from `python:3.12-slim`, copies Node.js 22 and npm from `node:22-bookworm-slim`, installs `requirements.txt`, then runs `npm ci --omit=dev` so `cbb-mcp-server` is present before `server.py` starts.

```bash
docker build -t cbbd-mcp .
docker run -e PORT=8080 -e CBBD_API_KEY -p 8080:8080 cbbd-mcp
```

## Railway

`railway.json` sets the builder to `DOCKERFILE` and `dockerfilePath` to `Dockerfile`. The image installs Python dependencies and `cbb-mcp-server`, then listens on `0.0.0.0:$PORT`. Keep `CBBD_API_KEY` set on the service; the analytics bridge maps it for the Node child.
