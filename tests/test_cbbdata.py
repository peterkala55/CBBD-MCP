import io
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import pyarrow as pa
import pyarrow.parquet as pq

import cbbdata_client as client
import cbbdata_tools as tools
import server


def _parquet_bytes(rows: list[dict]) -> bytes:
    table = pa.Table.from_pylist(rows)
    buf = io.BytesIO()
    pq.write_table(table, buf)
    return buf.getvalue()


class FakeResponse:
    def __init__(self, status_code=200, payload=None, content=None, headers=None, text=None):
        self.status_code = status_code
        self._payload = payload
        if content is not None:
            self.content = content
        elif payload is not None:
            self.content = json.dumps(payload).encode()
        else:
            self.content = (text or "").encode()
        self.headers = headers or {"content-type": "application/json"}
        self.text = text if text is not None else self.content.decode("utf-8", "replace")

    def json(self):
        if self._payload is not None:
            return self._payload
        return json.loads(self.text)


class FakeAsyncClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def post(self, url, json=None, data=None, headers=None, timeout=None):
        self.calls.append(("POST", url, json or data))
        return self.handler("POST", url, json or data)

    async def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(("GET", url, params))
        return self.handler("GET", url, params)

    async def aclose(self):
        return None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None


class CbbdataAuthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.env = {
            "MATCHUP_DB_PATH": os.path.join(self._tmp.name, "cache.db"),
        }
        client.reset_client_state()

    def tearDown(self) -> None:
        client.reset_client_state()
        self._tmp.cleanup()

    async def test_direct_api_key_is_used_without_login(self) -> None:
        parquet = _parquet_bytes([{"team": "Duke", "year": 2027, "barthag": 0.9}])

        def handler(method, url, payload):
            self.assertEqual(method, "GET")
            self.assertIn("/torvik/ratings", url)
            self.assertEqual(payload["key"], "direct-key")
            self.assertEqual(payload["year"], 2027)
            return FakeResponse(
                content=parquet,
                headers={"content-type": "application/octet-stream"},
            )

        fake = FakeAsyncClient(handler)
        with patch.dict(os.environ, {**self.env, "CBBDATA_API_KEY": "direct-key"}, clear=False):
            with patch("cbbdata_client.httpx.AsyncClient", return_value=fake):
                rows = await client.cbbdata_get("/torvik/ratings", {"year": 2027}, client=fake)
        self.assertEqual(rows[0]["team"], "Duke")
        self.assertFalse(any(call[0] == "POST" for call in fake.calls))

    async def test_username_password_login_caches_key(self) -> None:
        parquet = _parquet_bytes([{"team": "Duke", "year": 2027}])

        def handler(method, url, payload):
            if method == "POST":
                self.assertEqual(url, client.LOGIN_URL)
                self.assertEqual(payload, {"username": "garen", "password": "secret"})
                return FakeResponse(payload=["logged-in-key"])
            self.assertEqual(payload["key"], "logged-in-key")
            return FakeResponse(
                content=parquet,
                headers={"content-type": "application/octet-stream"},
            )

        fake = FakeAsyncClient(handler)
        env = {
            **self.env,
            "CBBDATA_USERNAME": "garen",
            "CBBDATA_PASSWORD": "secret",
        }
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("CBBDATA_API_KEY", None)
            os.environ.pop("CBD_API_KEY", None)
            key1 = await client.login(fake)
            key2 = await client.login(fake)
            rows = await client.cbbdata_get("/torvik/ratings", {"year": 2027}, client=fake)
        self.assertEqual(key1, "logged-in-key")
        self.assertEqual(key2, "logged-in-key")
        self.assertEqual(sum(1 for call in fake.calls if call[0] == "POST"), 1)
        self.assertEqual(rows[0]["team"], "Duke")

    async def test_missing_credentials_message(self) -> None:
        env = {
            key: value
            for key, value in os.environ.items()
            if key
            not in {
                "CBBDATA_API_KEY",
                "CBBDATA_USERNAME",
                "CBBDATA_PASSWORD",
                "CBD_API_KEY",
                "CBD_USER",
                "CBD_PW",
            }
        }
        env["MATCHUP_DB_PATH"] = self.env["MATCHUP_DB_PATH"]
        with patch.dict(os.environ, env, clear=True):
            result = await tools.torvik_ratings_archive(year=2027, team="Duke")
        self.assertTrue(result.startswith("Error:"), result)
        self.assertIn("CBBDATA_API_KEY", result)
        self.assertIn("CBBDATA_USERNAME", result)
        self.assertIn("https://cbbdata.aweatherman.com/", result)
        self.assertIn("CBBD_API_KEY", result)

    def test_extract_api_key_shapes(self) -> None:
        self.assertEqual(client.extract_api_key(["abc12345"]), "abc12345")
        self.assertEqual(client.extract_api_key({"api_key": "xyz98765"}), "xyz98765")
        self.assertEqual(client.extract_api_key({"key": "kkk11111"}), "kkk11111")
        self.assertEqual(client.extract_api_key("plainkey"), "plainkey")


class CbbdataMappingAndCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.env = {
            "MATCHUP_DB_PATH": os.path.join(self._tmp.name, "cache.db"),
            "CBBDATA_API_KEY": "direct-key",
        }
        client.reset_client_state()

    def tearDown(self) -> None:
        client.reset_client_state()
        self._tmp.cleanup()

    def test_factors_query_matches_r_package_names(self) -> None:
        query = client.factors_query(
            2027, "home", "conf", "1", 50, "2026-11-15", "20270101", conference=True
        )
        self.assertEqual(query["year"], 2027)
        self.assertEqual(query["venue"], "H")
        self.assertEqual(query["type"], "C")
        self.assertEqual(query["quad"], "1")
        self.assertEqual(query["top"], 50)
        self.assertEqual(query["begin"], "20261115")
        self.assertEqual(query["end"], "20270101")
        self.assertEqual(query["conyes"], 1)
        self.assertEqual(query["csv"], 1)
        self.assertEqual(query["revquad"], 0)

    async def test_archive_query_params_and_sqlite_cache(self) -> None:
        parquet = _parquet_bytes(
            [
                {"team": "Duke", "conf": "ACC", "year": 2027, "date": "2026-12-01", "barthag": 0.91},
                {"team": "Kansas", "conf": "B12", "year": 2027, "date": "2026-12-01", "barthag": 0.88},
            ]
        )
        calls = {"n": 0}

        def handler(method, url, payload):
            calls["n"] += 1
            self.assertEqual(method, "GET")
            self.assertTrue(url.endswith("/torvik/ratings/archive"))
            self.assertEqual(payload["key"], "direct-key")
            self.assertEqual(payload["year"], 2027)
            self.assertEqual(payload["team"], "Duke")
            return FakeResponse(
                content=parquet,
                headers={"content-type": "application/octet-stream"},
            )

        fake = FakeAsyncClient(handler)
        with patch.dict(os.environ, self.env, clear=False):
            with patch("cbbdata_client.httpx.AsyncClient", return_value=fake):
                first = await client.torvik_ratings_archive_payload(year=2027, team="Duke")
                second = await client.torvik_ratings_archive_payload(year=2027, team="Duke")
        self.assertEqual(first["rowCount"], 1)
        self.assertEqual(first["rows"][0]["team"], "Duke")
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(calls["n"], 1)

    async def test_prediction_query_params(self) -> None:
        def handler(method, url, payload):
            self.assertTrue(url.endswith("/torvik/game/prediction"))
            self.assertEqual(payload["team"], "Duke")
            self.assertEqual(payload["opp"], "UNC")
            self.assertEqual(payload["date"], "20261215")
            self.assertEqual(payload["location"], "H")
            self.assertEqual(payload["key"], "direct-key")
            return FakeResponse(payload=[{"team": "Duke", "opp": "UNC", "win_prob": 0.7}])

        fake = FakeAsyncClient(handler)
        with patch.dict(os.environ, self.env, clear=False):
            with patch("cbbdata_client.httpx.AsyncClient", return_value=fake):
                result = await client.torvik_game_prediction_payload(
                    team="Duke", opp="UNC", date="2026-12-15", location="H"
                )
        self.assertEqual(result["source"], "cbbdata")
        self.assertEqual(result["rows"][0]["win_prob"], 0.7)

    async def test_http_error_is_clean(self) -> None:
        def handler(method, url, payload):
            return FakeResponse(status_code=401, text="bad key", payload=None)

        fake = FakeAsyncClient(handler)
        with patch.dict(os.environ, self.env, clear=False):
            with patch("cbbdata_client.httpx.AsyncClient", return_value=fake):
                result = await tools.torvik_season_simulation(team="Duke")
        self.assertTrue(result.startswith("Error:"), result)
        self.assertIn("401", result)
        self.assertNotIn("direct-key", result)

    async def test_kenpom_archive_requires_password(self) -> None:
        env = dict(self.env)
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("KENPOM_PASSWORD", None)
            result = await tools.kenpom_ratings_archive(year=2027)
        self.assertIn("KENPOM_PASSWORD", result)
        self.assertIn("KenPom", result)

    async def test_player_logs_require_team_or_player(self) -> None:
        with patch.dict(os.environ, self.env, clear=False):
            result = await tools.torvik_player_game_logs(year=2027)
        self.assertIn("team or player", result)


class CbbdataToolRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_tools_are_registered_with_existing_tools(self) -> None:
        listed = await server.mcp.list_tools()
        names = [tool.name for tool in listed]
        for existing in (
            "team_ratings",
            "get_schedule",
            "get_team_play_style",
        ):
            self.assertIn(existing, names)
        for added in (
            "torvik_ratings",
            "torvik_ratings_archive",
            "torvik_team_factors",
            "torvik_conference_factors",
            "torvik_game_prediction",
            "torvik_season_prediction",
            "torvik_season_simulation",
            "cbbdata_net_rankings",
            "torvik_resume_database",
            "torvik_committee_sheet",
            "torvik_similar_resumes",
            "torvik_player_game_logs",
            "torvik_player_season_stats",
            "torvik_player_splits",
            "kenpom_ratings",
            "kenpom_ratings_archive",
        ):
            self.assertIn(added, names)
        self.assertGreaterEqual(len(names), 46)


if __name__ == "__main__":
    unittest.main()
