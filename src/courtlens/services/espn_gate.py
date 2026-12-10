"""One gate in front of every request CourtLens sends ESPN.

From 2026-12-02 ESPN's edge (Akamai) answered every request from the VPS with HTTP 403. Three
days earlier a crawler had walked Live's dates back to 1956, and the API fetched each date from
ESPN as it was asked for: about 2,100 reads on 2026-11-29, against fewer than 20 on an ordinary
day. Then every caller kept asking: each Live resource on its own back-off, the seal service
every 30 minutes, the rosters job every 6 hours. The gate stops both.

- A refusal (401, 403 or 429, or the empty 202 that ESPN's CDN sends as a bot challenge) from
  an ESPN host pauses that host for every caller in every container: 15 minutes, then 30, then
  an hour for as long as the refusals last, or longer when the host sends Retry-After. When a
  pause ends, the next caller's request is the probe, and the pause is extended while it is out;
  any answer that is not a refusal ends the pause.
- Reads a visitor sets off (the Live API) may fetch at most 30 resources an hour, and 240 a
  day, that CourtLens has never read. A resource it has read refreshes on its own schedule, and
  scheduled jobs run on theirs, so neither is budgeted; both are counted, for job health.

A refused robots.txt is not a refusal: site.api.espn.com answers that path with an edge 403 for
every client. Nothing here evades a refusal (source policy v3); the gate only stops asking.
Since 2026-12-10 a read the site API is paused for goes to another ESPN host, which the owner chose
when ESPN refused all of Oracle Cloud; each host keeps its own pause (services/espn_sources.py).

State lives in Postgres, the one store the API, jobs and seal containers share. Each call is
one short transaction holding the host's row, apart from the caller's session; pass a spare
connection (Live's resource lock holds one) to keep the API from taking another from the pool.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import Connection, Engine, Row, Table, delete, func, insert, select, update
from sqlalchemy.dialects import postgresql, sqlite

from courtlens.live_models import EspnGate, EspnRequestCount

API_HOST = "site.api.espn.com"
# 202: the CDN's challenge to prove a browser, which CourtLens never answers.
REFUSALS = frozenset({202, 401, 403, 429})
PAUSES = (timedelta(minutes=15), timedelta(minutes=30), timedelta(hours=1))
LONGEST_RETRY_AFTER = timedelta(hours=6)
NEW_READS_PER_HOUR = 30
NEW_READS_PER_DAY = 240
KEEP_COUNTS = timedelta(days=8)

GATES = cast(Table, EspnGate.__table__)
COUNTS = cast(Table, EspnRequestCount.__table__)


class Refused(Exception):
    """The gate held a request back; nothing was sent. `reason` is espn_paused or espn_budget."""

    def __init__(self, reason: str, until: datetime) -> None:
        super().__init__(f"{reason} until {until.isoformat(timespec='seconds')}")
        self.reason = reason
        self.until = until


def gated(host: str) -> bool:
    """ESPN's hosts: the site API, its other API hosts and its image CDN."""
    host = host.lower().split(":")[0]
    return host in {"espn.com", "espncdn.com"} or host.endswith((".espn.com", ".espncdn.com"))


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _now(now: datetime | None) -> datetime:
    return _utc(now) or datetime.now(UTC)


def _hour(now: datetime) -> datetime:
    return now.replace(minute=0, second=0, microsecond=0)


def _pause(refusals: int) -> timedelta:
    return PAUSES[min(max(refusals, 1), len(PAUSES)) - 1]


@contextmanager
def _connection(bind: Engine | Connection) -> Iterator[Connection]:
    if isinstance(bind, Connection):
        yield bind
        return
    with bind.connect() as conn:
        yield conn


@contextmanager
def _host_row(bind: Engine | Connection, host: str) -> Iterator[tuple[Connection, Row[Any]]]:
    """One transaction holding the host's row, so callers in every container take turns."""
    with _connection(bind) as conn:
        postgres = conn.dialect.name == "postgresql"
        if postgres:
            # The engine reads at REPEATABLE READ, where waiting on a row lock fails as soon as
            # its holder commits an update; READ COMMITTED waits, then reads the new row.
            conn.execution_options(isolation_level="READ COMMITTED")
        dialect = postgresql if postgres else sqlite
        new_row = dialect.insert(GATES).values(host=host, refusals=0)
        refusal = None
        with conn.begin():
            conn.execute(new_row.on_conflict_do_nothing(index_elements=["host"]))
            row = conn.execute(select(GATES).where(GATES.c.host == host).with_for_update()).one()
            try:
                yield conn, row
            except Refused as held:
                # Commit, never roll back: nothing was written but the row itself, and off
                # Postgres (SQLite, in tests) this can be the caller's own connection, whose
                # session's unsaved work a rollback would discard.
                refusal = held
        if refusal is not None:
            raise refusal


def _count(conn: Connection, host: str, kind: str, since: datetime) -> int:
    total = conn.execute(
        select(func.coalesce(func.sum(COUNTS.c.count), 0)).where(
            COUNTS.c.host == host, COUNTS.c.kind == kind, COUNTS.c.hour >= since
        )
    ).scalar_one()
    return int(total)


def _bump(conn: Connection, host: str, kind: str, now: datetime) -> None:
    hour = _hour(now)
    key = (COUNTS.c.hour == hour, COUNTS.c.host == host, COUNTS.c.kind == kind)
    if conn.execute(update(COUNTS).where(*key).values(count=COUNTS.c.count + 1)).rowcount:
        return
    conn.execute(insert(COUNTS).values(hour=hour, host=host, kind=kind, count=1))
    conn.execute(delete(COUNTS).where(COUNTS.c.hour < hour - KEEP_COUNTS))


def admit(
    bind: Engine | Connection,
    host: str,
    *,
    visitor: bool = False,
    new_read: bool = False,
    now: datetime | None = None,
) -> None:
    """Let one request to an ESPN host go, or raise `Refused` without sending it.

    `visitor`: a visitor's read set it off (the Live API). `new_read`: of a resource CourtLens
    has never read; only those are budgeted.
    """
    now = _now(now)
    with _host_row(bind, host) as (conn, gate):
        until = _utc(gate.paused_until)
        if until is not None and now < until:
            raise Refused("espn_paused", until)
        budgeted = visitor and new_read
        if budgeted:
            hour = _hour(now)
            if (
                _count(conn, host, "visitor_new", hour) >= NEW_READS_PER_HOUR
                or _count(conn, host, "visitor_new", hour - timedelta(hours=23))
                >= NEW_READS_PER_DAY
            ):
                raise Refused("espn_budget", hour + timedelta(hours=1))
        if gate.refused_since is not None:
            # The pause is over and this request is the probe: hold every other caller off
            # until it answers, or for the next pause if it never does.
            conn.execute(
                update(GATES)
                .where(GATES.c.host == host)
                .values(paused_until=now + _pause(gate.refusals + 1))
            )
        _bump(conn, host, "visitor_new" if budgeted else "visitor" if visitor else "job", now)


def record(
    bind: Engine | Connection,
    host: str,
    status: int | None,
    *,
    retry_after: int = 0,
    robots: bool = False,
    now: datetime | None = None,
) -> None:
    """What the host answered. A refusal pauses it for everyone; any other answer ends a pause.

    No status (the request got no answer) and a robots.txt answer change nothing.
    """
    if status is None or robots:
        return
    now = _now(now)
    with _host_row(bind, host) as (conn, gate):
        values: dict[str, Any]
        if status in REFUSALS:
            refusals = (gate.refusals or 0) + 1
            asked = min(timedelta(seconds=max(retry_after, 0)), LONGEST_RETRY_AFTER)
            values = {
                "paused_until": now + max(_pause(refusals), asked),
                "refused_since": _utc(gate.refused_since) or now,
                "refusals": refusals,
                "last_status": status,
                "last_refused_at": now,
            }
            _bump(conn, host, "refused", now)
        else:
            values = {
                "paused_until": None,
                "refused_since": None,
                "refusals": 0,
                "last_status": status,
                "last_answered_at": now,
            }
        conn.execute(update(GATES).where(GATES.c.host == host).values(**values))


def _iso(value: datetime | None) -> str | None:
    value = _utc(value)
    return value.isoformat(timespec="seconds") if value else None


def report(bind: Engine | Connection, now: datetime | None = None) -> dict[str, Any]:
    """Each ESPN host's state and its last 24 hours of requests, for job health."""
    now = _now(now)
    with _connection(bind) as conn:
        gates = conn.execute(select(GATES).order_by(GATES.c.host)).all()
        counts = conn.execute(
            select(COUNTS.c.host, COUNTS.c.kind, func.sum(COUNTS.c.count))
            .where(COUNTS.c.hour >= _hour(now) - timedelta(hours=23))
            .group_by(COUNTS.c.host, COUNTS.c.kind)
        ).all()
        conn.rollback()
    by_host: dict[str, dict[str, int]] = {}
    for host, kind, total in counts:
        by_host.setdefault(host, {})[kind] = int(total)
    hosts = []
    for gate in gates:
        until = _utc(gate.paused_until)
        state = (
            "paused"
            if until is not None and now < until
            else "probe_due"
            if gate.refused_since is not None
            else "answering"
        )
        hosts.append(
            {
                "host": gate.host,
                "state": state,
                "paused_until": _iso(until),
                "refused_since": _iso(gate.refused_since),
                "refusals": gate.refusals,
                "last_status": gate.last_status,
                "last_refused_at": _iso(gate.last_refused_at),
                "last_answered_at": _iso(gate.last_answered_at),
                "last_24_hours": by_host.get(gate.host, {}),
            }
        )
    return {
        "hosts": hosts,
        "new_visitor_reads": {"per_hour": NEW_READS_PER_HOUR, "per_day": NEW_READS_PER_DAY},
        "pauses_minutes": [int(p.total_seconds() // 60) for p in PAUSES],
    }
