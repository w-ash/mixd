"""Who a test acts as.

``TEST_USER_ID`` is the tenant every fixture writes under unless a test names
its own. It is not ``"default"``: that is the user context's own fallback, so a
code path that forgets to set a user would still find the test's rows.
"""

from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Final

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

TEST_USER_ID: Final = "test-user"

# The reasons for ``@pytest.mark.owner_role``. A test needs one of them, because
# on the owner's role it cannot notice a missing user context.
PREDICATE: Final = "the WHERE user_id predicate, which the policies would hide"
RUNS_AS_OWNER: Final = "production runs this code as the table owner"
BENEATH_POLICY: Final = "a constraint that the policy check would pre-empt"

_ACT_AS = text(
    "SELECT set_config('role', :role, true), set_config('app.user_id', :user, true)"
)


def _apply_identity(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    if transaction.parent is None:
        connection.execute(_ACT_AS, session.info["acting_as"])


def limit_to_app_role(session: AsyncSession, user_id: str) -> None:
    """Make every transaction of an owner's session act as the app, for one user.

    ``SET LOCAL ROLE`` drops the owner's rights, so the policies apply as they
    do to a login. The listener runs after the app's own ``after_begin`` hook,
    whose user comes from a context that this session does not enter.
    """
    session.info["acting_as"] = {"role": "mixd_app", "user": user_id}
    event.listen(session.sync_session, "after_begin", _apply_identity)


@asynccontextmanager
async def _switch(session: AsyncSession, **identity: str) -> AsyncGenerator[None]:
    before = session.info.get("acting_as")
    if before is None:  # the whole test runs as the owner
        yield
        return
    await session.flush()
    session.info["acting_as"] = before | identity
    await session.execute(_ACT_AS, session.info["acting_as"])
    try:
        yield
        await session.flush()
    finally:
        session.info["acting_as"] = before
    # Only after success: a failed statement leaves a transaction that accepts
    # nothing until a rollback, and the rollback restores the identity itself.
    await session.execute(_ACT_AS, before)


def as_owner(session: AsyncSession) -> AbstractAsyncContextManager[None]:
    """Bypass the policies inside the block, to seed or read any user's rows."""
    return _switch(session, role="none")


def acting_as(session: AsyncSession, user_id: str) -> AbstractAsyncContextManager[None]:
    """Act as another user inside the block, still under the policies."""
    return _switch(session, user=user_id)
