"""Encrypting the credentials a bank gives us for its own systems.

Until now a connector could only name an environment variable. That kept secrets out of the
database, which is the right instinct, but it meant onboarding a bank's API key required a host
change and a restart — so the "configure it in the console" story stopped one field short of
being true, and the person configuring the integration was never the person who could finish it.

This stores the credential instead, encrypted, so the console can complete the job. Three rules
make that safe enough to be worth doing:

  * **Encrypted at rest with a key the database does not hold.** A dump of the table is useless
    without the key, which lives in the environment. That is the whole point: the secret moves
    from "in an env var" to "in the database, locked by an env var", so there is exactly one
    thing to protect rather than one per tenant per provider.
  * **Write-only across the API.** There is no endpoint that returns a stored credential, in
    plaintext or otherwise. It goes in and it is used; it never comes back out. The console can
    tell you a credential *is set* and when, and nothing more.
  * **The environment still wins where it is set.** Existing deployments keep working unchanged,
    and an operator who prefers a secrets manager can keep using one. Stored credentials are the
    fallback, not a replacement — see ``bank_connector.resolve_credential``.

Fernet is AES-128-CBC with an HMAC, which is the right shape here: short strings, symmetric,
authenticated, and the ciphertext carries its own timestamp so a rotation can be reasoned about.
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings
from app.observability import get_logger

_logger = get_logger(__name__)


class SecretBoxUnavailable(Exception):
    """No usable encryption key. Storing or reading a credential is impossible."""


def _derive_key(material: str) -> bytes:
    """A Fernet key from arbitrary secret material.

    SHA-256 gives exactly the 32 bytes Fernet wants, and urlsafe-base64 is the encoding it
    expects. Deterministic on purpose: the same material always yields the same key, so a
    restart can still read what the previous process wrote.
    """
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _key() -> bytes:
    """The key to encrypt with, or raise.

    ``CONNECTOR_SECRET_KEY`` is the one to set in any real deployment — a value that exists for
    this and nothing else, so it can be rotated without touching session signing.

    Falling back to ``SECRET_KEY`` is deliberate and has a cost worth stating plainly: it means
    the feature works the moment you pull this branch, with nothing new to configure, but
    **rotating SECRET_KEY then makes every stored credential unreadable.** They are not lost
    dangerously — a credential that cannot be decrypted falls back to the environment variable
    and the console shows it needs re-entering — but they do have to be re-entered.
    """
    explicit = (getattr(settings, "connector_secret_key", "") or "").strip()
    if explicit:
        # Accept either a real Fernet key or any passphrase, so an operator cannot get this
        # wrong by pasting something that is merely strong rather than correctly encoded.
        try:
            Fernet(explicit.encode("utf-8"))
            return explicit.encode("utf-8")
        except Exception:  # noqa: BLE001 - not a Fernet key, treat it as material
            return _derive_key(explicit)
    base = (getattr(settings, "secret_key", "") or "").strip()
    if not base:
        raise SecretBoxUnavailable(
            "neither CONNECTOR_SECRET_KEY nor SECRET_KEY is set — cannot encrypt credentials"
        )
    return _derive_key(base)


def available() -> bool:
    """Whether credentials can be stored at all, without raising to ask."""
    try:
        _key()
        return True
    except SecretBoxUnavailable:
        return False


def encrypt(plaintext: str) -> bytes:
    """Ciphertext for a credential. Raises SecretBoxUnavailable if there is no key."""
    value = str(plaintext or "")
    if not value:
        raise ValueError("refusing to encrypt an empty credential")
    return Fernet(_key()).encrypt(value.encode("utf-8"))


def decrypt(ciphertext: bytes | None) -> str | None:
    """The credential, or None if it cannot be read.

    Never raises for bad input. A credential that will not decrypt — wrong key after a rotation,
    a truncated column — must degrade to "not available" so the caller falls through to the
    environment variable, rather than taking down every card block at the bank with a stack
    trace. The log line is the thing that gets somebody to re-enter it.
    """
    if not ciphertext:
        return None
    try:
        return Fernet(_key()).decrypt(bytes(ciphertext)).decode("utf-8")
    except (InvalidToken, SecretBoxUnavailable, ValueError, TypeError) as exc:
        _logger.error(
            "connector_secret_undecryptable",
            error=type(exc).__name__,
            hint="CONNECTOR_SECRET_KEY may have changed; the credential must be re-entered",
        )
        return None
