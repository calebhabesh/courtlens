"""Where CourtLens reads ESPN: the site API first, and ESPN's other two hosts while it refuses us.

From 2026-12-02 ESPN's edge has answered `site.api.espn.com` with 403 to every Oracle Cloud
address, the VPS's and a fresh one alike (docs/deployment.md#the-espn-gate). On 2026-12-10 the
owner chose to read the same data from the two ESPN hosts that still answer the VPS:

- `cdn.espn.com/core/nba/...?xhr=1`, the JSON behind espn.com's pages. Its scoreboard (the date
  goes in the path: a `dates` parameter is ignored and returns today's games) and game summary
  carry the site API's documents whole, in `content.sbData` and `gamepackageJSON`. Its standings
  list conferences only, so divisions, division games behind and seeds are rebuilt here from
  today's alignment, which holds back to 2004-05. Its robots.txt disallows every robot; policy v3
  records robots.txt without refusing on it.
- `sports.core.api.espn.com`, ESPN's linked-data API. The league injury report is rebuilt from the
  30 team injury lists (which entries, in order), the v3 injury list (each entry's status and
  details) and the v3 athlete list (names): 32 requests where the site API needs one. Entries the
  lists have not caught up with are read one by one.

Each was checked against the site API's answer on 2026-12-10: scoreboards on five dates from 1990
to today, a final game's plays and win probability, all 30 teams' standings and injuries. What the
other hosts lack stays unknown, never zero: a player's position on the injury report, the standings'
clinched marker, and a final game's injuries.

The site API stays first. Every read asks the ESPN gate for it, and while the gate holds it paused
(one probe at most an hour) the read goes to the next host, so CourtLens returns to the site API by
itself when ESPN answers it again. Nothing here hides who is asking: the same server and address,
CourtLens' own user agent, and each host gated and paused on its own refusals.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import Connection, Engine

from courtlens.domain.source_policy import USER_AGENT
from courtlens.domain.teams import TRICODE_TO_TEAM
from courtlens.ingestion.espn_rosters import ESPN_TEAMS
from courtlens.services import espn_gate

SITE = espn_gate.API_HOST
CDN = "cdn.espn.com"
CORE = "sports.core.api.espn.com"
SITE_NBA = f"https://{SITE}/apis/site/v2/sports/basketball/nba"
SITE_STANDINGS = f"https://{SITE}/apis/v2/sports/basketball/nba/standings"
CDN_NBA = f"https://{CDN}/core/nba"
CORE_LEAGUE = f"https://{CORE}/v2/sports/basketball/leagues/nba"
CORE_V3 = f"https://{CORE}/v3/sports/basketball/nba"
# Divisions are rebuilt from today's alignment, unchanged since the 2004-05 realignment.
FIRST_REBUILT_STANDINGS = 2005
EASTERN = ZoneInfo("America/New_York")
MIB = 1024 * 1024
# Bytes one response may hold. ESPN's CDN wraps each document in its page's configuration.
CAPS: dict[tuple[str, str], int] = {
    ("scoreboard", SITE): 2 * MIB,
    ("scoreboard", CDN): 3 * MIB,
    ("summary", SITE): 4 * MIB,
    ("summary", CDN): 6 * MIB,
    ("injuries", SITE): 2 * MIB,
    ("injuries", CORE): 2 * MIB,
    ("standings", SITE): 1 * MIB,
    ("standings", CDN): 6 * MIB,
    # About 0.85 MB for a full regular season (ESPN embeds logos and leaders per game).
    ("schedule", SITE): 4 * MIB,
}
INJURY_REF = re.compile(r"/seasons/(\d{4})/athletes/(\d+)/injuries/(-?\d+)")


class SourceError(Exception):
    """A read that gave no document: the host's HTTP answer, or what went wrong reading it."""

    def __init__(
        self,
        reason: str,
        *,
        status: int | None = None,
        retry_after: int = 0,
        size: int = 0,
        retryable: bool = False,
    ) -> None:
        super().__init__(reason)
        self.status = status
        self.retry_after = retry_after
        self.size = size
        # A network failure or a server error, which the scheduled clients try again.
        self.retryable = retryable


@dataclass(frozen=True)
class Read:
    raw: bytes  # the bytes one response held, or the rebuilt document when it took several
    payload: dict[str, Any]  # always in the site API's shape
    http_date: str | None
    host: str


def retry_seconds(value: str) -> int:
    if value.isdigit():
        return int(value)
    try:
        return max(0, int((parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return 0


def hosts(kind: str, params: dict[str, str]) -> tuple[str, ...]:
    """The hosts that can answer a read, in the order they are asked."""
    if kind in ("scoreboard", "summary"):
        return SITE, CDN
    if kind == "injuries":
        return SITE, CORE
    if kind == "standings" and int(params["season"]) >= FIRST_REBUILT_STANDINGS:
        return SITE, CDN
    return (SITE,)


def through_gate[T](
    candidates: Sequence[str],
    attempt: Callable[[str], T],
    gate: Engine | Connection,
    *,
    visitor: bool = False,
    new_read: bool = False,
    now: datetime | None = None,
) -> tuple[T, str]:
    """The first host the gate lets us ask that answers, and which host it was.

    A host the gate holds paused is passed over for the next one, and so is a host that fails;
    the last host's failure or refusal is the caller's. A visitor budget refusal is not passed
    over: it exists to stop a crawler, whichever host would answer it.
    """
    for index, host in enumerate(candidates):
        last = index == len(candidates) - 1
        try:
            espn_gate.admit(gate, host, visitor=visitor, new_read=new_read, now=now)
        except espn_gate.Refused as refusal:
            if refusal.reason == "espn_paused" and not last:
                continue
            raise
        try:
            value = attempt(host)
        except SourceError as error:
            espn_gate.record(gate, host, error.status, retry_after=error.retry_after, now=now)
            if last:
                raise
            continue
        espn_gate.record(gate, host, 200, now=now)
        return value, host
    raise ValueError("no ESPN host to ask")


class Reader:
    """Reads one kind of document from one host, serially; knows nothing of the gate."""

    def __init__(self, http: httpx.Client, *, deadline_seconds: float = 60.0) -> None:
        self.http = http
        self.deadline_seconds = deadline_seconds
        self.deadline = 0.0

    def read(self, kind: str, params: dict[str, str], host: str) -> Read:
        self.deadline = time.monotonic() + self.deadline_seconds
        cap = CAPS.get((kind, host))
        if cap is None:
            raise SourceError(f"no {kind} on {host}")
        try:
            if host == SITE:
                url, query = site_request(kind, params)
                raw, http_date = self._get(url, query, cap)
                return Read(raw, _document(json.loads(raw)), http_date, host)
            if kind == "injuries":
                payload = self._core_injuries(cap)
                raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
                return Read(raw, payload, None, host)
            url, query = cdn_request(kind, params)
            raw, http_date = self._get(url, query, cap)
            document = _document(json.loads(raw))
            if kind == "scoreboard":
                payload = cdn_scoreboard(document, params["dates"])
            elif kind == "summary":
                payload = cdn_game(document, params["event"])
            else:
                payload = cdn_standings(document)
            return Read(raw, payload, http_date, host)
        except SourceError:
            raise
        except httpx.HTTPError as error:
            raise SourceError(type(error).__name__, retryable=True) from error
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            raise SourceError(type(error).__name__) from error

    def _get(self, url: str, query: dict[str, str], cap: int) -> tuple[bytes, str | None]:
        if time.monotonic() > self.deadline:
            raise SourceError("deadline", retryable=True)
        body = bytearray()
        with self.http.stream(
            "GET",
            url,
            params=query,
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
            follow_redirects=False,
            timeout=httpx.Timeout(10, connect=5),
        ) as response:
            if response.status_code != 200:
                raise SourceError(
                    f"http_{response.status_code}",
                    status=response.status_code,
                    retry_after=retry_seconds(response.headers.get("retry-after", "0")),
                    retryable=response.status_code >= 500,
                )
            if response.headers.get("content-encoding", "identity") != "identity":
                raise SourceError("unsupported_content_encoding")
            for chunk in response.iter_bytes(chunk_size=16384):
                if len(body) + len(chunk) > cap:
                    raise SourceError("payload_too_large", size=len(body) + len(chunk))
                body.extend(chunk)
            return bytes(body), response.headers.get("date")

    def _json(self, url: str, cap: int, query: dict[str, str] | None = None) -> dict[str, Any]:
        raw, _ = self._get(url, query or {}, cap)
        return _document(json.loads(raw))

    def _core_injuries(self, cap: int) -> dict[str, Any]:
        """The league injury report in the site API's shape, rebuilt from the core API."""
        lists: dict[str, list[tuple[str, str, str, str]]] = {}
        for team in ESPN_TEAMS:
            page = self._json(f"{CORE_LEAGUE}/teams/{team}/injuries", cap, {"limit": "100"})
            lists[team] = [_injury_ref(item) for item in _one_page(page)]
        records = {
            str(r["id"]): r
            for r in _one_page(self._json(f"{CORE_V3}/injuries", cap, {"limit": "1000"}))
        }
        athletes = {
            str(a["id"]): a
            for a in _one_page(
                self._json(f"{CORE_V3}/athletes", 4 * cap, {"limit": "2000", "active": "true"})
            )
        }
        groups = []
        for team, rows in lists.items():
            injuries = []
            for season, athlete_id, injury_id, url in rows:
                # Entries newer than the lists, or athletes they leave out, are read one by one.
                record = records.get(injury_id) or self._json(url, cap)
                athlete = athletes.get(athlete_id) or self._json(
                    f"{CORE_LEAGUE}/seasons/{season}/athletes/{athlete_id}", cap
                )
                injuries.append(_injury(injury_id, record, athlete_id, athlete))
            if injuries:
                groups.append({"id": team, "displayName": _team_name(team), "injuries": injuries})
        groups.sort(key=lambda g: str(g["displayName"]))
        return {"injuries": groups, "source": {"host": CORE, "rebuilt": True}}


def site_request(kind: str, params: dict[str, str]) -> tuple[str, dict[str, str]]:
    if kind == "scoreboard":
        return f"{SITE_NBA}/scoreboard", {"dates": params["dates"]}
    if kind == "summary":
        return f"{SITE_NBA}/summary", {"event": params["event"]}
    if kind == "injuries":
        return f"{SITE_NBA}/injuries", {}
    if kind == "standings":
        return SITE_STANDINGS, {"season": params["season"], "level": "3"}
    if kind == "schedule":
        return f"{SITE_NBA}/teams/{params['team']}/schedule", {
            "season": params["season"],
            "seasontype": params["seasontype"],
        }
    raise ValueError(f"unknown ESPN read {kind}")


def cdn_request(kind: str, params: dict[str, str]) -> tuple[str, dict[str, str]]:
    if kind == "scoreboard":
        if not re.fullmatch(r"\d{8}", params["dates"]):
            raise ValueError("a scoreboard date is YYYYMMDD")
        return f"{CDN_NBA}/scoreboard/_/date/{params['dates']}", {"xhr": "1"}
    if kind == "summary":
        return f"{CDN_NBA}/game", {"xhr": "1", "gameId": params["event"]}
    if kind == "standings":
        return f"{CDN_NBA}/standings", {"xhr": "1", "season": params["season"]}
    raise ValueError(f"no {kind} on {CDN}")


def _document(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("ESPN answered with something other than a JSON object")
    return value


def _eastern_day(stamp: Any) -> date | None:
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(EASTERN).date() if moment.tzinfo else None


def cdn_scoreboard(document: dict[str, Any], dates: str) -> dict[str, Any]:
    """The site API's scoreboard inside the CDN page, refused when it is another day's.

    Asked for a date the wrong way, the CDN answers with today's games; the check keeps such an
    answer from ever being read as the date asked for.
    """
    board = _document(document["content"]["sbData"])
    if not isinstance(board.get("events"), list):
        raise ValueError("the CDN scoreboard lists no events")
    wanted = datetime.strptime(dates, "%Y%m%d").date()
    day = (board.get("day") or {}).get("date")
    if day and day != wanted.isoformat():
        raise ValueError("the CDN answered with another day's scoreboard")
    events = board["events"]
    if events and all(_eastern_day(e.get("date")) != wanted for e in events):
        raise ValueError("the CDN answered with another day's scoreboard")
    leagues = board.get("leagues")
    if isinstance(leagues, list) and leagues and isinstance(leagues[0], dict):
        board = {**board, "leagues": [_game_days(leagues[0]), *leagues[1:]]}
    return board


def _game_days(league: dict[str, Any]) -> dict[str, Any]:
    """The season's game days, as the site API lists them, from the CDN's days without games.

    The CDN's calendar is a blacklist (`calendarIsWhitelist: false`): the days between the season's
    start and end with no game. Read as the site API's list it would put Live's date strip on the
    off days. On 2026-12-10 the rebuilt list equalled the site API's 177 days.
    """
    if league.get("calendarIsWhitelist") is not False or league.get("calendarType") != "day":
        return league
    start = datetime.fromisoformat(str(league["calendarStartDate"]).replace("Z", "+00:00"))
    end = datetime.fromisoformat(str(league["calendarEndDate"]).replace("Z", "+00:00"))
    off = {_eastern_day(stamp) for stamp in league.get("calendar") or []}
    days = []
    day = start.astimezone(UTC).date()
    for _ in range(400):
        # ESPN stamps a calendar day 07:00 UTC, which is that day in US Eastern all year.
        moment = datetime(day.year, day.month, day.day, 7, tzinfo=UTC)
        if moment > end:
            break
        if moment >= start and moment.astimezone(EASTERN).date() not in off:
            days.append(moment.strftime("%Y-%m-%dT%H:%MZ"))
        day += timedelta(days=1)
    return {**league, "calendar": days, "calendarIsWhitelist": True}


def cdn_game(document: dict[str, Any], event_id: str) -> dict[str, Any]:
    game = _document(document["gamepackageJSON"])
    if str((game.get("header") or {}).get("id")) != event_id:
        raise ValueError("the CDN answered with another game")
    return game


def cdn_standings(document: dict[str, Any]) -> dict[str, Any]:
    """The site API's division standings (`level=3`), rebuilt from the CDN's conference tables.

    Each team joins its division by today's alignment. Games behind become division games behind,
    as the site API gives them, and the seed is the CDN's conference seed. The CDN has no clinched
    marker, so that stays unknown.
    """
    conferences = []
    for conference in document["content"]["standings"]["groups"]:
        divisions: dict[str, list[dict[str, Any]]] = {}
        for entry in conference["standings"]["entries"]:
            team = entry["team"]
            division = TRICODE_TO_TEAM[ESPN_TEAMS[str(team["id"])][1]].division
            if division is None:
                raise ValueError("a current team without a division")
            divisions.setdefault(division, []).append(entry)
        conferences.append(
            {
                "name": conference.get("name"),
                "abbreviation": conference.get("abbreviation"),
                "children": [
                    {"name": name, "standings": {"entries": _division(entries)}}
                    for name, entries in sorted(divisions.items())
                ],
            }
        )
    if not conferences:
        raise ValueError("the CDN standings list no conferences")
    return {"children": conferences}


def _stat(entry: dict[str, Any], name: str) -> Any:
    for stat in entry.get("stats") or []:
        if isinstance(stat, dict) and (stat.get("name") or stat.get("type")) == name:
            return stat.get("value", stat.get("displayValue"))
    return None


def _division(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records = {
        id(e): (int(float(_stat(e, "wins"))), int(float(_stat(e, "losses")))) for e in entries
    }
    lead_wins, lead_losses = max(records.values(), key=lambda r: (r[0] - r[1], r[0]))
    rebuilt = []
    for entry in entries:
        wins, losses = records[id(entry)]
        behind = ((lead_wins - wins) + (losses - lead_losses)) / 2
        shown = "-" if behind == 0 else f"{behind:g}"
        stats = [
            s
            for s in entry.get("stats") or []
            if isinstance(s, dict) and (s.get("name") or s.get("type")) != "gamesBehind"
        ]
        stats.append({"name": "gamesBehind", "value": behind, "displayValue": shown})
        seed = entry["team"].get("seed")
        if seed is not None and _stat(entry, "playoffSeed") is None:
            stats.append({"name": "playoffSeed", "value": seed, "displayValue": str(seed)})
        rebuilt.append({**entry, "stats": stats})
    return rebuilt


def _one_page(page: dict[str, Any]) -> list[dict[str, Any]]:
    if int(page.get("pageCount") or 1) > 1:
        raise ValueError("an ESPN core API list ran past one page")
    items = page.get("items")
    if not isinstance(items, list):
        raise ValueError("an ESPN core API list without items")
    return items


def _injury_ref(item: dict[str, Any]) -> tuple[str, str, str, str]:
    url = str(item["$ref"])
    match = INJURY_REF.search(url)
    if match is None:
        raise ValueError("an injury link without its athlete")
    season, athlete, injury = match.groups()
    return season, athlete, injury, url.replace("http://", "https://", 1)


def _team_name(team: str) -> str:
    return TRICODE_TO_TEAM[ESPN_TEAMS[team][1]].name


def _injury(
    injury_id: str, record: dict[str, Any], athlete_id: str, athlete: dict[str, Any]
) -> dict[str, Any]:
    name = athlete.get("displayName") or athlete.get("fullName")
    if not name:
        raise ValueError("an injured athlete without a name")
    return {
        "id": injury_id,
        "status": record.get("status"),
        "date": record.get("date"),
        "shortComment": record.get("shortComment"),
        "longComment": record.get("longComment"),
        "type": record.get("type"),
        "details": record.get("details"),
        "athlete": {
            "id": athlete_id,
            "displayName": name,
            "fullName": athlete.get("fullName") or name,
            "shortName": athlete.get("shortName"),
            "jersey": athlete.get("jersey"),
        },
    }
