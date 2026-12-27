"""Request bodies for the change of an account's address."""

from pydantic import BaseModel, Field, SecretStr


class NewAddressRequest(BaseModel):
    """The address that an account is to have."""

    new_address: str = Field(max_length=254)


class AddressChangeRequest(NewAddressRequest):
    """The new address with what proves it, and what proves the user.

    ``code`` went to the new address. The user gives the account's ``password``,
    or the ``current_code`` that went to the current address.
    """

    code: SecretStr = Field(max_length=64)
    password: SecretStr = SecretStr("")
    current_code: SecretStr | None = Field(default=None, max_length=64)
