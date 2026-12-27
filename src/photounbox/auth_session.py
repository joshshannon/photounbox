"""Signed HttpOnly session cookie management for Google OIDC Web UI authentication."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Optional

from .config import AppConfig

SESSION_COOKIE_NAME = "photounbox_session"


@dataclass(frozen=True)
class SessionUser:
    """Authenticated Web UI user identity extracted from a verified Google OIDC ID token."""

    sub: str
    email: str
    name: str
    picture: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sub": self.sub,
            "email": self.email,
            "name": self.name,
            "picture": self.picture,
        }


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def sanitize_next_path(next_path: Optional[str]) -> str:
    """Ensure post-login redirects stay strictly on same-origin relative paths."""
    if not next_path:
        return "/"
    cleaned = next_path.strip()
    if (
        not cleaned.startswith("/")
        or cleaned.startswith("//")
        or cleaned.startswith("/\\")
        or "\r" in cleaned
        or "\n" in cleaned
    ):
        return "/"
    return cleaned


def resolve_session_secret(config: AppConfig) -> bytes:
    """Return the HMAC signing key from config or persist a generated key under DATA_DIR."""
    if config.auth_session_secret:
        return config.auth_session_secret.encode("utf-8")

    config.data_dir.mkdir(parents=True, exist_ok=True)
    secret_path = config.data_dir / ".session_secret"
    if secret_path.is_file():
        existing = secret_path.read_text(encoding="utf-8").strip()
        if existing:
            return existing.encode("utf-8")

    generated = secrets.token_hex(32)
    try:
        fd = os.open(str(secret_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (generated + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        return generated.encode("utf-8")
    except FileExistsError:
        existing = secret_path.read_text(encoding="utf-8").strip()
        if existing:
            return existing.encode("utf-8")
        return generated.encode("utf-8")


class SessionManager:
    """Creates and validates HMAC-SHA256 signed session tokens."""

    def __init__(self, secret: bytes, *, ttl_seconds: int) -> None:
        self._secret = secret
        self.ttl_seconds = max(60, int(ttl_seconds))

    @classmethod
    def from_config(cls, config: AppConfig) -> "SessionManager":
        return cls(
            resolve_session_secret(config),
            ttl_seconds=config.auth_session_ttl_hours * 3600,
        )

    def _sign(self, payload_b64: str) -> str:
        digest = hmac.new(
            self._secret,
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        return _b64url_encode(digest)

    def create_token(self, user: SessionUser, *, now: Optional[float] = None) -> str:
        ts = int(time.time() if now is None else now)
        payload = {
            "sub": user.sub,
            "email": user.email.strip().lower(),
            "name": user.name,
            "picture": user.picture,
            "iat": ts,
            "exp": ts + self.ttl_seconds,
        }
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        payload_b64 = _b64url_encode(raw)
        sig_b64 = self._sign(payload_b64)
        return f"{payload_b64}.{sig_b64}"

    def verify_token(
        self,
        token: Optional[str],
        *,
        now: Optional[float] = None,
    ) -> Optional[SessionUser]:
        if not token or "." not in token:
            return None
        parts = token.split(".")
        if len(parts) != 2:
            return None
        payload_b64, sig_b64 = parts
        expected_sig = self._sign(payload_b64)
        if not hmac.compare_digest(sig_b64, expected_sig):
            return None

        try:
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None

        ts = time.time() if now is None else now
        exp = payload.get("exp")
        if not isinstance(exp, (int, float)) or exp <= ts:
            return None

        email = payload.get("email")
        sub = payload.get("sub")
        name = payload.get("name")
        picture = payload.get("picture")
        if not isinstance(email, str) or not email.strip():
            return None
        if not isinstance(sub, str) or not sub.strip():
            return None

        clean_email = email.strip().lower()
        clean_name = name.strip() if isinstance(name, str) and name.strip() else clean_email.split("@")[0]
        clean_picture = picture.strip() if isinstance(picture, str) and picture.strip() else None
        return SessionUser(
            sub=sub.strip(),
            email=clean_email,
            name=clean_name,
            picture=clean_picture,
        )
