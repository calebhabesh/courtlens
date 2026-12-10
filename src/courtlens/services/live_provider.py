"""Ordinary ESPN consumer access, with no retries or access-control bypass."""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from courtlens.domain.live import (
    parse_injury_feed,
    parse_scoreboard,
    parse_standings,
    parse_summary,
    parse_team_schedule,
)

BASE_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
STANDINGS_URL = "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings"


class LiveProviderError(Exception):
    def __init__(
        self,
        reason: str,
        *,
        denied: bool = False,
        retry_after: int = 0,
        size: int = 0,
        status: int | None = None,
    ):
        super().__init__(reason)
        self.denied = denied
        self.retry_after = retry_after
        self.size = size
        # The HTTP status ESPN answered with, when it answered (services/espn_gate.py).
        self.status = status


@dataclass(frozen=True)
class LiveFetch:
    raw: bytes
    normalized: dict[str, Any]
    http_date: str | None = None
    source_time: str | None = None


def retry_seconds(value: str) -> int:
    if value.isdigit():
        return int(value)
    try:
        return max(0, int((parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return 0


class ESPNLiveProvider:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    def fetch(self, slate: date, game_id: str | None = None) -> LiveFetch:
        if game_id:
            return asyncio.run(
                self._get(
                    "/summary",
                    {"event": game_id},
                    2 * 1024 * 1024,
                    lambda p: parse_summary(p, slate, game_id),
                )
            )
        return asyncio.run(
            self._get(
                "/scoreboard",
                {"dates": slate.strftime("%Y%m%d")},
                512 * 1024,
                lambda p: parse_scoreboard(p, slate),
            )
        )

    def fetch_injuries(self) -> LiveFetch:
        return asyncio.run(self._get("/injuries", {}, 2 * 1024 * 1024, parse_injury_feed))

    def fetch_standings(self, year: int) -> LiveFetch:
        return asyncio.run(
            self._get(
                "",
                {"season": str(year), "level": "3"},
                1024 * 1024,
                lambda p: parse_standings(p, year),
                url=STANDINGS_URL,
            )
        )

    def fetch_team_schedule(self, team_source_id: str, year: int, season_type: int) -> LiveFetch:
        # About 0.85 MB for a full regular season (ESPN embeds logos and leaders per game).
        return asyncio.run(
            self._get(
                f"/teams/{team_source_id}/schedule",
                {"season": str(year), "seasontype": str(season_type)},
                4 * 1024 * 1024,
                lambda p: parse_team_schedule(p, team_source_id, year, season_type),
            )
        )

    async def _get(
        self,
        path: str,
        params: dict[str, str],
        cap: int,
        parse: Callable[[dict[str, Any]], dict[str, Any]],
        url: str | None = None,
    ) -> LiveFetch:
        url = url or BASE_URL + path
        body = bytearray()
        try:
            async with (
                asyncio.timeout(10),
                httpx.AsyncClient(
                    timeout=httpx.Timeout(10, connect=5),
                    follow_redirects=False,
                    transport=self.transport,
                    headers={"Accept-Encoding": "identity"},
                ) as client,
                client.stream("GET", url, params=params) as response,
            ):
                if response.status_code != 200:
                    raise LiveProviderError(
                        f"http_{response.status_code}",
                        denied=response.status_code in {401, 403},
                        retry_after=retry_seconds(response.headers.get("retry-after", "0")),
                        status=response.status_code,
                    )
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise LiveProviderError("unsupported_content_encoding")
                async for chunk in response.aiter_raw(chunk_size=16384):
                    if len(body) + len(chunk) > cap:
                        raise LiveProviderError("payload_too_large", size=len(body) + len(chunk))
                    body.extend(chunk)
                raw = bytes(body)
                payload = json.loads(raw)
                normalized = parse(payload)
                source_time = payload.get("lastUpdated")
                return LiveFetch(
                    raw,
                    normalized,
                    response.headers.get("date"),
                    source_time if isinstance(source_time, str) else None,
                )
        except LiveProviderError:
            raise
        except (
            httpx.HTTPError,
            TimeoutError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
        ) as exc:
            raise LiveProviderError(type(exc).__name__, size=len(body)) from exc
