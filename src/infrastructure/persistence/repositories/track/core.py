"""Core track repository implementation for basic track operations."""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final, Literal, NamedTuple, cast
from uuid import UUID, uuid7

from attrs import evolve
from sqlalchemy import (
    ColumnElement,
    DateTime,
    Integer,
    Select,
    String,
    and_,
    bindparam,
    cast as sa_cast,
    column as sa_column,
    delete,
    func,
    or_,
    select,
    text,
    update,
    values as sa_values,
)
from sqlalchemy.dialects.postgresql import (
    ARRAY,
    UUID as PGUUID,
    insert as pg_insert,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.interfaces import ORMOption
from sqlalchemy.orm.util import identity_key

from src.config import get_logger
from src.domain.entities import Track
from src.domain.entities.preference import PREFERENCE_ORDER, TURNED_DOWN
from src.domain.entities.sourced_metadata import SOURCE_PRIORITY
from src.domain.entities.track_mapping import SupersessionReason
from src.domain.exceptions import (
    DomainError,
    OptimisticLockError,
    TrackStillReferencedError,
)
from src.domain.matching import normalize_for_comparison, strip_parentheticals
from src.domain.matching.artist_equivalence import (
    EMPTY_EQUIVALENCE,
    ArtistEquivalence,
)
from src.domain.repositories.errors import (
    IdentityKeyClaimedError,
    postgres_sqlstate,
)
from src.domain.repositories.resolution import SupersessionEdge
from src.domain.repositories.track import (
    DEFAULT_LIBRARY_SCOPE,
    DEFAULT_TRACK_SORT,
    NO_PLAY_FILTERS,
    TRACK_SORTS,
    LibraryScope,
    PlayFilters,
    TrackFacets,
    TrackListingPage,
    TrackSortBy,
)
from src.infrastructure.persistence.database.live_rows import (
    INCLUDE_SUPERSEDED,
    expire_mapping_identity,
    live_only,
)
from src.infrastructure.persistence.database.models import (
    DBTrack,
    DBTrackArtist,
    DBTrackMapping,
    DBTrackPreference,
    DBTrackTag,
)
from src.infrastructure.persistence.repositories._shared.artist_groups import (
    shown_with,
)
from src.infrastructure.persistence.repositories._shared.connector_tracks import (
    build_canonical_track_row,
)
from src.infrastructure.persistence.repositories._shared.credits import (
    write_canonical_credits,
)
from src.infrastructure.persistence.repositories._shared.values import (
    batch_table,
    in_batch,
    insert_rows,
)
from src.infrastructure.persistence.repositories.base_repo import (
    BaseRepository,
    rows_affected,
)
from src.infrastructure.persistence.repositories.repo_decorator import db_operation
from src.infrastructure.persistence.repositories.track.ingest_lock import (
    acquire_user_track_ingest_lock,
)
from src.infrastructure.persistence.repositories.track.library import (
    library_conditions,
)
from src.infrastructure.persistence.repositories.track.mapper import (
    CREDIT_LOADER,
    TrackMapper,
)

logger = get_logger(__name__)

# The supersession reason a merge writes: the retired mapping pointed at a
# duplicate canonical, not at a wrong connector track.
_CONFLATION: SupersessionReason = "conflation"


# The one user-scoped unique key a canonical carries. It is backed by
# ``uq_tracks_user_isrc``, so a batch insert has to know which ISRCs are
# already claimed before it can call its rows new. Every other external
# identifier lives in ``track_mappings`` and constrains nothing here.
_IDENTITY_COLUMNS: Final[tuple[str, ...]] = ("isrc",)


def _identity_keys(values: Mapping[str, object]) -> set[tuple[str, str, str]]:
    """The (column, user, value) identity keys one track row would claim."""
    user_id = cast("str", values["user_id"])
    return {
        (name, user_id, value)
        for name in _IDENTITY_COLUMNS
        if isinstance(value := values.get(name), str) and value
    }


def build_title_artist_probe(
    variants: list[tuple[str, str]], *, user_id: str
) -> Select[DBTrack]:
    """Canonical-reuse lookup: join ``tracks`` against a probe of title variants.

    ``variants`` are ``(normalized title variant, normalized artist)`` rows,
    already deduplicated. Both arrays travel as a single bind parameter each,
    so the statement text is identical at any batch size — one plan-cache
    entry, one ``pg_stat_statements`` row — and the planner gets join
    statistics from both sides rather than estimating a large disjunction.

    Module-level so the plan can be asserted on without going through a
    session.
    """
    zipped = func.unnest(
        bindparam("probe_titles", value=[t for t, _ in variants], type_=ARRAY(String)),
        bindparam("probe_artists", value=[a for _, a in variants], type_=ARRAY(String)),
    )
    # render_derived, not table_valued alone: PostgreSQL needs the derived
    # column list to name the two unnested arrays.
    probe = zipped.table_valued("title_variant", "artist_normalized").render_derived(
        name="probe"
    )

    return (
        select(DBTrack)
        .join_from(
            probe,
            DBTrack,
            and_(
                # Kept alongside RLS: a bind parameter the planner costs
                # properly and can drive the index prefix, and the only
                # tenancy guarantee under a BYPASSRLS role.
                DBTrack.user_id == user_id,
                DBTrack.artist_normalized == probe.c.artist_normalized,
                or_(
                    DBTrack.title_normalized == probe.c.title_variant,
                    DBTrack.title_stripped == probe.c.title_variant,
                ),
            ),
        )
        # A join yields a track once per matching probe row; the OR form it
        # replaced yielded it once. Without this the duplicate could be claimed
        # by a second pair, changing which pair a track resolves to.
        .distinct(DBTrack.id)
        .order_by(DBTrack.id.asc())
    )


def _empty_facets() -> TrackFacets:
    """Zero-valued facets for the total=0 early-exit path."""
    return TrackFacets(preference={}, connector={})


def _sql_case[K: str](values: Mapping[K, int], column: str) -> str:
    """Build a SQL CASE expression from a Python {string_key: int} mapping.

    Used to generate source-priority and preference-order ranking expressions
    from the domain constants so the merge CTE stays in sync with Python.
    """
    whens = " ".join(f"WHEN '{k}' THEN {v}" for k, v in values.items())
    return f"CASE {column} {whens} ELSE 0 END"


# SQL rank expressions derived from the domain's SOURCE_PRIORITY / PREFERENCE_ORDER.
# Used in the preference-merge CTE. A merge compares two stored preferences and
# none is a new choice, so it ranks by source, then state, and does not apply the
# rule of ``resolve_preference_change`` that a manual change always wins.
_LOSER_SOURCE_RANK = _sql_case(SOURCE_PRIORITY, "pc.loser_source")
_WINNER_SOURCE_RANK = _sql_case(SOURCE_PRIORITY, "pc.winner_source")
_LOSER_STATE_RANK = _sql_case(PREFERENCE_ORDER, "pc.loser_state")
_WINNER_STATE_RANK = _sql_case(PREFERENCE_ORDER, "pc.winner_state")


# Template with placeholder tokens that are substituted below at import time
# with the rank expressions derived from domain constants. Using a plain
# string + ``.replace()`` (rather than f-string) keeps the template auditable
# and avoids triggering SQL-injection lint heuristics, since there is no
# runtime interpolation.
_MOVE_REFERENCES_TEMPLATE = """
WITH filled_album AS (
    -- An album belongs to one user, so a merge across users leaves it behind.
    UPDATE tracks winner SET album_id = loser.album_id, updated_at = :now
    FROM tracks loser
    WHERE winner.id = :to_id
      AND loser.id = :from_id
      AND winner.album_id IS NULL
      AND loser.album_id IS NOT NULL
      AND loser.user_id = winner.user_id
),
moved_playlist_tracks AS (
    UPDATE playlist_tracks SET track_id = :to_id, updated_at = :now
    WHERE track_id = :from_id
    RETURNING id
),
moved_plays AS (
    UPDATE track_plays SET track_id = :to_id, updated_at = :now
    WHERE track_id = :from_id
    RETURNING id
),
-- The ledger observations the canonical plays above are a projection of.
-- v0.10.0 made canonical history a replayable projection of this table, so a
-- row lost here is the one loss a rebuild cannot repair.
--
-- No conflict arm, because a collision is unreachable:
-- ``uq_connector_plays_deduplication`` is (user_id, connector_name,
-- connector_track_identifier, played_at, ms_played) NULLS NOT DISTINCT, and
-- ``resolved_track_id`` appears in no unique key. This UPDATE therefore
-- changes no key column, and the table already held at most one row per key
-- whichever track it resolved to — the winner cannot be holding a twin.
--
-- ``resolved_at`` is deliberately untouched. It records when the resolution
-- decision was made; a merge revises *what* the row resolved to, not when.
-- Restamping it would date every observation's reconciliation to the merge.
--
-- Unscoped by tenant, like every arm here. The policies already limit it to
-- the merging user's rows, and a row that they hide makes the delete that
-- follows fail (migration 065) instead of taking the row.
moved_connector_plays AS (
    UPDATE connector_plays SET resolved_track_id = :to_id, updated_at = :now
    WHERE resolved_track_id = :from_id
    RETURNING id
),
-- Both tracks have a row for the same service and user: the winner keeps its row,
-- the loser's row goes. The next export takes the like back only if the user asked
-- that of both, and knows the rating before that only if it is the same for both.
-- A like that is there counts more than one that mixd took back.
like_conflicts AS (
    SELECT loser.id AS loser_id, winner.id AS winner_id,
           loser.liked_at AS loser_liked_at,
           loser.removal_asked_at AS loser_asked_at,
           loser.rating_before AS loser_rating_before,
           loser.taken_back_at AS loser_taken_back_at
    FROM track_likes loser
    JOIN track_likes winner
      ON loser.service = winner.service AND loser.user_id = winner.user_id
    WHERE loser.track_id = :from_id AND winner.track_id = :to_id
),
kept_conflict_likes AS (
    UPDATE track_likes winner
    SET liked_at = CASE
            WHEN winner.taken_back_at IS NOT NULL AND loser_taken_back_at IS NULL
            THEN loser_liked_at ELSE COALESCE(winner.liked_at, loser_liked_at)
        END,
        removal_asked_at = CASE
            WHEN loser_taken_back_at IS NULL
             AND (winner.taken_back_at IS NOT NULL OR loser_asked_at IS NULL)
            THEN loser_asked_at
            WHEN winner.taken_back_at IS NOT NULL
            THEN GREATEST(winner.removal_asked_at, loser_asked_at)
            ELSE winner.removal_asked_at
        END,
        rating_before = CASE
            WHEN winner.taken_back_at IS NOT NULL AND loser_taken_back_at IS NULL
            THEN loser_rating_before
            WHEN loser_taken_back_at IS NULL
             AND loser_rating_before IS DISTINCT FROM winner.rating_before
            THEN NULL ELSE winner.rating_before
        END,
        taken_back_at = CASE
            WHEN winner.taken_back_at IS NULL OR loser_taken_back_at IS NULL
            THEN NULL ELSE GREATEST(winner.taken_back_at, loser_taken_back_at)
        END
    FROM like_conflicts
    WHERE winner.id = winner_id
    RETURNING winner.id
),
-- Delete all conflicting loser likes
deleted_conflict_likes AS (
    DELETE FROM track_likes
    WHERE id IN (SELECT loser_id FROM like_conflicts)
    RETURNING id
),
-- Move non-conflicting likes (explicitly exclude conflict IDs because CTE
-- snapshot semantics mean the DELETE above hasn't removed them from this
-- CTE's view of the table)
moved_likes AS (
    UPDATE track_likes
    SET track_id = :to_id, updated_at = :now
    WHERE track_id = :from_id
      AND id NOT IN (SELECT loser_id FROM like_conflicts)
    RETURNING id
),
-- Find preferences where both tracks have a row for the same user
preference_conflicts AS (
    SELECT
        loser.id AS loser_id,
        winner.id AS winner_id,
        loser.state AS loser_state,
        loser.source AS loser_source,
        loser.preferred_at AS loser_preferred_at,
        winner.state AS winner_state,
        winner.source AS winner_source
    FROM track_preferences loser
    JOIN track_preferences winner ON loser.user_id = winner.user_id
    WHERE loser.track_id = :from_id AND winner.track_id = :to_id
),
-- Copy loser's values into winner when loser wins the priority comparison:
--   source_priority(loser) > source_priority(winner) OR
--   (same source AND preference_order(loser) > preference_order(winner))
updated_winner_prefs AS (
    UPDATE track_preferences tp
    SET
        state = pc.loser_state,
        source = pc.loser_source,
        preferred_at = pc.loser_preferred_at,
        updated_at = :now
    FROM preference_conflicts pc
    WHERE tp.id = pc.winner_id
      AND (
          (__LOSER_SOURCE_RANK__) > (__WINNER_SOURCE_RANK__)
          OR (
              pc.loser_source = pc.winner_source
              AND (__LOSER_STATE_RANK__) > (__WINNER_STATE_RANK__)
          )
      )
    RETURNING tp.id
),
-- Delete all conflicting loser preferences (either winner kept its own
-- or winner was updated to loser's values — either way, loser row goes)
deleted_conflict_prefs AS (
    DELETE FROM track_preferences
    WHERE id IN (SELECT loser_id FROM preference_conflicts)
    RETURNING id
),
-- Move non-conflicting preferences (loser has row, winner doesn't for that user)
moved_prefs AS (
    UPDATE track_preferences
    SET track_id = :to_id, updated_at = :now
    WHERE track_id = :from_id
      AND id NOT IN (SELECT loser_id FROM preference_conflicts)
    RETURNING id
),
-- Move all preference events to winner (append-only — no conflict resolution)
moved_preference_events AS (
    UPDATE track_preference_events
    SET track_id = :to_id, updated_at = :now
    WHERE track_id = :from_id
    RETURNING id
),
-- A tag on both tracks for the same user: the winner keeps its row
tag_conflicts AS (
    SELECT loser.id AS loser_id
    FROM track_tags loser
    JOIN track_tags winner
      ON loser.tag = winner.tag AND loser.user_id = winner.user_id
    WHERE loser.track_id = :from_id AND winner.track_id = :to_id
),
deleted_conflict_tags AS (
    DELETE FROM track_tags
    WHERE id IN (SELECT loser_id FROM tag_conflicts)
    RETURNING id
),
moved_tags AS (
    UPDATE track_tags
    SET track_id = :to_id, updated_at = :now
    WHERE track_id = :from_id
      AND id NOT IN (SELECT loser_id FROM tag_conflicts)
    RETURNING id
),
moved_tag_events AS (
    UPDATE track_tag_events
    SET track_id = :to_id, updated_at = :now
    WHERE track_id = :from_id
    RETURNING id
),
-- A playlist rule handles a song once. Without its row the winner would look new
-- to the rule, and get back a rating or tag that the user has changed since. Where
-- the rule handled both, the later date counts. A row without a date stands for all
-- that was added before the rule handled it.
joined_rule_members AS (
    UPDATE playlist_assignment_members winner
    SET added_at = GREATEST(
            COALESCE(winner.added_at, winner.synced_at),
            COALESCE(loser.added_at, loser.synced_at)
        ),
        synced_at = GREATEST(winner.synced_at, loser.synced_at),
        updated_at = :now
    FROM playlist_assignment_members loser
    WHERE loser.assignment_id = winner.assignment_id
      AND loser.track_id = :from_id AND winner.track_id = :to_id
    RETURNING loser.id AS loser_id
),
moved_rule_members AS (
    UPDATE playlist_assignment_members
    SET track_id = :to_id, updated_at = :now
    WHERE track_id = :from_id
      AND id NOT IN (SELECT loser_id FROM joined_rule_members)
    RETURNING id
)
SELECT
    (SELECT count(*) FROM moved_playlist_tracks) AS playlist_tracks_moved,
    (SELECT count(*) FROM moved_plays) AS plays_moved,
    (SELECT count(*) FROM moved_connector_plays) AS connector_plays_moved,
    (SELECT count(*) FROM deleted_conflict_likes) AS like_conflicts_resolved,
    (SELECT count(*) FROM moved_likes) AS likes_moved,
    (SELECT count(*) FROM deleted_conflict_prefs) AS pref_conflicts_resolved,
    (SELECT count(*) FROM moved_prefs) AS prefs_moved,
    (SELECT count(*) FROM moved_preference_events) AS preference_events_moved,
    (SELECT count(*) FROM deleted_conflict_tags) AS tag_conflicts_resolved,
    (SELECT count(*) FROM moved_tags) AS tags_moved,
    (SELECT count(*) FROM moved_tag_events) AS tag_events_moved,
    (SELECT count(*) FROM moved_rule_members) AS rule_members_moved
"""


_MOVE_REFERENCES_SQL = (
    _MOVE_REFERENCES_TEMPLATE
    .replace("__LOSER_SOURCE_RANK__", _LOSER_SOURCE_RANK)
    .replace("__WINNER_SOURCE_RANK__", _WINNER_SOURCE_RANK)
    .replace("__LOSER_STATE_RANK__", _LOSER_STATE_RANK)
    .replace("__WINNER_STATE_RANK__", _WINNER_STATE_RANK)
)


# A later setting could wake a mark that rests under a better rating.
_REST_MARKS_AFTER_MERGE_SQL = """
UPDATE track_likes SET removal_asked_at = NULL
WHERE track_id = :to_id
  AND removal_asked_at IS NOT NULL
  AND taken_back_at IS NULL
  AND NOT EXISTS (
      SELECT FROM track_preferences rated
      WHERE rated.track_id = track_likes.track_id
        AND rated.user_id = track_likes.user_id
        AND rated.source = 'manual'
        AND rated.state = ANY(:turned_down)
  )
"""


# Typed row shapes for the single-row aggregate SELECTs that terminate the
# raw-SQL merge CTEs below. Field order mirrors the SQL SELECT aliases.


class _MoveReferenceCounts(NamedTuple):
    """Final SELECT of ``_MOVE_REFERENCES_SQL``."""

    playlist_tracks_moved: int
    plays_moved: int
    connector_plays_moved: int
    like_conflicts_resolved: int
    likes_moved: int
    pref_conflicts_resolved: int
    prefs_moved: int
    preference_events_moved: int
    tag_conflicts_resolved: int
    tags_moved: int
    tag_events_moved: int
    rule_members_moved: int


class _MergeMappingRow(NamedTuple):
    """One row of the ``merge_mappings_to_track`` CTE chain's tagged output.

    The chain returns rows rather than a count tuple because one of its arms
    produces edges the caller must record as events, and a CTE chain gets
    exactly one final SELECT to say everything in.
    """

    kind: str
    mapping_id: UUID
    successor_id: UUID | None
    user_id: str | None
    connector_name: str | None


class _MergeMetricCounts(NamedTuple):
    """Final SELECT of the ``merge_metrics_to_track`` CTE chain."""

    conflicts_resolved: int
    metrics_moved: int


# PostgreSQL 17 reports a RESTRICT refusal as foreign_key_violation, 18 as
# restrict_violation.
_STILL_REFERENCED_SQLSTATES: Final = frozenset({"23503", "23001"})


class MappingHistoryLossError(DomainError):
    """Raised when deleting a track would take mapping history with it.

    Mappings have been append-only since migration 044. A retired row is not
    spare data: it is the artifact a ``superseded`` event names, and
    ``resolution_events`` is keyed by value with no FK, so the log outlives a
    delete that takes the row it describes. Production hit exactly that — an
    event recording a superseding mapping id that no longer resolves.

    ``track_mappings.track_id`` was ``ON DELETE CASCADE`` when that happened;
    migration 051 made it ``RESTRICT``, so the database now refuses too. This
    guard is still the one that reports *why*: a Core ``delete(DBTrack)`` past
    this repository raises a bare ``ForeignKeyViolation`` naming a constraint,
    not the history it was about to erase.

    A caller that genuinely means to remove the track moves its mappings
    somewhere first (what ``merge_mappings_to_track`` does) or retires them
    deliberately. There is no "delete the history too" affordance, because the
    history is the one thing a deletion cannot restore.
    """

    def __init__(self, track_id: UUID, mapping_ids: Sequence[UUID]) -> None:
        shown = ", ".join(str(mapping_id) for mapping_id in mapping_ids[:5])
        elided = len(mapping_ids) - 5
        suffix = f" (+{elided} more)" if elided > 0 else ""
        super().__init__(
            f"Refusing to delete track {track_id}: {len(mapping_ids)} mapping(s) "
            f"still point at it and would be cascade-deleted — {shown}{suffix}. "
            "Move or retire them first."
        )
        self.track_id = track_id
        self.mapping_ids = tuple(mapping_ids)


class TrackRepository(BaseRepository[DBTrack, Track]):
    """Repository for core track operations."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize repository with session and mapper."""
        super().__init__(
            session=session,
            model_class=DBTrack,
            mapper=TrackMapper(),
        )

    # -------------------------------------------------------------------------
    # CREDIT LOADING
    # -------------------------------------------------------------------------

    def _loaders(self, *, with_credits: bool) -> list[str | ORMOption]:
        """Give the loader options for a track read.

        The mapper defaults, plus :data:`CREDIT_LOADER` when ``with_credits``
        is set, so that each credit carries its ``artist_id``.
        """
        defaults = self.mapper.get_default_relationships()
        return [*defaults, CREDIT_LOADER] if with_credits else list(defaults)

    # -------------------------------------------------------------------------
    # PUBLIC API METHODS
    # -------------------------------------------------------------------------

    @db_operation("get_track_by_id")
    async def get_track_by_id(
        self,
        track_id: UUID,
        *,
        user_id: str,
        with_credits: bool = False,
    ) -> Track:
        """Get track by ID, scoped to user.

        ``with_credits`` gives each credit its ``artist_id``. Without it, the
        credits are the stored names only.

        Raises:
            NotFoundError: If track not found or belongs to another user.
        """
        stmt = self.with_relationship(
            self.select_by_id(track_id).where(DBTrack.user_id == user_id),
            *self._loaders(with_credits=with_credits),
        )

        db_model = await self.execute_select_one(stmt)
        if not db_model:
            from src.domain.exceptions import NotFoundError

            raise NotFoundError(f"Track {track_id} not found")

        return await self.mapper.to_domain(db_model)

    @db_operation("find_tracks_by_ids")
    async def find_tracks_by_ids(
        self, track_ids: list[UUID], *, with_credits: bool = False
    ) -> dict[UUID, Track]:
        """Find multiple tracks by their internal IDs in a single batch operation.

        Args:
            track_ids: List of internal track IDs to retrieve
            with_credits: Give each credit its ``artist_id``. Without it, the
                credits are the stored names only.

        Returns:
            Dictionary mapping track IDs to Track objects
        """
        if not track_ids:
            return {}

        tracks = await self.get_by_ids(
            track_ids, load_relationships=self._loaders(with_credits=with_credits)
        )
        return {track.id: track for track in tracks}

    @db_operation("find_owned_ids")
    async def find_owned_ids(
        self, track_ids: Sequence[UUID], *, user_id: str
    ) -> set[UUID]:
        """Give the subset of ``track_ids`` that exist and belong to the user."""
        if not track_ids:
            return set()
        result = await self.session.scalars(
            select(DBTrack.id).where(
                DBTrack.id.in_(track_ids), DBTrack.user_id == user_id
            )
        )
        return set(result)

    @db_operation("hold_existing")
    async def hold_existing(self, track_ids: Sequence[UUID]) -> set[UUID]:
        """Give the subset of ``track_ids`` that exist, and keep it from being deleted."""
        if not track_ids:
            return set()
        result = await self.session.scalars(
            select(DBTrack.id)
            .where(in_batch([DBTrack.id], [(track_id,) for track_id in track_ids]))
            .with_for_update(read=True, key_share=True, skip_locked=True)
        )
        return set(result)

    @db_operation("find_outside_library_ids")
    async def find_outside_library_ids(
        self, track_ids: Sequence[UUID], *, user_id: str
    ) -> set[UUID]:
        """Give the subset of the user's ``track_ids`` that is not in the library."""
        if not track_ids:
            return set()
        result = await self.session.scalars(
            select(DBTrack.id).where(
                DBTrack.id.in_(track_ids),
                DBTrack.user_id == user_id,
                *library_conditions("out", user_id=user_id),
            )
        )
        return set(result)

    @db_operation("acquire_ingest_lock")
    async def acquire_ingest_lock(self, user_id: str) -> None:
        """Take the user's canonical-track ingest lock for this transaction.

        ``save_tracks`` takes it itself before its identity probe; an
        orchestrator that probes *before* saving (the resolution service)
        takes it here first, so its probe answers are durable until it writes.
        """
        await acquire_user_track_ingest_lock(self.session, user_id)

    @db_operation("save_track")
    async def save_track(self, track: Track) -> Track:
        """Persist one track: an optimistic-locked UPDATE, or the batch insert of one.

        Update path (version > 0) uses WHERE version = :expected to detect
        concurrent modifications. A new track (version == 0) is the one-row
        case of ``save_tracks`` — no upsert ladder: which canonical an
        incoming row belongs to is decided upstream by the resolution
        planner, and a row whose identity key is already claimed raises
        ``IdentityKeyClaimedError`` rather than merging into the owner.
        """
        if track.version == 0:
            return (await self.save_tracks([track]))[0]

        updated = await self._update_track_row(track)
        await self._write_track_artists([(track.id, track)])
        await self._load_relationships_via_identity_map(
            [updated], relationships=self._loaders(with_credits=True)
        )
        return await TrackMapper.to_domain(updated)

    async def _update_track_row(self, track: Track) -> DBTrack:
        """The optimistic-locked UPDATE of one known track, credits untouched.

        ``WHERE version = :expected`` detects a concurrent modification; the
        caller writes the credit rows and loads the relationships the mapper
        reads, so a batch can do both once for every row it updated.
        """
        values = build_canonical_track_row(track)
        values["version"] = track.version + 1
        values["updated_at"] = datetime.now(UTC)

        stmt = (
            update(DBTrack)
            .where(DBTrack.id == track.id, DBTrack.version == track.version)
            .values(**values)
            .returning(DBTrack)
        )
        result = await self.session.execute(stmt)
        updated = result.scalar_one_or_none()

        if not updated:
            raise OptimisticLockError(track.id, track.version)
        return updated

    @db_operation("save_tracks")
    async def save_tracks(self, tracks: Sequence[Track]) -> list[Track]:
        """Insert a batch of new canonical tracks.

        One probe for every identity key the batch carries, then one
        batched INSERT — the Spotify inward resolver creates a whole 50-id
        chunk of canonicals at once, and at a 26ms round trip a per-row form
        was the bulk of import wall time.

        A row whose identity key (the ISRC) is **already claimed** — by an
        existing canonical, or by an earlier row of this
        same batch — is not new, and this repository does not decide what
        it is instead: it raises ``IdentityKeyClaimedError`` naming the
        keys. Every caller plans against the table before it writes (the
        resolution planner folds in-batch twins onto a leader and reuses
        persisted owners), so a claimed key here means the caller's lookup
        passes did not see the row it collides with — the v0.10.2
        mistenancy bug routed ~40 rows/chunk this way — and a loud failure
        the caller's per-item savepoint isolates beats a silent upsert.

        A track with ``version > 0`` takes the optimistic-locking UPDATE:
        that statement has no batch form, so it runs row-at-a-time — but the
        credit rows of every updated track are written in one pass after it.

        Returns one Track per input, in input order.
        """
        if not tracks:
            return []

        # Before the identity pre-probe: the probe's answer is only durable
        # while no competing writer can claim a key behind it. Sorted so two
        # multi-user batches can never take the same pair in opposite orders.
        # This method is also called inside larger transactions; the lock is
        # transaction-scoped, so it is simply held to that transaction's end.
        for user_id in sorted({track.user_id for track in tracks}):
            await acquire_user_track_ingest_lock(self.session, user_id)

        values_by_index = {
            index: build_canonical_track_row(track)
            for index, track in enumerate(tracks)
            if track.version == 0
        }
        claimed = await self._claimed_identity_keys(list(values_by_index.values()))

        rows: list[dict[str, object]] = []
        row_indexes: list[int] = []
        now = datetime.now(UTC)
        for index, values in values_by_index.items():
            keys = _identity_keys(values)
            if conflict := keys & claimed:
                raise IdentityKeyClaimedError(conflict)
            # This row now owns its keys for the rest of the batch.
            claimed |= keys
            rows.append({
                **values,
                # The id is needed here to put RETURNING back in input order.
                "id": uuid7(),
                "version": 1,
                "created_at": now,
                "updated_at": now,
            })
            row_indexes.append(index)

        saved: dict[int, Track] = {}
        if rows:
            result = await insert_rows(
                self.session, pg_insert(DBTrack).returning(DBTrack), rows
            )
            inserted = {db_track.id: db_track for db_track in result.scalars().all()}
            for index, row in zip(row_indexes, rows, strict=True):
                # A fresh row has no mappings, likes or metrics yet, so the
                # mapper's empty reads of them are exact. Its credit rows are
                # the input credits verbatim (a new track id has no row to
                # conflict with), so the input gives them, ``artist_id``
                # included, with no relationship round trip.
                mapped = await self.mapper.to_domain(inserted[cast("UUID", row["id"])])
                saved[index] = evolve(mapped, artists=tracks[index].artists)

            await self._write_track_artists([
                (cast("UUID", row["id"]), tracks[index])
                for index, row in zip(row_indexes, rows, strict=True)
            ])

        updated: dict[int, DBTrack] = {}
        for index, track in enumerate(tracks):
            if track.version > 0:
                updated[index] = await self._update_track_row(track)
        if updated:
            await self._write_track_artists([
                (tracks[index].id, tracks[index]) for index in updated
            ])
            await self._load_relationships_via_identity_map(
                list(updated.values()),
                relationships=self._loaders(with_credits=True),
            )
            for index, db_track in updated.items():
                saved[index] = await TrackMapper.to_domain(db_track)

        return [saved[index] for index in range(len(tracks))]

    async def _write_track_artists(self, pairs: Sequence[tuple[UUID, Track]]) -> None:
        """Keep ``track_artists`` current for the tracks just written.

        The credit rows are what the mapper reads back; the JSONB ``artists``
        column stays only for ``artists_text`` search and the first-artist
        sort. Both ``tracks`` writers land here, so a credit row can never be
        left describing a track's previous line-up. ``set_credit_artist_ids``
        is the one path that assigns an id to a credit row that has one to
        keep.
        """
        await write_canonical_credits(
            self.session,
            DBTrackArtist.track_id,
            {track_id: (track.user_id, track.artists) for track_id, track in pairs},
        )

    @db_operation("set_credit_artist_ids")
    async def set_credit_artist_ids(
        self, assignments: Sequence[tuple[UUID, int, UUID]], *, user_id: str
    ) -> int:
        """Resolve credits to canonical artists, filling only the empty ones.

        One ``UPDATE`` over ``(track_id, position, artist_id)`` triples.
        ``artist_id IS NULL`` is part of the predicate: the minter proposes an
        identity for a credit that has none, and never re-points a credit
        somebody — a user's manual link, an earlier and better-evidenced pass —
        already resolved. Returns the rows filled.
        """
        if not assignments:
            return 0
        assignment_values = batch_table(
            "credit_assignments",
            [DBTrackArtist.track_id, DBTrackArtist.position, DBTrackArtist.artist_id],
            assignments,
        )
        result = await self.session.execute(
            update(DBTrackArtist)
            .where(
                DBTrackArtist.track_id == assignment_values.c.track_id,
                DBTrackArtist.position == assignment_values.c.position,
                DBTrackArtist.user_id == user_id,
                DBTrackArtist.artist_id.is_(None),
            )
            .values(
                artist_id=assignment_values.c.artist_id,
                updated_at=datetime.now(UTC),
            )
            .execution_options(synchronize_session=False)
        )
        self._expire_credits(track_id for track_id, _, _ in assignments)
        return rows_affected(result)

    def _expire_credits(self, track_ids: Iterable[UUID]) -> None:
        """Drop the in-session credits of these tracks after a Core write.

        A track this session already loaded would otherwise answer the next
        read with the ``artist_id`` values from before the write.
        """
        session = self.session.sync_session
        for track_id in set(track_ids):
            db_track = session.identity_map.get(identity_key(DBTrack, track_id))
            if db_track is None:
                continue
            for credit in db_track.loaded_list(DBTrack.artist_credits, DBTrackArtist):
                session.expire(credit)
            session.expire(db_track, ["artist_credits"])

    @db_operation("fill_blank_metadata")
    async def fill_blank_metadata(self, fills: Sequence[Track]) -> list[Track]:
        """Fill blank descriptive columns on a batch of persisted tracks.

        One ``UPDATE … FROM (VALUES …)``: each column takes the row's own
        value where it has one and the fill otherwise, so a value another
        writer set since the caller read the row survives. Versioned like
        ``save_track`` — a row whose version moved is not written and raises
        ``OptimisticLockError``. Nothing else on the row changes, so the
        returned tracks are the inputs at their bumped version.
        """
        if not fills:
            return []
        fill_values = sa_values(
            sa_column("id", PGUUID(as_uuid=True)),
            sa_column("user_id", String()),
            sa_column("version", Integer()),
            sa_column("duration_ms", Integer()),
            sa_column("album", String()),
            sa_column("release_date", DateTime(timezone=True)),
            name="fill_values",
        ).data([
            (t.id, t.user_id, t.version, t.duration_ms, t.album, t.release_date)
            for t in fills
        ])
        result = await self.session.execute(
            update(DBTrack)
            .where(
                DBTrack.id == fill_values.c.id,
                DBTrack.user_id == fill_values.c.user_id,
                DBTrack.version == fill_values.c.version,
            )
            # A NULL fill renders as an untyped literal; the casts keep each
            # COALESCE over one type.
            .values(
                duration_ms=func.coalesce(
                    DBTrack.duration_ms, sa_cast(fill_values.c.duration_ms, Integer)
                ),
                album=func.coalesce(
                    DBTrack.album, sa_cast(fill_values.c.album, String)
                ),
                release_date=func.coalesce(
                    DBTrack.release_date,
                    sa_cast(fill_values.c.release_date, DateTime(timezone=True)),
                ),
                version=DBTrack.version + 1,
                updated_at=datetime.now(UTC),
            )
            .returning(DBTrack.id)
            .execution_options(synchronize_session=False)
        )
        written = set(result.scalars().all())
        for track in fills:
            if track.id not in written:
                raise OptimisticLockError(track.id, track.version)
        return [evolve(track, version=track.version + 1) for track in fills]

    async def _claimed_identity_keys(
        self, rows: Sequence[Mapping[str, object]]
    ) -> set[tuple[str, str, str]]:
        """Which (column, user, value) identity keys the table already holds.

        One statement for a whole batch: the user-scoped ISRC key.
        Existence is the only question asked.
        """
        wanted: set[str] = set()
        users: set[str] = set()
        for row in rows:
            users.add(cast("str", row["user_id"]))
            wanted.update(value for _name, _user, value in _identity_keys(row))

        if not wanted:
            return set()

        result = await self.session.execute(
            select(DBTrack.user_id, DBTrack.isrc).where(
                DBTrack.user_id.in_(sorted(users)), DBTrack.isrc.in_(sorted(wanted))
            )
        )
        return {
            ("isrc", user_id, isrc)
            for user_id, isrc in result
            if isrc is not None and isrc in wanted
        }

    # -------------------------------------------------------------------------
    # LIBRARY LISTING
    # -------------------------------------------------------------------------

    @db_operation("list_tracks")
    async def list_tracks(
        self,
        *,
        user_id: str,
        query: str | None = None,
        connector: str | None = None,
        artist_id: UUID | None = None,
        album_id: UUID | None = None,
        preference: str | None = None,
        tags: Sequence[str] | None = None,
        tag_mode: Literal["and", "or"] = "and",
        namespace: str | None = None,
        play_filters: PlayFilters = NO_PLAY_FILTERS,
        library: LibraryScope = DEFAULT_LIBRARY_SCOPE,
        sort_by: TrackSortBy = DEFAULT_TRACK_SORT,
        limit: int = 50,
        offset: int = 0,
        # Keyset pagination: seek after this (sort_value, id) pair.
        # ``after_value`` is opaque-to-store, comparable-to-use — its concrete
        # type depends on which sort column is active (str/int/datetime).
        after_value: object = None,
        after_id: UUID | None = None,
        include_total: bool = True,
        include_facets: bool = False,
    ) -> TrackListingPage:
        """List tracks with search, filters, sorting, and pagination.

        Supports both offset-based and keyset (cursor) pagination. When
        ``after_value`` and ``after_id`` are provided, uses a keyset WHERE clause
        for O(1) seeking regardless of page depth. Falls back to OFFSET otherwise.
        """
        conditions = self._build_list_filters(
            user_id=user_id,
            query=query,
            connector=connector,
            artist_id=artist_id,
            album_id=album_id,
            preference=preference,
            tags=tags,
            tag_mode=tag_mode,
            namespace=namespace,
            play_filters=play_filters,
            library=library,
        )

        # Count total matching tracks (skipped on cursor-paginated pages)
        total: int | None = None
        if include_total:
            count_stmt = select(func.count()).select_from(DBTrack)
            if conditions:
                count_stmt = count_stmt.where(*conditions)
            count_result = await self.session.execute(count_stmt)
            total = count_result.scalar_one()

            if total == 0:
                return TrackListingPage(
                    tracks=[],
                    total=0,
                    outside_library_ids=set(),
                    next_page_key=None,
                    facets=_empty_facets() if include_facets else None,
                )

        # Build data query with filters, sorting, pagination, and relationships
        data_stmt = self.select()
        if conditions:
            data_stmt = data_stmt.where(*conditions)
        # The listing renders each credit's artist link, so it loads the rows.
        data_stmt = self.with_relationship(data_stmt, *self._loaders(with_credits=True))
        db_tracks, next_page_key = await self._fetch_page(
            data_stmt,
            sort=TRACK_SORTS[sort_by],
            limit=limit,
            offset=offset,
            after_value=after_value,
            after_id=after_id,
        )

        tracks = [await self.mapper.to_domain(db_track) for db_track in db_tracks]

        track_ids = [t.id for t in tracks]
        facets = (
            await self._compute_facets(conditions, user_id) if include_facets else None
        )

        return TrackListingPage(
            tracks=tracks,
            total=total,
            outside_library_ids=(
                set()
                if library == "in"
                else await self.find_outside_library_ids(track_ids, user_id=user_id)
            ),
            next_page_key=next_page_key,
            facets=facets,
        )

    def _build_list_filters(
        self,
        *,
        user_id: str,
        query: str | None,
        connector: str | None,
        artist_id: UUID | None,
        album_id: UUID | None,
        preference: str | None,
        tags: Sequence[str] | None,
        tag_mode: Literal["and", "or"],
        namespace: str | None,
        play_filters: PlayFilters,
        library: LibraryScope,
    ) -> list[ColumnElement[bool]]:
        """Build the WHERE conditions for list_tracks — always user-scoped.

        The free-text ``query`` is a pg_trgm-accelerated ILIKE across
        title/album/artist. The album and play filters read the track's own
        columns. Every other filter is a correlated ``id IN (subquery)`` term. The
        ``tag_mode="and"`` branch keeps its distinct-count HAVING trick so a track
        must carry every listed tag; ``"or"`` matches any.
        """
        conditions = [
            DBTrack.user_id == user_id,
            *library_conditions(library, user_id=user_id),
        ]

        if query:
            pattern = f"%{query}%"
            # pg_trgm GIN indexes accelerate ILIKE with substring matching
            conditions.append(
                or_(
                    DBTrack.title.ilike(pattern),
                    DBTrack.album.ilike(pattern),
                    DBTrack.artists_text.ilike(pattern),
                )
            )

        if connector:
            connector_subq = (
                select(DBTrackMapping.track_id)
                .where(
                    DBTrackMapping.connector_name == connector,
                    DBTrackMapping.user_id == user_id,
                    live_only(DBTrackMapping),
                )
                .distinct()
            )
            conditions.append(DBTrack.id.in_(connector_subq))

        if artist_id:
            # The artist detail page's track table: any credit on the track
            # resolved to an artist of this group, at any position.
            credit_subq = (
                select(DBTrackArtist.track_id)
                .where(
                    DBTrackArtist.artist_id.in_(
                        shown_with([artist_id], user_id=user_id)
                    ),
                    DBTrackArtist.user_id == user_id,
                )
                .distinct()
            )
            conditions.append(DBTrack.id.in_(credit_subq))

        if album_id:
            conditions.append(DBTrack.album_id == album_id)

        if preference:
            pref_subq = select(DBTrackPreference.track_id).where(
                DBTrackPreference.state == preference,
                DBTrackPreference.user_id == user_id,
            )
            conditions.append(DBTrack.id.in_(pref_subq))

        if tags:
            # "and" needs each track to match EVERY listed tag; "or" needs any.
            # For "and" we group by track_id and require the distinct count to
            # hit the requested length — this is the standard relational
            # "tag-filter intersection" shape and keeps the filter as a single
            # correlated subquery.
            if tag_mode == "and":
                tag_subq = (
                    select(DBTrackTag.track_id)
                    .where(
                        DBTrackTag.tag.in_(tags),
                        DBTrackTag.user_id == user_id,
                    )
                    .group_by(DBTrackTag.track_id)
                    .having(func.count(func.distinct(DBTrackTag.tag)) == len(tags))
                )
            else:
                tag_subq = (
                    select(DBTrackTag.track_id)
                    .where(
                        DBTrackTag.tag.in_(tags),
                        DBTrackTag.user_id == user_id,
                    )
                    .distinct()
                )
            conditions.append(DBTrack.id.in_(tag_subq))

        if namespace:
            ns_subq = (
                select(DBTrackTag.track_id)
                .where(
                    DBTrackTag.namespace == namespace,
                    DBTrackTag.user_id == user_id,
                )
                .distinct()
            )
            conditions.append(DBTrack.id.in_(ns_subq))

        # Play filters read the denormalized aggregate columns directly.
        # One `now` so the two recency cutoffs describe the same instant.
        now = datetime.now(UTC)
        if play_filters.min_plays is not None:
            conditions.append(DBTrack.play_count >= play_filters.min_plays)
        if play_filters.never_played:
            conditions.append(DBTrack.play_count == 0)
        if play_filters.played_within is not None:
            cutoff = now - timedelta(days=play_filters.played_within)
            conditions.append(DBTrack.last_played_at >= cutoff)
        if play_filters.not_played_within is not None:
            # Rediscovery bucket: has plays, none recent. Never-played tracks
            # stay out — that is the separate never_played filter.
            cutoff = now - timedelta(days=play_filters.not_played_within)
            conditions.append(DBTrack.last_played_at < cutoff)

        return conditions

    async def _compute_facets(
        self,
        conditions: list[ColumnElement[bool]],
        user_id: str,
    ) -> TrackFacets:
        """Aggregate per-facet counts against the current filter context.

        Contextual-with-self semantics: each facet's count reflects the
        filter set *including* the dimension being counted, so the number
        is "what the user is seeing right now per bucket." Chosen over the
        Algolia-style peel-away-self shape because it maps to a single
        GROUP BY per dimension — no per-facet query rewrite. Cheap at mixd
        scale thanks to existing indexes on track_preferences(user_id, state)
        and track_mappings(user_id, connector_name).
        """
        # Preference facet — LEFT JOIN so unrated tracks count under "unrated".
        pref_stmt = (
            select(DBTrackPreference.state, func.count(DBTrack.id))
            .select_from(DBTrack)
            .outerjoin(
                DBTrackPreference,
                and_(
                    DBTrackPreference.track_id == DBTrack.id,
                    DBTrackPreference.user_id == user_id,
                ),
            )
            .where(*conditions)
            .group_by(DBTrackPreference.state)
        )
        pref_rows = cast(
            "list[tuple[str | None, int]]",
            (await self.session.execute(pref_stmt)).all(),
        )
        preference: dict[str, int] = {}
        for state, count in pref_rows:
            preference[state if state is not None else "unrated"] = count

        # Connector facet — one row per connector the user has in the filtered set.
        connector_stmt = (
            select(
                DBTrackMapping.connector_name,
                func.count(func.distinct(DBTrack.id)),
            )
            .select_from(DBTrack)
            .join(DBTrackMapping, DBTrackMapping.track_id == DBTrack.id)
            .where(
                *conditions,
                DBTrackMapping.user_id == user_id,
                live_only(DBTrackMapping),
            )
            .group_by(DBTrackMapping.connector_name)
        )
        connector_rows = cast(
            "list[tuple[str, int]]",
            (await self.session.execute(connector_stmt)).all(),
        )
        connector: dict[str, int] = dict(connector_rows)

        return TrackFacets(
            preference=preference,
            connector=connector,
        )

    # -------------------------------------------------------------------------
    # TRACK MERGE OPERATIONS
    # -------------------------------------------------------------------------

    @db_operation("move_references_to_track")
    async def move_references_to_track(self, from_id: UUID, to_id: UUID) -> None:
        """Move all foreign key references from one track to another.

        Single CTE chain: moves playlist tracks, plays, connector plays, likes,
        preferences, tags and the members of playlist rules (with conflict
        resolution). Preference and tag
        events are moved unconditionally — the append-only logs preserve
        history from both tracks. The destination takes the source's album when
        it has none.

        A row left on the loser makes ``hard_delete_track`` fail. See the
        ``connector_plays`` arm's own comment for why it needs no conflict
        resolution, leaves ``resolved_at`` alone, and is unscoped.

        ``track_artists`` is deliberately *not* an arm: credits describe the
        record, and the winner already carries its own at its own positions.
        Moving the loser's would collide on ``(track_id, position)`` and, where
        it did not, append a second spelling of the same line-up. The loser's
        credit rows go with it — the FK is ON DELETE CASCADE — when
        ``hard_delete_track`` removes the row after this call.
        """
        result = await self.session.execute(
            text(_MOVE_REFERENCES_SQL),
            {"from_id": from_id, "to_id": to_id, "now": datetime.now(UTC)},
        )
        counts = _MoveReferenceCounts._make(result.one())
        _ = await self.session.execute(
            text(_REST_MARKS_AFTER_MERGE_SQL),
            {"to_id": to_id, "turned_down": list(TURNED_DOWN)},
        )
        logger.debug(
            f"Moved references: {from_id} → {to_id} "
            f"(playlist_tracks={counts.playlist_tracks_moved}, "
            f"plays={counts.plays_moved}, "
            f"connector_plays={counts.connector_plays_moved}, "
            f"like_conflicts={counts.like_conflicts_resolved}, "
            f"likes_moved={counts.likes_moved}, "
            f"pref_conflicts={counts.pref_conflicts_resolved}, "
            f"prefs_moved={counts.prefs_moved}, "
            f"preference_events_moved={counts.preference_events_moved}, "
            f"tag_conflicts={counts.tag_conflicts_resolved}, "
            f"tags_moved={counts.tags_moved}, "
            f"tag_events_moved={counts.tag_events_moved}, "
            f"rule_members_moved={counts.rule_members_moved})"
        )

    @db_operation("merge_mappings_to_track")
    async def merge_mappings_to_track(
        self, from_id: UUID, to_id: UUID
    ) -> list[SupersessionEdge]:
        """Merge connector mappings from one track to another, append-only.

        Single CTE chain, four arms:

        - **Same connector track on both sides.** One live row must survive, so
          the loser is *retired into* the winner — ``superseded_at`` /
          ``supersession_reason = 'conflation'`` / ``superseded_by_id`` pointing
          at the winner's live row — and moved to the winner track so the loser
          track's cascade cannot take the history with it. It is not deleted:
          a merge is an assertion about identity, and deleting the row that
          assertion revises destroys the only evidence for it. Reachable only
          on data predating migration 044 —
          ``uq_track_mappings_live_connector`` now forbids the two live rows
          this arm reconciles — so it is a restore path, not a hot one.
        - **Different connector tracks.** Both stay live on the winner and the
          loser's becomes secondary. One winner per connector is promoted to
          primary *only if the track has none*: ``uq_primary_mapping`` admits
          a single live primary per (user, track, connector), and deposing an
          existing primary is not something a merge gets to decide.
        - **Non-conflicting live rows** follow their track and are re-stamped as
          manually pinned.
        - **Superseded rows** follow their track and *nothing else changes*.
          Rewriting ``origin`` on a retired row would edit history — that row
          records what mixd believed at the time, and it did not believe it
          because a human pinned it.

        No decision field (``confidence``, ``match_method``) is rewritten on any
        row. The pre-v0.10.2 chain copied a better-scoring loser's confidence
        onto the winner in place, which is a re-scoring disguised as a merge;
        the append-only table has no way to express that except as a
        supersession, and a merge is not the moment to re-score.

        Returns the conflation edges for the caller to record as events.
        """
        result = await self.session.execute(
            text("""
            WITH all_conflicts AS (
                -- DISTINCT ON collapses the source to one winner per loser.
                -- A loser can join two live winners on the same connector
                -- (one sharing its connector track, one not), and Branch 1
                -- and Branch 2 would then both UPDATE that loser row in a
                -- single statement — PostgreSQL applies one arm, and which
                -- one is not predictable. If the diff-ext arm won, the row
                -- would survive live on the winner track and trip
                -- uq_track_mappings_live_connector, aborting the merge.
                --
                -- Reachable only on pre-044 data. That index makes two live
                -- rows on one connector track impossible, so the
                -- same-connector-track join can only pair rows a database
                -- restored from an older dump still holds. Kept because that
                -- restore is exactly when a merge would hit it, and the arm
                -- it guards used to DELETE a mapping outright. The tests
                -- reach it by standing the index down for one transaction.
                -- (No semicolons in this literal, please — the live-rows
                -- conformance guard splits fragments on them.)
                --
                -- Preferring the same-connector-track winner is the correct
                -- reading when both apply: retiring a loser into a mapping
                -- that already asserts the same identity is the narrower
                -- claim. winner.id is the final tiebreak so the choice is
                -- deterministic across runs rather than plan-dependent.
                SELECT DISTINCT ON (loser.id)
                    loser.id AS loser_id,
                    winner.id AS winner_id,
                    loser.connector_track_id AS loser_ct_id,
                    winner.connector_track_id AS winner_ct_id,
                    loser.connector_name AS connector_name,
                    winner.is_primary AS winner_is_primary
                FROM track_mappings loser
                JOIN track_mappings winner
                  ON loser.connector_name = winner.connector_name
                 -- track_mappings carries its own user_id, so without this
                 -- two tenants' mappings on the same pair of tracks pair up
                 -- and the merge stamps a cross-tenant superseded_by_id.
                 -- This predicate is the isolation, and RLS is only its backstop.
                 AND loser.user_id = winner.user_id
                WHERE loser.track_id = :from_id AND winner.track_id = :to_id
                  AND loser.superseded_at IS NULL
                  AND winner.superseded_at IS NULL
                ORDER BY
                    loser.id,
                    (loser.connector_track_id = winner.connector_track_id) DESC,
                    winner.id
            ),

            -- Branch 1: same connector track — retire the loser into the winner.
            -- Pre-044 shape only (see all_conflicts): the live-connector index
            -- forbids the two rows this arm exists to reconcile.
            retired_same_ext_losers AS (
                UPDATE track_mappings tm
                SET
                    track_id = :to_id,
                    superseded_at = :now,
                    supersession_reason = :conflation,
                    superseded_by_id = ac.winner_id,
                    is_primary = FALSE,
                    updated_at = :now
                FROM all_conflicts ac
                WHERE tm.id = ac.loser_id
                  AND ac.loser_ct_id = ac.winner_ct_id
                  AND tm.superseded_at IS NULL
                RETURNING tm.id, ac.winner_id AS successor_id,
                          tm.user_id, tm.connector_name
            ),

            -- Branch 2: different connector tracks — keep both, winner primary.
            --
            -- uq_primary_mapping admits exactly one live primary per
            -- (user_id, track_id, connector_name), so promoting every
            -- diff-ext winner is unsafe twice over: two losers can select
            -- two different winners on one connector, and the winner track
            -- may already have a primary that is not in the conflict set.
            -- Pick one winner per connector, then promote only when the
            -- track has no live primary — so this arm heals a track that
            -- lacks one and is a no-op for a track that already has one.
            -- Flipping an existing primary is not the merge's business.
            diff_ext_winner_choice AS (
                SELECT DISTINCT ON (connector_name) winner_id
                FROM all_conflicts
                WHERE loser_ct_id != winner_ct_id
                ORDER BY connector_name, winner_is_primary DESC, winner_id
            ),
            updated_diff_ext_winners AS (
                UPDATE track_mappings tm
                SET is_primary = TRUE, updated_at = :now
                FROM diff_ext_winner_choice c
                WHERE tm.id = c.winner_id
                  AND tm.superseded_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1
                      FROM track_mappings p
                      WHERE p.user_id = tm.user_id
                        AND p.track_id = tm.track_id
                        AND p.connector_name = tm.connector_name
                        AND p.is_primary
                        AND p.superseded_at IS NULL
                  )
                RETURNING tm.id
            ),
            moved_diff_ext_losers AS (
                UPDATE track_mappings tm
                SET
                    track_id = :to_id,
                    is_primary = FALSE,
                    origin = :manual_override,
                    updated_at = :now
                FROM all_conflicts ac
                WHERE tm.id = ac.loser_id
                  AND ac.loser_ct_id != ac.winner_ct_id
                  AND tm.superseded_at IS NULL
                RETURNING tm.id
            ),

            -- Non-conflicting live rows: move and re-stamp.
            moved_live_non_conflict AS (
                UPDATE track_mappings
                SET
                    track_id = :to_id,
                    origin = :manual_override,
                    updated_at = :now
                WHERE track_id = :from_id
                  AND superseded_at IS NULL
                  AND id NOT IN (SELECT loser_id FROM all_conflicts)
                RETURNING id
            ),
            -- Retired rows: move only. History follows its track untouched.
            moved_history AS (
                UPDATE track_mappings
                SET track_id = :to_id
                WHERE track_id = :from_id
                  AND superseded_at IS NOT NULL
                RETURNING id
            )
            SELECT 'retired' AS kind, id, successor_id, user_id, connector_name
            FROM retired_same_ext_losers
            UNION ALL
            SELECT 'diff_ext', id, NULL::uuid, NULL::varchar, NULL::varchar
            FROM moved_diff_ext_losers
            UNION ALL
            SELECT 'diff_ext_winner', id, NULL::uuid, NULL::varchar, NULL::varchar
            FROM updated_diff_ext_winners
            UNION ALL
            SELECT 'non_conflict', id, NULL::uuid, NULL::varchar, NULL::varchar
            FROM moved_live_non_conflict
            UNION ALL
            SELECT 'history', id, NULL::uuid, NULL::varchar, NULL::varchar
            FROM moved_history
            """),
            {
                "from_id": from_id,
                "to_id": to_id,
                "now": datetime.now(UTC),
                "manual_override": "manual_override",
                "conflation": _CONFLATION,
            },
        )
        rows = [_MergeMappingRow._make(row) for row in result.all()]
        edges = [
            SupersessionEdge(
                predecessor_id=row.mapping_id,
                successor_id=row.successor_id,
                user_id=row.user_id,
                connector_name=row.connector_name,
            )
            for row in rows
            if row.kind == "retired"
            and row.successor_id is not None
            and row.user_id is not None
            and row.connector_name is not None
        ]
        # Every arm wrote through Core, so the identity map still holds the
        # pre-merge copies of these rows and of both tracks' collections.
        expire_mapping_identity(
            self.session,
            mapping_ids=[row.mapping_id for row in rows],
            track_ids=[from_id, to_id],
        )
        counted = Counter(row.kind for row in rows)
        logger.debug(
            f"Merged track mappings: {from_id} → {to_id} "
            f"({counted['retired']} same external ID retired, "
            f"{counted['diff_ext']} different external ID conflicts, "
            f"{counted['non_conflict']} non-conflicts moved, "
            f"{counted['history']} superseded rows followed)"
        )
        return edges

    @db_operation("merge_metrics_to_track")
    async def merge_metrics_to_track(self, from_id: UUID, to_id: UUID) -> None:
        """Merge track metrics from one track to another with conflict resolution.

        Single CTE chain: for conflicts (same connector_name + metric_type),
        keeps the most recently collected value. Non-conflicting metrics move directly.
        """
        result = await self.session.execute(
            text("""
            WITH metric_conflicts AS (
                SELECT
                    loser.id AS loser_id,
                    winner.id AS winner_id,
                    loser.value AS loser_value,
                    loser.collected_at AS loser_collected_at,
                    winner.collected_at AS winner_collected_at
                FROM track_metrics loser
                JOIN track_metrics winner ON (
                    loser.connector_name = winner.connector_name
                    AND loser.metric_type = winner.metric_type
                )
                WHERE loser.track_id = :from_id AND winner.track_id = :to_id
            ),
            -- When loser has more recent data, update the winner
            updated_winner_metrics AS (
                UPDATE track_metrics tm
                SET
                    value = mc.loser_value,
                    collected_at = mc.loser_collected_at,
                    updated_at = :now
                FROM metric_conflicts mc
                WHERE tm.id = mc.winner_id
                  AND mc.loser_collected_at > mc.winner_collected_at
                RETURNING tm.id
            ),
            -- Delete all conflicting loser metrics
            deleted_conflict_metrics AS (
                DELETE FROM track_metrics
                WHERE id IN (SELECT loser_id FROM metric_conflicts)
                RETURNING id
            ),
            -- Move non-conflicting metrics (exclude conflict IDs due to CTE snapshot)
            moved_metrics AS (
                UPDATE track_metrics
                SET track_id = :to_id, updated_at = :now
                WHERE track_id = :from_id
                  AND id NOT IN (SELECT loser_id FROM metric_conflicts)
                RETURNING id
            )
            SELECT
                (SELECT count(*) FROM deleted_conflict_metrics) AS conflicts_resolved,
                (SELECT count(*) FROM moved_metrics) AS metrics_moved
            """),
            {"from_id": from_id, "to_id": to_id, "now": datetime.now(UTC)},
        )
        counts = _MergeMetricCounts._make(result.one())
        logger.debug(
            f"Merged track metrics: {from_id} → {to_id} "
            f"({counts.conflicts_resolved} conflicts resolved, "
            f"{counts.metrics_moved} moved)"
        )

    @db_operation("hard_delete_track")
    async def hard_delete_track(self, track_id: UUID) -> None:
        """Permanently delete a track — refused while any mapping still points at it.

        Deleting a track used to take its mappings with it:
        ``track_mappings.track_id`` was ``ON DELETE CASCADE``, so the statement
        silently removed every mapping row on the track, retired ones included.
        Since 044 those rows are append-only history, and ``resolution_events``
        references them *by value* — no FK, nothing to cascade, nothing to
        complain — so the log was left describing a decision whose artifact was
        gone. That is the state production reached, and migration 051 closed it
        at the constraint (``RESTRICT`` on all three mapping FKs).

        This guard is the readable half of that pair. The constraint stops any
        path, including a Core ``delete(DBTrack)`` that never reaches this
        method; the guard is what turns the refusal into an error naming the
        mapping ids at risk instead of a constraint violation.

        So the check is "any mapping at all", not "any superseded mapping": a
        live row is a future predecessor, and by the time an event names it the
        track is long deleted. The one caller that legitimately deletes a track
        (:class:`~src.infrastructure.services.track_merge_service.TrackMergeService`)
        moves every mapping — live and retired — onto the winner first, so the
        guard is silent on the happy path and only speaks when something is
        about to take history with it.

        Raises:
            MappingHistoryLossError: When mappings would be cascade-deleted.
            TrackStillReferencedError: When a row that this role cannot see
                still points at the track. Foreign keys ignore the row-level
                security policies.
        """
        stranded = await self._mappings_on_track(track_id)
        if stranded:
            raise MappingHistoryLossError(track_id, stranded)
        try:
            await self.session.execute(delete(DBTrack).where(DBTrack.id == track_id))
        except IntegrityError as error:
            if postgres_sqlstate(error) in _STILL_REFERENCED_SQLSTATES:
                raise TrackStillReferencedError(track_id) from error
            raise
        logger.debug(f"Hard deleted track: {track_id}")

    async def _mappings_on_track(self, track_id: UUID) -> list[UUID]:
        """Every mapping id a delete of this track would cascade away.

        Deliberately unscoped by tenant and ``include_superseded``: the foreign
        key is neither user-scoped nor live-scoped, so the guard asks about
        every row that this role can see, the retired ones that an event names
        included. The constraint refuses the ones it cannot see.
        """
        result = await self.session.execute(
            select(DBTrackMapping.id)
            .where(DBTrackMapping.track_id == track_id)
            .execution_options(**{INCLUDE_SUPERSEDED: True})
        )
        return list(result.scalars().all())

    # ── Lookup queries ───────────────────────────────────────────────

    @db_operation("find_tracks_by_title_artist")
    async def find_tracks_by_title_artist(
        self,
        pairs: list[tuple[str, str]],
        *,
        user_id: str,
        artist_equivalence: ArtistEquivalence = EMPTY_EQUIVALENCE,
        with_credits: bool = False,
    ) -> dict[tuple[str, str], Track]:
        """Find existing tracks matching (title, first_artist) pairs.

        Uses pre-computed normalized columns for fuzzy matching that handles
        diacritics, smart quotes, articles, and feat./ft. variations.
        Also matches via parenthetical-stripped form so "Song (feat. X)" ↔ "Song".

        Probes by joining against an unnested array pair rather than OR-ing one
        condition group per input. The two forms match identically — a pair's
        four title predicates are exactly ``{normalized, stripped} x
        {title_normalized, title_stripped}``, so emitting one probe row per
        distinct title variant covers the same cross product — but this one
        takes two bind parameters at any batch size instead of 2N, which keeps
        the statement text (and so its plan-cache entry and pg_stat_statements
        row) constant, and gives the planner join statistics from both sides
        instead of a ~250-arm disjunction it must estimate independently.

        Each pair also asks under every other name in its artist's
        ``artist_equivalence`` group, as more probe rows in the same
        statement. Claims run oldest track first, in two passes. A pair takes
        a track credited under its own spelling, and a track answers one
        pair that way. A pair still unanswered then takes a track credited
        under one of its aliases, and a track answers every such pair: "TEED"
        and the full name asked in one batch are one artist.

        Args:
            pairs: List of (title, first_artist_name) tuples to search for.
            artist_equivalence: The batch's alias groups.
            with_credits: Give each credit its ``artist_id``. Without it, the
                credits are the stored names only.

        Returns:
            Dict keyed by lowercased (title, artist) → Track.
        """
        if not pairs:
            return {}

        # (title variant, normalized artist) → the pair asking under its own
        # spelling (the first one wins), and → every pair asking by alias.
        # The variants coincide whenever a title has no parenthetical.
        exact: dict[tuple[str, str], tuple[str, str]] = {}
        by_alias: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for title, artist in pairs:
            lower_key = (title.lower(), artist.lower())
            norm_artist = normalize_for_comparison(artist)
            aliases = artist_equivalence.aliases_of(artist)
            for title_variant in dict.fromkeys((
                normalize_for_comparison(title),
                normalize_for_comparison(strip_parentheticals(title)),
            )):
                _ = exact.setdefault((title_variant, norm_artist), lower_key)
                for alias in aliases:
                    by_alias.setdefault((title_variant, alias), []).append(lower_key)

        probe = build_title_artist_probe(
            list(dict.fromkeys([*exact, *by_alias])), user_id=user_id
        )
        if with_credits:
            probe = probe.options(CREDIT_LOADER)
        result = await self.session.execute(probe)
        rows = result.scalars().all()

        mapped: dict[UUID, Track] = {}

        async def to_track(db_track: DBTrack) -> Track:
            if db_track.id not in mapped:
                mapped[db_track.id] = await self.mapper.to_domain(db_track)
            return mapped[db_track.id]

        def row_keys(db_track: DBTrack) -> list[tuple[str, str]]:
            # Insertion-ordered, not a set: with a set the winning pair would
            # depend on PYTHONHASHSEED when the two variants differ.
            artist_norm = db_track.artist_normalized or ""
            return [
                (title_val, artist_norm)
                for title_val in dict.fromkeys((
                    db_track.title_normalized or "",
                    db_track.title_stripped or "",
                ))
            ]

        matched: dict[tuple[str, str], Track] = {}
        for db_track in rows:
            for key in row_keys(db_track):
                lower_key = exact.get(key)
                if lower_key is not None and lower_key not in matched:
                    matched[lower_key] = await to_track(db_track)
                    break

        # After every exact claim, so an alias never outranks a spelling hit.
        for db_track in rows:
            for key in row_keys(db_track):
                for lower_key in by_alias.get(key, ()):
                    if lower_key not in matched:
                        matched[lower_key] = await to_track(db_track)

        return matched

    @db_operation("find_tracks_by_isrcs")
    async def find_tracks_by_isrcs(
        self, isrcs: list[str], *, user_id: str, with_credits: bool = False
    ) -> dict[str, Track]:
        """Batch lookup tracks by ISRC. Returns {isrc: Track} for found tracks.

        ``with_credits`` gives each credit its ``artist_id``. Without it, the
        credits are the stored names only.
        """
        if not isrcs:
            return {}

        stmt = self.with_relationship(
            self.select().where(DBTrack.user_id == user_id, DBTrack.isrc.in_(isrcs)),
            *self._loaders(with_credits=with_credits),
        )

        matched: dict[str, Track] = {}
        for db_track in await self._execute_query(stmt):
            if db_track.isrc:
                matched[db_track.isrc] = await self.mapper.to_domain(db_track)
        return matched

    # ── Integrity check queries ──────────────────────────────────────

    @db_operation("find_duplicate_tracks_by_fingerprint")
    async def find_duplicate_tracks_by_fingerprint(
        self, *, user_id: str
    ) -> list[dict[str, object]]:
        """Find tracks with identical (title, first_artist, album) tuples."""
        # JSONB array index → text via .as_string() — SQLAlchemy stub returns Any;
        # the declared annotation caps the spread to this one boundary line.
        first_artist: ColumnElement[str] = DBTrack.artists["names"][0].as_string()  # pyright: ignore[reportAny]  # SQLAlchemy JSONB index/cast
        stmt = (
            select(
                DBTrack.title,
                first_artist.label("first_artist"),
                DBTrack.album,
                func.count().label("count"),
                # type_ declares the (text) result type; emitted SQL is unchanged.
                func.string_agg(sa_cast(DBTrack.id, String), ",", type_=String).label(
                    "track_ids"
                ),
            )
            .where(
                DBTrack.user_id == user_id,
                DBTrack.title.isnot(None),
                func.length(DBTrack.title) > 0,
            )
            .group_by(DBTrack.title, first_artist, DBTrack.album)
            .having(func.count() > 1)
        )
        result = await self.session.execute(stmt)
        return [
            {
                "title": title,
                "artist": artist,
                "album": album,
                "count": count,
                "track_ids": [UUID(x) for x in track_ids.split(",")],
            }
            for title, artist, album, count, track_ids in result
        ]
