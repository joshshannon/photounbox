"""Google OAuth 2.0 Web Application authorization flow helper (Production mode)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import os
import secrets
import threading
import time
from typing import Optional

from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from .config import AppConfig, ConfigError, validate_account_name

logger = logging.getLogger(__name__)

# Allow Google to return equivalent/reordered scopes without raising oauthlib warnings
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

OAUTH_STATE_TTL_SECONDS = 900  # 15 minutes


@dataclass
class PendingOAuthState:
    """In-memory CSRF + PKCE state for an in-flight Google OAuth authorization."""

    state: str
    account_name: str
    drive_folder: str
    reconnect_account_id: Optional[int]
    code_verifier: Optional[str]
    created_monotonic: float


@dataclass(frozen=True)
class OAuthTokenBundle:
    """Tokens and profile email returned after exchanging an authorization code."""

    access_token: Optional[str]
    refresh_token: str
    token_uri: str
    token_expiry: Optional[str]
    scopes: list[str]
    email: Optional[str]


class OAuthFlowError(RuntimeError):
    """Raised when Google OAuth authorization or token exchange fails."""


def _build_client_config(config: AppConfig) -> dict:
    if not config.oauth_configured:
        raise OAuthFlowError(
            "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be configured in environment variables."
        )
    return {
        "web": {
            "client_id": config.google_client_id,
            "client_secret": config.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [config.oauth_redirect_uri],
        }
    }


class GoogleOAuthManager:
    """Manages CSRF/PKCE state and token exchange for connecting Google accounts via Web UI."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._pending: dict[str, PendingOAuthState] = {}

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = [
            k
            for k, v in self._pending.items()
            if (now - v.created_monotonic) > OAUTH_STATE_TTL_SECONDS
        ]
        for k in expired:
            self._pending.pop(k, None)

    def start_flow(
        self,
        *,
        account_name: str,
        drive_folder: str = "Takeout",
        reconnect_account_id: Optional[int] = None,
    ) -> tuple[str, str]:
        """Generate a Google OAuth 2.0 consent URL and store CSRF/PKCE state.

        Returns (authorization_url, state).
        """
        try:
            clean_name = validate_account_name(account_name)
        except ConfigError as exc:
            raise OAuthFlowError(str(exc)) from exc

        clean_folder = drive_folder.strip().strip("/") or "Takeout"
        client_config = _build_client_config(self.config)
        state = secrets.token_urlsafe(32)

        flow = Flow.from_client_config(
            client_config,
            scopes=[self.config.google_drive_scope],
            redirect_uri=self.config.oauth_redirect_uri,
        )
        auth_url, _ = flow.authorization_url(
            access_type="offline",
            prompt="consent",
            include_granted_scopes="true",
            state=state,
        )
        code_verifier = getattr(flow, "code_verifier", None)

        with self._lock:
            self._prune_expired()
            self._pending[state] = PendingOAuthState(
                state=state,
                account_name=clean_name,
                drive_folder=clean_folder,
                reconnect_account_id=reconnect_account_id,
                code_verifier=code_verifier,
                created_monotonic=time.monotonic(),
            )

        return auth_url, state

    def consume_state(self, state: str) -> PendingOAuthState:
        """Pop and validate an in-flight OAuth state token."""
        with self._lock:
            self._prune_expired()
            pending = self._pending.pop(state, None)
        if pending is None:
            raise OAuthFlowError(
                "Invalid or expired OAuth state. Please start connecting the account again."
            )
        return pending

    def exchange_code(self, *, code: str, code_verifier: Optional[str]) -> OAuthTokenBundle:
        """Exchange an OAuth authorization code for access + refresh tokens and account email."""
        client_config = _build_client_config(self.config)
        flow = Flow.from_client_config(
            client_config,
            scopes=[self.config.google_drive_scope],
            redirect_uri=self.config.oauth_redirect_uri,
        )
        if code_verifier:
            flow.code_verifier = code_verifier

        try:
            flow.fetch_token(code=code)
        except Exception as exc:
            raise OAuthFlowError(f"Failed to exchange OAuth code with Google: {exc}") from exc

        creds = flow.credentials
        if not creds.refresh_token:
            raise OAuthFlowError(
                "Google did not return a refresh token. Revoke existing app access in your Google Account "
                "security settings and try connecting again."
            )

        email: Optional[str] = None
        try:
            service = build("drive", "v3", credentials=creds, cache_discovery=False)
            about = service.about().get(fields="user(emailAddress)").execute()
            email = about.get("user", {}).get("emailAddress")
        except Exception as exc:
            logger.warning("Could not fetch Google Drive account email after OAuth: %s", exc)

        expiry_iso: Optional[str] = None
        if creds.expiry is not None:
            dt = creds.expiry
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            expiry_iso = dt.astimezone(timezone.utc).isoformat()

        scopes = list(creds.scopes) if creds.scopes else [self.config.google_drive_scope]
        return OAuthTokenBundle(
            access_token=creds.token,
            refresh_token=creds.refresh_token,
            token_uri=creds.token_uri or "https://oauth2.googleapis.com/token",
            token_expiry=expiry_iso,
            scopes=scopes,
            email=email,
        )
