"""MCP tools for cbbdata / Barttorvik / optional KenPom.

Registered onto the existing CBBD MCP server. CBBD_API_KEY is never read here.
"""

from __future__ import annotations

from typing import Any

from cbbdata_client import (
    DEFAULT_YEAR,
    cbbdata_net_rankings_payload,
    committee_sheet_payload,
    current_resume_payload,
    kenpom_ratings_archive_payload,
    kenpom_ratings_payload,
    player_game_logs_payload,
    player_season_stats_payload,
    player_splits_payload,
    resume_database_payload,
    run_tool,
    similar_resumes_payload,
    torvik_conference_factors_payload,
    torvik_game_prediction_payload,
    torvik_ratings_archive_payload,
    torvik_ratings_payload,
    torvik_season_prediction_payload,
    torvik_season_simulation_payload,
    torvik_team_factors_payload,
)


async def torvik_ratings(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    limit: int | None = None,
) -> str:
    """Year-end or current T-Rank ratings from cbbdata GET /api/torvik/ratings.

    year defaults to 2027. Optional team and conference filters. If the cbbdata
    API is unavailable, falls back to the public Barttorvik team results CSV.
    """
    return await run_tool(torvik_ratings_payload(year=year, team=team, conf=conf, limit=limit))


async def torvik_ratings_archive(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    date: str | None = None,
    limit: int | None = 500,
) -> str:
    """Day-by-day T-Rank ratings archive from GET /api/torvik/ratings/archive.

    Requires cbbdata credentials. year defaults to 2027. Optional team, conf,
    and date (YYYY-MM-DD or YYYYMMDD). Results are SQLite-cached.
    """
    return await run_tool(
        torvik_ratings_archive_payload(
            year=year, team=team, conf=conf, date=date, limit=limit
        )
    )


async def torvik_team_factors(
    year: int = DEFAULT_YEAR,
    venue: str = "all",
    game_type: str = "all",
    quad: str = "all",
    top: int = 0,
    start: str | None = None,
    end: str | None = None,
    no_bias: bool = False,
    team: str | None = None,
    conf: str | None = None,
    limit: int | None = None,
) -> str:
    """Team four-factor splits with venue, game type, quad, top-X, and date filters.

    Matches cbbdata::cbd_torvik_team_factors. venue: all/home/away/neutral/road.
    game_type: all/nc/conf/reg/post/ncaa. quad: 1/2/3/4/all. Dates: YYYYMMDD.
    Unfiltered requests can fall back to the public Barttorvik fffinal CSV.
    """
    return await run_tool(
        torvik_team_factors_payload(
            year=year,
            venue=venue,
            game_type=game_type,
            quad=quad,
            top=top,
            start=start,
            end=end,
            no_bias=no_bias,
            team=team,
            conf=conf,
            limit=limit,
        )
    )


async def torvik_conference_factors(
    year: int = DEFAULT_YEAR,
    venue: str = "all",
    game_type: str = "all",
    quad: str = "all",
    top: int = 0,
    start: str | None = None,
    end: str | None = None,
    conf: str | None = None,
    limit: int | None = None,
) -> str:
    """Conference four-factor splits matching cbbdata::cbd_torvik_conf_factors.

    Same venue/game_type/quad/top/date filters as torvik_team_factors.
    year defaults to 2027.
    """
    return await run_tool(
        torvik_conference_factors_payload(
            year=year,
            venue=venue,
            game_type=game_type,
            quad=quad,
            top=top,
            start=start,
            end=end,
            conf=conf,
            limit=limit,
        )
    )


async def torvik_game_prediction(
    team: str,
    opp: str,
    date: str | None = None,
    location: str = "H",
    year: int = DEFAULT_YEAR,
) -> str:
    """Single-game T-Rank prediction from GET /api/torvik/game/prediction.

    team and opp are Barttorvik names. location is H, A, or N relative to team.
    date is YYYYMMDD or YYYY-MM-DD. Falls back to the public super schedule JSON.
    """
    return await run_tool(
        torvik_game_prediction_payload(
            team=team, opp=opp, date=date, location=location, year=year
        )
    )


async def torvik_season_prediction(
    team: str,
    year: int = DEFAULT_YEAR,
    date: str | None = None,
    include_postseason: bool = False,
) -> str:
    """Season schedule win predictions from GET /api/torvik/season/prediction.

    Falls back to the public Barttorvik super schedule JSON when needed.
    """
    return await run_tool(
        torvik_season_prediction_payload(
            team=team,
            year=year,
            date=date,
            include_postseason=include_postseason,
        )
    )


async def torvik_season_simulation(
    team: str,
    year: int = DEFAULT_YEAR,
    date: str | None = None,
    simulations: int = 10000,
    include_postseason: bool = False,
) -> str:
    """Monte Carlo season simulation from GET /api/torvik/season/simulation.

    Requires cbbdata credentials. simulations defaults to 10000.
    """
    return await run_tool(
        torvik_season_simulation_payload(
            team=team,
            year=year,
            date=date,
            simulations=simulations,
            include_postseason=include_postseason,
        )
    )


async def cbbdata_net_rankings(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    date: str | None = None,
    limit: int | None = None,
) -> str:
    """Current or historical NET rankings from GET /api/rankings/net.

    Optional team, conf, and date filters. Falls back to the public NCAA NET
    rankings page when the cbbdata archive is unavailable.
    """
    return await run_tool(
        cbbdata_net_rankings_payload(
            year=year, team=team, conf=conf, date=date, limit=limit
        )
    )


async def torvik_current_resume(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    limit: int | None = None,
) -> str:
    """Current tournament resume card: T-Rank ratings joined to NET ranks.

    Mirrors the intent of cbbdata::cbd_torvik_current_resume (NET + quadrant
    resume context). year defaults to 2027.
    """
    return await run_tool(
        current_resume_payload(team=team, conf=conf, limit=limit, year=year)
    )


async def torvik_resume_database(
    n: int = 500,
    min_year: int = 2008,
    max_year: int = DEFAULT_YEAR,
    min_net: int | None = None,
    max_net: int | None = None,
    conf_group: str | None = None,
) -> str:
    """Selection Sunday resume database matching cbbdata::cbd_torvik_resume_database.

    Scrapes barttorvik.com/resume-compare-all.php. conf_group: All, NCAA,
    Himajor, mid, or a conference abbreviation.
    """
    return await run_tool(
        resume_database_payload(
            n=n,
            min_year=min_year,
            max_year=max_year,
            min_net=min_net,
            max_net=max_net,
            conf_group=conf_group,
        )
    )


async def torvik_committee_sheet(year: int = DEFAULT_YEAR) -> str:
    """NCAA committee sheets matching cbbdata::cbd_torvik_ncaa_sheets.

    year defaults to 2027 and must be 2019 or later.
    """
    return await run_tool(committee_sheet_payload(year=year))


async def torvik_similar_resumes(
    team: str,
    year: int = DEFAULT_YEAR,
    conf_limit: str = "All",
    at_large_only: bool = False,
    current_resume: bool = False,
) -> str:
    """Find historically similar tournament resumes.

    Matches cbbdata::cbd_torvik_similar_resumes. team is required.
    """
    return await run_tool(
        similar_resumes_payload(
            team=team,
            year=year,
            conf_limit=conf_limit,
            at_large_only=at_large_only,
            current_resume=current_resume,
        )
    )


async def torvik_player_game_logs(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    player: str | None = None,
    limit: int | None = 500,
) -> str:
    """Barttorvik player game logs from GET /api/torvik/player/game.

    Provide team or player. year defaults to 2027. Requires cbbdata credentials.
    """
    return await run_tool(
        player_game_logs_payload(year=year, team=team, player=player, limit=limit)
    )


async def torvik_player_season_stats(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    player: str | None = None,
    conf: str | None = None,
    limit: int | None = 500,
) -> str:
    """Barttorvik player season averages from GET /api/torvik/player/season.

    year defaults to 2027. Requires cbbdata credentials.
    """
    return await run_tool(
        player_season_stats_payload(
            year=year, team=team, player=player, conf=conf, limit=limit
        )
    )


async def torvik_player_splits(
    year: int = DEFAULT_YEAR,
    split: str = "game_result",
    team: str | None = None,
    player: str | None = None,
    conf: str | None = None,
    limit: int | None = 500,
) -> str:
    """Barttorvik player splits from GET /api/torvik/player/splits.

    split: location, game_type, month, or game_result (default).
    Requires cbbdata credentials.
    """
    return await run_tool(
        player_splits_payload(
            year=year,
            split=split,
            team=team,
            player=player,
            conf=conf,
            limit=limit,
        )
    )


async def kenpom_ratings(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    limit: int | None = None,
) -> str:
    """Year-end or current KenPom ratings from GET /api/kenpom/ratings.

    Requires cbbdata credentials. If KENPOM_PASSWORD is set, the client first
    authorizes KenPom access. year defaults to 2027.
    """
    return await run_tool(
        kenpom_ratings_payload(year=year, team=team, conf=conf, limit=limit)
    )


async def kenpom_ratings_archive(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    date: str | None = None,
    limit: int | None = 500,
) -> str:
    """Day-by-day KenPom ratings archive from GET /api/kenpom/ratings/archive.

    Requires cbbdata credentials and KENPOM_PASSWORD. The cbbdata account email
    must match the paid KenPom account email.
    """
    return await run_tool(
        kenpom_ratings_archive_payload(
            year=year, team=team, conf=conf, date=date, limit=limit
        )
    )


CBBDATA_TOOLS = (
    torvik_ratings,
    torvik_ratings_archive,
    torvik_team_factors,
    torvik_conference_factors,
    torvik_game_prediction,
    torvik_season_prediction,
    torvik_season_simulation,
    cbbdata_net_rankings,
    torvik_current_resume,
    torvik_resume_database,
    torvik_committee_sheet,
    torvik_similar_resumes,
    torvik_player_game_logs,
    torvik_player_season_stats,
    torvik_player_splits,
    kenpom_ratings,
    kenpom_ratings_archive,
)


def register_cbbdata_tools(mcp: Any) -> None:
    """Register every cbbdata / Barttorvik tool on an MCPServer instance."""
    for tool in CBBDATA_TOOLS:
        mcp.tool()(tool)
