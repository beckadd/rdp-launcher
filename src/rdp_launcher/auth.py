"""OAuth2 Authorization Code + PKCE login and token refresh for AVD."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .aad_helper import (
    build_browser_command,
    ensure_handler_installed,
    wait_for_aad_redirect,
)
from .clouds import AVD_CLIENT_ID, AVD_REDIRECT_URI, AzureCloud
from .keyring import TokenBundle, TokenStore, create_default_token_store


class AuthError(RuntimeError):
    """Raised when Entra ID interactive sign-in or token refresh fails."""


def generate_pkce_pair() -> tuple[str, str]:
    """Returns (code_verifier, code_challenge) using S256."""
    verifier = (
        base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    )
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorize_url(
    cloud: AzureCloud,
    state: str,
    code_challenge: str,
    login_hint: str = "",
) -> str:
    params: dict[str, str] = {
        "client_id": AVD_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": AVD_REDIRECT_URI,
        "response_mode": "query",
        "scope": cloud.avd_scope,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if login_hint.strip():
        params["login_hint"] = login_hint.strip()
    return f"{cloud.authorize_url}?{urllib.parse.urlencode(params)}"


def parse_redirect_code(redirect_url: str, expected_state: str) -> str:
    parsed = urllib.parse.urlparse(redirect_url)
    qs = urllib.parse.parse_qs(parsed.query)
    if "error" in qs:
        err = qs["error"][0]
        desc = qs.get("error_description", [""])[0]
        raise AuthError(f"{err}: {desc}".strip(": "))
    state = qs.get("state", [""])[0]
    if state != expected_state:
        raise AuthError("OAuth state mismatch in redirect URL.")
    code = qs.get("code", [""])[0]
    if not code:
        raise AuthError("Authorization code missing from redirect URL.")
    return code


def _post_token_request(token_url: str, form_data: dict[str, str]) -> TokenBundle:
    body = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        token_url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(raw)
            msg = err_json.get("error_description") or err_json.get("error") or raw
        except ValueError:
            msg = raw or str(exc)
        raise AuthError(f"Token request failed (HTTP {exc.code}): {msg}") from exc
    except (OSError, ValueError) as exc:
        raise AuthError(f"Token request failed: {exc}") from exc

    access_token = str(payload.get("access_token") or "")
    if not access_token:
        raise AuthError("Token response did not contain an access_token.")
    expires_in = int(payload.get("expires_in") or 3600)
    return TokenBundle(
        access_token=access_token,
        refresh_token=str(payload.get("refresh_token") or ""),
        expires_at=time.time() + expires_in,
        scope=str(payload.get("scope") or ""),
        token_type=str(payload.get("token_type") or "Bearer"),
    )


def exchange_code_for_token(
    cloud: AzureCloud,
    code: str,
    code_verifier: str,
) -> TokenBundle:
    return _post_token_request(
        cloud.token_url,
        {
            "client_id": AVD_CLIENT_ID,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": AVD_REDIRECT_URI,
            "code_verifier": code_verifier,
            "scope": cloud.avd_scope,
        },
    )


def refresh_access_token(cloud: AzureCloud, refresh_token: str) -> TokenBundle:
    bundle = _post_token_request(
        cloud.token_url,
        {
            "client_id": AVD_CLIENT_ID,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "scope": cloud.avd_scope,
        },
    )
    if not bundle.refresh_token:
        bundle.refresh_token = refresh_token
    return bundle


def interactive_login(
    cloud: AzureCloud,
    login_hint: str = "",
    browser_cmd: str = "",
    timeout_seconds: int = 180,
    cancel_event: threading.Event | None = None,
) -> TokenBundle:
    """Runs browser-based OAuth2 PKCE sign-in via ms-appx-web:// and returns tokens."""
    ensure_handler_installed()

    session_id = uuid.uuid4().hex[:12]
    nonce = secrets.token_urlsafe(12)
    state = f"{session_id}.{nonce}"
    verifier, challenge = generate_pkce_pair()
    auth_url = build_authorize_url(
        cloud, state=state, code_challenge=challenge, login_hint=login_hint
    )
    cmd = build_browser_command(auth_url, browser_env=browser_cmd)
    redirect_url, error = wait_for_aad_redirect(
        session_id,
        cmd,
        timeout_seconds=timeout_seconds,
        cancel_event=cancel_event,
    )
    if error == "user_cancelled":
        raise AuthError("Sign-in cancelled.")
    if error or not redirect_url:
        raise AuthError("Sign-in timed out waiting for browser redirect.")

    code = parse_redirect_code(redirect_url, expected_state=state)
    return exchange_code_for_token(cloud, code=code, code_verifier=verifier)


def get_valid_token(
    store: TokenStore,
    upn: str,
    cloud: AzureCloud,
) -> TokenBundle | None:
    """Returns a non-expired token from the keyring, refreshing silently if needed."""
    bundle = store.load(upn, cloud.key)
    if bundle is None:
        return None
    if not bundle.is_expired():
        return bundle
    if not bundle.refresh_token:
        return None
    try:
        refreshed = refresh_access_token(cloud, bundle.refresh_token)
    except AuthError:
        return None
    store.save(upn, cloud.key, refreshed)
    return refreshed


class AvdAuthProvider:
    """Default AuthProvider implementation using Entra ID OAuth2 PKCE + OS keyring."""

    def __init__(self, token_store: TokenStore | None = None) -> None:
        self._store = token_store or create_default_token_store()

    def has_token(self, upn: str, cloud: AzureCloud) -> bool:
        return self._store.load(upn, cloud.key) is not None

    def get_valid_token(self, upn: str, cloud: AzureCloud) -> TokenBundle | None:
        return get_valid_token(self._store, upn, cloud)

    def authenticate(
        self,
        upn: str,
        cloud: AzureCloud,
        *,
        browser_cmd: str = "",
    ) -> TokenBundle:
        bundle = interactive_login(cloud, login_hint=upn, browser_cmd=browser_cmd)
        self._store.save(upn, cloud.key, bundle)
        return bundle

    def clear_token(self, upn: str, cloud: AzureCloud) -> None:
        self._store.delete(upn, cloud.key)

    def handle_redirect(self, url: str) -> int:
        from .freerdp import handle_aad_redirect

        return handle_aad_redirect(url)
