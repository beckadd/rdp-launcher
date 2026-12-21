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


class TokenValidationError(AuthError):
    """Raised when a JWT access token fails structure, lifetime, or audience checks."""


def _b64url_decode_json(segment: str, label: str) -> dict:
    if not segment:
        raise TokenValidationError(f"JWT {label} segment is empty.")
    padded = segment + "=" * (-len(segment) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TokenValidationError(f"Malformed JWT {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise TokenValidationError(f"JWT {label} must be a JSON object.")
    return data


def decode_jwt_claims(token: str) -> dict:
    """Decodes and structurally validates a compact JWS (header.payload.signature)."""
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise TokenValidationError("Access token is not a 3-part JWT.")
    header_seg, payload_seg, sig_seg = parts
    if not sig_seg:
        raise TokenValidationError("JWT signature segment is empty.")
    header = _b64url_decode_json(header_seg, "header")
    alg = str(header.get("alg") or "").strip()
    if not alg or alg.lower() == "none":
        raise TokenValidationError(f"Rejected unsigned or missing JWT alg: {alg!r}.")
    return _b64url_decode_json(payload_seg, "payload")


def validate_access_token(
    token: str,
    *,
    expected_audience: str | None = None,
    now: float | None = None,
    leeway_seconds: int = 120,
) -> dict:
    """Validates JWT structure, exp/nbf lifetime claims, and optional audience."""
    claims = decode_jwt_claims(token)
    ts = time.time() if now is None else now

    exp = claims.get("exp")
    if exp is not None:
        try:
            exp_val = float(exp)
        except (TypeError, ValueError) as exc:
            raise TokenValidationError("JWT exp claim is not numeric.") from exc
        if ts >= (exp_val - leeway_seconds):
            raise TokenValidationError("JWT access token is expired.")

    nbf = claims.get("nbf")
    if nbf is not None:
        try:
            nbf_val = float(nbf)
        except (TypeError, ValueError) as exc:
            raise TokenValidationError("JWT nbf claim is not numeric.") from exc
        if ts + leeway_seconds < nbf_val:
            raise TokenValidationError("JWT access token is not valid yet (nbf).")

    if expected_audience:
        raw_aud = claims.get("aud")
        aud_list = (
            raw_aud
            if isinstance(raw_aud, list)
            else ([raw_aud] if raw_aud is not None else [])
        )
        norm_expected = expected_audience.rstrip("/").lower()
        if not any(str(a).rstrip("/").lower() == norm_expected for a in aud_list):
            raise TokenValidationError(
                f"JWT audience mismatch: expected {expected_audience!r}, got {raw_aud!r}."
            )

    return claims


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

    jwt_exp: float | None = None
    if "." in access_token:
        claims = validate_access_token(access_token, leeway_seconds=0)
        if claims.get("exp") is not None:
            jwt_exp = float(claims["exp"])

    raw_expires = payload.get("expires_in")
    try:
        expires_in = int(raw_expires) if raw_expires is not None else 0
    except (TypeError, ValueError):
        expires_in = 0
    expires_at = (
        (time.time() + expires_in)
        if expires_in > 0
        else (jwt_exp or (time.time() + 3600))
    )
    return TokenBundle(
        access_token=access_token,
        refresh_token=str(payload.get("refresh_token") or ""),
        expires_at=expires_at,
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
    """Returns a non-expired, valid token from the keyring, refreshing silently if needed."""
    bundle = store.load(upn, cloud.key)
    if bundle is None:
        return None
    token_ok = not bundle.is_expired()
    if token_ok and "." in bundle.access_token:
        try:
            validate_access_token(
                bundle.access_token, expected_audience=cloud.avd_resource
            )
        except TokenValidationError:
            token_ok = False
    if token_ok:
        return bundle
    if not bundle.refresh_token:
        store.delete(upn, cloud.key)
        return None
    try:
        refreshed = refresh_access_token(cloud, bundle.refresh_token)
    except AuthError:
        store.delete(upn, cloud.key)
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
