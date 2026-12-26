import os
import unittest
from unittest.mock import AsyncMock, patch

import server


class AnalyticsToolWrapperTests(unittest.IsolatedAsyncioTestCase):
    async def test_play_style_wrappers_default_season_and_forward(self) -> None:
        with patch("server.call_analytics_tool", AsyncMock(return_value='{"styleTags":[]}')) as mocked:
            team = await server.get_team_play_style(team="Duke")
            player = await server.get_player_play_style(player="Cooper Flagg", team="Duke")
        self.assertEqual(team, '{"styleTags":[]}')
        self.assertEqual(player, '{"styleTags":[]}')
        mocked.assert_any_await(
            "get_team_play_style",
            {"team": "Duke", "season": 2027},
        )
        mocked.assert_any_await(
            "get_player_play_style",
            {"player": "Cooper Flagg", "team": "Duke", "season": 2027},
        )

    async def test_play_style_docs_note_heuristic_not_synergy(self) -> None:
        self.assertIn("shot-zone mix heuristics", server.get_team_play_style.__doc__)
        self.assertIn("Synergy", server.get_team_play_style.__doc__)
        self.assertIn("shot-zone mix heuristics", server.get_player_play_style.__doc__)
        self.assertIn("Synergy", server.get_player_play_style.__doc__)

    async def test_rapm_and_shot_chart_require_exactly_one_scope(self) -> None:
        self.assertIn("exactly one", await server.get_player_rapm())
        self.assertIn(
            "exactly one",
            await server.get_player_rapm(team="Duke", conference="ACC"),
        )
        self.assertIn("exactly one", await server.get_shot_chart())
        self.assertIn(
            "exactly one",
            await server.get_shot_chart(team="Duke", player="Cooper Flagg"),
        )


class LiveBridgeMissingKeyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self) -> None:
        await server.bridge.close()

    async def test_missing_api_key_returns_clean_error(self) -> None:
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"CBBD_API_KEY", "CBB_DATA_API_KEY"}
        }
        with patch.dict(os.environ, env, clear=True):
            result = await server.get_team_play_style(team="Duke", season=2027)
        self.assertTrue(result.startswith("Error:"), result)
        self.assertIn("CBBD_API_KEY", result)


if __name__ == "__main__":
    unittest.main()
