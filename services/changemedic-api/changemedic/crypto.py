"""Encryption for credentials stored in the database.

A GitHub token is write-only through the API, but write-only is not the same as
encrypted at rest: anyone with a copy of the DB file used to be able to read it.
Values written through this module are prefixed ``enc:`` and encrypted with a
Fernet key. The key comes from ``CM_TOKEN_ENCRYPTION_KEY``; when that is missing
a per-install key is generated in the data directory (mode 0600) so a local or
demo install still works, and the fact is logged.

Values without the prefix are read as legacy plaintext. That keeps existing
databases readable until the connection is saved again.
"""

from __future__ import annotations

import base64
import hashlib
import logging
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from .config import get_settings

log = logging.getLogger("changemedic.crypto")
PREFIX = "enc:"


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    settings = get_settings()
    key = (settings.token_encryption_key or "").strip()
    if not key:
        path = settings.data_dir / ".token_key"
        if path.exists():
            key = path.read_text().strip()
        else:
            key = Fernet.generate_key().decode()
            settings.data_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(key)
            path.chmod(0o600)
            log.warning(
                "CM_TOKEN_ENCRYPTION_KEY is unset; generated a local key at %s. "
                "Set the env var in production so credentials survive a data-dir rebuild.",
                path,
            )
    if not key.endswith("="):
        # A plain passphrase is accepted too; derive a valid 32-byte key from it.
        key = base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()).decode()
    return Fernet(key.encode())


def encrypt(value: str) -> str:
    if not value:
        return ""
    return PREFIX + _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    if not value:
        return ""
    if not value.startswith(PREFIX):
        return value  # written before encryption was added
    try:
        return _fernet().decrypt(value[len(PREFIX) :].encode()).decode()
    except InvalidToken:
        log.error("stored credential could not be decrypted (key rotated?)")
        return ""
