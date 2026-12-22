"""Use case runner for work that spans every user.

``runner.execute_use_case`` connects as the app's role, which the row-level
security policies limit to one user. This runner connects as the table owner.
An import-linter contract names the only callers: the startup run reaper, the
deploy busy gate and the admin reset.
"""

from collections.abc import Awaitable, Callable

from src.domain.repositories.uow import UnitOfWorkProtocol


async def execute_system_use_case[TResult](
    use_case_factory: Callable[[UnitOfWorkProtocol], Awaitable[TResult]],
) -> TResult:
    """Run a use case that must see the rows of every user.

    Raises an error, and never returns a partial result, when the database role
    cannot see all rows.
    """
    from src.infrastructure.persistence.database.system_engine import get_system_session
    from src.infrastructure.persistence.repositories.factories import get_unit_of_work

    async with get_system_session() as session:
        return await use_case_factory(get_unit_of_work(session))
