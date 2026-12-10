"""Keyring-only provider API keys, with safe error messages."""

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

from avr.domain.errors import CredentialError

SERVICE = "auto-vote"
REFERENCE = "captcha:2captcha"


def read_key() -> str | None:
    """Read the configured key without exposing it in diagnostics."""
    try:
        return keyring.get_password(SERVICE, REFERENCE)
    except KeyringError:
        raise CredentialError(
            "Could not read the CAPTCHA keyring entry"
        ) from None


def store_key(value: str) -> None:
    """Store a nonempty API key in the operating system keyring."""
    if (
        not value.strip()
        or len(value) > 512
        or any(c.isspace() for c in value)
    ):
        raise CredentialError(
            "The API key must be nonempty without whitespace"
        )
    try:
        keyring.set_password(SERVICE, REFERENCE, value)
    except KeyringError:
        raise CredentialError(
            "Could not store the CAPTCHA keyring entry"
        ) from None


def delete_key() -> None:
    """Remove the provider credential, tolerating an absent entry."""
    try:
        keyring.delete_password(SERVICE, REFERENCE)
    except PasswordDeleteError:
        if read_key() is not None:
            raise CredentialError(
                "Could not delete the CAPTCHA keyring entry"
            ) from None
    except KeyringError:
        raise CredentialError(
            "Could not delete the CAPTCHA keyring entry"
        ) from None
