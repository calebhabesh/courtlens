"""Entity discovery and incremental lookup service for players, teams, and navigation pages."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from courtlens.api.workbench_schemas import (
    LookupAvailability,
    LookupItem,
    LookupResponse,
    LookupTeamAssociation,
    QueryNormalizationInfo,
)
from courtlens.archive_models import ArchiveDataset
from courtlens.domain.entity_lookup import (
    LOOKUP_CATALOG_VERSION,
    LOOKUP_NORMALIZATION_VERSION,
    NBA_TEAM_EXTRA_ALIASES,
    STATIC_NAVIGATION_PAGES,
    IndexedEntity,
    MatchBasis,
    NameSearch,
    build_destination_url,
    generate_player_aliases,
    get_portrait_fallback,
    normalize_lookup_text,
    score_entity_match,
    tokenize_lookup_text,
)
from courtlens.domain.teams import NBA_TEAMS, TEAM_ERAS, get_team_info, resolve_team_tricode
from courtlens.reference_models import BbrefPlayerProfile
from courtlens.warehouse_models import PublishedSnapshot, ServingSnapshot
from courtlens.workbench_models import (
    WorkbenchDataset,
    WorkbenchIdentity,
    WorkbenchPlayerGame,
    WorkbenchReleaseBinding,
)

# Bounded LRU cache capacity for warm query responses
LOOKUP_CACHE_MAX_ENTRIES = 1024
# A new dataset is published daily: keep the newest indexes (the one being replaced included).
LOOKUP_INDEX_MAX_DATASETS = 2
# Season leaders offered before typing: alone in a player search, or ahead of pages and teams.
LEADER_SUGGESTIONS = 8
MIXED_LEADER_SUGGESTIONS = 5


def season_leaders(
    session: Session,
    dataset_id: str | None,
    season: str | None,
    phase: str | None,
    before_date: date | None,
    limit: int,
) -> list[str]:
    """Player IDs by points per game in the scope, the Stats table's default sort.

    Only players with at least half the scope's most games played qualify, so a short sample
    never leads early in a season. Without a season the newest admitted one is used. These are
    labelled season leaders, never "popular": there is no usage data behind them.
    """
    if dataset_id is None or limit <= 0:
        return []
    scope = [
        WorkbenchPlayerGame.dataset_id == dataset_id,
        WorkbenchPlayerGame.appearance == "appeared",
        WorkbenchPlayerGame.phase == (phase or "regular_season"),
    ]
    if season is None:
        season = session.scalar(select(func.max(WorkbenchPlayerGame.season)).where(*scope))
        if season is None:
            return []
    scope.append(WorkbenchPlayerGame.season == season)
    if before_date is not None:
        scope.append(WorkbenchPlayerGame.game_date < before_date)
    games = func.count()
    points = func.sum(WorkbenchPlayerGame.points)
    rows = session.execute(
        select(WorkbenchPlayerGame.player_id, games, points)
        .where(*scope)
        .group_by(WorkbenchPlayerGame.player_id)
    ).all()
    if not rows:
        return []
    floor = max(row[1] for row in rows) / 2
    ranked = sorted(
        (row for row in rows if row[1] >= floor),
        key=lambda row: (-(row[2] or 0) / row[1], -row[1], row[0]),
    )
    return [player_id for player_id, _, _ in ranked[:limit]]


@dataclass(frozen=True)
class PlayerAppearances:
    """A player's team-seasons in the indexed dataset, for search's team captions."""

    # (season, phase, team, last appeared date) from the game logs.
    games: tuple[tuple[str, str, str, date], ...] = ()
    # (season, phase, team) of seasons served only as totals.
    totals: tuple[tuple[str, str, str], ...] = ()


class EntityIndex(list[IndexedEntity]):
    """The searchable entities of one dataset, with what each keystroke reads (speed plan SP09).

    A list, as before, for callers that iterate it. `search` finds candidates without scoring
    every entity; `appearances` answers team captions without a database query (None when they
    could not be loaded, and the database answers instead).
    """

    def __init__(
        self,
        entities: Iterable[IndexedEntity],
        appearances: dict[str, PlayerAppearances] | None = None,
    ) -> None:
        super().__init__(entities)
        self.search = NameSearch(self)
        self.latest_player_season = latest_player_season(self)
        self.appearances = appearances


def latest_player_season(index: Iterable[IndexedEntity]) -> str | None:
    """The newest season any indexed player appeared in."""
    return max((s for e in index if e.kind == "player" for s in e.seasons[-1:]), default=None)


_index_lock = threading.RLock()
# One build at a time, outside `_index_lock`, so cached answers never wait for a build.
_build_lock = threading.Lock()
_indices_by_dataset: OrderedDict[str, EntityIndex] = OrderedDict()
_association_cache: OrderedDict[tuple[Any, ...], LookupTeamAssociation] = OrderedDict()
_response_cache: OrderedDict[tuple[Any, ...], LookupResponse] = OrderedDict()


def clear_lookup_caches() -> None:
    """Clear in-memory entity indices and query response caches (used for test isolation)."""
    with _index_lock:
        _indices_by_dataset.clear()
        _response_cache.clear()
        _association_cache.clear()


def resolve_lookup_binding(
    session: Session, release_id: str | None
) -> tuple[str | None, str | None]:
    """Resolve identity dataset through metadata only; typing never computes coverage.

    Resolve the publication pointer each time so a pointer swap invalidates scope.
    An unpublished installation can still discover identities/pages without an
    analytical team association. Explicit invalid releases never fall back.
    """
    target = release_id
    if target is None:
        pointer = session.get(PublishedSnapshot, "public")
        if pointer is None:
            return None, None
        target = pointer.snapshot_id
    binding = session.scalar(
        select(WorkbenchReleaseBinding).where(
            or_(
                WorkbenchReleaseBinding.snapshot_id == target,
                WorkbenchReleaseBinding.id == target,
            )
        )
    )
    dataset = session.get(WorkbenchDataset, binding.dataset_id if binding else target)
    if dataset is not None:
        return target, dataset.id
    snapshot = session.get(ServingSnapshot, target)
    if snapshot is not None:
        return target, snapshot.dataset_id
    archive = session.get(ArchiveDataset, target)
    if archive is not None:
        return target, archive.id
    raise HTTPException(status_code=404, detail="snapshot or dataset not found")


def _destination(
    entity: IndexedEntity,
    release_id: str | None,
    season: str | None,
    phase: str | None,
    before_date: date | None,
) -> str:
    """An entity's link in the search scope; an earlier team name opens its own last season."""
    fixed = entity.metadata.get("season")
    if entity.kind == "team" and isinstance(fixed, str):
        return build_destination_url(entity.base_destination, release_id=release_id, season=fixed)
    if entity.kind == "player" and entity.seasons and season and season not in entity.seasons:
        # A player who did not play the scope's season opens on their own latest season (the
        # player page's default), not on a season with no games (Chris Dudley from 2026-27).
        return build_destination_url(entity.base_destination, release_id=release_id)
    return build_destination_url(
        entity.base_destination,
        release_id=release_id,
        season=season,
        phase=phase,
        before_date=before_date.isoformat() if before_date else None,
    )


def build_entity_index(session: Session, dataset_id: str | None = None) -> EntityIndex:
    """Build in-memory searchable entity index from database identities, teams, and pages."""
    entities: list[IndexedEntity] = []

    # 1. Load Player Identities from WorkbenchIdentity
    player_identities = (
        session.execute(select(WorkbenchIdentity).where(WorkbenchIdentity.kind == "player"))
        .scalars()
        .all()
    )

    # 2. Load player appearance summaries (seasons, latest team, latest date). The same pass keeps
    # each player's appeared team-seasons for the team captions: the game logs are read once,
    # here (a whole-table scan, about 20 s live), never per keystroke.
    player_summaries: dict[str, dict[str, Any]] = {}
    played: dict[str, list[tuple[str, str, str, date]]] = {}
    totals_played: dict[str, list[tuple[str, str, str]]] = {}
    appearances_loaded = True
    try:
        summary_query = select(
            WorkbenchPlayerGame.player_id,
            WorkbenchPlayerGame.season,
            WorkbenchPlayerGame.phase,
            WorkbenchPlayerGame.team_id,
            WorkbenchPlayerGame.appearance,
            func.max(WorkbenchPlayerGame.game_date).label("latest_date"),
            func.count().label("games"),
        ).group_by(
            WorkbenchPlayerGame.player_id,
            WorkbenchPlayerGame.season,
            WorkbenchPlayerGame.phase,
            WorkbenchPlayerGame.team_id,
            WorkbenchPlayerGame.appearance,
        )
        if dataset_id is not None:
            summary_query = summary_query.where(WorkbenchPlayerGame.dataset_id == dataset_id)

        summary_rows = session.execute(summary_query).all()

        for pid, season, phase, team_id, appearance, latest_date, games in summary_rows:
            if appearance == "appeared":
                played.setdefault(pid, []).append((season, phase, team_id, latest_date))
            if pid not in player_summaries:
                player_summaries[pid] = {
                    "seasons": set(),
                    "latest_date": latest_date,
                    "latest_team_id": team_id,
                    "games": 0,
                }
            entry = player_summaries[pid]
            entry["seasons"].add(season)
            entry["games"] += games
            if latest_date and (
                entry["latest_date"] is None or latest_date >= entry["latest_date"]
            ):
                entry["latest_date"] = latest_date
                entry["latest_team_id"] = team_id
    except Exception:
        # Fallback if table is not accessible or dataset does not exist
        appearances_loaded = False

    # Seasons before the game logs (season totals pinned by the dataset).
    try:
        from courtlens.services.history_totals import (
            dataset_totals,
            player_team_seasons,
            season_end_date,
        )

        totals_sha, totals_seasons = dataset_totals(session, dataset_id)
        for pid, season, _phase, team_id, games in player_team_seasons(
            session, totals_sha, totals_seasons
        ):
            totals_played.setdefault(pid, []).append((season, _phase, team_id))
            entry = player_summaries.setdefault(
                pid, {"seasons": set(), "latest_date": None, "latest_team_id": None, "games": 0}
            )
            entry["seasons"].add(season)
            entry["games"] += games if _phase == "regular_season" else 0
            ended = season_end_date(season)
            if entry["latest_date"] is None or ended > entry["latest_date"]:
                entry["latest_date"] = ended
                entry["latest_team_id"] = team_id
    except Exception:
        session.rollback()
        appearances_loaded = False

    # 3. Basketball-Reference nicknames from each player's newest parsed profile
    nicknames: dict[str, list[str]] = {}
    try:
        nickname_rows = session.execute(
            select(BbrefPlayerProfile.player_id, BbrefPlayerProfile.profile["nicknames"])
            .where(BbrefPlayerProfile.player_id.in_([i.external_id for i in player_identities]))
            .order_by(BbrefPlayerProfile.observed_at, BbrefPlayerProfile.created_at)
        ).all()
        for pid, names in nickname_rows:
            # Profiles from parsers before bbref-player-v3 carry no nicknames key.
            if isinstance(names, list):
                nicknames[pid] = [str(name) for name in names]
    except Exception:
        session.rollback()

    # With appearances loaded for a dataset, a player with neither games nor season totals has no
    # page to open (unplayed signings, duplicate identities), so search leaves them out.
    hide_unplayed = dataset_id is not None and bool(player_summaries)

    for ident in player_identities:
        if hide_unplayed and ident.external_id not in player_summaries:
            continue
        raw_aliases = []
        if isinstance(ident.metadata_json, dict) and "aliases" in ident.metadata_json:
            raw_aliases = ident.metadata_json["aliases"]
        player_nicknames = {
            normalize_lookup_text(name): name for name in nicknames.get(ident.external_id, [])
        }
        player_nicknames.pop("", None)
        # "greek freak" should find "The Greek Freak" as a whole nickname, not a later word.
        for norm, name in list(player_nicknames.items()):
            if norm.startswith("the ") and len(norm) > 4:
                player_nicknames.setdefault(norm[4:], name)
        generated = generate_player_aliases(ident.display_name, [*raw_aliases, *player_nicknames])

        summary = player_summaries.get(ident.external_id, {})
        seasons = tuple(sorted(summary.get("seasons", [])))
        latest_team_id = summary.get("latest_team_id")
        latest_tricode = None
        if latest_team_id:
            team_info = get_team_info(latest_team_id)
            if team_info:
                latest_tricode = team_info.tricode

        display_norm = normalize_lookup_text(ident.display_name)
        tokens = tuple(tokenize_lookup_text(ident.display_name))
        fallback = get_portrait_fallback(ident.display_name, "player")

        entities.append(
            IndexedEntity(
                id=ident.external_id,
                kind="player",
                canonical_id=ident.canonical_id or ident.external_id,
                display_name=ident.display_name,
                display_name_norm=display_norm,
                aliases_norm=tuple(generated),
                tokens=tokens,
                subtitle=None,  # Dynamic based on requested season
                portrait_url=f"/api/workbench/players/{ident.external_id}/portrait",
                portrait_fallback=fallback,
                base_destination=f"/players/{ident.external_id}",
                seasons=seasons,
                latest_team_id=latest_team_id,
                latest_tricode=latest_tricode,
                metadata={"identity_id": ident.id, "namespace": ident.namespace},
                nicknames=player_nicknames,
                games=summary.get("games", 0),
            )
        )

    # 3. Load Teams from NBA_TEAMS domain
    for team_id, team in NBA_TEAMS.items():
        team_aliases: list[str] = [
            team.name.casefold(),
            team.tricode.casefold(),
            team.city.casefold(),
        ]
        extra = NBA_TEAM_EXTRA_ALIASES.get(team_id, [])
        for e in extra:
            e_norm = normalize_lookup_text(e)
            if e_norm and e_norm not in team_aliases:
                team_aliases.append(e_norm)

        display_norm = normalize_lookup_text(team.name)
        tokens = tuple(tokenize_lookup_text(team.name))

        entities.append(
            IndexedEntity(
                id=team.team_id,
                kind="team",
                canonical_id=team.team_id,
                display_name=team.name,
                display_name_norm=display_norm,
                aliases_norm=tuple(team_aliases),
                tokens=tokens,
                subtitle=f"NBA Team · {team.conference} {team.division}",
                portrait_url=None,
                portrait_fallback=team.tricode,
                base_destination=f"/teams/{team.team_id}",
                latest_team_id=team.team_id,
                latest_tricode=team.tricode,
                conference=team.conference,
                division=team.division,
                metadata={"tricode": team.tricode, "city": team.city},
            )
        )

    # 3b. Earlier team names (Seattle SuperSonics, Syracuse Nationals) and teams that folded
    # (Chicago Stags), each opening its last season; the season is fixed, not the search scope's.
    # Eras split only by a realignment (the Sonics' 2004-05) are one name: one entry, whole span.
    spans: dict[tuple[str, str], list[Any]] = {}
    for era in TEAM_ERAS:
        spans.setdefault((era.name, era.franchise_id or era.code), []).append(era)
    for (name, owner), group in spans.items():
        group.sort(key=lambda e: e.first_season)
        era, first_season = group[-1], group[0].first_season
        now = NBA_TEAMS.get(era.franchise_id) if era.franchise_id else None
        if now is not None and now.name == name:
            continue  # The franchise's own entry already has this name.
        era_aliases = [normalize_lookup_text(era.name), era.code.casefold()]
        entities.append(
            IndexedEntity(
                id=f"team:{owner}:{first_season}",
                kind="team",
                canonical_id=era.franchise_id or era.code,
                display_name=era.name,
                display_name_norm=normalize_lookup_text(era.name),
                aliases_norm=tuple(dict.fromkeys(a for a in era_aliases if a)),
                tokens=tuple(tokenize_lookup_text(era.name)),
                subtitle=f"{first_season} to {era.last_season} · "
                + (f"Now the {now.name}" if now else "Folded"),
                portrait_url=None,
                portrait_fallback=era.code,
                base_destination=f"/teams/{era.franchise_id or era.code}",
                latest_team_id=era.franchise_id or era.code,
                latest_tricode=era.code,
                conference=era.conference,
                division=era.division,
                metadata={"tricode": era.code, "city": era.city, "season": era.last_season},
            )
        )

    # 4. Load Static Navigation Pages
    for page in STATIC_NAVIGATION_PAGES:
        p_aliases: list[str] = []
        for a in page.get("aliases", []):
            a_norm = normalize_lookup_text(a)
            if a_norm and a_norm not in p_aliases:
                p_aliases.append(a_norm)

        display_norm = normalize_lookup_text(page["display_name"])
        tokens = tuple(tokenize_lookup_text(page["display_name"]))

        entities.append(
            IndexedEntity(
                id=page["id"],
                kind="page",
                canonical_id=page["canonical_id"],
                display_name=page["display_name"],
                display_name_norm=display_norm,
                aliases_norm=tuple(p_aliases),
                tokens=tokens,
                subtitle=page.get("subtitle"),
                portrait_url=None,
                portrait_fallback=page.get("portrait_fallback", "NAV"),
                base_destination=page["base_destination"],
                metadata={"canonical_id": page["canonical_id"]},
            )
        )

    appearances = None
    if appearances_loaded:
        appearances = {
            pid: PlayerAppearances(
                games=tuple(played.get(pid, ())), totals=tuple(totals_played.get(pid, ()))
            )
            for pid in played.keys() | totals_played.keys()
        }
    return EntityIndex(entities, appearances)


def _match_tier(entity: IndexedEntity, basis: MatchBasis, term: str | None) -> int:
    """Rank tier: an exact full name (or multi-word alias) outranks a word or prefix match.

    Within a tier, prominence decides, so "vic" lists Victor Wembanyama (nickname "Vic")
    before Vic Law (first name) and both before players who merely contain "vic" or have it
    later in a nickname.
    """
    if basis == "exact" and (term is None or term == entity.display_name or " " in term):
        return 0
    if basis == "token_prefix" and term in entity.nicknames:
        # A later word of a nickname ("Maple Jordan") is no stronger than a substring.
        return 2
    if basis in {"exact", "prefix", "token_prefix"}:
        return 1
    return 2 if basis == "substring" else 3


def get_or_build_entity_index(
    session: Session, dataset_id: str | None = None
) -> list[IndexedEntity]:
    """Retrieve thread-safe cached entity index or build from database.

    Builds run one at a time under their own lock: a request for an index being built waits
    for it, and a cached answer (`_index_lock`) never does.
    """
    cache_key = dataset_id or "default"
    with _index_lock:
        index = _indices_by_dataset.get(cache_key)
        if index is not None:
            _indices_by_dataset.move_to_end(cache_key)
            return index
    with _build_lock:
        with _index_lock:
            index = _indices_by_dataset.get(cache_key)
        if index is None:
            index = build_entity_index(session, dataset_id=dataset_id)
            with _index_lock:
                _indices_by_dataset[cache_key] = index
                while len(_indices_by_dataset) > LOOKUP_INDEX_MAX_DATASETS:
                    _indices_by_dataset.popitem(last=False)
        return index


def player_page_ids(index: Iterable[IndexedEntity]) -> list[str]:
    """Canonical ids of the players who played in the indexed dataset, each once.

    A player without a played season has no page to open, and a duplicate identity shares its
    canonical player's page, so neither adds an id.
    """
    return sorted({e.canonical_id for e in index if e.kind == "player" and e.seasons})


def indexed_team_associations(
    appearances: dict[str, PlayerAppearances],
    season: str | None,
    phase: str | None,
    player_ids: list[str],
) -> dict[str, LookupTeamAssociation]:
    """`scoped_team_associations` without a cutoff, read from the index (speed plan SP09).

    The same rules and the same answers, with no query: game logs first, and a player with none
    in the scope falls back to the seasons served as totals, each standing at its season's end.
    A scoped answer lists every team in the scope; an unscoped one, the teams tied on the last
    observed date.
    """
    from courtlens.services.history_totals import season_end_date

    def in_scope(row_season: str, row_phase: str) -> bool:
        return (season is None or row_season == season) and (phase is None or row_phase == phase)

    scoped = season is not None or phase is not None
    basis: Literal["selected_scope", "last_observed"] = (
        "selected_scope" if scoped else "last_observed"
    )
    result: dict[str, LookupTeamAssociation] = {}
    for player_id in player_ids:
        player = appearances.get(player_id, PlayerAppearances())
        latest_by_team: dict[str, date] = {}
        for row_season, row_phase, team, day in player.games:
            if in_scope(row_season, row_phase) and day > latest_by_team.get(team, date.min):
                latest_by_team[team] = day
        from_totals = not latest_by_team
        if from_totals:
            for row_season, row_phase, team in player.totals:
                ended = season_end_date(row_season)
                if in_scope(row_season, row_phase) and ended > latest_by_team.get(team, date.min):
                    latest_by_team[team] = ended
        if not latest_by_team:
            result[player_id] = LookupTeamAssociation(basis=basis, season=season, phase=phase)
            continue
        latest = max(latest_by_team.values())
        result[player_id] = LookupTeamAssociation(
            basis=basis,
            teams=sorted(
                {
                    resolve_team_tricode(team)
                    for team, day in latest_by_team.items()
                    if scoped or day == latest
                }
            ),
            observed_through=None if from_totals else latest,
            last_season=f"{latest.year - 1}-{latest.year % 100:02d}" if from_totals else None,
            season=season,
            phase=phase,
        )
    return result


def scoped_team_associations(
    session: Session,
    dataset_id: str | None,
    season: str | None,
    phase: str | None,
    before_date: date | None,
    player_ids: list[str],
    window: str = "season",
) -> dict[str, LookupTeamAssociation]:
    """Cache observed associations per entity and immutable scope; query at most 20 players.

    Scoped results include every represented team. Unscoped results include all teams
    tied on the last observed appearance date, without claiming a current roster.
    Unknown/historical abbreviations remain literal; no franchise migration is inferred.
    """
    if dataset_id is None:
        return {}
    scope = (dataset_id, season, phase, before_date, window)
    with _index_lock:
        result = {}
        for player_id in player_ids:
            key = (*scope, player_id)
            if key in _association_cache:
                _association_cache.move_to_end(key)
                result[player_id] = _association_cache[key]
        missing = [player_id for player_id in player_ids if player_id not in result]
        if not missing:
            return result
        query = select(
            WorkbenchPlayerGame.player_id,
            WorkbenchPlayerGame.team_id,
            func.max(WorkbenchPlayerGame.game_date),
        ).where(
            WorkbenchPlayerGame.appearance == "appeared",
            WorkbenchPlayerGame.player_id.in_(missing),
        )
        if dataset_id is not None:
            query = query.where(WorkbenchPlayerGame.dataset_id == dataset_id)
        if season is not None:
            query = query.where(WorkbenchPlayerGame.season == season)
        if phase is not None:
            query = query.where(WorkbenchPlayerGame.phase == phase)
        if before_date is not None:
            query = query.where(WorkbenchPlayerGame.game_date < before_date)
        if window in ("last_5", "last_10"):
            # Bounded comparison identity follows the same appearance ordering.
            conditions = query.whereclause
            assert conditions is not None
            ranked = (
                select(
                    WorkbenchPlayerGame.player_id,
                    WorkbenchPlayerGame.team_id,
                    WorkbenchPlayerGame.game_date,
                    func.row_number()
                    .over(
                        partition_by=WorkbenchPlayerGame.player_id,
                        order_by=(
                            WorkbenchPlayerGame.game_date.desc(),
                            WorkbenchPlayerGame.game_id.desc(),
                        ),
                    )
                    .label("appearance_rank"),
                )
                .where(conditions)
                .subquery()
            )
            query = (
                select(
                    ranked.c.player_id,
                    ranked.c.team_id,
                    func.max(ranked.c.game_date),
                )
                .where(ranked.c.appearance_rank <= (5 if window == "last_5" else 10))
                .group_by(
                    ranked.c.player_id,
                    ranked.c.team_id,
                )
            )
        else:
            query = query.group_by(WorkbenchPlayerGame.player_id, WorkbenchPlayerGame.team_id)
        scoped = any(value is not None for value in (season, phase, before_date))
        grouped: dict[str, list[tuple[str, date]]] = {}
        for player_id, team_id, latest in session.execute(query).all():
            grouped.setdefault(player_id, []).append((team_id, latest))
        # Seasons served as totals (before 1983-84) stand at their season end, whole seasons only.
        unseen = [player_id for player_id in missing if player_id not in grouped]
        totals_dates: set[date] = set()
        if unseen and window == "season":
            from courtlens.services.history_totals import (
                dataset_totals,
                player_team_seasons,
                season_end_date,
            )

            totals_sha, totals_seasons = dataset_totals(session, dataset_id)
            in_scope = [s for s in totals_seasons if season is None or s == season]
            for player_id, totals_season, _, team_id, _ in player_team_seasons(
                session, totals_sha, in_scope, player_ids=unseen, phase=phase
            ):
                ended = season_end_date(totals_season)
                if before_date is None or ended < before_date:
                    grouped.setdefault(player_id, []).append((team_id, ended))
                    totals_dates.add(ended)
        for player_id in missing:
            rows = grouped.get(player_id, [])
            if not rows:
                result[player_id] = LookupTeamAssociation(
                    basis="selected_scope" if scoped else "last_observed",
                    season=season,
                    phase=phase,
                    before_date=before_date,
                )
                continue
            latest = max(day for _, day in rows)
            teams = sorted(
                {resolve_team_tricode(team) for team, day in rows if scoped or day == latest}
            )
            from_totals = latest in totals_dates
            result[player_id] = LookupTeamAssociation(
                basis="selected_scope" if scoped else "last_observed",
                teams=teams,
                observed_through=None if from_totals else latest,
                last_season=f"{latest.year - 1}-{latest.year % 100:02d}" if from_totals else None,
                season=season,
                phase=phase,
                before_date=before_date,
            )
        for player_id in missing:
            if len(_association_cache) >= LOOKUP_CACHE_MAX_ENTRIES:
                _association_cache.popitem(last=False)
            _association_cache[(*scope, player_id)] = result[player_id]
        return result


def lookup_entities(
    session: Session,
    query: str = "",
    release_id: str | None = None,
    dataset_id: str | None = None,
    season: str | None = None,
    phase: str | None = None,
    before_date: date | None = None,
    kinds: list[str] | None = None,
    limit: int = 10,
) -> LookupResponse:
    """Execute bounded entity discovery search and return ranked, normalized lookup items."""
    t0 = time.perf_counter()

    clamped_limit = min(max(1, limit), 20)
    allowed_kinds = set(kinds) if kinds else {"player", "team", "page"}

    norm_q = normalize_lookup_text(query)
    q_tokens = tokenize_lookup_text(query)

    cache_key = (
        LOOKUP_CATALOG_VERSION,
        dataset_id,
        release_id,
        season,
        phase,
        before_date,
        tuple(sorted(allowed_kinds)),
        norm_q,
        clamped_limit,
    )

    with _index_lock:
        cached = _response_cache.get(cache_key)
        if cached is not None:
            # Recompute latency for accurate measurement
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)
            return cached.model_copy(update={"latency_ms": elapsed_ms})

    index = get_or_build_entity_index(session, dataset_id=dataset_id)

    items: list[LookupItem] = []
    total_matches = 0

    # 1. Empty query -> Navigation suggestions
    if not norm_q:
        # Players have no order of their own before typing, so the scope's season leaders lead
        # (row 3, 64); pages and teams follow when the search allows them.
        if "player" in allowed_kinds:
            players = {e.canonical_id: e for e in index if e.kind == "player"}
            wanted = min(
                clamped_limit,
                LEADER_SUGGESTIONS if allowed_kinds == {"player"} else MIXED_LEADER_SUGGESTIONS,
            )
            for player_id in season_leaders(
                session, dataset_id, season, phase, before_date, wanted
            ):
                entity = players.get(player_id)
                if entity is None:
                    continue
                items.append(
                    LookupItem(
                        id=entity.id,
                        kind="player",
                        canonical_id=entity.canonical_id,
                        display_name=entity.display_name,
                        subtitle=entity.latest_tricode,
                        match_basis="leader",
                        match_score=0.0,
                        matched_alias=None,
                        # Nicknames help only once typed; untyped suggestions stay plain.
                        nicknames=[],
                        portrait_url=entity.portrait_url,
                        portrait_fallback=entity.portrait_fallback,
                        availability=LookupAvailability(
                            has_current_season=True,
                            status="available",
                            seasons=list(entity.seasons),
                            latest_team_id=entity.latest_team_id,
                            latest_tricode=entity.latest_tricode,
                            conference=entity.conference,
                            division=entity.division,
                        ),
                        destination_url=_destination(
                            entity, release_id, season, phase, before_date
                        ),
                        metadata=entity.metadata,
                    )
                )
        suggestion_entities = [e for e in index if e.kind in allowed_kinds and e.kind != "player"]
        # Prefer pages and prominent entities for empty suggestions
        suggestion_entities.sort(
            key=lambda e: 0 if e.kind == "page" else 1 if e.kind == "team" else 2
        )
        for entity in suggestion_entities[: max(0, clamped_limit - len(items))]:
            items.append(
                LookupItem(
                    id=entity.id,
                    kind=entity.kind,
                    canonical_id=entity.canonical_id,
                    display_name=entity.display_name,
                    subtitle=(
                        entity.subtitle
                        or (
                            f"{entity.latest_tricode or 'NBA'} · Player"
                            if entity.kind == "player"
                            else None
                        )
                    ),
                    match_basis="suggestion",
                    match_score=0.0,
                    matched_alias=None,
                    portrait_url=entity.portrait_url,
                    portrait_fallback=entity.portrait_fallback,
                    availability=LookupAvailability(
                        has_current_season=True,
                        status="available",
                        seasons=list(entity.seasons),
                        latest_team_id=entity.latest_team_id,
                        latest_tricode=entity.latest_tricode,
                        conference=entity.conference,
                        division=entity.division,
                    ),
                    destination_url=_destination(entity, release_id, season, phase, before_date),
                    metadata=entity.metadata,
                )
            )
        total_matches = len(items)

    # 2. Non-empty query -> Search and rank candidates
    else:
        scored_candidates: list[tuple[float, int, IndexedEntity, MatchBasis, str | None]] = []
        kind_rank_map = {"player": 1, "team": 2, "page": 3}

        # Only the entities the query can match are scored (SP09); the result is the same.
        search = index.search if isinstance(index, EntityIndex) else NameSearch(index)
        for position in search.candidates(norm_q):
            entity = index[position]
            if entity.kind not in allowed_kinds:
                continue

            match_res = score_entity_match(entity, norm_q, q_tokens)
            if match_res is not None:
                match_basis, match_score, matched_term = match_res
                k_rank = kind_rank_map.get(entity.kind, 4)
                scored_candidates.append((match_score, k_rank, entity, match_basis, matched_term))

        # Players in the scope's season (or the newest indexed season) come first within a tier.
        current_season = season or (
            index.latest_player_season
            if isinstance(index, EntityIndex)
            else latest_player_season(index)
        )

        # Stable deterministic ordering:
        # 1. match tier (full name, then name/nickname word or prefix, substring, typo)
        # 2. players in the current season, then most observed games
        # 3. match_score DESC
        # 4. kind priority (player > team > page)
        # 5. display_name ASC, id ASC
        scored_candidates.sort(
            key=lambda item: (
                _match_tier(item[2], item[3], item[4]),
                current_season not in item[2].seasons,
                -item[2].games,
                -item[0],
                item[1],
                item[2].display_name_norm,
                item[2].id,
            )
        )

        total_matches = len(scored_candidates)

        for match_score, _, entity, match_basis, matched_term in scored_candidates[:clamped_limit]:
            # Evaluate availability in requested season
            sub: str | None = None
            if entity.kind == "player":
                if not entity.seasons:
                    has_current = False
                    status = "no_current_games"
                    sub = "Rookie / No observed games"
                elif season is not None and season not in entity.seasons:
                    has_current = False
                    status = "no_current_games"
                    sub = f"{entity.latest_tricode or 'NBA'} · No appearances in {season}"
                else:
                    has_current = True
                    status = "available"
                    seasons_str = (
                        f"{entity.seasons[0]}-{entity.seasons[-1]}"
                        if len(entity.seasons) > 1
                        else entity.seasons[0]
                    )
                    sub = f"{entity.latest_tricode or 'NBA'} · Active ({seasons_str})"
            else:
                has_current = True
                status = "available"
                sub = entity.subtitle

            matched_nickname = entity.nicknames.get(matched_term or "")
            # "The Greek Freak" is indexed twice (with and without "The"); list it once.
            nicknames = list(dict.fromkeys(entity.nicknames.values()))
            if matched_nickname:
                nicknames = [matched_nickname, *(n for n in nicknames if n != matched_nickname)]
            items.append(
                LookupItem(
                    id=entity.id,
                    kind=entity.kind,
                    canonical_id=entity.canonical_id,
                    display_name=entity.display_name,
                    subtitle=sub,
                    match_basis=match_basis,
                    match_score=round(match_score, 4),
                    matched_alias=matched_nickname,
                    nicknames=nicknames,
                    portrait_url=entity.portrait_url,
                    portrait_fallback=entity.portrait_fallback,
                    availability=LookupAvailability(
                        has_current_season=has_current,
                        status=status,
                        seasons=list(entity.seasons),
                        latest_team_id=entity.latest_team_id,
                        latest_tricode=entity.latest_tricode,
                        conference=entity.conference,
                        division=entity.division,
                    ),
                    destination_url=_destination(entity, release_id, season, phase, before_date),
                    metadata=entity.metadata,
                )
            )

    if any(item.kind == "player" for item in items):
        player_ids = [item.id for item in items if item.kind == "player"]
        appearances = index.appearances if isinstance(index, EntityIndex) else None
        if dataset_id is not None and before_date is None and appearances is not None:
            # Whole seasons only: a cutoff inside a season still asks the database.
            associations = indexed_team_associations(appearances, season, phase, player_ids)
        else:
            associations = scoped_team_associations(
                session, dataset_id, season, phase, before_date, player_ids
            )
        scoped = any(value is not None for value in (season, phase, before_date))
        for item in items:
            if item.kind != "player":
                continue
            association = associations.get(item.id) or LookupTeamAssociation(
                basis="selected_scope" if scoped else "last_observed",
                season=season,
                phase=phase,
                before_date=before_date,
            )
            item.team_association = association
            label = ", ".join(association.teams)
            item.subtitle = (
                f"{label} · Observed in selected scope"
                if scoped and label
                else f"{label} · Last season {association.last_season}"
                if label and association.last_season
                else f"{label} · Last observed {association.observed_through}"
                if label
                else "No observed appearances in selected scope"
                if scoped
                else "No observed appearances"
            )
            item.availability.has_current_season = bool(association.teams)
            item.availability.status = "available" if association.teams else "no_current_games"

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)

    response = LookupResponse(
        query=QueryNormalizationInfo(
            raw=query,
            normalized=norm_q,
            tokens=q_tokens,
            version=LOOKUP_NORMALIZATION_VERSION,
        ),
        catalog_version=LOOKUP_CATALOG_VERSION,
        release_id=release_id,
        season=season,
        total_matches=total_matches,
        items=items,
        latency_ms=elapsed_ms,
    )

    with _index_lock:
        if len(_response_cache) >= LOOKUP_CACHE_MAX_ENTRIES:
            _response_cache.popitem(last=False)
        _response_cache[cache_key] = response

    return response
