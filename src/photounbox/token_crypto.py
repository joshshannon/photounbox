"""AES-256-GCM authenticated encryption with AAD for OAuth 2.0 refresh tokens stored in SQLite."""

from __future__ import annotations

import base64
import binascii
import hmac
import os
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import ConfigError

ENCRYPTED_TOKEN_PREFIX = "enc:aes256gcm:v1:"
AES_256_KEY_BYTES = 32
GCM_NONCE_BYTES = 12
GCM_TAG_BYTES = 16

KEY_GEN_COMMAND = "openssl rand -base64 32"


class TokenEncryptionError(RuntimeError):
    """Raised when an OAuth refresh token cannot be encrypted before persistence."""


class TokenDecryptionError(RuntimeError):
    """Raised when a stored OAuth refresh token cannot be decrypted or fails authentication."""


def account_refresh_token_aad(account_name: str) -> bytes:
    """Build Associated Data binding a ciphertext strictly to a specific account row & column."""
    return f"photounbox:accounts.refresh_token:{account_name}".encode("utf-8")


def generate_token_encryption_key() -> str:
    """Generate a new base64-encoded 32-byte (256-bit) AES-256-GCM encryption key."""
    return base64.b64encode(os.urandom(AES_256_KEY_BYTES)).decode("ascii")


def _decode_key_bytes(raw_key: Optional[str]) -> bytes:
    cleaned = (raw_key or "").strip()
    if not cleaned:
        raise ConfigError(
            "TOKEN_ENCRYPTION_KEY is required to encrypt Google OAuth refresh tokens at rest. "
            f"Generate one with: {KEY_GEN_COMMAND}"
        )
    # Accept both standard base64 (`openssl rand -base64 32`) and URL-safe base64
    normalized = cleaned.replace("-", "+").replace("_", "/")
    try:
        key_bytes = base64.b64decode(normalized.encode("ascii"), validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
        raise ConfigError(
            "Invalid TOKEN_ENCRYPTION_KEY: must be a base64-encoded 32-byte (256-bit) key "
            f"(44 characters). Generate one with: {KEY_GEN_COMMAND}"
        ) from exc
    if len(key_bytes) != AES_256_KEY_BYTES:
        raise ConfigError(
            f"Invalid TOKEN_ENCRYPTION_KEY: decoded key must be exactly {AES_256_KEY_BYTES} bytes "
            f"(256 bits), got {len(key_bytes)} bytes. Generate one with: {KEY_GEN_COMMAND}"
        )
    return key_bytes


def validate_token_encryption_key(raw_key: Optional[str]) -> str:
    """Validate TOKEN_ENCRYPTION_KEY and return the normalized key string.

    Raises ConfigError with generation instructions if missing or invalid.
    """
    _decode_key_bytes(raw_key)
    return (raw_key or "").strip()


def keys_are_equal(key_a: str, key_b: str) -> bool:
    """Return True if two valid base64 encryption keys decode to the exact same 32-byte key."""
    return hmac.compare_digest(_decode_key_bytes(key_a), _decode_key_bytes(key_b))


def is_encrypted_token(value: Optional[str]) -> bool:
    """Return True if a stored token string carries the versioned encryption prefix."""
    return isinstance(value, str) and value.startswith(ENCRYPTED_TOKEN_PREFIX)


class TokenCipher:
    """Encrypts and decrypts OAuth refresh tokens using AES-256-GCM with Associated Data (AAD)."""

    def __init__(self, key: str) -> None:
        self._aesgcm = AESGCM(_decode_key_bytes(key))

    def encrypt(self, plaintext: str, *, associated_data: bytes) -> str:
        """Encrypt a non-empty refresh token string bound to `associated_data`."""
        if not isinstance(plaintext, str) or not plaintext:
            raise TokenEncryptionError("Cannot encrypt an empty OAuth refresh token.")
        if not associated_data:
            raise TokenEncryptionError("Associated data (AAD) must be non-empty.")
        nonce = os.urandom(GCM_NONCE_BYTES)
        ciphertext_and_tag = self._aesgcm.encrypt(
            nonce,
            plaintext.encode("utf-8"),
            associated_data,
        )
        encoded = base64.urlsafe_b64encode(nonce + ciphertext_and_tag).decode("ascii")
        return f"{ENCRYPTED_TOKEN_PREFIX}{encoded}"

    def decrypt(self, stored: Optional[str], *, associated_data: bytes) -> str:
        """Decrypt a version-prefixed stored refresh token string and verify `associated_data`.

        Raises TokenDecryptionError if the value is empty, unencrypted, corrupted, tampered with,
        transplanted from another account row (AAD mismatch), or encrypted under a different key.
        """
        if not stored or not isinstance(stored, str):
            raise TokenDecryptionError(
                "Stored OAuth refresh token is missing — click Reconnect to re-authorize this Google account."
            )
        if not stored.startswith(ENCRYPTED_TOKEN_PREFIX):
            raise TokenDecryptionError(
                "Stored OAuth refresh token is not encrypted — click Reconnect to re-authorize this Google account."
            )
        encoded = stored[len(ENCRYPTED_TOKEN_PREFIX) :]
        if not encoded:
            raise TokenDecryptionError(
                "Stored OAuth refresh token is empty — click Reconnect to re-authorize this Google account."
            )
        try:
            blob = base64.urlsafe_b64decode(encoded.encode("ascii"))
        except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
            raise TokenDecryptionError(
                "Stored OAuth refresh token is corrupted — click Reconnect to re-authorize this Google account."
            ) from exc
        if len(blob) <= GCM_NONCE_BYTES + GCM_TAG_BYTES:
            raise TokenDecryptionError(
                "Stored OAuth refresh token is truncated — click Reconnect to re-authorize this Google account."
            )
        nonce = blob[:GCM_NONCE_BYTES]
        ciphertext_and_tag = blob[GCM_NONCE_BYTES:]
        try:
            plaintext_bytes = self._aesgcm.decrypt(nonce, ciphertext_and_tag, associated_data)
        except InvalidTag as exc:
            raise TokenDecryptionError(
                "Stored OAuth refresh token could not be decrypted (TOKEN_ENCRYPTION_KEY may have changed "
                "or token integrity check failed) — click Reconnect to re-authorize this Google account."
            ) from exc
        return plaintext_bytes.decode("utf-8")
