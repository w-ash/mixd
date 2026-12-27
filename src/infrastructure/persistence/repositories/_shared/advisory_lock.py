"""Advisory locks that a transaction holds for one user, or another named owner.

Each seam has a class id of its own in ``src/config/constants.py``. The other half
of the key comes from the owner's name.
"""

from typing import Final
import zlib

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_INT4_SIGN: Final = 2**31
_INT4_WRAP: Final = 2**32


def advisory_lock_keys(class_id: int, owner: str) -> tuple[int, int]:
    """The key pair for the two-int overload of ``pg_advisory_xact_lock``.

    Pure and deterministic: ``crc32(owner)``, moved into the signed int4 range.
    """
    raw = zlib.crc32(owner.encode())
    return (class_id, raw - _INT4_WRAP if raw >= _INT4_SIGN else raw)


async def take_advisory_lock(
    session: AsyncSession, keys: tuple[int, int], *, shared: bool = False
) -> None:
    """Wait for the lock and hold it until the transaction ends.

    Commit, rollback and connection loss all release it, so a failed writer
    never strands the next one. A caller that waits longer than the connection's
    ``lock_timeout`` fails with 55P03. Several transactions can have a ``shared``
    lock at once, but none beside one that is not.
    """
    take = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    class_id, obj_id = keys
    _ = await session.execute(
        text(f"SELECT {take}(:class_id, :obj_id)"),
        {"class_id": class_id, "obj_id": obj_id},
    )
