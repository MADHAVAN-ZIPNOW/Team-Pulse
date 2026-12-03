"""Encryption at rest for any GitHub credential GIT SHIELD stores, plus secret masking.

Same approach as the meeting store: a Fernet key derived from SESSION_SECRET, so no extra secret has
to be managed. GITSHIELD_ENCRYPTION_KEYS (comma-separated Fernet keys, first one encrypts, all decrypt)
may be set instead to allow rotation independent of SESSION_SECRET.
"""
import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class CryptoError(RuntimeError):
    pass


def _fernet(keys: str | None = None) -> MultiFernet:
    raw = keys if keys is not None else os.getenv("GITSHIELD_ENCRYPTION_KEYS", "")
    parts = [k.strip() for k in raw.split(",") if k.strip()]
    if parts:
        try:
            return MultiFernet([Fernet(k.encode()) for k in parts])
        except ValueError as exc:
            raise CryptoError("GITSHIELD_ENCRYPTION_KEYS contains an invalid Fernet key") from exc
    if keys is not None:  # explicit but empty
        raise CryptoError("no encryption key configured")
    from ..config import get_settings
    secret = get_settings().session_secret
    if not os.getenv("SESSION_SECRET", "").strip():
        raise CryptoError("SESSION_SECRET is not set; stored credentials could not be read after a restart")
    return MultiFernet([Fernet(base64.urlsafe_b64encode(hashlib.sha256(("gitshield:" + secret).encode()).digest()))])


def encrypt_secret(plaintext: str, keys: str | None = None) -> str:
    return _fernet(keys).encrypt(plaintext.encode()).decode()


def decrypt_secret(token: str, keys: str | None = None) -> str:
    try:
        return _fernet(keys).decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise CryptoError("cannot decrypt: wrong key or corrupted data") from exc


def rotate_secret(token: str, keys: str | None = None) -> str:
    """Re-encrypt under the primary (first) key."""
    return _fernet(keys).rotate(token.encode()).decode()


def mask_secret(value: str, visible: int = 4) -> str:
    """Safe preview for the UI: never more than the last `visible` characters, nothing for short values."""
    if len(value) <= visible * 3:
        return "*" * 8
    return "*" * 8 + value[-visible:]
