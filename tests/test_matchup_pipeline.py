import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from matchup_cache import MatchupCache
from matchup_pipeline import (
    MatchupService,
    classify_shot,
    parse_window,
    process_game_plays,
    resolve_date_range,
)
import server


def _play(**kwargs):
    base = {
        "id": 1,
        "gameId": 1,
        "period": 1,
        "secondsRemaining": 1100,
        "homeScore": 0,
        "awayScore": 0,
        "scoringPlay": False,
        "shootingPlay": False,
        "scoreValue": None,
        "playType": "JumpShot",
        "playText": "",
        "team": "Kentucky",
        "teamId": 96,
        "opponent": "Gardner-Webb",
        "opponentId": 1,
        "isHomeTeam": True,
        "participants": [],
        "onFloor": [],
        "shotInfo": None,
    }
    base.update(kwargs)
    return base


def kentucky_game():
    return {
        "id": 101,
        "season": 2027,
        "seasonType": "regular",
        "startDate": "2026-11-10T00:00:00.000Z",
        "status": "final",
        "homeTeam": "Kentucky",
        "awayTeam": "Gardner-Webb",
        "homeTeamId": 96,
        "awayTeamId": 225,
        "homePoints": 5,
        "awayPoints": 2,
    }


def later_kentucky_game():
    game = kentucky_game()
    game["id"] = 202
    game["startDate"] = "2026-12-20T00:00:00.000Z"
    game["homePoints"] = 3
    game["awayPoints"] = 0
    return game


def sample_plays(game_id: int, home_makes_three: bool = True):
    floor = [
        {"team": "Kentucky", "name": "Star Guard", "id": 11},
        {"team": "Kentucky", "name": "Wing", "id": 12},
        {"team": "Gardner-Webb", "name": "Bulldog", "id": 21},
    ]
    plays = [
        _play(
            id=1,
            gameId=game_id,
            shootingPlay=True,
            scoringPlay=True,
            scoreValue=2,
            playType="LayUpShot",
            playText="Star Guard made Layup.",
            homeScore=2,
            participants=[{"name": "Star Guard", "id": 11}],
            onFloor=floor,
            shotInfo={"shooter": {"name": "Star Guard", "id": 11}, "made": True, "range": "rim"},
        ),
        _play(
            id=2,
            gameId=game_id,
            team="Gardner-Webb",
            teamId=225,
            opponent="Kentucky",
            opponentId=96,
            isHomeTeam=False,
            shootingPlay=True,
            scoringPlay=True,
            scoreValue=2,
            playType="JumpShot",
            playText="Bulldog made Jumper.",
            homeScore=2,
            awayScore=2,
            secondsRemaining=1000,
            participants=[{"name": "Bulldog", "id": 21}],
            onFloor=floor,
            shotInfo={"shooter": {"name": "Bulldog", "id": 21}, "made": True, "range": "jumper"},
        ),
        _play(
            id=3,
            gameId=game_id,
            shootingPlay=True,
            scoringPlay=home_makes_three,
            scoreValue=3,
            playType="JumpShot",
            playText="Star Guard three.",
            homeScore=5 if home_makes_three else 2,
            awayScore=2,
            secondsRemaining=900,
            participants=[{"name": "Star Guard", "id": 11}],
            onFloor=floor,
            shotInfo={
                "shooter": {"name": "Star Guard", "id": 11},
                "made": home_makes_three,
                "range": "three_pointer",
            },
        ),
        _play(
            id=4,
            gameId=game_id,
            playType="LostBall",
            playText="Star Guard turnover.",
            homeScore=5 if home_makes_three else 2,
            awayScore=2,
            secondsRemaining=800,
            participants=[{"name": "Star Guard", "id": 11}],
            onFloor=floor,
        ),
        _play(
            id=5,
            gameId=game_id,
            team="Gardner-Webb",
            opponent="Kentucky",
            isHomeTeam=False,
            playType="DefensiveRebound",
            playText="Defensive rebound.",
            homeScore=5 if home_makes_three else 2,
            awayScore=2,
            secondsRemaining=790,
            onFloor=floor,
        ),
        _play(
            id=6,
            gameId=game_id,
            playType="FreeThrow",
            shootingPlay=True,
            scoringPlay=False,
            playText="Free throw missed.",
            homeScore=5 if home_makes_three else 2,
            awayScore=2,
            secondsRemaining=700,
            participants=[{"name": "Star Guard", "id": 11}],
            onFloor=floor,
            shotInfo={"shooter": {"name": "Star Guard", "id": 11}, "made": False, "range": "free_throw"},
        ),
    ]
    return plays


class FakeClient:
    def __init__(self, games, plays_by_id, extras=None):
        self.games = games
        self.plays_by_id = plays_by_id
        self.extras = extras or {}
        self.calls = 0
        self.paths = []

    async def get(self, path, params=None):
        self.calls += 1
        self.paths.append((path, params or {}))
        if path == "/games":
            team = (params or {}).get("team")
            date_start = (params or {}).get("startDateRange")
            rows = list(self.games)
            if team:
                rows = [
                    game
                    for game in rows
                    if team.lower() in {str(game.get("homeTeam")).lower(), str(game.get("awayTeam")).lower()}
                ]
            if date_start and not team:
                # schedule queries pass a date window and no team
                wanted = (params or {}).get("_keep")
                return rows
            return rows
        if path.startswith("/plays/game/"):
            game_id = int(path.rsplit("/", 1)[-1])
            return self.plays_by_id[game_id]
        if path in self.extras:
            value = self.extras[path]
            return value(params) if callable(value) else value
        raise AssertionError(f"unexpected path {path} {params}")


class ClassificationTests(unittest.TestCase):
    def test_shot_info_range_maps_to_card_buckets(self):
        self.assertEqual(classify_shot(_play(shotInfo={"range": "rim"})), "at_rim")
        self.assertEqual(classify_shot(_play(shotInfo={"range": "jumper"})), "two_point_jumper")
        self.assertEqual(classify_shot(_play(shotInfo={"range": "three_pointer"})), "three_point_jumper")
        self.assertEqual(classify_shot(_play(shotInfo={"range": "free_throw"})), "free_throw")

    def test_play_type_fallback(self):
        self.assertEqual(classify_shot(_play(playType="DunkShot", shootingPlay=True, shotInfo=None)), "at_rim")
        self.assertEqual(
            classify_shot(_play(playType="JumpShot", shootingPlay=True, scoreValue=3, shotInfo=None)),
            "three_point_jumper",
        )


class WindowParsingTests(unittest.TestCase):
    def test_last_n_days_and_short_forms(self):
        self.assertEqual(parse_window("last 14 days"), 14)
        self.assertEqual(parse_window("last 7 days"), 7)
        self.assertEqual(parse_window("7d"), 7)
        self.assertEqual(parse_window("14d"), 14)
        resolved = resolve_date_range(window="last 14 days", today=date(2026, 12, 26))
        self.assertEqual(resolved["start_date"], "2026-12-13")
        self.assertEqual(resolved["end_date"], "2026-12-26")
        self.assertEqual(resolved["window"], "last 14 days")

    def test_explicit_start_and_end(self):
        resolved = resolve_date_range("2026-11-01", "2026-11-15", today=date(2026, 12, 26))
        self.assertEqual(resolved["start_date"], "2026-11-01")
        self.assertEqual(resolved["end_date"], "2026-11-15")


class PipelineServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "matchup.db"
        games = [kentucky_game(), later_kentucky_game()]
        plays = {
            101: sample_plays(101, home_makes_three=True),
            202: sample_plays(202, home_makes_three=False),
        }
        extras = {
            "/ratings/adjusted": [
                {
                    "team": "Kentucky",
                    "conference": "SEC",
                    "offensiveRating": 120.0,
                    "defensiveRating": 95.0,
                    "netRating": 25.0,
                },
                {
                    "team": "Gardner-Webb",
                    "conference": "Big South",
                    "offensiveRating": 100.0,
                    "defensiveRating": 110.0,
                    "netRating": -10.0,
                },
            ],
            "/ratings/srs": [
                {"team": "Kentucky", "conference": "SEC", "rating": 20.0},
                {"team": "Gardner-Webb", "conference": "Big South", "rating": -5.0},
            ],
            "/ratings/elo": [
                {"team": "Kentucky", "conference": "SEC", "elo": 1800},
                {"team": "Gardner-Webb", "conference": "Big South", "elo": 1400},
            ],
            "/records": [
                {"team": "Kentucky", "conference": "SEC", "total": {"wins": 10, "losses": 1}},
                {"team": "Gardner-Webb", "conference": "Big South", "total": {"wins": 4, "losses": 7}},
            ],
            "/stats/team/leaderboard": [
                {
                    "team": "Kentucky",
                    "conference": "SEC",
                    "summary": {"pace": 68.5},
                    "teamStats": {
                        "effectiveFieldGoalPct": 0.55,
                        "turnoverRatio": 0.15,
                        "offensiveReboundPct": 0.32,
                        "freeThrowRate": 0.34,
                    },
                    "shotProfile": {
                        "atRim": {"rate": 0.38, "pct": 0.64},
                        "twoPointJumper": {"pct": 0.41},
                        "threePointJumper": {"pct": 0.36},
                        "distribution": {"threeRate": 0.39},
                    },
                },
                {
                    "team": "Gardner-Webb",
                    "conference": "Big South",
                    "summary": {"pace": 71.0},
                    "teamStats": {
                        "effectiveFieldGoalPct": 0.48,
                        "turnoverRatio": 0.19,
                        "offensiveReboundPct": 0.27,
                        "freeThrowRate": 0.29,
                    },
                    "shotProfile": {
                        "atRim": {"rate": 0.30, "pct": 0.58},
                        "twoPointJumper": {"pct": 0.37},
                        "threePointJumper": {"pct": 0.32},
                        "distribution": {"threeRate": 0.42},
                    },
                },
            ],
            "/conferences": [{"abbreviation": "SEC"}, {"abbreviation": "Big South"}],
            "/stats/team/shooting/season": lambda params: [
                {
                    "team": "Kentucky" if params.get("conference") == "SEC" else "Gardner-Webb",
                    "conference": params.get("conference"),
                    "twoPointJumpers": {"pct": 0.41 if params.get("conference") == "SEC" else 0.37},
                    "threePointJumpers": {"pct": 0.36 if params.get("conference") == "SEC" else 0.32},
                    "freeThrowRate": 0.34,
                }
            ],
            "/player/search": [{"id": 11, "name": "Star Guard", "team": "Kentucky"}],
        }
        self.client = FakeClient(games, plays, extras)
        self.cache = MatchupCache(self.db)
        self.service = MatchupService(
            cache=self.cache,
            client=self.client,
            today_fn=lambda: date(2026, 12, 26),
        )

    def tearDown(self):
        self.cache.close()
        self.tmp.cleanup()

    async def test_process_game_builds_offense_and_player_rows(self):
        processed, team_rows, player_rows = process_game_plays(kentucky_game(), sample_plays(101))
        self.assertEqual(processed["game_id"], 101)
        kentucky = next(row for row in team_rows if row["team"] == "Kentucky")
        self.assertEqual(kentucky["at_rim_makes"], 1)
        self.assertEqual(kentucky["three_point_jumper_attempts"], 1)
        self.assertEqual(kentucky["free_throw_attempts"], 1)
        self.assertEqual(kentucky["turnovers"], 1)
        self.assertTrue(any(row["player_name"] == "Star Guard" for row in player_rows))

    async def test_second_sync_fetches_zero_processed_games(self):
        first = await self.service.sync(season=2027, team="Kentucky")
        pbp_after_first = [path for path, _ in self.client.paths if path.startswith("/plays/game/")]
        second = await self.service.sync(season=2027, team="Kentucky")
        pbp_after_second = [path for path, _ in self.client.paths if path.startswith("/plays/game/")]
        self.assertEqual(first["newlyProcessed"], 2)
        self.assertEqual(second["newlyProcessed"], 0)
        self.assertEqual(second["alreadyCached"], 2)
        self.assertEqual(len(pbp_after_first), 2)
        self.assertEqual(len(pbp_after_second), 2)

    async def test_team_profile_and_matrix_cards(self):
        profile = await self.service.team_matchup_profile("Kentucky", 2027)
        self.assertEqual(profile["team"], "Kentucky")
        self.assertIn("effectiveFieldGoalPct", profile["offense"])
        self.assertIn("at_rim", profile["offense"]["shotZones"])
        self.assertIn("defense", profile)
        self.assertEqual(profile["cache"]["newly_fetched"], 2)
        matrix = await self.service.matchup_matrix("Kentucky", "Gardner-Webb", 2027)
        self.assertEqual(matrix["offense_team"], "Kentucky")
        self.assertIn("edges", matrix)
        self.assertIn("effectiveFieldGoalPct", matrix["edges"])
        self.assertEqual(matrix["cache"]["Kentucky"]["newlyProcessed"], 0)

    async def test_date_range_and_window_return_season_and_range(self):
        await self.service.sync(season=2027, team="Kentucky")
        calls_before = self.client.calls
        ranged = await self.service.team_matchup_profile(
            "Kentucky",
            2027,
            start_date="2026-11-01",
            end_date="2026-11-30",
        )
        self.assertIn("season", ranged)
        self.assertIn("range", ranged)
        self.assertEqual(ranged["range"]["start_date"], "2026-11-01")
        self.assertEqual(ranged["range"]["end_date"], "2026-11-30")
        self.assertEqual(ranged["range"]["games_played"], 1)
        self.assertEqual(ranged["season"]["games_played"], 2)
        windowed = await self.service.team_matchup_profile(
            "Kentucky",
            2027,
            window="last 14 days",
        )
        self.assertEqual(windowed["range"]["window"], "last 14 days")
        self.assertEqual(windowed["range"]["games_played"], 1)
        empty = await self.service.matchup_matrix(
            "Kentucky",
            "Gardner-Webb",
            2027,
            start_date="2026-10-01",
            end_date="2026-10-02",
        )
        self.assertEqual(empty["range"]["games_played"]["Kentucky"], 0)
        self.assertIn("note", empty["range"])
        preview = await self.service.game_preview(
            "Kentucky",
            "Gardner-Webb",
            2027,
            window="7d",
        )
        self.assertIn("season", preview)
        self.assertIn("range", preview)
        self.assertIn("teamAOffenseVsTeamBDefense", preview["season"])
        self.assertIn("teamBOffenseVsTeamADefense", preview["range"])
        pbp_calls = [path for path, _ in self.client.paths[calls_before:] if path.startswith("/plays/game/")]
        self.assertEqual(pbp_calls, [])

    async def test_player_profile_tags_and_on_off(self):
        profile = await self.service.player_profile("Star Guard", 2027, team="Kentucky")
        self.assertEqual(profile["player"], "Star Guard")
        self.assertIn("shotProfile", profile)
        self.assertIn("onOff", profile)
        self.assertGreaterEqual(profile["onOff"]["coverage"]["gamesWithOnFloor"], 1)
        self.assertIn("heuristic", profile["playStyleNote"])

    async def test_rankings_use_cached_snapshots(self):
        first = await self.service.team_rankings("adjusted_defense", 2027, limit=1)
        self.assertEqual(first["rankings"][0]["team"], "Kentucky")
        self.assertEqual(first["order"], "asc")
        calls_after_first = self.client.calls
        second = await self.service.team_rankings("adj_d", 2027)
        self.assertEqual(second["stat"], "adjusted_defense")
        self.assertEqual(self.client.calls, calls_after_first)
        bad = await self.service.team_rankings("not_a_stat", 2027)
        self.assertIn("supportedStats", bad)
        self.assertIn("effective_fg", bad["supportedStats"])

    async def test_schedule_filters_eastern_date_and_uses_cached_ratings(self):
        slate = await self.service.schedule("2026-11-09", 2027)
        # 2026-11-10T00:00:00Z is 2026-11-09 evening in America/New_York
        self.assertEqual(slate["gameCount"], 1)
        self.assertEqual(slate["games"][0]["home"]["team"], "Kentucky")
        self.assertEqual(slate["games"][0]["home"]["adjusted_net"], 25.0)
        self.assertEqual(slate["games"][0]["away"]["record"]["text"], "4-7")
        calls_after = self.client.calls
        again = await self.service.schedule("2026-11-09", 2027)
        self.assertEqual(again["gameCount"], 1)
        # second call still fetches the day's games, but ratings snapshots are cached
        self.assertLess(self.client.calls - calls_after, 5)


class ServerToolRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_tools_are_registered_with_existing_ones(self):
        tools = await server.mcp.list_tools()
        names = {tool.name for tool in tools}
        for required in (
            "team_ratings",
            "team_rankings",
            "get_team_play_style",
            "get_shot_chart",
            "get_team_matchup_profile",
            "get_matchup_matrix",
            "get_player_profile",
            "sync_matchup_cache",
            "get_team_rankings",
            "get_game_preview",
            "get_schedule",
        ):
            self.assertIn(required, names)
        self.assertGreaterEqual(len(names), 29)


if __name__ == "__main__":
    unittest.main()
