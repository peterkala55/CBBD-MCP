# CBBD-MCP

Remote MCP server for College Basketball Data. It exposes team-level metric tools over Streamable HTTP at `/mcp`. Season defaults to `2027` (the 2026-27 season) unless noted.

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
