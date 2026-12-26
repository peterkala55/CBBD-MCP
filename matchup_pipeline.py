"""Incremental PBP matchup pipeline, season snapshots, and card builders.

Play-by-play is fetched once per unprocessed game and stored in SQLite.
Season-wide ranking, record, and shooting snapshots use a handful of CBBD
calls and are reused by rankings, schedule, and preview tools.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

import httpx

from matchup_cache import MatchupCache, resolve_db_path

BASE = "https://api.collegebasketballdata.com"
DEFAULT_SEASON = 2027
ET = ZoneInfo("America/New_York")
SNAPSHOT_TTL_HOURS = 6
DEFAULT_TEAM_SYNC_CAP = 40
DEFAULT_SEASON_SYNC_CAP = 100
FETCH_CONCURRENCY = 4
FETCH_PAUSE_SECONDS = 0.15

ZONES = ("at_rim", "two_point_jumper", "three_point_jumper", "free_throw")
ZONE_POINTS = {
    "at_rim": 2,
    "two_point_jumper": 2,
    "three_point_jumper": 3,
    "free_throw": 1,
}

RANGE_TO_ZONE = {
    "rim": "at_rim",
    "jumper": "two_point_jumper",
    "three_pointer": "three_point_jumper",
    "free_throw": "free_throw",
}

LOWER_IS_BETTER = {"adjusted_defense", "turnover_rate"}

STAT_ALIASES = {
    "adjusted_offense": "adjusted_offense",
    "adj_o": "adjusted_offense",
    "adj_off": "adjusted_offense",
    "offensive_rating": "adjusted_offense",
    "adj_offense": "adjusted_offense",
    "adjusted_defense": "adjusted_defense",
    "adj_d": "adjusted_defense",
    "adj_def": "adjusted_defense",
    "defensive_rating": "adjusted_defense",
    "adj_defense": "adjusted_defense",
    "adjusted_net": "adjusted_net",
    "adj_net": "adjusted_net",
    "net": "adjusted_net",
    "net_rating": "adjusted_net",
    "srs": "srs",
    "elo": "elo",
    "effective_fg": "effective_fg",
    "efg": "effective_fg",
    "efg_pct": "effective_fg",
    "effective_fg_pct": "effective_fg",
    "effectivefieldgoalpct": "effective_fg",
    "turnover_rate": "turnover_rate",
    "tov": "turnover_rate",
    "tov_rate": "turnover_rate",
    "turnover_pct": "turnover_rate",
    "turnover_ratio": "turnover_rate",
    "offensive_rebound_rate": "offensive_rebound_rate",
    "orb": "offensive_rebound_rate",
    "orb_pct": "offensive_rebound_rate",
    "oreb_rate": "offensive_rebound_rate",
    "offensive_rebound_pct": "offensive_rebound_rate",
    "free_throw_rate": "free_throw_rate",
    "ftr": "free_throw_rate",
    "ft_rate": "free_throw_rate",
    "pace": "pace",
    "at_rim_rate": "at_rim_rate",
    "rim_rate": "at_rim_rate",
    "at_rim": "at_rim_rate",
    "three_pt_share": "three_pt_share",
    "three_share": "three_pt_share",
    "three_rate": "three_pt_share",
    "3pt_share": "three_pt_share",
    "two_pt_pct": "two_pt_pct",
    "2pt_pct": "two_pt_pct",
    "two_point_pct": "two_pt_pct",
    "two_point_jumper_pct": "two_pt_pct",
    "three_pt_pct": "three_pt_pct",
    "3pt_pct": "three_pt_pct",
    "three_point_pct": "three_pt_pct",
    "at_rim_pct": "at_rim_pct",
    "rim_pct": "at_rim_pct",
}

SUPPORTED_STATS = (
    "adjusted_offense",
    "adjusted_defense",
    "adjusted_net",
    "srs",
    "elo",
    "effective_fg",
    "turnover_rate",
    "offensive_rebound_rate",
    "free_throw_rate",
    "pace",
    "at_rim_rate",
    "at_rim_pct",
    "three_pt_share",
    "two_pt_pct",
    "three_pt_pct",
)

WINDOW_RE = re.compile(
    r"^\s*(?:last\s+)?(\d+)\s*(?:d|day|days)?\s*$",
    re.IGNORECASE,
)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class PipelineError(Exception):
    """User-facing pipeline error."""


def dumps(payload: Any) -> str:
    return json.dumps(payload, indent=2, default=str)


def today_et() -> date:
    return datetime.now(ET).date()


def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    text = value.strip()
    if not DATE_RE.match(text):
        raise PipelineError(f"Error: date must be YYYY-MM-DD, got {value!r}")
    return date.fromisoformat(text)


def game_calendar_date(start_date: str | None) -> str | None:
    if not start_date:
        return None
    try:
        parsed = datetime.fromisoformat(start_date.replace("Z", "+00:00"))
    except ValueError:
        return start_date[:10] if len(start_date) >= 10 else None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(ET).date().isoformat()


def parse_window(window: str | None) -> int | None:
    if window is None or not str(window).strip():
        return None
    text = str(window).strip().lower().replace("_", " ")
    match = WINDOW_RE.match(text)
    if not match:
        raise PipelineError(
            "Error: window must look like 'last 7 days', 'last 14 days', "
            "'last N days', '7d', or '14d'"
        )
    days = int(match.group(1))
    if days <= 0:
        raise PipelineError("Error: window must be a positive number of days")
    return days


def resolve_date_range(
    start_date: str | None = None,
    end_date: str | None = None,
    window: str | None = None,
    today: date | None = None,
) -> dict[str, Any] | None:
    """Return a resolved range dict, or None when the caller wants full season."""
    if not start_date and not end_date and not window:
        return None
    current = today or today_et()
    parsed_end = parse_iso_date(end_date) if end_date else current
    parsed_start = parse_iso_date(start_date) if start_date else None
    days = parse_window(window)
    if days is not None:
        parsed_start = parsed_end - timedelta(days=days - 1)
    if parsed_start is None:
        parsed_start = date(parsed_end.year - 1, 11, 1)
    if parsed_start > parsed_end:
        raise PipelineError("Error: start_date must be on or before end_date")
    return {
        "start_date": parsed_start.isoformat(),
        "end_date": parsed_end.isoformat(),
        "window": window.strip() if window else None,
        "window_days": days,
        "timezone": "America/New_York",
    }


def _norm(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


STAT_ALIASES.update({_norm(alias): canonical for alias, canonical in list(STAT_ALIASES.items())})
for _stat_name in SUPPORTED_STATS:
    STAT_ALIASES[_norm(_stat_name)] = _stat_name


def classify_shot(play: dict[str, Any]) -> str | None:
    """Map a CBBD play onto at-rim / 2PT jumper / 3PT jumper / free throw."""
    shot = play.get("shotInfo") or {}
    mapped = RANGE_TO_ZONE.get(str(shot.get("range") or "").lower())
    if mapped:
        return mapped

    play_type = _norm(play.get("playType"))
    play_text = (play.get("playText") or "").lower()
    score_value = play.get("scoreValue")
    shooting = bool(play.get("shootingPlay"))

    if "freethrow" in play_type or "free throw" in play_text:
        return "free_throw"
    if any(token in play_type for token in ("dunk", "layup", "tipin", "tipshot", "alleyoop")):
        return "at_rim"
    if "three" in play_type or score_value == 3:
        return "three_point_jumper"
    if shooting or any(token in play_type for token in ("jumpshot", "jumper", "hookshot")):
        if score_value == 3:
            return "three_point_jumper"
        return "two_point_jumper"
    return None


def is_turnover(play: dict[str, Any]) -> bool:
    play_type = _norm(play.get("playType"))
    play_text = (play.get("playText") or "").lower()
    return "turnover" in play_type or "lostball" in play_type or "turnover" in play_text


def is_offensive_rebound(play: dict[str, Any]) -> bool:
    play_type = _norm(play.get("playType"))
    play_text = (play.get("playText") or "").lower()
    return "offensiverebound" in play_type or "offensive rebound" in play_text


def is_defensive_rebound(play: dict[str, Any]) -> bool:
    play_type = _norm(play.get("playType"))
    play_text = (play.get("playText") or "").lower()
    return "defensiverebound" in play_type or "defensive rebound" in play_text


def estimate_possessions(fga: int, orb: int, turnovers: int, fta: int) -> float:
    return max(float(fga) - float(orb) + float(turnovers) + 0.44 * float(fta), 0.0)


def game_minutes_from_plays(plays: list[dict[str, Any]]) -> float:
    if not plays:
        return 40.0
    max_period = max(int(play.get("period") or 1) for play in plays)
    if max_period <= 2:
        return 40.0
    return 40.0 + 5.0 * (max_period - 2)


def _empty_counts() -> dict[str, int]:
    counts = {
        "fgm": 0,
        "fga": 0,
        "tpm": 0,
        "tpa": 0,
        "ftm": 0,
        "fta": 0,
        "orb": 0,
        "drb": 0,
        "turnovers": 0,
        "points": 0,
        "tracked_shots": 0,
    }
    for zone in ZONES:
        counts[f"{zone}_makes"] = 0
        counts[f"{zone}_attempts"] = 0
    return counts


def _pct(makes: float, attempts: float) -> float | None:
    if not attempts:
        return None
    return round(makes / attempts, 4)


def zone_block(makes: int, attempts: int, share_base: int, zone: str) -> dict[str, Any]:
    pct = _pct(makes, attempts)
    points = ZONE_POINTS[zone]
    return {
        "makes": makes,
        "attempts": attempts,
        "pct": pct,
        "attemptShare": _pct(attempts, share_base),
        "pointsPerAttempt": round(points * pct, 4) if pct is not None else None,
    }


def aggregate_team_rows(rows: list[dict[str, Any]], opponent_rows: list[dict[str, Any]]) -> dict[str, Any]:
    totals = _empty_counts()
    minutes = 0.0
    possessions = 0.0
    opp_drb = 0
    for row in rows:
        for key in totals:
            totals[key] += int(row.get(key) or 0)
        minutes += float(row.get("game_minutes") or 0)
        possessions += float(row.get("possessions") or 0)
    for row in opponent_rows:
        opp_drb += int(row.get("drb") or 0)

    games = len(rows)
    fga = totals["fga"]
    fgm = totals["fgm"]
    tpm = totals["tpm"]
    fta = totals["fta"]
    tov = totals["turnovers"]
    orb = totals["orb"]
    poss = possessions or estimate_possessions(fga, orb, tov, fta)
    pace = round((poss * 40.0 / minutes), 2) if minutes else None
    tracked = totals["tracked_shots"] or fga
    share_base = tracked + totals["fta"]
    zones = {
        zone: zone_block(
            totals[f"{zone}_makes"],
            totals[f"{zone}_attempts"],
            fga if zone != "free_throw" else share_base,
            zone,
        )
        for zone in ZONES
    }
    return {
        "games": games,
        "points": totals["points"],
        "possessions": round(poss, 2),
        "effectiveFieldGoalPct": _pct(fgm + 0.5 * tpm, fga),
        "turnoverPct": _pct(tov, poss) if poss else None,
        "turnovers": tov,
        "offensiveReboundPct": _pct(orb, orb + opp_drb),
        "offensiveRebounds": orb,
        "freeThrowRate": _pct(fta, fga),
        "pace": pace,
        "trackedShots": tracked,
        "shotZones": zones,
        "fieldGoals": {"makes": fgm, "attempts": fga, "pct": _pct(fgm, fga)},
        "threePointers": {"makes": tpm, "attempts": totals["tpa"], "pct": _pct(tpm, totals["tpa"])},
        "freeThrows": {"makes": totals["ftm"], "attempts": fta, "pct": _pct(totals["ftm"], fta)},
    }


def empty_aggregate_note(games_played: int = 0) -> dict[str, Any]:
    return {
        "games": games_played,
        "note": "No processed games fell in this date range.",
        "effectiveFieldGoalPct": None,
        "turnoverPct": None,
        "turnovers": 0,
        "offensiveReboundPct": None,
        "offensiveRebounds": 0,
        "freeThrowRate": None,
        "pace": None,
        "trackedShots": 0,
        "shotZones": {
            zone: {
                "makes": 0,
                "attempts": 0,
                "pct": None,
                "attemptShare": None,
                "pointsPerAttempt": None,
            }
            for zone in ZONES
        },
    }


def _metric_delta(offense_value: Any, defense_value: Any, lower_better_for_offense: bool = False) -> float | None:
    if offense_value is None or defense_value is None:
        return None
    raw = float(offense_value) - float(defense_value)
    if lower_better_for_offense:
        raw = -raw
    return round(raw, 4)


def comparison_edges(offense: dict[str, Any], defense: dict[str, Any]) -> dict[str, Any]:
    edges = {
        "effectiveFieldGoalPct": _metric_delta(
            offense.get("effectiveFieldGoalPct"), defense.get("effectiveFieldGoalPct")
        ),
        "turnoverPct": _metric_delta(
            offense.get("turnoverPct"), defense.get("turnoverPct"), lower_better_for_offense=True
        ),
        "offensiveReboundPct": _metric_delta(
            offense.get("offensiveReboundPct"), defense.get("offensiveReboundPct")
        ),
        "freeThrowRate": _metric_delta(offense.get("freeThrowRate"), defense.get("freeThrowRate")),
        "pace": _metric_delta(offense.get("pace"), defense.get("pace")),
        "shotZones": {},
    }
    for zone in ZONES:
        off_zone = (offense.get("shotZones") or {}).get(zone) or {}
        def_zone = (defense.get("shotZones") or {}).get(zone) or {}
        edges["shotZones"][zone] = {
            "pct": _metric_delta(off_zone.get("pct"), def_zone.get("pct")),
            "attemptShare": _metric_delta(off_zone.get("attemptShare"), def_zone.get("attemptShare")),
            "pointsPerAttempt": _metric_delta(
                off_zone.get("pointsPerAttempt"), def_zone.get("pointsPerAttempt")
            ),
        }
    edges["note"] = (
        "Positive four-factor and zone edges favor the offense. "
        "turnoverPct is inverted so a lower offensive turnover rate is a positive edge."
    )
    return edges


def play_style_tags(profile: dict[str, Any]) -> list[str]:
    zones = profile.get("shotZones") or {}
    tags: list[str] = []
    mapping = (
        ("three_point_jumper", "Perimeter Sniper"),
        ("at_rim", "Rim Attacker"),
        ("two_point_jumper", "Mid-Range Scorer"),
        ("free_throw", "Free-Throw Merchant"),
    )
    for zone, tag in mapping:
        share = (zones.get(zone) or {}).get("attemptShare")
        if share is not None and share >= 0.30:
            tags.append(tag)
    return tags


def _player_key(player_id: Any, name: str | None) -> tuple[int | None, str]:
    pid = int(player_id) if player_id not in (None, "") else None
    return pid, (name or "Unknown")


def process_game_plays(
    game: dict[str, Any],
    plays: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Classify one game's PBP into team and player aggregate rows."""
    home = game.get("homeTeam") or game.get("home_team")
    away = game.get("awayTeam") or game.get("away_team")
    home_id = game.get("homeTeamId") or game.get("home_team_id")
    away_id = game.get("awayTeamId") or game.get("away_team_id")
    season = int(game.get("season") or DEFAULT_SEASON)
    game_id = int(game.get("id") or game.get("game_id"))
    start_date = game.get("startDate") or game.get("start_date")
    game_date = game_calendar_date(start_date)
    minutes = game_minutes_from_plays(plays)

    teams = {
        home: {"team": home, "team_id": home_id, "opponent": away, "opponent_id": away_id, "is_home": 1},
        away: {"team": away, "team_id": away_id, "opponent": home, "opponent_id": home_id, "is_home": 0},
    }
    counts = {home: _empty_counts(), away: _empty_counts()}
    players: dict[tuple[str, str], dict[str, Any]] = {}

    def ensure_player(team: str | None, player_id: Any, name: str | None) -> dict[str, Any] | None:
        if not team or not name:
            return None
        key = (team, name)
        if key not in players:
            pid, pname = _player_key(player_id, name)
            row = {
                "game_id": game_id,
                "season": season,
                "player_id": pid,
                "player_name": pname,
                "team": team,
                "team_id": home_id if team == home else away_id,
                "on_off_poss": 0.0,
                "on_def_poss": 0.0,
                "on_pts_for": 0.0,
                "on_pts_against": 0.0,
                "off_off_poss": 0.0,
                "off_def_poss": 0.0,
                "off_pts_for": 0.0,
                "off_pts_against": 0.0,
                "on_floor_plays": 0,
                "lineup_plays": 0,
            }
            for zone in ZONES:
                row[f"{zone}_makes"] = 0
                row[f"{zone}_attempts"] = 0
            players[key] = row
        elif player_id not in (None, "") and players[key]["player_id"] is None:
            players[key]["player_id"] = int(player_id)
        return players[key]

    last_home_score = 0
    last_away_score = 0
    current_lineups: dict[str, set[str]] = {home: set(), away: set()}
    saw_lineups = False

    ordered = sorted(plays, key=lambda play: (int(play.get("period") or 0), -int(play.get("secondsRemaining") or 0), int(play.get("id") or 0)))
    for play in ordered:
        team = play.get("team")
        opponent = play.get("opponent")
        if team not in counts and team:
            counts[team] = _empty_counts()
            teams[team] = {
                "team": team,
                "team_id": play.get("teamId"),
                "opponent": opponent,
                "opponent_id": play.get("opponentId"),
                "is_home": 1 if play.get("isHomeTeam") else 0,
            }
        zone = classify_shot(play)
        made = bool((play.get("shotInfo") or {}).get("made") or play.get("scoringPlay"))
        if zone and team in counts:
            counts[team][f"{zone}_attempts"] += 1
            if made:
                counts[team][f"{zone}_makes"] += 1
            if zone == "free_throw":
                counts[team]["fta"] += 1
                if made:
                    counts[team]["ftm"] += 1
                    counts[team]["points"] += 1
            else:
                counts[team]["fga"] += 1
                counts[team]["tracked_shots"] += 1
                if made:
                    counts[team]["fgm"] += 1
                    counts[team]["points"] += 3 if zone == "three_point_jumper" else 2
                if zone == "three_point_jumper":
                    counts[team]["tpa"] += 1
                    if made:
                        counts[team]["tpm"] += 1
            shooter = (play.get("shotInfo") or {}).get("shooter") or {}
            participants = play.get("participants") or []
            shooter_name = shooter.get("name") or (participants[0].get("name") if participants else None)
            shooter_id = shooter.get("id") or (participants[0].get("id") if participants else None)
            player_row = ensure_player(team, shooter_id, shooter_name)
            if player_row:
                player_row[f"{zone}_attempts"] += 1
                if made:
                    player_row[f"{zone}_makes"] += 1

        if team in counts and is_turnover(play):
            counts[team]["turnovers"] += 1
        if team in counts and is_offensive_rebound(play):
            counts[team]["orb"] += 1
        if team in counts and is_defensive_rebound(play):
            counts[team]["drb"] += 1

        on_floor = play.get("onFloor") or []
        if on_floor:
            saw_lineups = True
            lineups: dict[str, set[str]] = {home: set(), away: set()}
            for person in on_floor:
                person_team = person.get("team")
                person_name = person.get("name")
                if person_team and person_name:
                    lineups.setdefault(person_team, set()).add(person_name)
                    ensure_player(person_team, person.get("id"), person_name)
            current_lineups = lineups

        home_score = int(play.get("homeScore") or last_home_score)
        away_score = int(play.get("awayScore") or last_away_score)
        home_delta = max(home_score - last_home_score, 0)
        away_delta = max(away_score - last_away_score, 0)
        last_home_score, last_away_score = home_score, away_score

        possession_event = bool(zone) or (team in counts and is_turnover(play))
        if saw_lineups and possession_event:
            offense_team = team if team in (home, away) else None
            defense_team = away if offense_team == home else home if offense_team == away else None
            for club, names in current_lineups.items():
                roster_names = {
                    row["player_name"]
                    for row in players.values()
                    if row["team"] == club
                } | names
                for name in roster_names:
                    row = ensure_player(club, None, name)
                    if not row:
                        continue
                    row["lineup_plays"] += 1
                    on_court = name in names
                    if on_court:
                        row["on_floor_plays"] += 1
                    if club == offense_team:
                        if on_court:
                            row["on_off_poss"] += 1
                            row["on_pts_for"] += home_delta if club == home else away_delta
                        else:
                            row["off_off_poss"] += 1
                            row["off_pts_for"] += home_delta if club == home else away_delta
                    elif club == defense_team:
                        if on_court:
                            row["on_def_poss"] += 1
                            row["on_pts_against"] += home_delta if club == away else away_delta
                        else:
                            row["off_def_poss"] += 1
                            row["off_pts_against"] += home_delta if club == away else away_delta

    team_rows = []
    for team_name, meta in teams.items():
        if not team_name:
            continue
        stats = counts.get(team_name) or _empty_counts()
        poss = estimate_possessions(stats["fga"], stats["orb"], stats["turnovers"], stats["fta"])
        team_rows.append(
            {
                "game_id": game_id,
                "season": season,
                "start_date": start_date,
                "game_date": game_date,
                "team": team_name,
                "team_id": meta.get("team_id"),
                "opponent": meta.get("opponent"),
                "opponent_id": meta.get("opponent_id"),
                "is_home": meta.get("is_home"),
                "points": stats["points"] or (
                    game.get("homePoints") if team_name == home else game.get("awayPoints")
                ),
                "possessions": poss,
                "game_minutes": minutes,
                **stats,
            }
        )

    processed = {
        "game_id": game_id,
        "season": season,
        "season_type": game.get("seasonType") or game.get("season_type"),
        "start_date": start_date,
        "game_date": game_date,
        "home_team": home,
        "away_team": away,
        "home_team_id": home_id,
        "away_team_id": away_id,
        "home_points": game.get("homePoints") or game.get("home_points"),
        "away_points": game.get("awayPoints") or game.get("away_points"),
        "game_minutes": minutes,
        "play_count": len(plays),
    }
    return processed, team_rows, list(players.values())


class CbbdClient:
    """Minimal CBBD HTTP client with call counting for tests and budget notes."""

    def __init__(self, api_key: str | None = None, timeout: float = 30.0) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("CBBD_API_KEY")
        self.timeout = timeout
        self.calls = 0

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not self.api_key:
            raise PipelineError("Error: CBBD_API_KEY not set")
        query = {key: value for key, value in (params or {}).items() if value is not None}
        headers = {"Authorization": f"Bearer {self.api_key}"}
        self.calls += 1
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    f"{BASE}{path}",
                    params=query,
                    headers=headers,
                    timeout=self.timeout,
                )
                response.raise_for_status()
                return response.json()
        except httpx.TimeoutException as exc:
            raise PipelineError(f"Error: CBBD API request timed out for {path}") from exc
        except httpx.HTTPStatusError as exc:
            body = exc.response.text.strip()
            detail = f": {body}" if body else ""
            raise PipelineError(
                f"Error: CBBD API HTTP {exc.response.status_code} for {path}{detail}"
            ) from exc
        except httpx.HTTPError as exc:
            raise PipelineError(f"Error: CBBD API request failed for {path}: {exc}") from exc


class MatchupService:
    def __init__(
        self,
        cache: MatchupCache | None = None,
        client: CbbdClient | None = None,
        today_fn: Callable[[], date] | None = None,
    ) -> None:
        self.cache = cache or MatchupCache()
        self.client = client or CbbdClient()
        self.today_fn = today_fn or today_et
        self._sync_lock = asyncio.Lock()

    def _canonical_team(self, team: str, season: int, extra_names: list[str] | None = None) -> str:
        names = list(self.cache.known_teams(season))
        if extra_names:
            names.extend(extra_names)
        needle = team.strip()
        for name in names:
            if name and name.lower() == needle.lower():
                return name
        partial = [name for name in names if name and needle.lower() in name.lower()]
        unique = sorted(set(partial))
        if len(unique) == 1:
            return unique[0]
        return needle

    async def _snapshot(
        self,
        cache_key: str,
        endpoint: str,
        season: int | None,
        fetcher: Callable[[], Any],
        force: bool = False,
    ) -> tuple[Any, bool]:
        cached = self.cache.get_snapshot(cache_key)
        if cached and not force:
            fetched = datetime.fromisoformat(cached["fetched_at"])
            age = datetime.now(timezone.utc) - fetched.replace(tzinfo=timezone.utc)
            if age <= timedelta(hours=SNAPSHOT_TTL_HOURS):
                return cached["payload"], True
        payload = await fetcher()
        calls = getattr(self.client, "calls", 1)
        self.cache.save_snapshot(cache_key, endpoint, payload, season=season, api_calls=1)
        return payload, False

    async def list_completed_games(
        self,
        season: int,
        team: str | None = None,
    ) -> list[dict[str, Any]]:
        if team:
            games = await self.client.get(
                "/games",
                {"season": season, "team": team, "status": "final"},
            )
            return list(games or [])

        games: list[dict[str, Any]] = []
        # /games returns at most 3,000 rows, so a full season is paged by month.
        start_year = season - 1
        windows = [
            (f"{start_year}-10-15T00:00:00.000Z", f"{start_year}-11-30T23:59:59.999Z"),
            (f"{start_year}-12-01T00:00:00.000Z", f"{start_year}-12-31T23:59:59.999Z"),
            (f"{season}-01-01T00:00:00.000Z", f"{season}-01-31T23:59:59.999Z"),
            (f"{season}-02-01T00:00:00.000Z", f"{season}-02-28T23:59:59.999Z"),
            (f"{season}-03-01T00:00:00.000Z", f"{season}-04-20T23:59:59.999Z"),
        ]
        seen: set[int] = set()
        for start, end in windows:
            chunk = await self.client.get(
                "/games",
                {
                    "season": season,
                    "status": "final",
                    "startDateRange": start,
                    "endDateRange": end,
                },
            )
            for game in chunk or []:
                game_id = int(game["id"])
                if game_id not in seen:
                    seen.add(game_id)
                    games.append(game)
        return games

    async def sync(
        self,
        season: int = DEFAULT_SEASON,
        team: str | None = None,
        max_games: int | None = None,
    ) -> dict[str, Any]:
        async with self._sync_lock:
            cap = max_games
            if cap is None:
                cap = DEFAULT_TEAM_SYNC_CAP if team else DEFAULT_SEASON_SYNC_CAP
            cap = max(int(cap), 0)
            games = await self.list_completed_games(season, team=team)
            processed_ids = self.cache.processed_game_ids(season)
            pending = [game for game in games if int(game["id"]) not in processed_ids]
            already = len(games) - len(pending)
            to_fetch = pending[:cap]
            remaining = max(len(pending) - len(to_fetch), 0)
            fetched = 0
            errors: list[str] = []
            semaphore = asyncio.Semaphore(FETCH_CONCURRENCY)

            async def fetch_one(game: dict[str, Any]) -> None:
                nonlocal fetched
                async with semaphore:
                    try:
                        plays = await self.client.get(f"/plays/game/{int(game['id'])}")
                        processed, team_rows, player_rows = process_game_plays(game, list(plays or []))
                        self.cache.save_processed_game(processed, team_rows, player_rows)
                        fetched += 1
                    except PipelineError as exc:
                        errors.append(str(exc))
                    await asyncio.sleep(FETCH_PAUSE_SECONDS)

            if to_fetch:
                await asyncio.gather(*(fetch_one(game) for game in to_fetch))

            return {
                "season": season,
                "team": team,
                "gamesListed": len(games),
                "alreadyCached": already,
                "newlyProcessed": fetched,
                "remainingUnprocessed": remaining,
                "maxGames": cap,
                "cacheHits": already,
                "errors": errors,
                "dbPath": str(self.cache.db_path),
                "apiCallsThisProcess": getattr(self.client, "calls", None),
            }

    def _profile_block(
        self,
        season: int,
        team: str,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, Any]:
        offense_rows = self.cache.team_game_rows(season, team, start_date, end_date)
        defense_rows = self.cache.opponent_game_rows(season, team, start_date, end_date)
        if not offense_rows:
            empty = empty_aggregate_note(0)
            return {"offense": empty, "defense": empty, "games_played": 0}
        return {
            "offense": aggregate_team_rows(offense_rows, defense_rows),
            "defense": aggregate_team_rows(defense_rows, offense_rows),
            "games_played": len(offense_rows),
        }

    def _attach_range(
        self,
        payload: dict[str, Any],
        season_block: dict[str, Any],
        range_info: dict[str, Any] | None,
        range_block: dict[str, Any] | None,
    ) -> dict[str, Any]:
        payload["season"] = season_block
        if range_info is None:
            payload.update(season_block)
            return payload
        labeled = {
            **range_info,
            "games_played": (range_block or {}).get("games_played", 0),
            **(range_block or empty_aggregate_note(0)),
            "ratingsNote": (
                "Adjusted offense, adjusted defense, adjusted net, SRS, and Elo "
                "are season-level ratings and are not recomputed for the date window."
            ),
        }
        games_played = labeled.get("games_played")
        empty = games_played == 0 or (
            isinstance(games_played, dict) and all(int(value or 0) == 0 for value in games_played.values())
        )
        if empty:
            labeled["note"] = "No processed games fell in this date range."
        payload["range"] = labeled
        return payload

    async def team_matchup_profile(
        self,
        team: str,
        season: int = DEFAULT_SEASON,
        start_date: str | None = None,
        end_date: str | None = None,
        window: str | None = None,
        max_games: int | None = None,
    ) -> dict[str, Any]:
        range_info = resolve_date_range(start_date, end_date, window, today=self.today_fn())
        sync_meta = await self.sync(season=season, team=team, max_games=max_games)
        canonical = self._canonical_team(team, season)
        season_block = self._profile_block(season, canonical)
        payload = {
            "team": canonical,
            "seasonYear": season,
            "cache": {
                "games_processed": season_block["games_played"],
                "cache_hits": sync_meta["alreadyCached"],
                "newly_fetched": sync_meta["newlyProcessed"],
                "remaining_unprocessed": sync_meta["remainingUnprocessed"],
                "dbPath": sync_meta["dbPath"],
            },
        }
        range_block = None
        if range_info:
            range_block = self._profile_block(
                season,
                canonical,
                range_info["start_date"],
                range_info["end_date"],
            )
        return self._attach_range(payload, season_block, range_info, range_block)

    async def _ratings_bundle(self, season: int) -> dict[str, Any]:
        adjusted, adj_hit = await self._snapshot(
            f"ratings_adjusted:{season}",
            "/ratings/adjusted",
            season,
            lambda: self.client.get("/ratings/adjusted", {"season": season}),
        )
        srs, srs_hit = await self._snapshot(
            f"ratings_srs:{season}",
            "/ratings/srs",
            season,
            lambda: self.client.get("/ratings/srs", {"season": season}),
        )
        elo, elo_hit = await self._snapshot(
            f"ratings_elo:{season}",
            "/ratings/elo",
            season,
            lambda: self.client.get("/ratings/elo", {"season": season}),
        )
        records, rec_hit = await self._snapshot(
            f"records:{season}",
            "/records",
            season,
            lambda: self.client.get("/records", {"season": season}),
        )
        return {
            "adjusted": adjusted or [],
            "srs": srs or [],
            "elo": elo or [],
            "records": records or [],
            "cacheHits": {
                "adjusted": adj_hit,
                "srs": srs_hit,
                "elo": elo_hit,
                "records": rec_hit,
            },
        }

    def _team_headline(self, team: str, bundle: dict[str, Any]) -> dict[str, Any]:
        def find(rows: list[dict[str, Any]], key: str = "team") -> dict[str, Any] | None:
            for row in rows:
                if str(row.get(key) or "").lower() == team.lower():
                    return row
            return None

        adj = find(bundle["adjusted"]) or {}
        srs = find(bundle["srs"]) or {}
        elo = find(bundle["elo"]) or {}
        rec = find(bundle["records"]) or {}
        total = rec.get("total") or {}
        wins = total.get("wins")
        losses = total.get("losses")
        return {
            "team": adj.get("team") or srs.get("team") or elo.get("team") or rec.get("team") or team,
            "conference": adj.get("conference") or srs.get("conference") or elo.get("conference") or rec.get("conference"),
            "adjusted_offense": adj.get("offensiveRating"),
            "adjusted_defense": adj.get("defensiveRating"),
            "adjusted_net": adj.get("netRating"),
            "srs": srs.get("rating"),
            "elo": elo.get("elo"),
            "record": {
                "wins": wins,
                "losses": losses,
                "text": f"{int(wins)}-{int(losses)}" if wins is not None and losses is not None else None,
            },
            "ratingsNote": "Headline ratings and record are season-level.",
        }

    async def matchup_matrix(
        self,
        offense_team: str,
        defense_team: str,
        season: int = DEFAULT_SEASON,
        start_date: str | None = None,
        end_date: str | None = None,
        window: str | None = None,
    ) -> dict[str, Any]:
        range_info = resolve_date_range(start_date, end_date, window, today=self.today_fn())
        offense_sync = await self.sync(season=season, team=offense_team)
        defense_sync = await self.sync(season=season, team=defense_team)
        offense_name = self._canonical_team(offense_team, season)
        defense_name = self._canonical_team(defense_team, season)

        def build(start: str | None, end: str | None) -> dict[str, Any]:
            left = self._profile_block(season, offense_name, start, end)
            right = self._profile_block(season, defense_name, start, end)
            return {
                "offense_team": offense_name,
                "defense_team": defense_name,
                "offense": left["offense"],
                "defense": right["defense"],
                "edges": comparison_edges(left["offense"], right["defense"]),
                "games_played": {
                    offense_name: left["games_played"],
                    defense_name: right["games_played"],
                },
            }

        season_block = build(None, None)
        payload = {
            "seasonYear": season,
            "offense_team": offense_name,
            "defense_team": defense_name,
            "cache": {
                offense_name: offense_sync,
                defense_name: defense_sync,
            },
        }
        range_block = None
        if range_info:
            range_block = build(range_info["start_date"], range_info["end_date"])
            range_block["games_played_total"] = sum(range_block["games_played"].values())
        attached = self._attach_range(payload, season_block, range_info, range_block)
        if range_info and attached.get("range") is not None:
            attached["range"]["games_played"] = range_block["games_played"] if range_block else {
                offense_name: 0,
                defense_name: 0,
            }
        return attached

    async def game_preview(
        self,
        team_a: str,
        team_b: str,
        season: int = DEFAULT_SEASON,
        start_date: str | None = None,
        end_date: str | None = None,
        window: str | None = None,
    ) -> dict[str, Any]:
        range_info = resolve_date_range(start_date, end_date, window, today=self.today_fn())
        await self.sync(season=season, team=team_a)
        await self.sync(season=season, team=team_b)
        name_a = self._canonical_team(team_a, season)
        name_b = self._canonical_team(team_b, season)
        bundle = await self._ratings_bundle(season)

        def side(offense_name: str, defense_name: str, start: str | None, end: str | None) -> dict[str, Any]:
            left = self._profile_block(season, offense_name, start, end)
            right = self._profile_block(season, defense_name, start, end)
            return {
                "offense_team": offense_name,
                "defense_team": defense_name,
                "offense": left["offense"],
                "defense": right["defense"],
                "edges": comparison_edges(left["offense"], right["defense"]),
                "games_played": {
                    offense_name: left["games_played"],
                    defense_name: right["games_played"],
                },
            }

        def block(start: str | None, end: str | None) -> dict[str, Any]:
            a = self._profile_block(season, name_a, start, end)
            b = self._profile_block(season, name_b, start, end)
            return {
                "teamA": {"team": name_a, **a},
                "teamB": {"team": name_b, **b},
                "teamAOffenseVsTeamBDefense": side(name_a, name_b, start, end),
                "teamBOffenseVsTeamADefense": side(name_b, name_a, start, end),
                "games_played": {name_a: a["games_played"], name_b: b["games_played"]},
            }

        season_block = block(None, None)
        payload = {
            "seasonYear": season,
            "team_a": name_a,
            "team_b": name_b,
            "headlines": {
                name_a: self._team_headline(name_a, bundle),
                name_b: self._team_headline(name_b, bundle),
            },
        }
        range_block = block(range_info["start_date"], range_info["end_date"]) if range_info else None
        attached = self._attach_range(payload, season_block, range_info, range_block)
        if range_info and range_block:
            attached["range"]["games_played"] = range_block["games_played"]
        return attached

    async def player_profile(
        self,
        player_id: str,
        season: int = DEFAULT_SEASON,
        team: str | None = None,
    ) -> dict[str, Any]:
        query = str(player_id).strip()
        if not query:
            raise PipelineError("Error: player_id is required")
        sync_meta = None
        if team:
            sync_meta = await self.sync(season=season, team=team)
            team = self._canonical_team(team, season)

        numeric_id = int(query) if query.isdigit() else None
        rows = self.cache.player_rows(
            season,
            player_id=numeric_id,
            player_name=None if numeric_id is not None else query,
            team=team,
        )
        if not rows and numeric_id is None:
            matches = self.cache.search_players(season, query, team=team)
            unique_ids = {(item.get("player_id"), item.get("player_name"), item.get("team")) for item in matches}
            if len(unique_ids) > 1 and not team:
                return {
                    "error": "Multiple players matched that name. Pass team or a numeric player_id.",
                    "matches": matches[:10],
                }
            if matches:
                chosen = matches[0]
                rows = self.cache.player_rows(
                    season,
                    player_id=chosen.get("player_id"),
                    player_name=chosen.get("player_name"),
                    team=chosen.get("team"),
                )
        if not rows and team is None:
            search = await self.client.get("/player/search", {"searchTerm": query, "season": season})
            if search:
                found = search[0]
                found_team = found.get("team")
                if found_team:
                    sync_meta = await self.sync(season=season, team=found_team)
                rows = self.cache.player_rows(
                    season,
                    player_id=found.get("id"),
                    team=found_team,
                )
        if not rows:
            raise PipelineError(
                f"Error: no cached PBP rows for player {query!r} in season {season}. "
                "Pass team to sync that team's games first."
            )

        totals = {f"{zone}_makes": 0 for zone in ZONES}
        totals.update({f"{zone}_attempts": 0 for zone in ZONES})
        on_off = {
            "on_off_poss": 0.0,
            "on_def_poss": 0.0,
            "on_pts_for": 0.0,
            "on_pts_against": 0.0,
            "off_off_poss": 0.0,
            "off_def_poss": 0.0,
            "off_pts_for": 0.0,
            "off_pts_against": 0.0,
            "on_floor_plays": 0,
            "lineup_plays": 0,
        }
        for row in rows:
            for key in totals:
                totals[key] += row.get(key) or 0
            for key in on_off:
                on_off[key] += row.get(key) or 0

        fga = totals["at_rim_attempts"] + totals["two_point_jumper_attempts"] + totals["three_point_jumper_attempts"]
        fgm = totals["at_rim_makes"] + totals["two_point_jumper_makes"] + totals["three_point_jumper_makes"]
        tracked = fga
        share_base = tracked + totals["free_throw_attempts"]
        shot_profile = {
            "trackedShots": tracked,
            "effectiveFieldGoalPct": _pct(fgm + 0.5 * totals["three_point_jumper_makes"], fga),
            "shotZones": {
                zone: zone_block(
                    int(totals[f"{zone}_makes"]),
                    int(totals[f"{zone}_attempts"]),
                    fga if zone != "free_throw" else share_base,
                    zone,
                )
                for zone in ZONES
            },
        }
        games_with_lineups = sum(1 for row in rows if int(row.get("lineup_plays") or 0) > 0)

        def rating(pts: float, poss: float) -> float | None:
            if not poss:
                return None
            return round(100.0 * pts / poss, 2)

        on_ortg = rating(on_off["on_pts_for"], on_off["on_off_poss"])
        on_drtg = rating(on_off["on_pts_against"], on_off["on_def_poss"])
        off_ortg = rating(on_off["off_pts_for"], on_off["off_off_poss"])
        off_drtg = rating(on_off["off_pts_against"], on_off["off_def_poss"])
        first = rows[0]
        return {
            "player_id": first.get("player_id"),
            "player": first.get("player_name"),
            "team": first.get("team"),
            "season": season,
            "games_processed": len(rows),
            "shotProfile": shot_profile,
            "playStyleTags": play_style_tags(shot_profile),
            "playStyleNote": (
                "Play-style tags are shot-zone mix heuristics, not Synergy play-type tagging."
            ),
            "onOff": {
                "on": {
                    "offensivePossessions": on_off["on_off_poss"],
                    "defensivePossessions": on_off["on_def_poss"],
                    "offensiveRating": on_ortg,
                    "defensiveRating": on_drtg,
                    "netRating": round(on_ortg - on_drtg, 2) if on_ortg is not None and on_drtg is not None else None,
                },
                "off": {
                    "offensivePossessions": on_off["off_off_poss"],
                    "defensivePossessions": on_off["off_def_poss"],
                    "offensiveRating": off_ortg,
                    "defensiveRating": off_drtg,
                    "netRating": round(off_ortg - off_drtg, 2) if off_ortg is not None and off_drtg is not None else None,
                },
                "coverage": {
                    "gamesProcessed": len(rows),
                    "gamesWithOnFloor": games_with_lineups,
                    "note": "On/off splits use PBP onFloor lineups when CBBD provides them.",
                },
            },
            "cache": sync_meta,
        }

    async def _leaderboard_snapshot(self, season: int) -> list[dict[str, Any]]:
        payload, _hit = await self._snapshot(
            f"leaderboard:{season}",
            "/stats/team/leaderboard",
            season,
            lambda: self.client.get("/stats/team/leaderboard", {"season": season}),
        )
        return list(payload or [])

    async def _shooting_snapshot(self, season: int) -> list[dict[str, Any]]:
        cached = self.cache.get_snapshot(f"shooting_season:{season}")
        if cached:
            fetched = datetime.fromisoformat(cached["fetched_at"])
            age = datetime.now(timezone.utc) - fetched.replace(tzinfo=timezone.utc)
            if age <= timedelta(hours=SNAPSHOT_TTL_HOURS):
                return list(cached["payload"] or [])
        conferences = await self.client.get("/conferences")
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for conference in conferences or []:
            abbr = conference.get("abbreviation") or conference.get("shortName")
            if not abbr:
                continue
            rows = await self.client.get(
                "/stats/team/shooting/season",
                {"season": season, "conference": abbr},
            )
            for row in rows or []:
                team = row.get("team")
                if team and team not in seen:
                    seen.add(team)
                    merged.append(row)
        self.cache.save_snapshot(
            f"shooting_season:{season}",
            "/stats/team/shooting/season",
            merged,
            season=season,
            api_calls=1 + len(conferences or []),
        )
        return merged

    def _ranking_rows(self, season: int, bundle: dict[str, Any], leaderboard: list[dict[str, Any]], shooting: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        teams: dict[str, dict[str, Any]] = {}

        def ensure(name: str, conference: str | None = None) -> dict[str, Any]:
            row = teams.setdefault(name, {"team": name, "conference": conference})
            if conference and not row.get("conference"):
                row["conference"] = conference
            return row

        for item in bundle["adjusted"]:
            row = ensure(item.get("team"), item.get("conference"))
            row["adjusted_offense"] = item.get("offensiveRating")
            row["adjusted_defense"] = item.get("defensiveRating")
            row["adjusted_net"] = item.get("netRating")
        for item in bundle["srs"]:
            row = ensure(item.get("team"), item.get("conference"))
            row["srs"] = item.get("rating")
        for item in bundle["elo"]:
            row = ensure(item.get("team"), item.get("conference"))
            row["elo"] = item.get("elo")
        for item in leaderboard:
            row = ensure(item.get("team"), (item.get("conference") or {}).get("abbreviation") if isinstance(item.get("conference"), dict) else item.get("conference"))
            stats = item.get("teamStats") or {}
            summary = item.get("summary") or {}
            profile = item.get("shotProfile") or {}
            row["effective_fg"] = stats.get("effectiveFieldGoalPct")
            row["turnover_rate"] = stats.get("turnoverRatio")
            row["offensive_rebound_rate"] = stats.get("offensiveReboundPct")
            row["free_throw_rate"] = stats.get("freeThrowRate")
            row["pace"] = summary.get("pace")
            row["at_rim_rate"] = (profile.get("atRim") or {}).get("rate")
            row["at_rim_pct"] = (profile.get("atRim") or {}).get("pct")
            row["three_pt_share"] = (profile.get("distribution") or {}).get("threeRate")
            row["two_pt_pct"] = (profile.get("twoPointJumper") or {}).get("pct")
            row["three_pt_pct"] = (profile.get("threePointJumper") or {}).get("pct")
        for item in shooting:
            row = ensure(item.get("team"), item.get("conference"))
            if row.get("two_pt_pct") is None:
                row["two_pt_pct"] = (item.get("twoPointJumpers") or {}).get("pct")
            if row.get("three_pt_pct") is None:
                row["three_pt_pct"] = (item.get("threePointJumpers") or {}).get("pct")
            if row.get("free_throw_rate") is None:
                row["free_throw_rate"] = item.get("freeThrowRate")
        return teams

    async def team_rankings(
        self,
        stat: str,
        season: int = DEFAULT_SEASON,
        limit: int | None = None,
        order: str | None = None,
    ) -> dict[str, Any]:
        raw = stat.strip().lower()
        key = (
            STAT_ALIASES.get(raw)
            or STAT_ALIASES.get(raw.replace(" ", "_").replace("-", "_"))
            or STAT_ALIASES.get(_norm(stat))
        )
        if key is None:
            return {
                "error": f"Unsupported stat {stat!r}",
                "supportedStats": list(SUPPORTED_STATS),
                "aliases": sorted(set(STAT_ALIASES) | set(SUPPORTED_STATS)),
            }
        bundle = await self._ratings_bundle(season)
        leaderboard = await self._leaderboard_snapshot(season)
        shooting: list[dict[str, Any]] = []
        if key in {"two_pt_pct", "three_pt_pct", "free_throw_rate"}:
            shooting = await self._shooting_snapshot(season)
        teams = self._ranking_rows(season, bundle, leaderboard, shooting)
        reverse_default = key not in LOWER_IS_BETTER
        if order:
            normalized = order.strip().lower()
            if normalized in {"asc", "ascending", "low", "lower"}:
                reverse = False
            elif normalized in {"desc", "descending", "high", "higher"}:
                reverse = True
            else:
                raise PipelineError("Error: order must be 'asc' or 'desc'")
        else:
            reverse = reverse_default
        ranked = [row for row in teams.values() if row.get(key) is not None]
        ranked.sort(key=lambda row: float(row.get(key)), reverse=reverse)
        output = []
        for index, row in enumerate(ranked, start=1):
            output.append(
                {
                    "rank": index,
                    "team": row.get("team"),
                    "conference": row.get("conference"),
                    "value": row.get(key),
                }
            )
        if limit is not None:
            output = output[: max(int(limit), 0)]
        return {
            "stat": key,
            "season": season,
            "order": "desc" if reverse else "asc",
            "defaultOrder": "lower-is-better" if key in LOWER_IS_BETTER else "higher-is-better",
            "limit": limit,
            "count": len(output),
            "rankings": output,
            "cache": {
                "dbPath": str(self.cache.db_path),
                "snapshots": [
                    f"ratings_adjusted:{season}",
                    f"ratings_srs:{season}",
                    f"ratings_elo:{season}",
                    f"leaderboard:{season}",
                ],
            },
            "note": (
                "National rankings are built from cached season snapshots "
                "(/ratings/adjusted, /ratings/srs, /ratings/elo, /stats/team/leaderboard, "
                "and conference shooting snapshots when needed), not from per-game PBP."
            ),
        }

    async def schedule(self, date_str: str, season: int = DEFAULT_SEASON) -> dict[str, Any]:
        day = parse_iso_date(date_str)
        if day is None:
            raise PipelineError("Error: date is required as YYYY-MM-DD")
        # /games uses ISO timestamps. Expand the UTC window, then keep games whose
        # America/New_York calendar date matches the requested slate.
        start = datetime(day.year, day.month, day.day, 0, 0, tzinfo=ET) - timedelta(hours=6)
        end = datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=ET) + timedelta(hours=6)
        games = await self.client.get(
            "/games",
            {
                "season": season,
                "startDateRange": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "endDateRange": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.999Z"),
            },
        )
        bundle = await self._ratings_bundle(season)
        slate = []
        for game in games or []:
            game_day = game_calendar_date(game.get("startDate"))
            if game_day != day.isoformat():
                continue
            home = game.get("homeTeam")
            away = game.get("awayTeam")
            slate.append(
                {
                    "gameId": game.get("id"),
                    "startTime": game.get("startDate"),
                    "startTimeTbd": game.get("startTimeTbd"),
                    "status": game.get("status"),
                    "venue": game.get("venue"),
                    "city": game.get("city"),
                    "state": game.get("state"),
                    "neutralSite": game.get("neutralSite"),
                    "conferenceGame": game.get("conferenceGame"),
                    "away": {
                        "team": away,
                        "score": game.get("awayPoints"),
                        **self._team_headline(away, bundle),
                    },
                    "home": {
                        "team": home,
                        "score": game.get("homePoints"),
                        **self._team_headline(home, bundle),
                    },
                    "matchup": f"{away} at {home}" if not game.get("neutralSite") else f"{away} vs {home}",
                }
            )
        slate.sort(key=lambda item: item.get("startTime") or "")
        return {
            "date": day.isoformat(),
            "timezone": "America/New_York",
            "season": season,
            "games": slate,
            "gameCount": len(slate),
            "source": "GET /games with startDateRange/endDateRange, filtered to the Eastern calendar date",
            "ratingsCache": bundle["cacheHits"],
        }


_SERVICE: MatchupService | None = None


def get_service() -> MatchupService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = MatchupService(cache=MatchupCache(resolve_db_path()))
    return _SERVICE


def reset_service(service: MatchupService | None = None) -> None:
    global _SERVICE
    _SERVICE = service
