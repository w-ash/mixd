"""What decides which artists are shown as one, and where the result is stored.

:mod:`src.domain.matching.artist_groups` has the rules. A read finds a group with
the expressions in ``_shared/artist_groups.py``.
"""

from collections.abc import Collection, Mapping, Sequence
from itertools import starmap
from uuid import UUID

from sqlalchemy import (
    column,
    delete,
    distinct,
    func,
    or_,
    select,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID, insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from src.config.constants import ArtistConstants
from src.domain.matching.artist_groups import (
    ArtistAnswer,
    ArtistGroup,
    JoinableArtist,
    Pair,
)
from src.infrastructure.persistence.database.models import (
    DBArtist,
    DBArtistAnswer,
    DBTrack,
    DBTrackArtist,
)
from src.infrastructure.persistence.repositories._shared.advisory_lock import (
    advisory_lock_keys,
    take_advisory_lock,
)
from src.infrastructure.persistence.repositories._shared.artist_groups import (
    shown_as,
    shown_with,
)
from src.infrastructure.persistence.repositories._shared.values import (
    batch_table,
    in_batch,
)
from src.infrastructure.persistence.repositories.repo_decorator import db_operation
from src.infrastructure.persistence.repositories.track.library import in_library


class ArtistGroupRepository:
    """The user's answers, and the pointers that the groups are read from.

    No row is read back as an entity, so there is no mapper and no
    ``BaseRepository``.
    """

    session: AsyncSession

    def __init__(self, session: AsyncSession) -> None:
        """Initialize with database session."""
        self.session = session

    @db_operation("lock_artist_groups")
    async def lock(self, *, user_id: str) -> None:
        """Keep other writers of the user's groups out until the transaction ends.

        Two answers at one time would else each group the artists without the
        other one, and leave a lead that has a lead.
        """
        keys = advisory_lock_keys(ArtistConstants.GROUP_LOCK_CLASS, user_id)
        await take_advisory_lock(self.session, keys)

    @db_operation("get_artist_groups")
    async def get_groups(
        self, artist_ids: Collection[UUID], *, user_id: str
    ) -> dict[UUID, ArtistGroup]:
        """The group that each artist is in, also when it is there alone."""
        if not artist_ids:
            return {}
        rows = await self.session.execute(
            select(DBArtist.id, shown_as(), DBArtist.page_mbid)
            .where(
                DBArtist.id.in_(shown_with(artist_ids, user_id=user_id)),
                DBArtist.user_id == user_id,
            )
            .order_by(DBArtist.id)
        )
        pages: dict[UUID, dict[UUID, str | None]] = {}
        for artist_id, lead_id, page_mbid in rows:
            pages.setdefault(lead_id, {})[artist_id] = page_mbid
        group_of = {
            artist_id: ArtistGroup(lead_id, its_pages)
            for lead_id, its_pages in pages.items()
            for artist_id in its_pages
        }
        return {i: group_of[i] for i in artist_ids if i in group_of}

    @db_operation("list_joinable_artists")
    async def list_joinable(
        self, *, user_id: str, also: Collection[UUID] = ()
    ) -> list[JoinableArtist]:
        """Every artist that is in a group, or that an answer or a page can join."""
        leads = select(DBArtist.lead_id).where(
            DBArtist.user_id == user_id, DBArtist.lead_id.is_not(None)
        )
        answered = union_all(
            *(
                select(named).where(DBArtistAnswer.user_id == user_id)
                for named in (DBArtistAnswer.artist_id, DBArtistAnswer.other_id)
            )
        )
        shared_pages = (
            select(DBArtist.page_mbid)
            .where(DBArtist.user_id == user_id, DBArtist.page_mbid.is_not(None))
            .group_by(DBArtist.page_mbid)
            .having(func.count() > 1)
        )
        joinable = (
            select(DBArtist.id, DBArtist.page_mbid, DBArtist.lead_id)
            .where(
                DBArtist.user_id == user_id,
                or_(
                    shown_as().in_(leads.correlate(None)),
                    DBArtist.page_mbid.in_(shared_pages.correlate(None)),
                    DBArtist.id.in_(answered),
                    *([DBArtist.id.in_(also)] if also else []),
                ),
            )
            .cte("joinable")
        )
        songs = (
            select(
                DBTrackArtist.artist_id,
                func.count(distinct(DBTrackArtist.track_id)).label("track_count"),
            )
            .join(DBTrack, DBTrack.id == DBTrackArtist.track_id)
            .where(
                DBTrackArtist.user_id == user_id,
                DBTrackArtist.artist_id.in_(select(joinable.c.id)),
                DBTrack.user_id == user_id,
                in_library(user_id),
            )
            .group_by(DBTrackArtist.artist_id)
            .subquery()
        )
        rows = await self.session.execute(
            select(
                joinable.c.id,
                joinable.c.page_mbid,
                func.coalesce(songs.c.track_count, 0),
                joinable.c.lead_id,
            ).outerjoin(songs, songs.c.artist_id == joinable.c.id)
        )
        return list(starmap(JoinableArtist, rows))

    @db_operation("find_credited_together")
    async def find_credited_together(
        self, artist_ids: Collection[UUID], *, user_id: str
    ) -> set[Pair]:
        """The pairs of these artists that one song credits both of."""
        if not artist_ids:
            return set()
        one, other = aliased(DBTrackArtist), aliased(DBTrackArtist)
        rows = await self.session.execute(
            select(one.artist_id, other.artist_id)
            .join(other, other.track_id == one.track_id)
            .where(
                one.user_id == user_id,
                other.user_id == user_id,
                one.artist_id.in_(artist_ids),
                other.artist_id.in_(artist_ids),
                one.artist_id < other.artist_id,
            )
            .distinct()
        )
        return {
            (one_id, other_id)
            for one_id, other_id in rows
            if one_id is not None and other_id is not None
        }

    @db_operation("get_artist_answers")
    async def get_answers(
        self, artist_ids: Collection[UUID], *, user_id: str
    ) -> list[ArtistAnswer]:
        """The user's answers that name any of these artists."""
        if not artist_ids:
            return []
        rows = await self.session.execute(
            select(
                DBArtistAnswer.artist_id,
                DBArtistAnswer.other_id,
                DBArtistAnswer.same,
                DBArtistAnswer.answered_at,
            ).where(
                DBArtistAnswer.user_id == user_id,
                or_(
                    DBArtistAnswer.artist_id.in_(artist_ids),
                    DBArtistAnswer.other_id.in_(artist_ids),
                ),
            )
        )
        return [
            ArtistAnswer((artist_id, other_id), same, answered_at)
            for artist_id, other_id, same, answered_at in rows
        ]

    @db_operation("save_artist_answers")
    async def save_answers(
        self, answers: Sequence[ArtistAnswer], *, user_id: str
    ) -> None:
        """Store each answer in the place of an older one about the same two."""
        if not answers:
            return
        insert = pg_insert(DBArtistAnswer).values([
            {
                "user_id": user_id,
                "artist_id": answer.pair[0],
                "other_id": answer.pair[1],
                "same": answer.same,
                "answered_at": answer.answered_at,
            }
            for answer in answers
        ])
        _ = await self.session.execute(
            insert.on_conflict_do_update(
                index_elements=["artist_id", "other_id"],
                set_={
                    "same": insert.excluded.same,
                    "answered_at": insert.excluded.answered_at,
                },
                where=DBArtistAnswer.user_id == user_id,
            )
        )

    @db_operation("forget_artist_answers")
    async def forget_answers(self, pairs: Collection[Pair], *, user_id: str) -> None:
        """Delete what the user answered about these pairs."""
        if not pairs:
            return
        _ = await self.session.execute(
            delete(DBArtistAnswer).where(
                DBArtistAnswer.user_id == user_id,
                in_batch(
                    [DBArtistAnswer.artist_id, DBArtistAnswer.other_id], list(pairs)
                ),
            )
        )

    @db_operation("set_artist_leads")
    async def set_leads(
        self, leads: Mapping[UUID, UUID | None], *, user_id: str
    ) -> None:
        """Write which artist each one is shown with; None for itself."""
        if not leads:
            return
        shown = batch_table(
            "shown",
            [column("artist_id", PGUUID()), column("lead_id", PGUUID())],
            list(leads.items()),
        )
        _ = await self.session.execute(
            update(DBArtist)
            .where(DBArtist.id == shown.c.artist_id, DBArtist.user_id == user_id)
            .values(lead_id=shown.c.lead_id, updated_at=func.now())
        )


__all__ = ["ArtistGroupRepository"]
