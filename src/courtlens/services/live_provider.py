"""ESPN reads for Live: ordinary consumer access, with no retries or access-control bypass.

Each fetch reads one host, which `services/live.py` picks through the ESPN gate: the site API
first, ESPN's CDN or core API while ESPN refuses it (services/espn_sources.py). Every answer comes
back in the site API's shape, so the parsers read one shape whichever host gave it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

from courtlens.domain.live import (
    parse_injury_feed,
    parse_scoreboard,
    parse_standings,
    parse_summary,
    parse_team_schedule,
)
from courtlens.services.espn_sources import SITE, Reader, SourceError, retry_seconds

__all__ = ["ESPNLiveProvider", "LiveFetch", "LiveProviderError", "retry_seconds"]
# A visitor waits on a refresh; the injury report takes 32 reads of the core API.
DEADLINE_SECONDS = 25.0


class LiveProviderError(SourceError):
    def __init__(
        self,
        reason: str,
        *,
        denied: bool = False,
        retry_after: int = 0,
        size: int = 0,
        status: int | None = None,
    ):
        # The HTTP status ESPN answered with, when it answered (services/espn_gate.py).
        super().__init__(reason, status=status, retry_after=retry_after, size=size)
        self.denied = denied


@dataclass(frozen=True)
class LiveFetch:
    raw: bytes
    normalized: dict[str, Any]
    http_date: str | None = None
    source_time: str | None = None


class ESPNLiveProvider:
    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self.transport = transport

    def fetch(self, slate: date, game_id: str | None = None, *, host: str = SITE) -> LiveFetch:
        if game_id:
            return self._read(
                "summary",
                {"event": game_id},
                host,
                lambda p: parse_summary(p, slate, game_id),
            )
        return self._read(
            "scoreboard",
            {"dates": slate.strftime("%Y%m%d")},
            host,
            lambda p: parse_scoreboard(p, slate),
        )

    def fetch_injuries(self, *, host: str = SITE) -> LiveFetch:
        return self._read("injuries", {}, host, parse_injury_feed)

    def fetch_standings(self, year: int, *, host: str = SITE) -> LiveFetch:
        return self._read(
            "standings", {"season": str(year)}, host, lambda p: parse_standings(p, year)
        )

    def fetch_team_schedule(
        self, team_source_id: str, year: int, season_type: int, *, host: str = SITE
    ) -> LiveFetch:
        return self._read(
            "schedule",
            {"team": team_source_id, "season": str(year), "seasontype": str(season_type)},
            host,
            lambda p: parse_team_schedule(p, team_source_id, year, season_type),
        )

    def _read(
        self,
        kind: str,
        params: dict[str, str],
        host: str,
        parse: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> LiveFetch:
        with httpx.Client(transport=self.transport) as http:
            try:
                read = Reader(http, deadline_seconds=DEADLINE_SECONDS).read(kind, params, host)
                normalized = parse(read.payload)
            except SourceError as error:
                raise LiveProviderError(
                    str(error),
                    denied=error.status in {401, 403},
                    retry_after=error.retry_after,
                    size=error.size,
                    status=error.status,
                ) from error
            except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
                raise LiveProviderError(type(error).__name__) from error
        source_time = read.payload.get("lastUpdated")
        return LiveFetch(
            read.raw,
            normalized,
            read.http_date,
            source_time if isinstance(source_time, str) else None,
        )
