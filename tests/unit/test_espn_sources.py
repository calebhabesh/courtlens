"""ESPN's other hosts: each rebuilds the site API's document, and the gate decides who is asked."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from live_fakes import NOW, SLATE, event

from courtlens.domain.live import parse_injury_feed, parse_scoreboard, parse_standings
from courtlens.domain.source_policy import USER_AGENT
from courtlens.live_models import EspnGate
from courtlens.services import espn_gate
from courtlens.services.espn_sources import (
    CDN,
    CORE,
    SITE,
    Reader,
    SourceError,
    cdn_game,
    cdn_scoreboard,
    cdn_standings,
    hosts,
    through_gate,
)
from courtlens.services.live import read
from courtlens.services.live_provider import ESPNLiveProvider

FIXTURES = Path(__file__).parents[1] / "fixtures/espn-sources"


def by_division(parsed: dict) -> dict:
    """Each division's teams by id: the site API lists them worst first, the CDN best first, and
    the page sorts them by seed itself."""
    return {
        (d["conference"], d["division"]): {
            e["team_source_id"]: {k: v for k, v in e.items() if k != "clincher"}
            for e in d["entries"]
        }
        for d in parsed["standings"]
    }


def test_the_cdn_standings_rebuild_the_site_api_divisions() -> None:
    # Both answers were read on 2026-12-10, a minute apart, trimmed to what the parser reads.
    site = json.loads((FIXTURES / "site-standings-2027-2026-12-10.json").read_text())
    cdn = json.loads((FIXTURES / "cdn-standings-2027-2026-12-10.json").read_text())
    expected = by_division(parse_standings(site, 2027))
    rebuilt = by_division(parse_standings(cdn_standings(cdn), 2027))
    assert len(rebuilt) == 6
    # Division games behind and seeds included; only the clinched marker is the CDN's gap.
    assert rebuilt == expected


def test_standings_before_the_last_realignment_have_only_the_site_api() -> None:
    assert hosts("standings", {"season": "2004"}) == (SITE,)
    assert hosts("standings", {"season": "2005"}) == (SITE, CDN)
    assert hosts("schedule", {}) == (SITE,)
    assert hosts("injuries", {}) == (SITE, CORE)
    assert hosts("scoreboard", {}) == hosts("summary", {}) == (SITE, CDN)


def scoreboard_page(events: list[dict], day: str | None = None) -> dict:
    board: dict = {"events": events, "leagues": []}
    if day:
        board["day"] = {"date": day}
    return {"content": {"sbData": board}}


def test_a_cdn_scoreboard_for_another_day_is_refused() -> None:
    page = scoreboard_page([event("1")])
    assert cdn_scoreboard(page, "20261003")["events"][0]["id"] == "1"
    assert cdn_scoreboard(scoreboard_page([]), "20260801")["events"] == []
    # Asked the wrong way, the CDN answers with today's games and names today.
    with pytest.raises(ValueError, match="another day"):
        cdn_scoreboard(scoreboard_page([event("1")], day="2026-12-10"), "20261003")
    with pytest.raises(ValueError, match="another day"):
        cdn_scoreboard(page, "20261124")


def test_a_cdn_game_for_another_game_is_refused() -> None:
    page = {"gamepackageJSON": {"header": {"id": "401"}, "plays": []}}
    assert cdn_game(page, "401")["plays"] == []
    with pytest.raises(ValueError, match="another game"):
        cdn_game(page, "402")


def test_the_cdn_is_asked_for_a_date_in_its_path_as_courtlens() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=scoreboard_page([event("1")]))

    with httpx.Client(transport=httpx.MockTransport(answer)) as http:
        got = Reader(http).read("scoreboard", {"dates": "20261003"}, CDN)
    assert got.payload["events"][0]["id"] == "1" and got.host == CDN
    (request,) = seen
    assert request.url.path == "/core/nba/scoreboard/_/date/20261003"
    assert dict(request.url.params) == {"xhr": "1"}
    assert request.headers["user-agent"] == USER_AGENT


def core_api(requests: list[str]):
    """Two teams with injuries: one entry newer than the injury list, one athlete it leaves out."""
    league = "/v2/sports/basketball/leagues/nba"

    def ref(athlete: str, injury: str) -> dict:
        return {
            "$ref": f"http://{CORE}{league}/seasons/2027/athletes/{athlete}/injuries/{injury}?lang=en"
        }

    teams = {"1": [ref("11", "501"), ref("12", "-77")], "14": [ref("99", "502")]}
    records = {
        "501": {
            "id": "501",
            "status": "Out",
            "date": "2026-12-09T20:00Z",
            "details": {"type": "Knee"},
        },
        "502": {"id": "502", "status": "Day-To-Day", "date": "2026-12-08T20:00Z"},
        "900": {"id": "900", "status": "Out", "date": "2026-11-01T20:00Z"},  # no longer listed
    }
    athletes = [
        {"id": "11", "displayName": "Ada Hawk", "fullName": "Ada Hawk"},
        {"id": "12", "displayName": "Bo Hawk", "fullName": "Bo Hawk"},
    ]

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requests.append(path)
        if path.startswith(f"{league}/teams/") and path.endswith("/injuries"):
            items = teams.get(path.split("/")[-2], [])
            return httpx.Response(200, json={"pageCount": 1, "items": items})
        if path == "/v3/sports/basketball/nba/injuries":
            return httpx.Response(200, json={"pageCount": 1, "items": list(records.values())})
        if path == "/v3/sports/basketball/nba/athletes":
            return httpx.Response(200, json={"pageCount": 1, "items": athletes})
        if path == f"{league}/seasons/2027/athletes/12/injuries/-77":
            return httpx.Response(
                200, json={"id": "-77", "status": "Out", "date": "2026-12-10T01:00Z"}
            )
        if path == f"{league}/seasons/2027/athletes/99":
            return httpx.Response(200, json={"id": "99", "displayName": "Cy Heat"})
        return httpx.Response(404)

    return answer


def test_the_core_api_injury_report_rebuilds_the_site_api_report() -> None:
    requests: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(core_api(requests))) as http:
        got = Reader(http).read("injuries", {}, CORE)
    report = parse_injury_feed(got.payload)["teams"]
    assert report == {
        "1": [
            {"source_id": "501", "name": "Ada Hawk", "position": None, "status": "Out"},
            {"source_id": "-77", "name": "Bo Hawk", "position": None, "status": "Out"},
        ],
        "14": [{"source_id": "502", "name": "Cy Heat", "position": None, "status": "Day-To-Day"}],
    }
    # 30 team lists, the injury and athlete lists, and one entry and one athlete one by one.
    assert len(requests) == 34
    assert json.loads(got.raw) == got.payload


def test_a_paused_site_api_passes_the_read_to_the_next_host(test_engine) -> None:
    asked: list[str] = []
    espn_gate.record(test_engine, SITE, 403, now=NOW)

    def attempt(host: str) -> str:
        asked.append(host)
        return f"from {host}"

    value, host = through_gate((SITE, CDN), attempt, test_engine, now=NOW)
    assert (value, host, asked) == (f"from {CDN}", CDN, [CDN])


def test_a_refusal_pauses_that_host_and_the_next_one_answers(test_engine) -> None:
    asked: list[str] = []

    def attempt(host: str) -> str:
        asked.append(host)
        if host == SITE:
            raise SourceError("http_403", status=403)
        return "ok"

    assert through_gate((SITE, CDN), attempt, test_engine, now=NOW) == ("ok", CDN)
    assert asked == [SITE, CDN]
    with test_engine.connect() as conn:
        rows = {r.host: r for r in conn.execute(EspnGate.__table__.select())}
    assert rows[SITE].refusals == 1 and rows[CDN].refused_since is None


def test_a_visitor_budget_is_not_passed_to_another_host(test_engine, monkeypatch) -> None:
    monkeypatch.setattr(espn_gate, "NEW_READS_PER_HOUR", 0)
    with pytest.raises(espn_gate.Refused, match="espn_budget"):
        through_gate((SITE, CDN), lambda host: host, test_engine, visitor=True, new_read=True)


def test_the_last_hosts_failure_is_the_callers(test_engine) -> None:
    def attempt(host: str) -> str:
        raise SourceError("http_500", status=500)

    with pytest.raises(SourceError, match="http_500"):
        through_gate((SITE, CDN), attempt, test_engine, now=NOW)


def test_live_reads_the_cdn_while_the_site_api_is_paused(session) -> None:
    hosts_asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        hosts_asked.append(request.url.host)
        return httpx.Response(200, json=scoreboard_page([event("7", "in")]))

    espn_gate.record(session.get_bind().engine, SITE, 403, now=NOW - timedelta(minutes=1))
    got = read(session, ESPNLiveProvider(httpx.MockTransport(answer)), SLATE, now=NOW)
    assert got["status"] == "observed" and got["error"] is None
    assert got["data"]["games"][0]["source_id"] == "7"
    assert hosts_asked == [CDN]


def test_the_cdn_calendar_of_days_without_games_becomes_the_game_days() -> None:
    league = {
        "calendarType": "day",
        "calendarIsWhitelist": False,
        "calendarStartDate": "2026-09-30T07:00Z",
        "calendarEndDate": "2026-10-05T06:59Z",
        "calendar": ["2026-09-30T07:00Z", "2026-10-02T07:00Z"],
    }
    page = {"content": {"sbData": {"events": [], "leagues": [league]}}}
    board = cdn_scoreboard(page, "20261001")
    assert board["leagues"][0]["calendar"] == [
        "2026-10-01T07:00Z",
        "2026-10-03T07:00Z",
        "2026-10-04T07:00Z",
    ]
    slate = parse_scoreboard(board, SLATE)
    assert slate["calendar"] == ["2026-10-01", "2026-10-03", "2026-10-04"]
    # Unconverted, a list of days without games is not read as game days.
    assert parse_scoreboard({"events": [], "leagues": [league]}, SLATE)["calendar"] is None
