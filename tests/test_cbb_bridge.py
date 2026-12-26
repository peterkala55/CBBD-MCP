import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import cbb_bridge
from cbb_bridge import child_env, format_tool_result, mapped_cbb_data_api_key


class EnvMappingTests(unittest.TestCase):
    def test_maps_cbbd_api_key_when_node_var_is_unset(self) -> None:
        with patch.dict(os.environ, {"CBBD_API_KEY": "railway-key"}, clear=False):
            os.environ.pop("CBB_DATA_API_KEY", None)
            self.assertEqual(mapped_cbb_data_api_key(), "railway-key")
            self.assertEqual(child_env()["CBB_DATA_API_KEY"], "railway-key")

    def test_prefers_explicit_cbb_data_api_key(self) -> None:
        with patch.dict(
            os.environ,
            {"CBBD_API_KEY": "railway-key", "CBB_DATA_API_KEY": "node-key"},
            clear=False,
        ):
            self.assertEqual(mapped_cbb_data_api_key(), "node-key")
            self.assertEqual(child_env()["CBB_DATA_API_KEY"], "node-key")


class FormatResultTests(unittest.TestCase):
    def test_success_returns_text(self) -> None:
        result = SimpleNamespace(
            content=[SimpleNamespace(text='{"styleTags":["Perimeter Sniper"]}')],
            structured_content=None,
            is_error=False,
        )
        self.assertEqual(
            format_tool_result(result),
            '{"styleTags":["Perimeter Sniper"]}',
        )

    def test_missing_key_error_mentions_cbbd_api_key(self) -> None:
        result = SimpleNamespace(
            content=[
                SimpleNamespace(
                    text=(
                        "No CBD API key found. Set the CBB_DATA_API_KEY environment "
                        "variable to a free key from https://collegebasketballdata.com"
                    )
                )
            ],
            structured_content=None,
            is_error=True,
        )
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CBBD_API_KEY", None)
            os.environ.pop("CBB_DATA_API_KEY", None)
            message = format_tool_result(result)
        self.assertIn("CBBD_API_KEY not set", message)
        self.assertTrue(message.startswith("Error:"))


class BridgeCallTests(unittest.IsolatedAsyncioTestCase):
    async def test_call_analytics_tool_forwards_params_and_returns_text(self) -> None:
        async def fake_call_tool(name: str, arguments: dict | None = None) -> str:
            self.seen_name = name
            self.seen_arguments = arguments
            return '{"ok":true}'

        with patch.object(cbb_bridge.bridge, "call_tool", fake_call_tool):
            text = await cbb_bridge.call_analytics_tool(
                "get_team_play_style",
                {"team": "Duke", "season": 2027, "conference": None},
            )
        self.assertEqual(text, '{"ok":true}')
        self.assertEqual(self.seen_name, "get_team_play_style")
        self.assertEqual(self.seen_arguments, {"team": "Duke", "season": 2027})


if __name__ == "__main__":
    unittest.main()
