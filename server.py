import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

from cbb_bridge import bridge, call_analytics_tool
from cbbdata_tools import register_cbbdata_tools
from matchup_pipeline import PipelineError, dumps, get_service


@asynccontextmanager
async def app_lifespan(_server: MCPServer) -> AsyncIterator[None]:
    """Keep the Node analytics child alive for the HTTP server process."""
    try:
        yield None
    finally:
        await bridge.close()


mcp = MCPServer("CBBD", lifespan=app_lifespan)
register_cbbdata_tools(mcp)

BASE = "https://api.collegebasketballdata.com"
DEFAULT_SEASON = 2027


@mcp.custom_route("/", methods=["GET"])
@mcp.custom_route("/health", methods=["GET"])
async def health_check(request: Request) -> JSONResponse:
    """Railway healthchecks and platform probes."""
    return JSONResponse({"status": "ok", "server": "CBBD"})


def _query_params(**kwargs: Any) -> dict[str, Any]:
    """Drop unset optional filters so CBBD only receives provided query params."""
    return {key: value for key, value in kwargs.items() if value is not None}


async def cbbd_get(path: str, params: dict[str, Any] | None = None) -> str:
    """GET a CBBD endpoint with the Bearer token and consistent error handling."""
    api_key = os.environ.get("CBBD_API_KEY")
    if not api_key:
        return "Error: CBBD_API_KEY not set"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{BASE}{path}",
                params=_query_params(**(params or {})),
                headers=headers,
                timeout=30,
            )
            response.raise_for_status()
            return response.text
    except httpx.TimeoutException:
        return f"Error: CBBD API request timed out for {path}"
    except httpx.HTTPStatusError as exc:
        body = exc.response.text.strip()
        detail = f": {body}" if body else ""
        return f"Error: CBBD API HTTP {exc.response.status_code} for {path}{detail}"
    except httpx.HTTPError as exc:
        return f"Error: CBBD API request failed for {path}: {exc}"


@mcp.tool()
async def team_ratings(
    season: int = DEFAULT_SEASON,
    team: str | None = None,
    conference: str | None = None,
) -> str:
    """Get adjusted efficiency ratings from GET /ratings/adjusted.

    Returns offensiveRating, defensiveRating, netRating, and rankings
    (offense, defense, net). Season = ending year (2027 = 2026-27).
    Optional filters: team name, conference abbreviation.
    """
    return await cbbd_get(
        "/ratings/adjusted",
        {"season": season, "team": team, "conference": conference},
    )


@mcp.tool()
async def teams(
    conference: str | None = None,
    season: int | None = None,
) -> str:
    """List Division I teams from GET /teams.

    Returns team id, school, mascot, abbreviation, display names, colors,
    venue, city, state, conference, and logos. Optional filters: conference
    abbreviation and season (conference membership for that season).
    """
    return await cbbd_get("/teams", {"conference": conference, "season": season})


@mcp.tool()
async def team_srs_ratings(
    season: int = DEFAULT_SEASON,
    team: str | None = None,
    conference: str | None = None,
) -> str:
    """Get Simple Rating System (SRS) ratings from GET /ratings/srs.

    Returns season, teamId, team, conference, and SRS rating.
    Optional filters: team name, conference abbreviation.
    """
    return await cbbd_get(
        "/ratings/srs",
        {"season": season, "team": team, "conference": conference},
    )


@mcp.tool()
async def team_elo_ratings(
    season: int = DEFAULT_SEASON,
    team: str | None = None,
    conference: str | None = None,
) -> str:
    """Get historical Elo ratings from GET /ratings/elo.

    Returns season, teamId, team, conference, and elo.
    Optional filters: team name, conference abbreviation.
    """
    return await cbbd_get(
        "/ratings/elo",
        {"season": season, "team": team, "conference": conference},
    )


@mcp.tool()
async def team_rating_history(
    season: int = DEFAULT_SEASON,
    date: str | None = None,
    team: str | None = None,
    conference: str | None = None,
) -> str:
    """Get daily adjusted efficiency and SRS snapshots from GET /ratings/history.

    Returns offensiveRating, defensiveRating, netRating, srs, rankings,
    and netRatingChange (1, 7, and 30 days). Provide date (YYYY-MM-DD) or team.
    Requires Patreon Tier 2+; earlier seasons require Tier 3+.
    """
    if not date and not team:
        return "Error: provide date (YYYY-MM-DD) or team for /ratings/history"
    return await cbbd_get(
        "/ratings/history",
        {
            "season": season,
            "date": date,
            "team": team,
            "conference": conference,
        },
    )


@mcp.tool()
async def team_season_stats(
    season: int = DEFAULT_SEASON,
    seasonType: str | None = None,
    team: str | None = None,
    conference: str | None = None,
    startDateRange: str | None = None,
    endDateRange: str | None = None,
) -> str:
    """Get team season statistics from GET /stats/team/season.

    Returns wins/losses, pace, possessions, and teamStats plus opponentStats:
    FG%, 2PT%, 3PT%, FT%, eFG%, true shooting, raw offensive/defensive rating,
    four factors (eFG%, turnover ratio, offensive rebound %, free throw rate),
    rebounds, turnovers, assists, blocks, steals, fouls, points in paint,
    fast-break points, and points off turnovers.
    seasonType: regular, postseason, or preseason.
    """
    return await cbbd_get(
        "/stats/team/season",
        {
            "season": season,
            "seasonType": seasonType,
            "team": team,
            "conference": conference,
            "startDateRange": startDateRange,
            "endDateRange": endDateRange,
        },
    )


@mcp.tool()
async def team_shooting_stats(
    season: int = DEFAULT_SEASON,
    seasonType: str | None = None,
    team: str | None = None,
    conference: str | None = None,
    startDateRange: str | None = None,
    endDateRange: str | None = None,
) -> str:
    """Get team shooting splits and shot types from GET /stats/team/shooting/season.

    Returns trackedShots, assistedPct, freeThrowRate, and made/attempted/pct for
    dunks, layups, tip-ins, two-point jumpers, three-point jumpers, and free
    throws, plus attemptsBreakdown. Provide team or conference.
    seasonType: regular, postseason, or preseason.
    """
    if not team and not conference:
        return "Error: provide team or conference for /stats/team/shooting/season"
    return await cbbd_get(
        "/stats/team/shooting/season",
        {
            "season": season,
            "seasonType": seasonType,
            "team": team,
            "conference": conference,
            "startDateRange": startDateRange,
            "endDateRange": endDateRange,
        },
    )


@mcp.tool()
async def team_leaderboard(
    season: int = DEFAULT_SEASON,
    team: str | None = None,
    conference: str | None = None,
) -> str:
    """Get the team stats leaderboard from GET /stats/team/leaderboard.

    Returns pace, rawNetRating, raw offensive rating, adjusted offensive /
    defensive / net efficiency, FG/2PT/3PT/FT makes and attempts, eFG%, true
    shooting, turnover ratio, offensive rebound %, free throw rate, rebounds,
    assists, blocks, steals, and shotProfile location data: at-rim rate and
    FG%, dunks, layups, tip-ins, two-point jumpers, three-point jumpers,
    midrangeRate, jumperRate, and threeRate. Also includes opponentStats.
    Requires Patreon Tier 2+.
    """
    return await cbbd_get(
        "/stats/team/leaderboard",
        {"season": season, "team": team, "conference": conference},
    )


@mcp.tool()
async def team_season_overview(
    teamId: int,
    season: int = DEFAULT_SEASON,
) -> str:
    """Get a stored full-season team overview from GET /teams/{teamId}/season/{season}/overview.

    Bundles record, AP/Coaches ranks, SRS, Elo, adjusted offense/defense/net
    ratings, pace, raw offensive and defensive ratings, FG/2PT/3PT/FT splits,
    eFG%, turnover %, offensive rebound %, free throw rate, rebounds, assists,
    blocks, steals, and shooting buckets (at_rim, two_point_jumper,
    three_point_jumper) with attempts and field-goal percentages.
    Look up teamId with the teams tool.
    """
    return await cbbd_get(f"/teams/{teamId}/season/{season}/overview")


@mcp.tool()
async def team_game_stats(
    season: int = DEFAULT_SEASON,
    seasonType: str | None = None,
    team: str | None = None,
    conference: str | None = None,
    tournament: str | None = None,
    startDateRange: str | None = None,
    endDateRange: str | None = None,
) -> str:
    """Get team box scores and advanced metrics from GET /games/teams.

    Returns per-game pace, FG/2PT/3PT/FT splits, eFG%, true shooting, rating,
    gameScore, four factors (free throw rate, offensive rebound %, turnover
    ratio), rebounds, turnovers, assists, blocks, steals, points in paint,
    fast-break points, and opponentStats. Up to 3,000 games.
    seasonType: regular, postseason, or preseason.
    """
    return await cbbd_get(
        "/games/teams",
        {
            "season": season,
            "seasonType": seasonType,
            "team": team,
            "conference": conference,
            "tournament": tournament,
            "startDateRange": startDateRange,
            "endDateRange": endDateRange,
        },
    )


@mcp.tool()
async def team_records(
    season: int = DEFAULT_SEASON,
    team: str | None = None,
    conference: str | None = None,
    teamId: int | None = None,
) -> str:
    """Get team records and splits from GET /records.

    Returns overall, conference, home, away, neutral, regular-season, and
    postseason records. Optional filters: team name, conference abbreviation,
    teamId.
    """
    return await cbbd_get(
        "/records",
        {
            "season": season,
            "team": team,
            "conference": conference,
            "teamId": teamId,
        },
    )


@mcp.tool()
async def team_rankings(
    season: int = DEFAULT_SEASON,
    seasonType: str | None = None,
    week: int | None = None,
    pollType: str | None = None,
    team: str | None = None,
    conference: str | None = None,
) -> str:
    """Get historical poll rankings from GET /rankings.

    Returns AP or Coaches poll ranking, points, first-place votes, week, and
    poll date. pollType: ap or coaches. seasonType: regular, postseason, or
    preseason.
    """
    return await cbbd_get(
        "/rankings",
        {
            "season": season,
            "seasonType": seasonType,
            "week": week,
            "pollType": pollType,
            "team": team,
            "conference": conference,
        },
    )


@mcp.tool()
async def team_ats(
    season: int = DEFAULT_SEASON,
    team: str | None = None,
    conference: str | None = None,
    teamId: int | None = None,
) -> str:
    """Get against-the-spread records from GET /teams/ats.

    Returns atsWins, atsLosses, atsPushes, avgCoverMargin, eligible games,
    missing-spread games, and provider counts.
    """
    return await cbbd_get(
        "/teams/ats",
        {
            "season": season,
            "team": team,
            "conference": conference,
            "teamId": teamId,
        },
    )


@mcp.tool()
async def team_lineups(
    team: str,
    season: int = DEFAULT_SEASON,
    startDateRange: str | None = None,
    endDateRange: str | None = None,
) -> str:
    """Get lineup statistics for a team and season from GET /lineups/team.

    Returns five-player lineup pace, offensive/defensive/net rating, FG/2PT/3PT/FT
    splits, eFG%, true shooting, four factors, rebounds, assists, blocks,
    steals, turnovers, and opponentStats. team is required.
    """
    return await cbbd_get(
        "/lineups/team",
        {
            "season": season,
            "team": team,
            "startDateRange": startDateRange,
            "endDateRange": endDateRange,
        },
    )


@mcp.tool()
async def team_pregame_features(
    season: int = DEFAULT_SEASON,
    gameId: int | None = None,
    teamId: int | None = None,
    date: str | None = None,
    cursor: str | None = None,
) -> str:
    """Get pregame team features from GET /games/pregame/features.

    Returns one row per team per game: pace, offensive/defensive four factors
    (eFG%, turnover %, offensive rebound %, free throw rate), adjusted
    offense/defense/net ratings and ranks, SRS, start Elo, rest, and market
    spread/total. Up to 500 rows; pass cursor to page.
    Requires Patreon Tier 2+; earlier seasons require Tier 3+.
    """
    return await cbbd_get(
        "/games/pregame/features",
        {
            "season": season,
            "gameId": gameId,
            "teamId": teamId,
            "date": date,
            "cursor": cursor,
        },
    )


@mcp.tool()
async def team_recruiting_rankings(
    year: int = DEFAULT_SEASON,
    team: str | None = None,
    conference: str | None = None,
) -> str:
    """Get historical composite team recruiting rankings from GET /recruiting/teams.

    Returns teamId, team, conference, year, ranking, and rating.
    Optional filters: team name, conference abbreviation.
    """
    return await cbbd_get(
        "/recruiting/teams",
        {"year": year, "team": team, "conference": conference},
    )


@mcp.tool()
async def teams_directory(season: int = DEFAULT_SEASON) -> str:
    """Get the season team directory from GET /teams/directory.

    Returns season, seasonLabel, teams (id, school, mascot, abbreviation,
    display names, conferenceId), and conferences. Use team ids with
    team_season_overview.
    """
    return await cbbd_get("/teams/directory", {"season": season})


@mcp.tool()
async def get_team_play_style(team: str, season: int = DEFAULT_SEASON) -> str:
    """Classify a team's shot profile into heuristic style tags.

    Bridged from cbb-mcp-server. Requires team. Season defaults to 2027.
    Returns rim/mid-range/three-point/free-throw frequency and efficiency
    plus style tags when a zone is at least 30% of attempts.

    Play-style tags such as Perimeter Sniper, Rim Attacker, Mid-Range Shooter,
    and Gets to the Line are derived from shot-zone mix heuristics, not real
    play-type tagging like Synergy.
    """
    return await call_analytics_tool(
        "get_team_play_style",
        {"team": team, "season": season},
    )


@mcp.tool()
async def get_player_play_style(
    player: str | int,
    team: str,
    season: int = DEFAULT_SEASON,
) -> str:
    """Classify a player's shot profile into heuristic style tags.

    Bridged from cbb-mcp-server. Requires player (name or CBD player/athlete
    ID) and team. Season defaults to 2027.

    Play-style tags such as Perimeter Sniper, Rim Attacker, Mid-Range Shooter,
    and Gets to the Line are derived from shot-zone mix heuristics, not real
    play-type tagging like Synergy.
    """
    return await call_analytics_tool(
        "get_player_play_style",
        {"player": player, "team": team, "season": season},
    )


@mcp.tool()
async def get_player_on_off(
    team: str,
    player: str | int,
    season: int = DEFAULT_SEASON,
    seasonType: str | None = None,
) -> str:
    """Get a player's on/off rating splits from cbb-mcp-server.

    Reconstructs team offensive/defensive/net rating and four factors with
    the player on the court vs. off it from play-by-play stints. Requires
    team and player (name or CBD player/athlete ID). Season defaults to 2027.
    seasonType: regular, postseason, or preseason.
    """
    return await call_analytics_tool(
        "get_player_on_off",
        {
            "team": team,
            "player": player,
            "season": season,
            "seasonType": seasonType,
        },
    )


@mcp.tool()
async def get_player_rapm(
    season: int = DEFAULT_SEASON,
    team: str | None = None,
    conference: str | None = None,
) -> str:
    """Get Regularized Adjusted Plus-Minus for players from cbb-mcp-server.

    Requires exactly one of team or conference. Season defaults to 2027.
    This is approximate and can take several minutes on a cold cache because
    cbb-mcp-server fetches play-by-play one request at a time.
    """
    if bool(team) == bool(conference):
        return "Error: provide exactly one of team or conference for get_player_rapm"
    return await call_analytics_tool(
        "get_player_rapm",
        {"season": season, "team": team, "conference": conference},
    )


@mcp.tool()
async def get_shot_chart(
    season: int = DEFAULT_SEASON,
    team: str | None = None,
    player: str | int | None = None,
) -> str:
    """Get hex-binned shot frequency and efficiency from cbb-mcp-server.

    Requires exactly one of team or player (name or CBD player/athlete ID).
    Season defaults to 2027. Returns structured bin data compared with the
    D1 average, not an image. Player-only queries can take a while on a
    cold cache because they scan season play-by-play.
    """
    if (team is None) == (player is None):
        return "Error: provide exactly one of team or player for get_shot_chart"
    return await call_analytics_tool(
        "get_shot_chart",
        {"season": season, "team": team, "player": player},
    )


def _pipeline_error(exc: Exception) -> str:
    text = str(exc)
    return text if text.startswith("Error:") else f"Error: {text}"


@mcp.tool()
async def get_team_matchup_profile(
    team: str,
    season: int = DEFAULT_SEASON,
    start_date: str | None = None,
    end_date: str | None = None,
    window: str | None = None,
) -> str:
    """Return a team's offense and defense matchup card from cached PBP.

    Incrementally syncs only that team's unprocessed completed games.
    Optional start_date/end_date (YYYY-MM-DD) or window ("last 14 days",
    "7d") add a range block computed from cached per-game rows with no
    extra PBP calls. Season defaults to 2027.
    """
    try:
        payload = await get_service().team_matchup_profile(
            team=team,
            season=season,
            start_date=start_date,
            end_date=end_date,
            window=window,
        )
        return dumps(payload)
    except PipelineError as exc:
        return _pipeline_error(exc)
    except Exception as exc:  # noqa: BLE001
        return _pipeline_error(exc)


@mcp.tool()
async def get_matchup_matrix(
    offense_team: str,
    defense_team: str,
    season: int = DEFAULT_SEASON,
    start_date: str | None = None,
    end_date: str | None = None,
    window: str | None = None,
) -> str:
    """Compare offense_team offense against defense_team defense.

    Syncs both teams incrementally, then returns four-factor and shot-zone
    edges. Optional date windows add season and range blocks from SQLite.
    """
    try:
        payload = await get_service().matchup_matrix(
            offense_team=offense_team,
            defense_team=defense_team,
            season=season,
            start_date=start_date,
            end_date=end_date,
            window=window,
        )
        return dumps(payload)
    except PipelineError as exc:
        return _pipeline_error(exc)
    except Exception as exc:  # noqa: BLE001
        return _pipeline_error(exc)


@mcp.tool()
async def get_player_profile(
    player_id: str,
    season: int = DEFAULT_SEASON,
    team: str | None = None,
) -> str:
    """Return a player's shot profile, heuristic style tags, and on/off splits.

    player_id may be a numeric CBBD athlete id or a player name. If team is
    provided, that team's unprocessed games are synced first. Season defaults
    to 2027. Play-style tags are shot-zone heuristics, not Synergy.
    """
    try:
        payload = await get_service().player_profile(
            player_id=player_id,
            season=season,
            team=team,
        )
        return dumps(payload)
    except PipelineError as exc:
        return _pipeline_error(exc)
    except Exception as exc:  # noqa: BLE001
        return _pipeline_error(exc)


@mcp.tool()
async def sync_matchup_cache(
    season: int = DEFAULT_SEASON,
    team: str | None = None,
    max_games: int = 100,
) -> str:
    """Fetch and cache unprocessed completed-game PBP for a team or season.

    Already-processed game IDs are skipped. max_games caps new PBP calls so a
    single request cannot burn the monthly CBBD budget. Season defaults to 2027.
    """
    try:
        payload = await get_service().sync(
            season=season,
            team=team,
            max_games=max_games,
        )
        return dumps(payload)
    except PipelineError as exc:
        return _pipeline_error(exc)
    except Exception as exc:  # noqa: BLE001
        return _pipeline_error(exc)


@mcp.tool()
async def get_team_rankings(
    stat: str,
    season: int = DEFAULT_SEASON,
    limit: int | None = None,
    order: str | None = None,
) -> str:
    """Rank Division I teams for a season stat from cached CBBD snapshots.

    Supported stats include adjusted_offense, adjusted_defense, adjusted_net,
    srs, elo, effective_fg, turnover_rate, offensive_rebound_rate,
    free_throw_rate, pace, at_rim_rate, three_pt_share, two_pt_pct, and
    three_pt_pct. Invalid stats return the supported list. This tool is
    distinct from team_rankings, which returns AP/Coaches poll rankings.
    """
    try:
        payload = await get_service().team_rankings(
            stat=stat,
            season=season,
            limit=limit,
            order=order,
        )
        return dumps(payload)
    except PipelineError as exc:
        return _pipeline_error(exc)
    except Exception as exc:  # noqa: BLE001
        return _pipeline_error(exc)


@mcp.tool()
async def get_game_preview(
    team_a: str,
    team_b: str,
    season: int = DEFAULT_SEASON,
    start_date: str | None = None,
    end_date: str | None = None,
    window: str | None = None,
) -> str:
    """Return a two-way preview: both offenses versus the other team's defense.

    Includes headline season ratings, records, shot-zone splits, and matchup
    edges. Optional date windows add season and range blocks from SQLite.
    """
    try:
        payload = await get_service().game_preview(
            team_a=team_a,
            team_b=team_b,
            season=season,
            start_date=start_date,
            end_date=end_date,
            window=window,
        )
        return dumps(payload)
    except PipelineError as exc:
        return _pipeline_error(exc)
    except Exception as exc:  # noqa: BLE001
        return _pipeline_error(exc)


@mcp.tool()
async def get_schedule(
    date: str,
    season: int = DEFAULT_SEASON,
) -> str:
    """Return one day's slate with records and cached headline ratings.

    date must be YYYY-MM-DD. Games come from GET /games using an expanded
    startDateRange/endDateRange, then filtered to the America/New_York
    calendar date. Records and ratings are loaded from SQLite snapshots.
    """
    try:
        payload = await get_service().schedule(date_str=date, season=season)
        return dumps(payload)
    except PipelineError as exc:
        return _pipeline_error(exc)
    except Exception as exc:  # noqa: BLE001
        return _pipeline_error(exc)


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
