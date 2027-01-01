"""Google OAuth 2.0 Web Application authorization flow helper (Production mode)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hmac
import logging
import os
import secrets
import threading
import time
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request as UrlRequest, urlopen

from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from .auth_session import sanitize_next_path
from .config import AppConfig, ConfigError, validate_account_name

logger = logging.getLogger(__name__)

# Allow Google to return equivalent/reordered scopes without raising oauthlib warnings
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

OAUTH_STATE_TTL_SECONDS = 900  # 15 minutes
MAX_PENDING_OAUTH_STATES = 64
MAX_PENDING_OIDC_STATES = 128
GOOGLE_TOKEN_REVOKE_URI = "https://oauth2.googleapis.com/revoke"
OAUTH_REVOKE_TIMEOUT_SECONDS = 5.0
OIDC_BIND_COOKIE_NAME = "photounbox_oidc_bind"
OIDC_LOGIN_SCOPES = ["openid", "email", "profile"]


@dataclass
class PendingOAuthState:
    """In-memory CSRF + PKCE state for an in-flight Google Drive account OAuth flow."""

    state: str
    account_name: str
    drive_folder: str
    reconnect_account_id: Optional[int]
    code_verifier: Optional[str]
    created_monotonic: float
    initiated_by_sub: Optional[str] = None


@dataclass
class PendingOidcState:
    """In-memory CSRF + PKCE + nonce + browser-binding state for an in-flight Google OIDC sign-in."""

    state: str
    nonce: str
    next_path: str
    code_verifier: Optional[str]
    created_monotonic: float
    bind_token: str = ""


@dataclass(frozen=True)
class OAuthTokenBundle:
    """Refresh token and profile email returned after exchanging an authorization code."""

    refresh_token: str
    token_uri: str
    scopes: list[str]
    email: Optional[str]


@dataclass(frozen=True)
class OidcUserClaims:
    """Verified identity claims returned by Google OIDC ID token validation."""

    sub: str
    email: str
    email_verified: bool
    name: str
    picture: Optional[str] = None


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

    def __init__(
        self,
        config: AppConfig,
        *,
        max_pending_oauth: int = MAX_PENDING_OAUTH_STATES,
        max_pending_oidc: int = MAX_PENDING_OIDC_STATES,
    ) -> None:
        self.config = config
        self._max_pending_oauth = max(1, int(max_pending_oauth))
        self._max_pending_oidc = max(1, int(max_pending_oidc))
        self._lock = threading.Lock()
        self._pending: dict[str, PendingOAuthState] = {}
        self._pending_oidc: dict[str, PendingOidcState] = {}

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = [
            k
            for k, v in self._pending.items()
            if (now - v.created_monotonic) > OAUTH_STATE_TTL_SECONDS
        ]
        for k in expired:
            self._pending.pop(k, None)

        expired_oidc = [
            k
            for k, v in self._pending_oidc.items()
            if (now - v.created_monotonic) > OAUTH_STATE_TTL_SECONDS
        ]
        for k in expired_oidc:
            self._pending_oidc.pop(k, None)

    def is_oidc_state(self, state: str) -> bool:
        """Return True if the given callback state belongs to an in-flight OIDC sign-in."""
        with self._lock:
            self._prune_expired()
            return state in self._pending_oidc

    def discard_state(self, state: Optional[str]) -> None:
        """Discard any pending OAuth or OIDC state entry (e.g. on provider error callbacks)."""
        if not state:
            return
        with self._lock:
            self._prune_expired()
            self._pending.pop(state, None)
            self._pending_oidc.pop(state, None)

    def start_oidc_login(
        self,
        *,
        next_path: str = "/",
        bind_token: Optional[str] = None,
    ) -> tuple[str, str]:
        """Generate a Google OIDC sign-in URL reusing the configured OAuth web client."""
        client_config = _build_client_config(self.config)
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(24)
        clean_next = sanitize_next_path(next_path)

        flow = Flow.from_client_config(
            client_config,
            scopes=OIDC_LOGIN_SCOPES,
            redirect_uri=self.config.oauth_redirect_uri,
        )
        auth_url, _ = flow.authorization_url(
            access_type="online",
            prompt="select_account",
            state=state,
            nonce=nonce,
        )
        code_verifier = getattr(flow, "code_verifier", None)

        with self._lock:
            self._prune_expired()
            while len(self._pending_oidc) >= self._max_pending_oidc:
                oldest_key = next(iter(self._pending_oidc))
                self._pending_oidc.pop(oldest_key, None)
            self._pending_oidc[state] = PendingOidcState(
                state=state,
                nonce=nonce,
                next_path=clean_next,
                code_verifier=code_verifier,
                created_monotonic=time.monotonic(),
                bind_token=(bind_token or ""),
            )

        return auth_url, state

    def consume_oidc_state(
        self,
        state: str,
        *,
        bind_token: Optional[str] = None,
    ) -> PendingOidcState:
        """Pop and validate an in-flight OIDC login state token and browser binding."""
        with self._lock:
            self._prune_expired()
            pending = self._pending_oidc.pop(state, None)
        if pending is None:
            raise OAuthFlowError("Invalid or expired sign-in state. Please try signing in again.")
        if pending.bind_token:
            if not bind_token or not hmac.compare_digest(pending.bind_token, bind_token):
                raise OAuthFlowError(
                    "Sign-in browser verification failed. Please try signing in again."
                )
        return pending

    def exchange_oidc_code(
        self,
        *,
        code: str,
        code_verifier: Optional[str],
        expected_nonce: str,
    ) -> OidcUserClaims:
        """Exchange an OIDC authorization code and cryptographically verify Google's ID token."""
        client_config = _build_client_config(self.config)
        flow = Flow.from_client_config(
            client_config,
            scopes=OIDC_LOGIN_SCOPES,
            redirect_uri=self.config.oauth_redirect_uri,
        )
        if code_verifier:
            flow.code_verifier = code_verifier

        try:
            token_response = flow.fetch_token(code=code)
        except Exception as exc:
            logger.warning("Failed to exchange Google sign-in code: %s", exc)
            raise OAuthFlowError(
                "Failed to exchange Google sign-in code. Check PhotoUnbox server logs for details."
            ) from exc

        raw_id_token: Optional[str] = None
        if isinstance(token_response, dict):
            raw_id_token = token_response.get("id_token")
        if not raw_id_token:
            raw_id_token = getattr(flow.credentials, "id_token", None)
        if not raw_id_token or not isinstance(raw_id_token, str):
            raise OAuthFlowError("Google did not return an OIDC ID token.")

        try:
            claims = google_id_token.verify_oauth2_token(
                raw_id_token,
                google_requests.Request(),
                audience=self.config.google_client_id,
                clock_skew_in_seconds=10,
            )
        except Exception as exc:
            logger.warning("Invalid Google ID token: %s", exc)
            raise OAuthFlowError(
                "Google ID token verification failed. Please try signing in again."
            ) from exc

        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, expected_nonce):
            raise OAuthFlowError("OIDC nonce verification failed. Please try signing in again.")

        email = str(claims.get("email") or "").strip().lower()
        sub = str(claims.get("sub") or "").strip()
        email_verified = bool(claims.get("email_verified"))
        if not email or not sub:
            raise OAuthFlowError("Google ID token is missing required email or subject claims.")

        raw_name = claims.get("name")
        name = (
            str(raw_name).strip()
            if isinstance(raw_name, str) and raw_name.strip()
            else email.split("@")[0]
        )
        raw_picture = claims.get("picture")
        picture = (
            str(raw_picture).strip()
            if isinstance(raw_picture, str) and raw_picture.strip()
            else None
        )
        return OidcUserClaims(
            sub=sub,
            email=email,
            email_verified=email_verified,
            name=name,
            picture=picture,
        )

    def start_flow(
        self,
        *,
        account_name: str,
        drive_folder: str = "Takeout",
        reconnect_account_id: Optional[int] = None,
        initiated_by_sub: Optional[str] = None,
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
            while len(self._pending) >= self._max_pending_oauth:
                oldest_key = next(iter(self._pending))
                self._pending.pop(oldest_key, None)
            self._pending[state] = PendingOAuthState(
                state=state,
                account_name=clean_name,
                drive_folder=clean_folder,
                reconnect_account_id=reconnect_account_id,
                code_verifier=code_verifier,
                created_monotonic=time.monotonic(),
                initiated_by_sub=initiated_by_sub,
            )

        return auth_url, state

    def consume_state(
        self,
        state: str,
        *,
        expected_sub: Optional[str] = None,
    ) -> PendingOAuthState:
        """Pop and validate an in-flight OAuth state token and optional initiating user."""
        with self._lock:
            self._prune_expired()
            pending = self._pending.pop(state, None)
        if pending is None:
            raise OAuthFlowError(
                "Invalid or expired OAuth state. Please start connecting the account again."
            )
        if pending.initiated_by_sub:
            if not expected_sub or not hmac.compare_digest(pending.initiated_by_sub, expected_sub):
                raise OAuthFlowError(
                    "OAuth session mismatch. Please start connecting the account again from your signed-in session."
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
            logger.warning("Failed to exchange OAuth code with Google: %s", exc)
            raise OAuthFlowError(
                "Failed to exchange OAuth code with Google. Check PhotoUnbox server logs for details."
            ) from exc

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

        scopes = list(creds.scopes) if creds.scopes else [self.config.google_drive_scope]
        return OAuthTokenBundle(
            refresh_token=creds.refresh_token,
            token_uri=creds.token_uri or "https://oauth2.googleapis.com/token",
            scopes=scopes,
            email=email,
        )

    def revoke_token(
        self,
        token: str,
        *,
        timeout: float = OAUTH_REVOKE_TIMEOUT_SECONDS,
    ) -> bool:
        """Best-effort revocation of a Google OAuth refresh token via Google's revocation endpoint.

        Returns True when Google confirms revocation (HTTP 200) or reports the token is already
        invalid/revoked (HTTP 400). Never raises or logs the token value.
        """
        cleaned = (token or "").strip()
        if not cleaned:
            return False
        body = urlencode({"token": cleaned}).encode("ascii")
        req = UrlRequest(
            GOOGLE_TOKEN_REVOKE_URI,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                return int(getattr(resp, "status", 200)) == 200
        except HTTPError as exc:
            if exc.code == 400:
                logger.info("Google OAuth token was already expired or revoked (HTTP 400)")
                return True
            logger.warning(
                "Google OAuth token revocation returned HTTP %s; local account still removed",
                exc.code,
            )
            return False
        except (URLError, OSError, TimeoutError) as exc:
            logger.warning(
                "Could not reach Google token revocation endpoint (%s); local account still removed",
                type(exc).__name__,
            )
            return False
