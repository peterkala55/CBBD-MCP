"""SQLite cache for matchup profiles, player PBP aggregates, and season snapshots.

The database path is configurable with MATCHUP_DB_PATH. When that variable is
unset, the cache prefers a writable /data volume, then /app/cache, then /tmp.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_games (
    game_id INTEGER PRIMARY KEY,
    season INTEGER NOT NULL,
    season_type TEXT,
    start_date TEXT,
    game_date TEXT,
    home_team TEXT,
    away_team TEXT,
    home_team_id INTEGER,
    away_team_id INTEGER,
    home_points INTEGER,
    away_points INTEGER,
    game_minutes REAL,
    play_count INTEGER,
    processed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_processed_games_season
    ON processed_games (season);
CREATE INDEX IF NOT EXISTS idx_processed_games_date
    ON processed_games (season, game_date);

CREATE TABLE IF NOT EXISTS team_game_stats (
    game_id INTEGER NOT NULL,
    season INTEGER NOT NULL,
    start_date TEXT,
    game_date TEXT,
    team TEXT NOT NULL,
    team_id INTEGER,
    opponent TEXT,
    opponent_id INTEGER,
    is_home INTEGER,
    points INTEGER,
    possessions REAL,
    game_minutes REAL,
    fgm INTEGER NOT NULL DEFAULT 0,
    fga INTEGER NOT NULL DEFAULT 0,
    tpm INTEGER NOT NULL DEFAULT 0,
    tpa INTEGER NOT NULL DEFAULT 0,
    ftm INTEGER NOT NULL DEFAULT 0,
    fta INTEGER NOT NULL DEFAULT 0,
    orb INTEGER NOT NULL DEFAULT 0,
    drb INTEGER NOT NULL DEFAULT 0,
    turnovers INTEGER NOT NULL DEFAULT 0,
    tracked_shots INTEGER NOT NULL DEFAULT 0,
    at_rim_makes INTEGER NOT NULL DEFAULT 0,
    at_rim_attempts INTEGER NOT NULL DEFAULT 0,
    two_point_jumper_makes INTEGER NOT NULL DEFAULT 0,
    two_point_jumper_attempts INTEGER NOT NULL DEFAULT 0,
    three_point_jumper_makes INTEGER NOT NULL DEFAULT 0,
    three_point_jumper_attempts INTEGER NOT NULL DEFAULT 0,
    free_throw_makes INTEGER NOT NULL DEFAULT 0,
    free_throw_attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (game_id, team)
);

CREATE INDEX IF NOT EXISTS idx_team_game_stats_team_season
    ON team_game_stats (season, team);
CREATE INDEX IF NOT EXISTS idx_team_game_stats_date
    ON team_game_stats (season, team, game_date);

CREATE TABLE IF NOT EXISTS player_game_stats (
    game_id INTEGER NOT NULL,
    season INTEGER NOT NULL,
    player_id INTEGER,
    player_name TEXT NOT NULL,
    team TEXT,
    team_id INTEGER,
    at_rim_makes INTEGER NOT NULL DEFAULT 0,
    at_rim_attempts INTEGER NOT NULL DEFAULT 0,
    two_point_jumper_makes INTEGER NOT NULL DEFAULT 0,
    two_point_jumper_attempts INTEGER NOT NULL DEFAULT 0,
    three_point_jumper_makes INTEGER NOT NULL DEFAULT 0,
    three_point_jumper_attempts INTEGER NOT NULL DEFAULT 0,
    free_throw_makes INTEGER NOT NULL DEFAULT 0,
    free_throw_attempts INTEGER NOT NULL DEFAULT 0,
    on_off_poss REAL NOT NULL DEFAULT 0,
    on_def_poss REAL NOT NULL DEFAULT 0,
    on_pts_for REAL NOT NULL DEFAULT 0,
    on_pts_against REAL NOT NULL DEFAULT 0,
    off_off_poss REAL NOT NULL DEFAULT 0,
    off_def_poss REAL NOT NULL DEFAULT 0,
    off_pts_for REAL NOT NULL DEFAULT 0,
    off_pts_against REAL NOT NULL DEFAULT 0,
    on_floor_plays INTEGER NOT NULL DEFAULT 0,
    lineup_plays INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (game_id, player_name, team)
);

CREATE INDEX IF NOT EXISTS idx_player_game_stats_player
    ON player_game_stats (season, player_id, player_name);

CREATE TABLE IF NOT EXISTS snapshots (
    cache_key TEXT PRIMARY KEY,
    season INTEGER,
    endpoint TEXT NOT NULL,
    payload TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    api_calls INTEGER NOT NULL DEFAULT 1
);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def resolve_db_path(explicit: str | None = None) -> Path:
    """Return the SQLite path from MATCHUP_DB_PATH or a writable default."""
    configured = explicit or os.environ.get("MATCHUP_DB_PATH")
    if configured:
        path = Path(configured)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    data_dir = Path("/data")
    if data_dir.exists() and _writable_dir(data_dir):
        return data_dir / "matchup_cache.db"

    app_cache = Path("/app/cache")
    if _writable_dir(app_cache):
        return app_cache / "matchup_cache.db"

    local_cache = Path(__file__).resolve().parent / "cache"
    if _writable_dir(local_cache):
        return local_cache / "matchup_cache.db"

    tmp_cache = Path("/tmp")
    tmp_cache.mkdir(parents=True, exist_ok=True)
    return tmp_cache / "matchup_cache.db"


class MatchupCache:
    """Thread-safe SQLite store for processed games and season snapshots."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else resolve_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.initialize()

    def initialize(self) -> None:
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("schema_version", str(SCHEMA_VERSION)),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def processed_game_ids(self, season: int | None = None) -> set[int]:
        with self._lock:
            if season is None:
                rows = self._conn.execute("SELECT game_id FROM processed_games")
            else:
                rows = self._conn.execute(
                    "SELECT game_id FROM processed_games WHERE season = ?",
                    (season,),
                )
            return {int(row["game_id"]) for row in rows}

    def is_processed(self, game_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM processed_games WHERE game_id = ?",
                (game_id,),
            ).fetchone()
            return row is not None

    def save_processed_game(
        self,
        game: dict[str, Any],
        team_rows: Iterable[dict[str, Any]],
        player_rows: Iterable[dict[str, Any]],
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO processed_games (
                    game_id, season, season_type, start_date, game_date, home_team, away_team,
                    home_team_id, away_team_id, home_points, away_points,
                    game_minutes, play_count, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    game["game_id"],
                    game["season"],
                    game.get("season_type"),
                    game.get("start_date"),
                    game.get("game_date"),
                    game.get("home_team"),
                    game.get("away_team"),
                    game.get("home_team_id"),
                    game.get("away_team_id"),
                    game.get("home_points"),
                    game.get("away_points"),
                    game.get("game_minutes"),
                    game.get("play_count"),
                    _utcnow(),
                ),
            )
            self._conn.execute(
                "DELETE FROM team_game_stats WHERE game_id = ?",
                (game["game_id"],),
            )
            self._conn.execute(
                "DELETE FROM player_game_stats WHERE game_id = ?",
                (game["game_id"],),
            )
            for row in team_rows:
                self._conn.execute(
                    """
                    INSERT INTO team_game_stats (
                        game_id, season, start_date, game_date, team, team_id, opponent, opponent_id, is_home,
                        points, possessions, game_minutes, fgm, fga, tpm, tpa, ftm, fta,
                        orb, drb, turnovers, tracked_shots,
                        at_rim_makes, at_rim_attempts,
                        two_point_jumper_makes, two_point_jumper_attempts,
                        three_point_jumper_makes, three_point_jumper_attempts,
                        free_throw_makes, free_throw_attempts
                    ) VALUES (
                        :game_id, :season, :start_date, :game_date, :team, :team_id, :opponent, :opponent_id, :is_home,
                        :points, :possessions, :game_minutes, :fgm, :fga, :tpm, :tpa, :ftm, :fta,
                        :orb, :drb, :turnovers, :tracked_shots,
                        :at_rim_makes, :at_rim_attempts,
                        :two_point_jumper_makes, :two_point_jumper_attempts,
                        :three_point_jumper_makes, :three_point_jumper_attempts,
                        :free_throw_makes, :free_throw_attempts
                    )
                    """,
                    row,
                )
            for row in player_rows:
                self._conn.execute(
                    """
                    INSERT INTO player_game_stats (
                        game_id, season, player_id, player_name, team, team_id,
                        at_rim_makes, at_rim_attempts,
                        two_point_jumper_makes, two_point_jumper_attempts,
                        three_point_jumper_makes, three_point_jumper_attempts,
                        free_throw_makes, free_throw_attempts,
                        on_off_poss, on_def_poss, on_pts_for, on_pts_against,
                        off_off_poss, off_def_poss, off_pts_for, off_pts_against,
                        on_floor_plays, lineup_plays
                    ) VALUES (
                        :game_id, :season, :player_id, :player_name, :team, :team_id,
                        :at_rim_makes, :at_rim_attempts,
                        :two_point_jumper_makes, :two_point_jumper_attempts,
                        :three_point_jumper_makes, :three_point_jumper_attempts,
                        :free_throw_makes, :free_throw_attempts,
                        :on_off_poss, :on_def_poss, :on_pts_for, :on_pts_against,
                        :off_off_poss, :off_def_poss, :off_pts_for, :off_pts_against,
                        :on_floor_plays, :lineup_plays
                    )
                    """,
                    row,
                )
            self._conn.commit()

    def team_game_rows(
        self,
        season: int,
        team: str,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["season = ?", "lower(team) = lower(?)"]
        params: list[Any] = [season, team]
        if start_date:
            clauses.append("game_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("game_date <= ?")
            params.append(end_date)
        sql = "SELECT * FROM team_game_stats WHERE " + " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def opponent_game_rows(
        self,
        season: int,
        team: str,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["self.season = ?", "lower(self.team) = lower(?)"]
        params: list[Any] = [season, team]
        if start_date:
            clauses.append("self.game_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("self.game_date <= ?")
            params.append(end_date)
        sql = (
            """
            SELECT opp.*
            FROM team_game_stats AS self
            JOIN team_game_stats AS opp
              ON opp.game_id = self.game_id AND opp.team != self.team
            WHERE """
            + " AND ".join(clauses)
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def processed_games_for_team(self, season: int, team: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM processed_games
                WHERE season = ?
                  AND (lower(home_team) = lower(?) OR lower(away_team) = lower(?))
                ORDER BY start_date
                """,
                (season, team, team),
            ).fetchall()
            return [dict(row) for row in rows]

    def known_teams(self, season: int) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT DISTINCT team FROM team_game_stats WHERE season = ?
                UNION
                SELECT DISTINCT home_team FROM processed_games WHERE season = ?
                UNION
                SELECT DISTINCT away_team FROM processed_games WHERE season = ?
                """,
                (season, season, season),
            ).fetchall()
            return [row[0] for row in rows if row[0]]

    def player_rows(
        self,
        season: int,
        player_id: int | None = None,
        player_name: str | None = None,
        team: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["season = ?"]
        params: list[Any] = [season]
        if player_id is not None:
            clauses.append("player_id = ?")
            params.append(player_id)
        if player_name:
            clauses.append("lower(player_name) = lower(?)")
            params.append(player_name)
        if team:
            clauses.append("lower(team) = lower(?)")
            params.append(team)
        sql = "SELECT * FROM player_game_stats WHERE " + " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def search_players(
        self,
        season: int,
        query: str,
        team: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["season = ?", "lower(player_name) LIKE lower(?)"]
        params: list[Any] = [season, f"%{query}%"]
        if team:
            clauses.append("lower(team) = lower(?)")
            params.append(team)
        sql = (
            "SELECT player_id, player_name, team, COUNT(*) AS games "
            "FROM player_game_stats WHERE "
            + " AND ".join(clauses)
            + " GROUP BY player_id, player_name, team ORDER BY games DESC, player_name"
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def get_snapshot(self, cache_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload, fetched_at, api_calls, endpoint, season FROM snapshots WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            return {
                "payload": json.loads(row["payload"]),
                "fetched_at": row["fetched_at"],
                "api_calls": row["api_calls"],
                "endpoint": row["endpoint"],
                "season": row["season"],
            }

    def save_snapshot(
        self,
        cache_key: str,
        endpoint: str,
        payload: Any,
        season: int | None = None,
        api_calls: int = 1,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO snapshots (
                    cache_key, season, endpoint, payload, fetched_at, api_calls
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    season,
                    endpoint,
                    json.dumps(payload),
                    _utcnow(),
                    api_calls,
                ),
            )
            self._conn.commit()

    def snapshot_keys(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT cache_key FROM snapshots").fetchall()
            return [row["cache_key"] for row in rows]
