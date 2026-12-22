"""Use case runner with session/UoW lifecycle management.

The entry point for executing use cases with proper database session and
unit-of-work wiring. Both CLI (via run_async) and FastAPI (via Depends) should
use this runner — zero business logic duplication. Work that must see every
user's rows uses ``system_runner`` instead.
"""

from collections.abc import Awaitable, Callable
from contextlib import ExitStack

from src.domain.repositories.uow import UnitOfWorkProtocol


async def execute_use_case[TResult](
    use_case_factory: Callable[[UnitOfWorkProtocol], Awaitable[TResult]],
    user_id: str | None = None,
    *,
    rollback: bool = True,
    statement_timeout: str | None = None,
) -> TResult:
    """Run a use case with proper session/UoW lifecycle.

    Creates a database session, wraps it in a UnitOfWork, passes it to the
    factory function, and returns the result. Session is committed on success,
    rolled back on failure.

    When ``user_id`` is provided, sets the ContextVar that feeds the
    ``after_begin`` event handler — this calls ``SET LOCAL app.user_id``
    on the PostgreSQL transaction for RLS enforcement.  ``None`` is for
    background work on tables that have no policy, such as schedules.

    Args:
        use_case_factory: Async callable that receives a UoW and returns a result.
            Typically constructs and executes a use case.
        user_id: The acting user, or ``None`` for background work that has none.
        rollback: When ``False``, an exception closes the session without an
            explicit ``rollback()`` first. Only ``services/run_lifecycle.py``
            wants this: it writes terminal run status *during* failure
            teardown, when the connection may already be unhappy and a
            rollback round-trip can raise or hang on top of the original
            error. ``close()`` discards the uncommitted work either way, so
            the committed/not-committed outcome is identical.
        statement_timeout: PostgreSQL interval literal (e.g.
            ``BusinessLimits.BULK_IMPORT_STATEMENT_TIMEOUT``) applied to every
            transaction the use case opens, for bulk work whose statements
            outlive the 30s connection default. ``None`` keeps that default.

    Returns:
        The result of the use case execution.

    Example::

        result = await execute_use_case(
            lambda uow: SyncLikesUseCase(uow).execute(command),
            user_id=user_id,
        )
    """
    from src.infrastructure.persistence.database.db_connection import get_session
    from src.infrastructure.persistence.database.user_context import (
        statement_timeout_context,
        system_context,
        user_context,
    )
    from src.infrastructure.persistence.repositories.factories import get_unit_of_work

    async with get_session(rollback=rollback) as session:
        uow = get_unit_of_work(session)
        with ExitStack() as stack:
            if user_id is not None:
                _ = stack.enter_context(user_context(user_id))
            else:
                # No user_id means cross-tenant work on tables that have no
                # row-level security policy (the sweeper, the scheduler); work on
                # a table with one goes through ``system_runner``. Declaring it
                # lets the session layer refuse an *accidental* default-user
                # transaction without also refusing these.
                _ = stack.enter_context(system_context())
            if statement_timeout is not None:
                _ = stack.enter_context(statement_timeout_context(statement_timeout))
            return await use_case_factory(uow)
