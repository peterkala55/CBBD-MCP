"""Client for Andrew Weatherman's cbbdata API and public Barttorvik files.

Auth and endpoint paths follow the official cbbdata R package:
https://github.com/andreweatherman/cbbdata

- Login: POST https://www.cbbdata.com/api/auth/login  JSON {username, password}
- Data:  GET  https://www.cbbdata.com/api/...?key=<api key>&...
- KenPom authorization: POST https://www.cbbdata.com/api/auth/access/kenpom
  form fields key + password (KenPom password)

These credentials are independent of CBBD_API_KEY and never consume the
College Basketball Data call budget.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import httpx

from matchup_cache import MatchupCache, resolve_db_path

CBBDATA_BASE = "https://www.cbbdata.com/api"
LOGIN_URL = f"{CBBDATA_BASE}/auth/login"
REGISTER_URL = f"{CBBDATA_BASE}/auth/register"
KENPOM_AUTH_URL = f"{CBBDATA_BASE}/auth/access/kenpom"
TORVIK_CSV_BASE = "https://barttorvik.com"
NCAA_NET_URL = (
    "https://www.ncaa.com/rankings/basketball-men/d1/ncaa-mens-basketball-net-rankings"
)

DEFAULT_YEAR = 2027
LIVE_TTL = timedelta(minutes=15)
ARCHIVE_TTL = timedelta(hours=6)
USER_AGENT = "CBB-DATA"
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

MISSING_CREDS = (
    "Error: cbbdata credentials are not set. Set CBBDATA_API_KEY, or "
    "CBBDATA_USERNAME and CBBDATA_PASSWORD, on the Railway service. "
    "Register a free account at https://cbbdata.aweatherman.com/ "
    "(R: cbbdata::cbd_create_account; API: POST "
    "https://www.cbbdata.com/api/auth/register). These variables are "
    "separate from CBBD_API_KEY and do not use the CBBD call budget."
)

MISSING_KENPOM = (
    "Error: KenPom archive data requires a paid KenPom subscription. Set "
    "KENPOM_PASSWORD (the KenPom account password, not the cbbdata password). "
    "The cbbdata account email must match the KenPom account email. Optional: "
    "KENPOM_EMAIL. Year-end KenPom ratings from cbbdata do not need this "
    "authorization; the day-by-day archive does. Authorize via POST "
    "https://www.cbbdata.com/api/auth/access/kenpom."
)

VENUE_MAP = {
    "all": "All",
    "home": "H",
    "away": "A",
    "neutral": "N",
    "road": "A-N",
}
TYPE_MAP = {
    "all": "All",
    "nc": "N",
    "conf": "C",
    "reg": "R",
    "post": "P",
    "ncaa": "T",
}
QUAD_MAP = {"1": "1", "2": "2", "3": "3", "4": "4", "all": "5"}

FACTOR_COLUMNS = [
    "team",
    "adj_o",
    "adj_d",
    "barthag",
    "drop",
    "wins",
    "games",
    "efg",
    "def_efg",
    "ftr",
    "def_ftr",
    "tov_rate",
    "def_tov_rate",
    "oreb_rate",
    "dreb_rate",
    "drop2",
    "two_pt_pct",
    "def_two_pt_pct",
    "three_pt_pct",
    "def_three_pt_pct",
    "block_rate",
    "block_rate_allowed",
    "assist_rate",
    "def_assist_rate",
    "three_fg_rate",
    "def_three_fg_rate",
    "adj_t",
    "drop3",
    "drop4",
    "drop5",
    "year",
    "drop6",
    "drop7",
    "drop8",
    "wab",
    "ft_pct",
    "def_ft_pct",
]
CONF_FACTOR_COLUMNS = ["conf", *FACTOR_COLUMNS[1:]]
DROP_FACTOR_COLS = {"drop", "drop2", "drop3", "drop4", "drop5", "drop6", "drop7", "drop8"}

_KEY_LOCK = threading.Lock()
_CACHED_KEY: str | None = None
_KENPOM_AUTHORIZED = False
_CACHE: MatchupCache | None = None
_CACHE_LOCK = threading.Lock()


class CbbdataError(Exception):
    """Raised for credential, HTTP, or parse failures. Message is user-safe."""


def reset_client_state() -> None:
    """Clear in-memory auth and cache handles. Used by tests."""
    global _CACHED_KEY, _KENPOM_AUTHORIZED, _CACHE
    with _KEY_LOCK:
        _CACHED_KEY = None
        _KENPOM_AUTHORIZED = False
    with _CACHE_LOCK:
        if _CACHE is not None:
            try:
                _CACHE.close()
            except Exception:  # noqa: BLE001
                pass
        _CACHE = None


def _env(*names: str) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def configured_api_key() -> str:
    return _env("CBBDATA_API_KEY", "CBD_API_KEY")


def configured_username() -> str:
    return _env("CBBDATA_USERNAME", "CBD_USER")


def configured_password() -> str:
    return _env("CBBDATA_PASSWORD", "CBD_PW")


def kenpom_password() -> str:
    return _env("KENPOM_PASSWORD")


def has_cbbdata_credentials() -> bool:
    return bool(configured_api_key() or (configured_username() and configured_password()))


def missing_credentials_message() -> str:
    return MISSING_CREDS


def _cache() -> MatchupCache:
    global _CACHE
    with _CACHE_LOCK:
        if _CACHE is None:
            _CACHE = MatchupCache(resolve_db_path())
        return _CACHE


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _redact(text: str, secret: str | None) -> str:
    if not secret:
        return text
    return text.replace(secret, "***")


def extract_api_key(payload: Any) -> str:
    """Pull the API key out of the login JSON, matching cbd_login()'s pluck(1)."""
    data = payload
    for _ in range(5):
        if isinstance(data, str):
            return data.strip()
        if isinstance(data, list):
            data = data[0] if data else ""
            continue
        if isinstance(data, dict):
            lowered = {str(k).lower().replace("_", ""): v for k, v in data.items()}
            for key in ("apikey", "key", "token", "cbdapikey"):
                value = lowered.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            if data:
                data = next(iter(data.values()))
                continue
            return ""
        break
    return data.strip() if isinstance(data, str) else ""


def yyyymmdd(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"[^0-9]", "", value)
    if len(digits) != 8:
        raise CbbdataError(f"Error: date must be YYYYMMDD or YYYY-MM-DD, got {value!r}")
    return digits


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "isoformat") and not isinstance(value, (str, bytes)):
        try:
            return value.isoformat()
        except Exception:  # noqa: BLE001
            return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def parse_table_bytes(payload: bytes) -> list[dict[str, Any]]:
    """Parse a cbbdata payload: Parquet (usual), JSON records, or CSV."""
    if payload[:4] == b"PAR1":
        try:
            import pyarrow.parquet as pq
        except ImportError as exc:
            raise CbbdataError("Error: pyarrow is required to read cbbdata Parquet responses") from exc
        table = pq.read_table(io.BytesIO(payload))
        return [_jsonable(row) for row in table.to_pylist()]
    text = payload.decode("utf-8", "replace").strip()
    if not text:
        return []
    if text[0] in "[{":
        data = json.loads(text)
        if isinstance(data, dict):
            for key in ("data", "rows", "results"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
            else:
                data = [data]
        if isinstance(data, list):
            if data and all(isinstance(row, dict) for row in data):
                return [_jsonable(row) for row in data]
            return [{"value": _jsonable(row)} for row in data]
    reader = csv.DictReader(io.StringIO(text))
    rows = [dict(row) for row in reader]
    if rows:
        return rows
    raise CbbdataError("Error: cbbdata response was not Parquet, JSON, or CSV")


def _looks_blocked(text: str) -> bool:
    lowered = text[:2000].lower()
    return any(
        marker in lowered
        for marker in (
            "verifying your browser",
            "human verification",
            "js_required",
            "captcha",
            "x-amzn-waf-action",
        )
    )


def _filter_rows(
    rows: list[dict[str, Any]],
    *,
    team: str | None = None,
    conf: str | None = None,
    player: str | None = None,
    date: str | None = None,
    year: int | None = None,
) -> list[dict[str, Any]]:
    def match(row: dict[str, Any], keys: tuple[str, ...], needle: str) -> bool:
        target = needle.strip().lower()
        for key in keys:
            value = row.get(key)
            if value is not None and str(value).strip().lower() == target:
                return True
        return False

    out = rows
    if year is not None:
        filtered = []
        for row in out:
            raw = row.get("year", row.get("season"))
            if raw is None or str(raw) == str(year) or raw == year:
                filtered.append(row)
        if filtered:
            out = filtered
    if team:
        out = [row for row in out if match(row, ("team", "Team", "TeamName", "school"), team)]
    if conf:
        out = [row for row in out if match(row, ("conf", "Conf", "conference"), conf)]
    if player:
        needle = player.strip().lower()
        out = [
            row
            for row in out
            if needle in str(row.get("player") or row.get("Player") or "").lower()
        ]
    if date:
        digits = yyyymmdd(date)
        iso = f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
        kept = []
        for row in out:
            raw = str(row.get("date") or row.get("Date") or "")
            compact = re.sub(r"[^0-9]", "", raw)[:8]
            if compact == digits or raw.startswith(iso):
                kept.append(row)
        out = kept
    return out


def _limit_rows(rows: list[dict[str, Any]], limit: int | None) -> tuple[list[dict[str, Any]], bool]:
    if limit is None or limit <= 0 or len(rows) <= limit:
        return rows, False
    return rows[:limit], True


def _snapshot_get(cache_key: str, ttl: timedelta) -> Any | None:
    cached = _cache().get_snapshot(cache_key)
    if not cached:
        return None
    fetched = datetime.fromisoformat(cached["fetched_at"])
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    if _utcnow() - fetched <= ttl:
        return cached["payload"]
    return None


def _snapshot_put(cache_key: str, endpoint: str, payload: Any, year: int | None) -> None:
    _cache().save_snapshot(cache_key, endpoint, payload, season=year, api_calls=1)


async def login(client: httpx.AsyncClient | None = None) -> str:
    """Return a cbbdata API key from env or by logging in with username/password."""
    global _CACHED_KEY
    direct = configured_api_key()
    if direct:
        return direct
    with _KEY_LOCK:
        if _CACHED_KEY:
            return _CACHED_KEY
    username = configured_username()
    password = configured_password()
    if not username or not password:
        raise CbbdataError(MISSING_CREDS)
    owns_client = client is None
    http = client or httpx.AsyncClient()
    try:
        response = await http.post(
            LOGIN_URL,
            json={"username": username, "password": password},
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=30,
        )
        if response.status_code >= 400:
            raise CbbdataError(
                f"Error: cbbdata login failed (HTTP {response.status_code}). "
                "Check CBBDATA_USERNAME and CBBDATA_PASSWORD."
            )
        try:
            payload = response.json()
        except ValueError:
            payload = response.text
        key = extract_api_key(payload)
        if not key:
            raise CbbdataError(
                "Error: cbbdata login succeeded but no API key was returned. "
                "Check CBBDATA_USERNAME and CBBDATA_PASSWORD."
            )
        with _KEY_LOCK:
            _CACHED_KEY = key
        return key
    except httpx.HTTPError as exc:
        raise CbbdataError(f"Error: cbbdata login request failed: {exc}") from exc
    finally:
        if owns_client:
            await http.aclose()


async def authorize_kenpom(client: httpx.AsyncClient, api_key: str) -> None:
    global _KENPOM_AUTHORIZED
    password = kenpom_password()
    if not password:
        raise CbbdataError(MISSING_KENPOM)
    if _KENPOM_AUTHORIZED:
        return
    try:
        response = await client.post(
            KENPOM_AUTH_URL,
            data={"key": api_key, "password": password},
            headers={"User-Agent": USER_AGENT},
            timeout=30,
        )
        body = _redact(response.text, api_key)
        message = ""
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                message = str(parsed.get("message") or "")
        except ValueError:
            message = body
        if response.status_code >= 400 or (
            message and "granted" not in message.lower() and "success" not in message.lower()
        ):
            raise CbbdataError(
                "Error: KenPom authorization failed. Confirm KENPOM_PASSWORD and that "
                "the cbbdata account email matches the KenPom email. "
                f"HTTP {response.status_code}: {message or body[:200]}"
            )
        _KENPOM_AUTHORIZED = True
    except httpx.HTTPError as exc:
        raise CbbdataError(f"Error: KenPom authorization request failed: {exc}") from exc


async def cbbdata_get(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    require_kenpom: bool = False,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]] | dict[str, Any] | list[Any]:
    """GET a cbbdata endpoint with the API key query parameter."""
    owns_client = client is None
    http = client or httpx.AsyncClient()
    api_key = ""
    try:
        api_key = await login(http)
        if require_kenpom:
            await authorize_kenpom(http, api_key)
        query = {k: v for k, v in (params or {}).items() if v is not None}
        query["key"] = api_key
        url = f"{CBBDATA_BASE}{path}"
        response = await http.get(
            url,
            params=query,
            headers={"User-Agent": USER_AGENT},
            timeout=60,
        )
        if response.status_code >= 400:
            detail = _redact(response.text.strip()[:300], api_key)
            extra = f": {detail}" if detail else ""
            raise CbbdataError(f"Error: cbbdata HTTP {response.status_code} for {path}{extra}")
        content_type = (response.headers.get("content-type") or "").lower()
        payload = response.content
        if payload[:4] == b"PAR1" or "parquet" in content_type or "octet-stream" in content_type:
            return parse_table_bytes(payload)
        text = payload.decode("utf-8", "replace").strip()
        if text[:1] in "[{":
            return _jsonable(json.loads(text))
        return parse_table_bytes(payload)
    except CbbdataError:
        raise
    except httpx.TimeoutException as exc:
        raise CbbdataError(f"Error: cbbdata request timed out for {path}") from exc
    except httpx.HTTPError as exc:
        raise CbbdataError(
            f"Error: cbbdata request failed for {path}: {_redact(str(exc), api_key)}"
        ) from exc
    finally:
        if owns_client:
            await http.aclose()


async def fetch_cached_table(
    path: str,
    params: dict[str, Any] | None,
    *,
    year: int | None,
    ttl: timedelta,
    require_kenpom: bool = False,
    team: str | None = None,
    conf: str | None = None,
    player: str | None = None,
    date: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    query = {k: v for k, v in (params or {}).items() if v is not None}
    cache_key = "cbbdata:" + path + "?" + urlencode(sorted((str(k), str(v)) for k, v in query.items()))
    cached_payload = _snapshot_get(cache_key, ttl)
    cached = cached_payload is not None
    if cached_payload is None:
        raw = await cbbdata_get(path, query, require_kenpom=require_kenpom)
        if isinstance(raw, dict):
            rows = raw.get("data") if isinstance(raw.get("data"), list) else [raw]
        elif isinstance(raw, list):
            rows = raw
        else:
            rows = [{"value": raw}]
        rows = [_jsonable(row) if isinstance(row, dict) else {"value": _jsonable(row)} for row in rows]
        _snapshot_put(cache_key, path, rows, year)
    else:
        rows = cached_payload
    filtered = _filter_rows(rows, team=team, conf=conf, player=player, date=date, year=year)
    limited, truncated = _limit_rows(filtered, limit)
    return {
        "source": "cbbdata",
        "endpoint": path,
        "cached": cached,
        "year": year,
        "rowCount": len(filtered),
        "returned": len(limited),
        "truncated": truncated,
        "rows": limited,
    }


async def fetch_public_csv(url: str, cache_key: str, year: int | None, ttl: timedelta) -> list[dict[str, Any]]:
    cached = _snapshot_get(cache_key, ttl)
    if cached is not None:
        return cached
    async with httpx.AsyncClient(follow_redirects=True) as client:
        response = await client.get(url, headers={"User-Agent": BROWSER_UA}, timeout=45)
        if response.status_code >= 400:
            raise CbbdataError(f"Error: HTTP {response.status_code} fetching {url}")
        text = response.text
        if _looks_blocked(text) or text.lstrip().startswith("<"):
            raise CbbdataError(
                f"Error: {url} returned a browser-check page instead of data"
            )
        rows = parse_table_bytes(response.content)
    _snapshot_put(cache_key, url, rows, year)
    return rows


def _normalize_team_results(rows: list[dict[str, Any]], year: int) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        team = row.get("team") or row.get("Team")
        if not team:
            continue
        out.append(
            {
                "year": year,
                "rank": _maybe_number(row.get("rank")),
                "team": team,
                "conf": row.get("conf"),
                "record": row.get("record"),
                "adj_o": _maybe_number(row.get("adjoe") or row.get("adj_o")),
                "adj_o_rk": _maybe_number(row.get("oe Rank") or row.get("adj_o_rk")),
                "adj_d": _maybe_number(row.get("adjde") or row.get("adj_d")),
                "adj_d_rk": _maybe_number(row.get("de Rank") or row.get("adj_d_rk")),
                "barthag": _maybe_number(row.get("barthag")),
                "wab": _maybe_number(row.get("WAB") or row.get("wab")),
                "adj_t": _maybe_number(row.get("adjt") or row.get("adj_t")),
            }
        )
    return out


def _normalize_fffinal(rows: list[dict[str, Any]], year: int) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        team = row.get("TeamName") or row.get("team")
        if not team:
            continue
        out.append(
            {
                "year": year,
                "team": team,
                "efg": _maybe_number(row.get("eFG%")),
                "def_efg": _maybe_number(row.get("eFG% Def")),
                "ftr": _maybe_number(row.get("FTR")),
                "def_ftr": _maybe_number(row.get("FTR Def")),
                "oreb_rate": _maybe_number(row.get("OR%")),
                "dreb_rate": _maybe_number(row.get("DR%")),
                "tov_rate": _maybe_number(row.get("TO%")),
                "def_tov_rate": _maybe_number(row.get("TO% Def.") or row.get("TO% Def")),
                "three_pt_pct": _maybe_number(row.get("3P%")),
                "def_three_pt_pct": _maybe_number(row.get("3pD%")),
                "two_pt_pct": _maybe_number(row.get("2p%")),
                "def_two_pt_pct": _maybe_number(row.get("2p%D")),
                "ft_pct": _maybe_number(row.get("ft%")),
                "def_ft_pct": _maybe_number(row.get("ft%D")),
                "three_fg_rate": _maybe_number(row.get("3P rate")),
                "def_three_fg_rate": _maybe_number(row.get("3P rate D")),
                "assist_rate": _maybe_number(row.get("arate")),
                "def_assist_rate": _maybe_number(row.get("arateD")),
            }
        )
    return out


def _maybe_number(value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        number = float(str(value).strip())
    except ValueError:
        return value
    if number.is_integer():
        return int(number)
    return number


def _parse_factor_csv(text: str, columns: list[str], year: int) -> list[dict[str, Any]]:
    if _looks_blocked(text) or text.lstrip().startswith("<"):
        raise CbbdataError("Error: Barttorvik returned a browser-check page instead of CSV")
    reader = csv.reader(io.StringIO(text))
    rows = []
    for raw in reader:
        if not raw or not any(cell.strip() for cell in raw):
            continue
        if raw[0].lower() in {"team", "teamname", "conf"}:
            continue
        padded = raw + [""] * max(0, len(columns) - len(raw))
        item = {
            columns[i]: _maybe_number(padded[i]) if i else padded[i]
            for i in range(min(len(columns), len(padded)))
        }
        for drop in DROP_FACTOR_COLS:
            item.pop(drop, None)
        item["year"] = year
        if "games" in item and "wins" in item and item["games"] is not None and item["wins"] is not None:
            try:
                item["losses"] = int(item["games"]) - int(item["wins"])
            except (TypeError, ValueError):
                pass
        rows.append(item)
    return rows


def factors_query(
    year: int,
    venue: str,
    game_type: str,
    quad: str,
    top: int,
    start: str | None,
    end: str | None,
    conference: bool = False,
) -> dict[str, Any]:
    venue_key = venue.lower()
    type_key = game_type.lower()
    quad_key = str(quad).lower()
    if venue_key not in VENUE_MAP:
        raise CbbdataError("Error: venue must be one of all, home, away, neutral, road")
    if type_key not in TYPE_MAP:
        raise CbbdataError("Error: game_type must be one of all, nc, conf, reg, post, ncaa")
    if quad_key not in QUAD_MAP:
        raise CbbdataError("Error: quad must be one of 1, 2, 3, 4, all")
    query: dict[str, Any] = {
        "year": year,
        "revquad": 0,
        "quad": QUAD_MAP[quad_key],
        "venue": VENUE_MAP[venue_key],
        "type": TYPE_MAP[type_key],
        "top": top,
        "csv": 1,
    }
    if start:
        query["begin"] = yyyymmdd(start)
    if end:
        query["end"] = yyyymmdd(end)
    if conference:
        query["conyes"] = 1
    return query


def _filters_are_default(
    venue: str,
    game_type: str,
    quad: str,
    top: int,
    start: str | None,
    end: str | None,
    no_bias: bool,
) -> bool:
    return (
        venue.lower() == "all"
        and game_type.lower() == "all"
        and str(quad).lower() in {"all", "4"}
        and int(top or 0) == 0
        and not start
        and not end
        and not no_bias
    )


async def torvik_ratings_payload(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    if has_cbbdata_credentials():
        try:
            return await fetch_cached_table(
                "/torvik/ratings",
                {"year": year, "team": team, "conf": conf},
                year=year,
                ttl=LIVE_TTL,
                team=team,
                conf=conf,
                limit=limit,
            )
        except CbbdataError as exc:
            fallback_error = str(exc)
    else:
        fallback_error = MISSING_CREDS
    url = f"{TORVIK_CSV_BASE}/{year}_team_results.csv"
    rows = _normalize_team_results(
        await fetch_public_csv(url, f"torvik:team_results:{year}", year, LIVE_TTL),
        year,
    )
    filtered = _filter_rows(rows, team=team, conf=conf, year=year)
    limited, truncated = _limit_rows(filtered, limit)
    payload = {
        "source": "barttorvik-public-csv",
        "endpoint": url,
        "cached": False,
        "year": year,
        "rowCount": len(filtered),
        "returned": len(limited),
        "truncated": truncated,
        "rows": limited,
        "note": (
            "cbbdata API was unavailable or credentials were not set, so current "
            "T-Rank ratings were read from the public Barttorvik team results CSV."
        ),
    }
    if not has_cbbdata_credentials():
        payload["credentials"] = fallback_error
    elif fallback_error:
        payload["cbbdataError"] = fallback_error
    return payload


async def torvik_ratings_archive_payload(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    date: str | None = None,
    limit: int | None = 500,
) -> dict[str, Any]:
    return await fetch_cached_table(
        "/torvik/ratings/archive",
        {"year": year, "team": team, "conf": conf, "date": yyyymmdd(date) if date else None},
        year=year,
        ttl=ARCHIVE_TTL,
        team=team,
        conf=conf,
        date=date,
        limit=limit,
    )


async def _fetch_trank_factors(
    year: int,
    venue: str,
    game_type: str,
    quad: str,
    top: int,
    start: str | None,
    end: str | None,
    conference: bool,
) -> list[dict[str, Any]]:
    query = factors_query(year, venue, game_type, quad, top, start, end, conference)
    url = f"{TORVIK_CSV_BASE}/trank.php"
    cache_key = "torvik:trank:" + urlencode(sorted((k, str(v)) for k, v in query.items()))
    cached = _snapshot_get(cache_key, LIVE_TTL)
    if cached is not None:
        return cached
    async with httpx.AsyncClient(follow_redirects=True) as client:
        response = await client.get(
            url,
            params=query,
            headers={"User-Agent": USER_AGENT},
            timeout=45,
        )
        if response.status_code >= 400:
            raise CbbdataError(f"Error: Barttorvik factors HTTP {response.status_code}")
        columns = CONF_FACTOR_COLUMNS if conference else FACTOR_COLUMNS
        rows = _parse_factor_csv(response.text, columns, year)
    _snapshot_put(cache_key, url, rows, year)
    return rows


async def torvik_team_factors_payload(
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
) -> dict[str, Any]:
    if no_bias:
        start = f"{year - 1}1101"
    # Prefer the cbbdata factors endpoint when credentials exist. The R package
    # scrapes barttorvik.com; a 2026 client observed GET /api/torvik/factors.
    if has_cbbdata_credentials():
        try:
            payload = await fetch_cached_table(
                "/torvik/factors",
                {
                    "year": year,
                    "venue": venue,
                    "type": game_type,
                    "quad": quad,
                    "top": top,
                    "start": yyyymmdd(start) if start else None,
                    "end": yyyymmdd(end) if end else None,
                },
                year=year,
                ttl=LIVE_TTL,
                team=team,
                conf=conf,
                limit=limit,
            )
            if payload["rowCount"]:
                return payload
        except CbbdataError:
            pass
    try:
        rows = await _fetch_trank_factors(year, venue, game_type, quad, top, start, end, False)
        source = "barttorvik-trank-csv"
        endpoint = "https://barttorvik.com/trank.php"
        note = None
    except CbbdataError as exc:
        if not _filters_are_default(venue, game_type, quad, top, start, end, no_bias):
            raise CbbdataError(
                f"{exc}. Filtered four-factor splits need the cbbdata API "
                "(set CBBDATA_API_KEY or CBBDATA_USERNAME/CBBDATA_PASSWORD) "
                "because barttorvik.com currently challenges automated trank.php requests."
            ) from exc
        url = f"{TORVIK_CSV_BASE}/{year}_fffinal.csv"
        rows = _normalize_fffinal(
            await fetch_public_csv(url, f"torvik:fffinal:{year}", year, LIVE_TTL),
            year,
        )
        source = "barttorvik-public-csv"
        endpoint = url
        note = (
            "Unfiltered season four factors from the public Barttorvik fffinal CSV. "
            "Filtered splits (venue/quad/date/type) need cbbdata credentials."
        )
    filtered = _filter_rows(rows, team=team, conf=conf, year=year)
    limited, truncated = _limit_rows(filtered, limit)
    payload = {
        "source": source,
        "endpoint": endpoint,
        "year": year,
        "rowCount": len(filtered),
        "returned": len(limited),
        "truncated": truncated,
        "rows": limited,
    }
    if note:
        payload["note"] = note
    return payload


async def torvik_conference_factors_payload(
    year: int = DEFAULT_YEAR,
    venue: str = "all",
    game_type: str = "all",
    quad: str = "all",
    top: int = 0,
    start: str | None = None,
    end: str | None = None,
    conf: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    try:
        rows = await _fetch_trank_factors(year, venue, game_type, quad, top, start, end, True)
        source = "barttorvik-trank-csv"
        endpoint = "https://barttorvik.com/trank.php"
        note = None
    except CbbdataError as exc:
        team_payload = await torvik_team_factors_payload(
            year=year,
            venue=venue,
            game_type=game_type,
            quad=quad,
            top=top,
            start=start,
            end=end,
            limit=None,
        )
        ratings = await torvik_ratings_payload(year=year, limit=None)
        conf_by_team = {
            str(row.get("team")): row.get("conf")
            for row in ratings.get("rows", [])
            if row.get("team")
        }
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in team_payload.get("rows", []):
            conference = row.get("conf") or conf_by_team.get(str(row.get("team")))
            if not conference:
                continue
            grouped.setdefault(str(conference), []).append(row)
        rows = []
        numeric_keys = [
            "adj_o",
            "adj_d",
            "barthag",
            "efg",
            "def_efg",
            "ftr",
            "def_ftr",
            "oreb_rate",
            "dreb_rate",
            "tov_rate",
            "def_tov_rate",
            "adj_t",
        ]
        for conference, members in grouped.items():
            item: dict[str, Any] = {"conf": conference, "year": year, "teams": len(members)}
            for key in numeric_keys:
                values = [m[key] for m in members if isinstance(m.get(key), (int, float))]
                if values:
                    item[key] = sum(values) / len(values)
            rows.append(item)
        source = "conference-aggregate"
        endpoint = team_payload.get("endpoint")
        note = (
            f"{exc}. Conference four factors were aggregated from team rows because "
            "barttorvik.com challenged the conference CSV request."
        )
    filtered = _filter_rows(rows, conf=conf, year=year)
    limited, truncated = _limit_rows(filtered, limit)
    payload = {
        "source": source,
        "endpoint": endpoint,
        "year": year,
        "rowCount": len(filtered),
        "returned": len(limited),
        "truncated": truncated,
        "rows": limited,
    }
    if note:
        payload["note"] = note
    return payload


def _as_rows(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("data", "rows", "games", "predictions"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    return [{"value": data}]


async def torvik_game_prediction_payload(
    team: str,
    opp: str,
    date: str | None = None,
    location: str = "H",
    year: int = DEFAULT_YEAR,
) -> dict[str, Any]:
    loc = location.upper()
    if loc not in {"H", "A", "N"}:
        raise CbbdataError("Error: location must be H, A, or N")
    params = {
        "team": team,
        "opp": opp,
        "date": yyyymmdd(date) if date else None,
        "location": loc,
    }
    if has_cbbdata_credentials():
        try:
            data = await cbbdata_get("/torvik/game/prediction", params)
            return {
                "source": "cbbdata",
                "endpoint": "/torvik/game/prediction",
                "team": team,
                "opp": opp,
                "location": loc,
                "date": params["date"],
                "rows": _as_rows(data),
            }
        except CbbdataError as exc:
            api_error = str(exc)
    else:
        api_error = MISSING_CREDS
    games = await _super_sked_games(year, team=team, opp=opp, date=date)
    if not games:
        raise CbbdataError(
            f"{api_error} No matching game was found in the public {year}_super_sked.json file."
        )
    return {
        "source": "barttorvik-super-sked",
        "endpoint": f"{TORVIK_CSV_BASE}/{year}_super_sked.json",
        "team": team,
        "opp": opp,
        "rows": games,
        "note": "Prediction parsed from the public Barttorvik super schedule JSON.",
        "cbbdataError": api_error,
    }


async def _super_sked_games(
    year: int,
    team: str | None = None,
    opp: str | None = None,
    date: str | None = None,
) -> list[dict[str, Any]]:
    cache_key = f"torvik:super_sked:{year}"
    cached = _snapshot_get(cache_key, LIVE_TTL)
    if cached is None:
        url = f"{TORVIK_CSV_BASE}/{year}_super_sked.json"
        async with httpx.AsyncClient(follow_redirects=True) as client:
            response = await client.get(url, headers={"User-Agent": BROWSER_UA}, timeout=60)
            if response.status_code >= 400:
                raise CbbdataError(f"Error: HTTP {response.status_code} fetching {url}")
            cached = response.json()
        _snapshot_put(cache_key, url, cached, year)
    games = []
    date_digits = yyyymmdd(date) if date else None
    for row in cached:
        if not isinstance(row, list) or len(row) < 15:
            continue
        home = str(row[8])
        away = str(row[14])
        game_date = str(row[1])
        if team and team.lower() not in {home.lower(), away.lower()}:
            continue
        if opp and opp.lower() not in {home.lower(), away.lower()}:
            continue
        if date_digits:
            parsed = None
            match = re.match(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", game_date)
            if match:
                month, day, yr = match.groups()
                year_full = int(yr) + 2000 if len(yr) == 2 else int(yr)
                parsed = f"{year_full:04d}{int(month):02d}{int(day):02d}"
            if parsed != date_digits:
                continue
        games.append(
            {
                "date": game_date,
                "matchup": row[3],
                "prediction": row[4],
                "team": home,
                "opp": away,
                "team_adj_o": row[9],
                "team_adj_d": row[10],
                "team_win_prob": row[11],
                "opp_adj_o": row[15] if len(row) > 15 else None,
                "opp_adj_d": row[16] if len(row) > 16 else None,
                "opp_win_prob": row[17] if len(row) > 17 else None,
                "result": row[24] if len(row) > 24 else None,
            }
        )
    return games


async def torvik_season_prediction_payload(
    team: str,
    year: int = DEFAULT_YEAR,
    date: str | None = None,
    include_postseason: bool = False,
) -> dict[str, Any]:
    params = {
        "team": team,
        "year": year,
        "date": yyyymmdd(date) if date else None,
        "postseason": include_postseason,
    }
    if has_cbbdata_credentials():
        try:
            data = await cbbdata_get("/torvik/season/prediction", params)
            return {
                "source": "cbbdata",
                "endpoint": "/torvik/season/prediction",
                "team": team,
                "year": year,
                "rows": _as_rows(data),
            }
        except CbbdataError as exc:
            api_error = str(exc)
    else:
        api_error = MISSING_CREDS
    games = await _super_sked_games(year, team=team)
    return {
        "source": "barttorvik-super-sked",
        "endpoint": f"{TORVIK_CSV_BASE}/{year}_super_sked.json",
        "team": team,
        "year": year,
        "rowCount": len(games),
        "rows": games,
        "note": "Season schedule predictions from the public Barttorvik super schedule JSON.",
        "cbbdataError": api_error,
    }


async def torvik_season_simulation_payload(
    team: str,
    year: int = DEFAULT_YEAR,
    date: str | None = None,
    simulations: int = 10000,
    include_postseason: bool = False,
) -> dict[str, Any]:
    sim_date = yyyymmdd(date) if date else datetime.now(timezone.utc).strftime("%Y%m%d")
    params = {
        "team": team,
        "year": year,
        "date": sim_date,
        "num_simulations": simulations,
        "postseason": include_postseason,
    }
    data = await cbbdata_get("/torvik/season/simulation", params)
    return {
        "source": "cbbdata",
        "endpoint": "/torvik/season/simulation",
        "team": team,
        "year": year,
        "date": sim_date,
        "simulations": simulations,
        "rows": _as_rows(data),
    }


async def cbbdata_net_rankings_payload(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    date: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    if has_cbbdata_credentials():
        try:
            return await fetch_cached_table(
                "/rankings/net",
                {"year": year, "team": team, "conf": conf, "date": yyyymmdd(date) if date else None},
                year=year,
                ttl=ARCHIVE_TTL,
                team=team,
                conf=conf,
                date=date,
                limit=limit,
            )
        except CbbdataError as exc:
            api_error = str(exc)
    else:
        api_error = MISSING_CREDS
    rows = await _ncaa_net_rows()
    filtered = _filter_rows(rows, team=team, conf=conf)
    limited, truncated = _limit_rows(filtered, limit)
    return {
        "source": "ncaa-net",
        "endpoint": NCAA_NET_URL,
        "year": year,
        "rowCount": len(filtered),
        "returned": len(limited),
        "truncated": truncated,
        "rows": limited,
        "note": "Current NCAA NET rankings parsed from ncaa.com because the cbbdata NET archive was unavailable.",
        "cbbdataError": api_error,
    }


async def _ncaa_net_rows() -> list[dict[str, Any]]:
    cache_key = "ncaa:net:current"
    cached = _snapshot_get(cache_key, LIVE_TTL)
    if cached is not None:
        return cached
    async with httpx.AsyncClient(follow_redirects=True) as client:
        response = await client.get(NCAA_NET_URL, headers={"User-Agent": BROWSER_UA}, timeout=45)
        if response.status_code >= 400:
            raise CbbdataError(f"Error: NCAA NET page HTTP {response.status_code}")
        html = response.text
    rows = []
    for match in re.finditer(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I):
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", cell)).strip()
            for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", match.group(1), re.S | re.I)
        ]
        if len(cells) < 2 or not cells[0].isdigit():
            continue
        rows.append(
            {
                "net": int(cells[0]),
                "team": cells[1],
                "record": cells[2] if len(cells) > 2 else None,
                "conf": cells[3] if len(cells) > 3 else None,
                "conference": cells[3] if len(cells) > 3 else None,
                "quad1": cells[9] if len(cells) > 9 else None,
                "quad2": cells[10] if len(cells) > 10 else None,
                "quad3": cells[11] if len(cells) > 11 else None,
                "quad4": cells[12] if len(cells) > 12 else None,
            }
        )
    if len(rows) < 50:
        raise CbbdataError("Error: NCAA NET page did not contain a usable rankings table")
    _snapshot_put(cache_key, NCAA_NET_URL, rows, None)
    return rows


async def current_resume_payload(
    team: str | None = None,
    conf: str | None = None,
    limit: int | None = None,
    year: int = DEFAULT_YEAR,
) -> dict[str, Any]:
    ratings = await torvik_ratings_payload(year=year, team=team, conf=conf, limit=None)
    net = await cbbdata_net_rankings_payload(year=year, team=team, conf=conf, limit=None)
    net_by_team = {str(row.get("team")).lower(): row for row in net.get("rows", []) if row.get("team")}
    rows = []
    for row in ratings.get("rows", []):
        name = str(row.get("team") or "")
        merged = dict(row)
        net_row = net_by_team.get(name.lower())
        if net_row:
            merged["net"] = net_row.get("net")
            for key in ("quad1", "quad2", "quad3", "quad4", "record"):
                if net_row.get(key) is not None:
                    merged[key] = net_row.get(key)
            if net_row.get("conf") and not merged.get("conf"):
                merged["conf"] = net_row.get("conf")
        rows.append(merged)
    limited, truncated = _limit_rows(rows, limit)
    return {
        "source": "ratings+net",
        "year": year,
        "rowCount": len(rows),
        "returned": len(limited),
        "truncated": truncated,
        "rows": limited,
        "note": (
            "Current resume card joins T-Rank ratings with NET ranks. Quadrant records "
            "from barttorvik.com HTML are included when that scrape succeeds."
        ),
        "ratingsSource": ratings.get("source"),
        "netSource": net.get("source"),
    }


async def scrape_html_tables(url: str) -> list[list[list[str]]]:
    async with httpx.AsyncClient(follow_redirects=True) as client:
        response = await client.get(url, headers={"User-Agent": USER_AGENT}, timeout=45)
        text = response.text
        if response.status_code >= 400 or _looks_blocked(text):
            raise CbbdataError(
                f"Error: {url} is blocked by a browser check or captcha "
                f"(HTTP {response.status_code})."
            )
    tables: list[list[list[str]]] = []
    for table_html in re.findall(r"<table[^>]*>(.*?)</table>", text, re.S | re.I):
        table: list[list[str]] = []
        for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.S | re.I):
            cells = [
                re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", cell)).strip()
                for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.S | re.I)
            ]
            if cells:
                table.append(cells)
        if table:
            tables.append(table)
    if not tables:
        raise CbbdataError(f"Error: no HTML tables found at {url}")
    return tables


def _table_to_dicts(table: list[list[str]]) -> list[dict[str, Any]]:
    if not table:
        return []
    header = [re.sub(r"[^a-z0-9]+", "_", cell.lower()).strip("_") or f"col_{i}" for i, cell in enumerate(table[0])]
    rows = []
    for raw in table[1:]:
        item = {header[i]: _maybe_number(raw[i]) if i < len(raw) else None for i in range(len(header))}
        rows.append(item)
    return rows


async def resume_database_payload(
    n: int = 500,
    min_year: int = 2008,
    max_year: int = DEFAULT_YEAR,
    min_net: int | None = None,
    max_net: int | None = None,
    conf_group: str | None = None,
) -> dict[str, Any]:
    query = {
        "start": min_year,
        "end": max_year,
        "netlow": min_net,
        "nethigh": max_net,
        "maxct": n,
        "conlimit": conf_group,
    }
    url = "https://barttorvik.com/resume-compare-all.php?" + urlencode(
        {k: v for k, v in query.items() if v is not None}
    )
    tables = await scrape_html_tables(url)
    table = tables[1] if len(tables) > 1 else tables[0]
    rows = _table_to_dicts(table)
    return {
        "source": "barttorvik",
        "endpoint": url,
        "rowCount": len(rows),
        "rows": rows[:n],
    }


async def committee_sheet_payload(year: int = DEFAULT_YEAR) -> dict[str, Any]:
    if year < 2019:
        raise CbbdataError("Error: committee sheets only go back to 2019")
    url = f"https://barttorvik.com/teamsheets.php?year={year}"
    tables = await scrape_html_tables(url)
    rows = _table_to_dicts(tables[0])
    return {"source": "barttorvik", "endpoint": url, "year": year, "rowCount": len(rows), "rows": rows}


async def similar_resumes_payload(
    team: str,
    year: int = DEFAULT_YEAR,
    conf_limit: str = "All",
    at_large_only: bool = False,
    current_resume: bool = False,
) -> dict[str, Any]:
    query = {
        "team": team,
        "year": year,
        "conlimit": conf_limit,
        "atlonly": 1 if at_large_only else 0,
        "now": 1 if current_resume else 0,
        "net": 1,
        "resume": 1,
        "elo": 1,
        "power": 1,
    }
    url = "https://barttorvik.com/resume-compare.php?" + urlencode(query)
    tables = await scrape_html_tables(url)
    table = tables[1] if len(tables) > 1 else tables[0]
    rows = _table_to_dicts(table)
    return {
        "source": "barttorvik",
        "endpoint": url,
        "team": team,
        "year": year,
        "rowCount": len(rows),
        "rows": rows,
    }


async def player_game_logs_payload(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    player: str | None = None,
    limit: int | None = 500,
) -> dict[str, Any]:
    if not team and not player:
        raise CbbdataError("Error: provide team or player for Torvik player game logs")
    return await fetch_cached_table(
        "/torvik/player/game",
        {"year": year, "team": team, "player": player},
        year=year,
        ttl=LIVE_TTL,
        team=team,
        player=player,
        limit=limit,
    )


async def player_season_stats_payload(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    player: str | None = None,
    conf: str | None = None,
    limit: int | None = 500,
) -> dict[str, Any]:
    return await fetch_cached_table(
        "/torvik/player/season",
        {"year": year, "team": team, "player": player, "conf": conf},
        year=year,
        ttl=LIVE_TTL,
        team=team,
        player=player,
        conf=conf,
        limit=limit,
    )


async def player_splits_payload(
    year: int = DEFAULT_YEAR,
    split: str = "game_result",
    team: str | None = None,
    player: str | None = None,
    conf: str | None = None,
    limit: int | None = 500,
) -> dict[str, Any]:
    allowed = {"location", "game_type", "month", "game_result"}
    if split not in allowed:
        raise CbbdataError("Error: split must be one of location, game_type, month, game_result")
    return await fetch_cached_table(
        "/torvik/player/splits",
        {"split": split, "year": year, "team": team, "player": player, "conf": conf},
        year=year,
        ttl=LIVE_TTL,
        team=team,
        player=player,
        conf=conf,
        limit=limit,
    )


async def kenpom_ratings_payload(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    return await fetch_cached_table(
        "/kenpom/ratings",
        {"year": year, "team": team, "conf": conf},
        year=year,
        ttl=LIVE_TTL,
        team=team,
        conf=conf,
        limit=limit,
        require_kenpom=bool(kenpom_password()),
    )


async def kenpom_ratings_archive_payload(
    year: int = DEFAULT_YEAR,
    team: str | None = None,
    conf: str | None = None,
    date: str | None = None,
    limit: int | None = 500,
) -> dict[str, Any]:
    if not kenpom_password():
        raise CbbdataError(MISSING_KENPOM)
    return await fetch_cached_table(
        "/kenpom/ratings/archive",
        {"year": year, "team": team, "conf": conf, "date": yyyymmdd(date) if date else None},
        year=year,
        ttl=ARCHIVE_TTL,
        team=team,
        conf=conf,
        date=date,
        limit=limit,
        require_kenpom=True,
    )


def dumps(payload: Any) -> str:
    return json.dumps(payload, indent=2, default=str)


async def run_tool(coro: Any) -> str:
    try:
        payload = await coro
        return dumps(payload)
    except CbbdataError as exc:
        text = str(exc)
        return text if text.startswith("Error:") else f"Error: {text}"
    except Exception as exc:  # noqa: BLE001
        return f"Error: {exc}"
