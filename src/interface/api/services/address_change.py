"""The rules for a new address on an account, in the order they are asked.

It uses the sign-in service and the owner's table directly, under the credential
carve-out: this is how a user signs in, not domain data.
"""

import re
from typing import Final

from pydantic import SecretStr

from src.config import get_logger, settings
from src.domain.exceptions import AddressChangeRefusedError, ServiceUnavailableError
from src.infrastructure.persistence.repositories.account_address import (
    current_address,
    replace_address,
)
from src.infrastructure.services.sign_in_service import SignInService
from src.interface.api.auth_gate import parse_allowed_emails

logger = get_logger(__name__)

# Only what can't be an address. The sign-in service is stricter, and the code
# has to arrive.
_ADDRESS: Final = re.compile(r"[^\s@,]+@[^\s@,]+\.[^\s@,]+")


async def address_now(user_id: str) -> str:
    """The address that the account has. A token can name an older one."""
    address = await current_address(user_id)
    if address is None:
        raise ServiceUnavailableError("This account isn't in the sign-in service.")
    return address


def usable_address(typed: str, current: str) -> str:
    """The typed address as the sign-in service writes it, or a refusal.

    It doesn't say whether the address has an account: only its owner may know.
    """
    new = typed.strip().lower()
    if not _ADDRESS.fullmatch(new):
        raise AddressChangeRefusedError("INVALID_EMAIL")
    if new == current.lower():
        raise AddressChangeRefusedError("ADDRESS_UNCHANGED")
    allowed = parse_allowed_emails(settings.server.allowed_emails)
    if allowed is not None and new not in allowed:
        raise AddressChangeRefusedError("ADDRESS_NOT_ALLOWED")
    return new


async def change_address(
    service: SignInService,
    user_id: str,
    typed: str,
    *,
    code: SecretStr,
    password: SecretStr,
    current_code: SecretStr | None,
) -> None:
    """Move an account to a new address, once two things are proven.

    ``code`` proves that the new address is the user's own. A session can be
    stolen, so the user also proves who they are: with the account's password, or
    with a code that the current address got. That code is worth as much, because
    the same mailbox can set a new password.
    """
    current = await address_now(user_id)
    new = usable_address(typed, current)

    if await service.address_has_account(new, code):
        raise AddressChangeRefusedError("ADDRESS_TAKEN")
    if current_code is not None:
        await _check_current_code(service, current, current_code)
    else:
        await service.check_password(current, password, user_id)

    await replace_address(user_id, current=current, new=new)
    logger.info("account_address_changed", user_id=user_id)


async def _check_current_code(
    service: SignInService, current: str, code: SecretStr
) -> None:
    try:
        await service.check_confirmation_code(current, code)
    except AddressChangeRefusedError as refusal:
        if refusal.code != "INVALID_OTP":
            raise
        # The page has two codes, so it has to know which one is wrong.
        raise AddressChangeRefusedError("INVALID_CURRENT_OTP") from None
