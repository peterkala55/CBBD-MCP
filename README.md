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

## Matchup pipeline tools

These tools share one SQLite cache of processed play-by-play. A completed game is fetched once (`GET /plays/game/{gameId}`), classified into CBBD shot-zone buckets (`at_rim`, `two_point_jumper`, `three_point_jumper`, `free_throw`), and stored as per-game offense/defense and player rows. Later calls skip game IDs already in the cache.

| Tool | What it returns |
| --- | --- |
| `get_team_matchup_profile(team, season=2027, start_date, end_date, window)` | Team offense and defense card: eFG%, turnover rate, offensive rebound rate, free-throw rate, pace, tracked shots, and shot-zone makes/attempts/pct/share/PPA |
| `get_matchup_matrix(offense_team, defense_team, season=2027, start_date, end_date, window)` | Offense vs defense cross-comparison with four-factor and zone edges |
| `get_game_preview(team_a, team_b, season=2027, start_date, end_date, window)` | Two-way preview: both offenses vs the other defense, plus season headline ratings and records |
| `get_player_profile(player_id, season=2027, team)` | Player shot profile, heuristic style tags, and on/off splits from cached PBP. `player_id` may be a numeric id or name |
| `sync_matchup_cache(season=2027, team, max_games=100)` | Explicit incremental PBP sync. Reports already cached vs newly processed vs remaining |
| `get_team_rankings(stat, season=2027, limit, order)` | National D-I ranking for one stat. Distinct from `team_rankings`, which returns AP/Coaches poll rankings |
| `get_schedule(date, season=2027)` | One day's slate (`YYYY-MM-DD`) with venue, status, records, and cached headline ratings |

When `start_date`, `end_date`, or `window` is omitted, profile/matrix/preview tools return full-season cards under `season` and at the top level. When any of those arguments is set, the same tools return `season` and `range` side by side. The `range` block is computed only from cached per-game rows, so it costs zero extra PBP calls. `window` accepts phrases such as `last 7 days`, `last 14 days`, `last N days`, `7d`, and `14d`, resolved in `America/New_York`. Adjusted offense/defense/net, SRS, and Elo stay season-level.

`get_team_rankings` caches season snapshots from `/ratings/adjusted`, `/ratings/srs`, `/ratings/elo`, `/stats/team/leaderboard`, and conference `/stats/team/shooting/season` pulls. That covers all D-I teams without fetching ~5,500 play-by-play games. Lower values rank first for `adjusted_defense` and `turnover_rate`; other supported stats default to higher-is-better. Invalid stats return the supported list.

`get_schedule` calls `GET /games` with `startDateRange` and `endDateRange` (ISO 8601), then keeps games whose Eastern calendar date matches `date`. `/games` accepts those range params; a single UTC day would miss late Eastern tipoffs.

Play-style tags on `get_player_profile` are shot-zone heuristics, not Synergy.

## cbbdata / Barttorvik tools

These tools call Andrew Weatherman's [cbbdata](https://cbbdata.aweatherman.com/) API (`https://www.cbbdata.com/api/...`) and, where the R package itself scrapes Barttorvik, the matching public Barttorvik files. They do **not** use `CBBD_API_KEY` and do not count against the CBBD call budget. Year defaults to `2027`.

Auth follows the R package: send the API key as the `key` query parameter. If `CBBDATA_API_KEY` is unset, the server logs in with `CBBDATA_USERNAME` + `CBBDATA_PASSWORD` via `POST https://www.cbbdata.com/api/auth/login` and caches the returned key in memory. The R-package aliases `CBD_API_KEY`, `CBD_USER`, and `CBD_PW` are also accepted.

If cbbdata credentials are missing, API-only tools return an error that names the env vars and the free registration site. Current T-Rank ratings, unfiltered four factors, game/season predictions, and current NET can still fall back to public Barttorvik/NCAA files.

| Tool | Source | What it returns |
| --- | --- | --- |
| `torvik_ratings(year=2027, team, conf, limit)` | `GET /api/torvik/ratings` | Year-end / current T-Rank ratings |
| `torvik_ratings_archive(year=2027, team, conf, date, limit=500)` | `GET /api/torvik/ratings/archive` | Day-by-day T-Rank archive |
| `torvik_team_factors(year=2027, venue, game_type, quad, top, start, end, no_bias, team, conf)` | cbbdata factors / Barttorvik | Team four-factor splits with filters |
| `torvik_conference_factors(year=2027, venue, game_type, quad, top, start, end, conf)` | Barttorvik conference CSV | Conference four-factor splits |
| `torvik_game_prediction(team, opp, date, location=H, year=2027)` | `GET /api/torvik/game/prediction` | Single-game T-Rank prediction |
| `torvik_season_prediction(team, year=2027, date, include_postseason=false)` | `GET /api/torvik/season/prediction` | Season schedule win predictions |
| `torvik_season_simulation(team, year=2027, date, simulations=10000, include_postseason=false)` | `GET /api/torvik/season/simulation` | Monte Carlo season simulation |
| `cbbdata_net_rankings(year=2027, team, conf, date, limit)` | `GET /api/rankings/net` | Current / historical NET rankings |
| `torvik_current_resume(year=2027, team, conf, limit)` | ratings + NET | Current resume card |
| `torvik_resume_database(n=500, min_year=2008, max_year=2027, min_net, max_net, conf_group)` | Barttorvik resume database | Selection Sunday resumes |
| `torvik_committee_sheet(year=2027)` | Barttorvik teamsheets | NCAA committee sheets |
| `torvik_similar_resumes(team, year=2027, conf_limit, at_large_only, current_resume)` | Barttorvik resume compare | Similar historical resumes |
| `torvik_player_game_logs(year=2027, team, player, limit=500)` | `GET /api/torvik/player/game` | Player game logs (`team` or `player` required) |
| `torvik_player_season_stats(year=2027, team, player, conf, limit=500)` | `GET /api/torvik/player/season` | Player season averages |
| `torvik_player_splits(year=2027, split=game_result, team, player, conf, limit=500)` | `GET /api/torvik/player/splits` | Player splits (`location`, `game_type`, `month`, `game_result`) |
| `kenpom_ratings(year=2027, team, conf, limit)` | `GET /api/kenpom/ratings` | KenPom ratings (cbbdata account; KenPom auth if `KENPOM_PASSWORD` is set) |
| `kenpom_ratings_archive(year=2027, team, conf, date, limit=500)` | `GET /api/kenpom/ratings/archive` | KenPom day-by-day archive; requires paid KenPom authorization |

KenPom archive access uses `POST /api/auth/access/kenpom` with the cbbdata API key and the KenPom password. The cbbdata account email must match the KenPom email.

## SQLite cache and call budget

- `MATCHUP_DB_PATH` sets the SQLite file. If unset, the server uses `/data/matchup_cache.db` when `/data` exists and is writable, otherwise `/app/cache/matchup_cache.db`, then a local `cache/` directory, then `/tmp/matchup_cache.db`.
- Team tools sync only that team's unprocessed completed games, with a default cap of 40 new PBP calls.
- Season-wide `sync_matchup_cache` defaults to `max_games=100` so one MCP call cannot burn the Tier 3 monthly budget (~75,000 calls). A full season is about 5,500 games, so refresh in batches.
- Ranking and schedule headline ratings reuse cached snapshots (refreshed after 6 hours) instead of recomputing from raw PBP.

## Environment

- `CBBD_API_KEY` — Bearer token for `https://api.collegebasketballdata.com`. Also forwarded to `cbb-mcp-server` as `CBB_DATA_API_KEY`.
- `CBB_DATA_API_KEY` — optional override used only by the Node analytics child. If unset, `CBBD_API_KEY` is used.
- `CBBDATA_API_KEY` — optional cbbdata API key. Independent of `CBBD_API_KEY`.
- `CBBDATA_USERNAME` / `CBBDATA_PASSWORD` — cbbdata login used when `CBBDATA_API_KEY` is unset. Register at `https://cbbdata.aweatherman.com/`.
- `CBD_API_KEY` / `CBD_USER` / `CBD_PW` — optional aliases matching the cbbdata R package.
- `KENPOM_PASSWORD` — KenPom account password for KenPom archive authorization. Optional `KENPOM_EMAIL` is documented only; cbbdata matches the cbbdata account email to KenPom.
- `MATCHUP_DB_PATH` — optional SQLite path for the matchup/PBP cache and cbbdata snapshots.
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
docker run -e PORT=8080 -e CBBD_API_KEY -e CBBDATA_API_KEY -e CBBDATA_USERNAME -e CBBDATA_PASSWORD -p 8080:8080 cbbd-mcp
```

## Railway

`railway.json` sets the builder to `DOCKERFILE` and `dockerfilePath` to `Dockerfile`. The image installs Python dependencies and `cbb-mcp-server`, then listens on `0.0.0.0:$PORT`. Keep `CBBD_API_KEY` set on the service; the analytics bridge maps it for the Node child. Add `CBBDATA_API_KEY` or `CBBDATA_USERNAME` + `CBBDATA_PASSWORD` to enable the cbbdata API tools. Add `KENPOM_PASSWORD` only if you have a paid KenPom account whose email matches the cbbdata account.
