"""OAuth2 Authorization Code + PKCE login and token refresh for AVD."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from .aad_helper import build_browser_command, ensure_handler_installed, get_aad_socket_dir
from .clouds import AVD_CLIENT_ID, AVD_REDIRECT_URI, AzureCloud
from .keyring import TokenBundle, TokenStore


class AuthError(RuntimeError):
    """Raised when Entra ID interactive sign-in or token refresh fails."""


def generate_pkce_pair() -> tuple[str, str]:
    """Returns (code_verifier, code_challenge) using S256."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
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
    auth_url = build_authorize_url(cloud, state=state, code_challenge=challenge, login_hint=login_hint)

    sock_dir = Path(get_aad_socket_dir())
    sock_dir.mkdir(parents=True, exist_ok=True)
    sock_path = sock_dir / f"freerdp_aad_{session_id}.sock"
    try:
        sock_path.unlink()
    except FileNotFoundError:
        pass

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    redirect_url = ""
    try:
        server.bind(str(sock_path))
        os.chmod(sock_path, 0o600)
        server.listen(1)
        server.settimeout(0.5)

        cmd = build_browser_command(auth_url, browser_env=browser_cmd)
        subprocess.Popen(cmd)

        deadline = time.monotonic() + timeout_seconds
        while not redirect_url:
            if cancel_event is not None and cancel_event.is_set():
                raise AuthError("Sign-in cancelled.")
            if time.monotonic() >= deadline:
                raise AuthError("Sign-in timed out waiting for browser redirect.")
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            with conn:
                conn.settimeout(2.0)
                chunks: list[bytes] = []
                try:
                    while True:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        chunks.append(chunk)
                except socket.timeout:
                    pass
                redirect_url = b"".join(chunks).decode("utf-8", errors="replace").strip()
    finally:
        server.close()
        try:
            sock_path.unlink()
        except FileNotFoundError:
            pass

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
