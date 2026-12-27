"""The address that the signed-in user's account has at the sign-in service.

The browser asks ``/check`` first, then has the service email the codes, and comes
back with them. A mixd without Neon Auth answers 404.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from src.config import settings
from src.domain.exceptions import NotFoundError
from src.infrastructure.services.sign_in_service import SignInService
from src.interface.api.deps import get_current_user_id
from src.interface.api.rate_limit import InMemoryRateLimiter
from src.interface.api.schemas.account import AddressChangeRequest, NewAddressRequest
from src.interface.api.services.address_change import (
    address_now,
    change_address,
    usable_address,
)

router = APIRouter(prefix="/account/address", tags=["account"])

# Each try checks a password, so a stolen session must not get many. It also keeps
# one user from using up what the service allows this server.
_limiter = InMemoryRateLimiter(
    max_requests=5, window_seconds=60, message="Too many tries. Wait a minute."
)


# Each answer tells whether an address is on the allowlist.
_check_limiter = InMemoryRateLimiter(
    max_requests=10, window_seconds=60, message="Too many tries. Wait a minute."
)


def sign_in_service(request: Request) -> SignInService:
    """The sign-in service of this mixd, or a 404 when it has none."""
    url = settings.server.neon_auth_url
    if not url:
        raise NotFoundError("This mixd has no sign-in service")
    return SignInService(url, origin=request.headers.get("origin"))


@router.post("/check", status_code=204, dependencies=[Depends(sign_in_service)])
async def check_new_address(
    body: NewAddressRequest, user_id: str = Depends(get_current_user_id)
) -> Response:
    """Refuse an address that the account can't have, before any code goes out."""
    _check_limiter.check(user_id)
    _ = usable_address(body.new_address, await address_now(user_id))
    return Response(status_code=204)


@router.post("", status_code=204)
async def change_account_address(
    body: AddressChangeRequest,
    service: Annotated[SignInService, Depends(sign_in_service)],
    user_id: str = Depends(get_current_user_id),
) -> Response:
    """Change the address, given the codes or the password that prove it."""
    _limiter.check(user_id)
    await change_address(
        service,
        user_id,
        body.new_address,
        code=body.code,
        password=body.password,
        current_code=body.current_code,
    )
    return Response(status_code=204)
