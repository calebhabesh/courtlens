"""The ESPN gate: a refusal pauses every caller; visitors' new reads are budgeted (2026-12-02)."""

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from live_fakes import NOW, FakeProvider, event
from sqlalchemy import func, select

from courtlens.live_models import EspnGate, EspnRequestCount, LiveCurrent
from courtlens.services import espn_gate
from courtlens.services.espn_gate import API_HOST, Refused, admit, record, report
from courtlens.services.espn_sources import CDN, CORE
from courtlens.services.live import read
from courtlens.services.live_provider import LiveProviderError

T0 = datetime(2026, 12, 2, 17, 30, tzinfo=UTC)


def test_espn_hosts_are_gated_and_others_are_not():
    assert espn_gate.gated("site.api.espn.com") and espn_gate.gated("a.espncdn.com")
    assert espn_gate.gated("SITE.API.ESPN.COM:443")
    assert not espn_gate.gated("www.basketball-reference.com")
    assert not espn_gate.gated("notespn.com")


def test_a_refusal_pauses_every_caller_then_one_probe_goes(test_engine):
    admit(test_engine, API_HOST, now=T0)
    record(test_engine, API_HOST, 403, now=T0)
    for visitor in (False, True):
        with pytest.raises(Refused) as held:
            admit(test_engine, API_HOST, visitor=visitor, now=T0 + timedelta(minutes=14))
        assert held.value.reason == "espn_paused"
        assert held.value.until == T0 + timedelta(minutes=15)
    probe = T0 + timedelta(minutes=15)
    admit(test_engine, API_HOST, now=probe)
    # While the probe is out, everyone else still waits (the next pause: 30 minutes).
    with pytest.raises(Refused):
        admit(test_engine, API_HOST, now=probe + timedelta(seconds=1))
    record(test_engine, API_HOST, 200, now=probe + timedelta(seconds=2))
    admit(test_engine, API_HOST, now=probe + timedelta(seconds=3))
    gate = report(test_engine, now=probe + timedelta(seconds=3))["hosts"][0]
    assert gate["state"] == "answering" and gate["refused_since"] is None
    assert gate["last_24_hours"] == {"job": 3, "refused": 1}


@pytest.mark.parametrize("status", [401, 403, 429])
def test_refusals_lengthen_the_pause_up_to_an_hour(test_engine, status):
    t = T0
    pauses = []
    for _ in range(5):
        admit(test_engine, API_HOST, now=t)
        record(test_engine, API_HOST, status, now=t)
        until = report(test_engine, now=t)["hosts"][0]["paused_until"]
        pauses.append(datetime.fromisoformat(until) - t)
        t = datetime.fromisoformat(until)
    assert pauses == [timedelta(minutes=m) for m in (15, 30, 60, 60, 60)]
    gate = report(test_engine, now=t)["hosts"][0]
    assert gate["refused_since"] == T0.isoformat() and gate["refusals"] == 5
    assert gate["state"] == "probe_due"


def test_retry_after_is_honoured_within_six_hours(test_engine):
    record(test_engine, API_HOST, 429, retry_after=7200, now=T0)
    assert (
        report(test_engine, now=T0)["hosts"][0]["paused_until"]
        == (T0 + timedelta(hours=2)).isoformat()
    )
    record(test_engine, API_HOST, 429, retry_after=10**7, now=T0)
    assert (
        report(test_engine, now=T0)["hosts"][0]["paused_until"]
        == (T0 + timedelta(hours=6)).isoformat()
    )


def test_robots_and_unanswered_requests_change_nothing(test_engine):
    record(test_engine, API_HOST, 403, robots=True, now=T0)
    record(test_engine, API_HOST, None, now=T0)
    admit(test_engine, API_HOST, now=T0)
    assert report(test_engine, now=T0)["hosts"][0]["state"] == "answering"


def test_other_answers_end_a_pause_and_hosts_are_separate(test_engine):
    record(test_engine, "a.espncdn.com", 403, now=T0)
    admit(test_engine, API_HOST, now=T0)
    record(test_engine, "a.espncdn.com", 404, now=T0 + timedelta(minutes=20))
    admit(test_engine, "a.espncdn.com", now=T0 + timedelta(minutes=21))


def test_visitors_new_reads_are_budgeted_by_hour_and_day(test_engine, monkeypatch):
    monkeypatch.setattr(espn_gate, "NEW_READS_PER_HOUR", 3)
    monkeypatch.setattr(espn_gate, "NEW_READS_PER_DAY", 5)
    for _ in range(3):
        admit(test_engine, API_HOST, visitor=True, new_read=True, now=T0)
    with pytest.raises(Refused) as held:
        admit(test_engine, API_HOST, visitor=True, new_read=True, now=T0)
    assert held.value.reason == "espn_budget"
    assert held.value.until == datetime(2026, 12, 2, 18, tzinfo=UTC)
    # Refreshes of read resources and scheduled jobs are counted, never refused.
    admit(test_engine, API_HOST, visitor=True, now=T0)
    admit(test_engine, API_HOST, now=T0)
    next_hour = T0 + timedelta(hours=1)
    admit(test_engine, API_HOST, visitor=True, new_read=True, now=next_hour)
    admit(test_engine, API_HOST, visitor=True, new_read=True, now=next_hour)
    with pytest.raises(Refused):  # the day's 5 are spent
        admit(test_engine, API_HOST, visitor=True, new_read=True, now=next_hour)
    counts = report(test_engine, now=next_hour)["hosts"][0]["last_24_hours"]
    assert counts == {"visitor_new": 5, "visitor": 1, "job": 1}
    # A day after the first hour's reads, its three no longer count.
    admit(test_engine, API_HOST, visitor=True, new_read=True, now=T0 + timedelta(hours=24))


def test_hour_counts_older_than_eight_days_are_deleted(test_engine, session):
    admit(test_engine, API_HOST, now=T0)
    admit(test_engine, API_HOST, now=T0 + timedelta(days=9))
    hours = session.scalars(select(EspnRequestCount.hour)).all()
    assert len(hours) == 1


# ---------------------------------------------------------------------------------------------
# Live reads through the gate.


def test_a_crawler_walking_dates_stops_at_the_budget(session, monkeypatch):
    monkeypatch.setattr(espn_gate, "NEW_READS_PER_HOUR", 4)
    provider = FakeProvider()
    provider.events = []
    results = [
        read(session, provider, date(1956, 3, 25) + timedelta(days=i), now=NOW) for i in range(10)
    ]
    assert len(provider.calls) == 4
    held = results[4:]
    assert all(r["error"] == "espn_budget" and r["data"] is None for r in held)
    assert all(r["status"] == "source_error" for r in held)
    # Nothing was sent for them, so nothing about them was written.
    assert session.scalar(select(func.count()).select_from(LiveCurrent)) == 4


def test_a_refusal_on_one_resource_pauses_all_of_them(session):
    provider = FakeProvider([event("1", "in")])
    read(session, provider, NOW.date(), now=NOW)
    provider.error = LiveProviderError("http_403", denied=True, status=403)
    later = NOW + timedelta(seconds=20)
    refused = read(session, provider, NOW.date(), now=later)
    assert refused["error"] == "http_403"
    calls = len(provider.calls)
    for day in range(1, 6):
        result = read(session, provider, NOW.date() - timedelta(days=day), now=later)
        assert result["error"] == "espn_paused"
    # The read slate's own retry, a minute on, is held too, and still serves its last read.
    again = read(session, provider, NOW.date(), now=later + timedelta(seconds=60))
    assert len(provider.calls) == calls
    assert again["error"] == "espn_paused" and again["data"]["games"][0]["source_id"] == "1"
    gate = session.get(EspnGate, API_HOST)
    assert gate.refusals == 1 and gate.last_status == 403
    provider.error = None
    resumed = read(session, provider, NOW.date(), now=later + timedelta(minutes=16))
    assert resumed["status"] == "observed" and resumed["error"] is None


# ---------------------------------------------------------------------------------------------
# The seal service's client and the scheduled fetcher.


def test_the_seal_client_moves_hosts_and_stops_when_every_host_is_paused(test_engine):
    from courtlens.ingestion import espn_win_probability as espn

    sent = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.host)
        return httpx.Response(403)

    client = espn.Client(gate=test_engine)
    client.http = httpx.Client(transport=httpx.MockTransport(answer))
    client.last = -100.0
    # The site API refuses, so the CDN is asked; it refuses too, which ends the read.
    with pytest.raises(espn.Denied, match="http 403"):
        client.get("scoreboard", {"dates": "20261202"})
    assert sent == [API_HOST, CDN]
    # Both are paused now: a summary (site API or CDN) is not sent anywhere.
    client.last = -100.0
    with pytest.raises(espn.Denied, match="espn_paused"):
        client.get("summary", {"event": "401"})
    assert sent == [API_HOST, CDN]
    # The injury report's other host has not refused, so it is asked; nothing else is.
    client.last = -100.0
    with pytest.raises(espn.Denied, match="http 403"):
        client.get("injuries", {})
    assert sent == [API_HOST, CDN, CORE]


def test_the_scheduled_fetcher_ignores_robots_and_stops_on_a_pause(session, tmp_path, monkeypatch):
    from courtlens.services import espn_rosters
    from courtlens.services.espn_rosters import SOURCE, RosterFetcher

    monkeypatch.setattr(espn_rosters, "INTERVAL_SECONDS", 0.001)
    base = "/apis/site/v2/sports/basketball/nba/teams"
    sent = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        # site.api.espn.com refuses robots.txt to every client; that is not a refusal of us.
        refused = request.url.path in {"/robots.txt", f"{base}/2/roster"}
        return httpx.Response(403 if refused else 200, content=b"{}")

    def fetcher() -> RosterFetcher:
        return RosterFetcher(session, tmp_path, httpx.Client(transport=httpx.MockTransport(answer)))

    run = fetcher()
    url = f"https://{API_HOST}{base}"
    assert run.fetch(SOURCE, f"{url}/1/roster", "2026-27").status == "success"
    assert session.get(EspnGate, API_HOST).refused_since is None
    assert run.fetch(SOURCE, f"{url}/2/roster", "2026-27").status == "failed"
    session.expire_all()
    assert session.get(EspnGate, API_HOST).refusals == 1
    # The next run is held by the gate before it sends anything, robots.txt included.
    held = fetcher().fetch(SOURCE, f"{url}/3/roster", "2026-27")
    assert held.status == "failed" and "espn_paused" in held.error_summary
    assert sent == ["/robots.txt", f"{base}/1/roster", f"{base}/2/roster"]
