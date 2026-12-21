"""Tests for Azure cloud detection, OAuth PKCE, keyring store, and AVD feed parsing."""

from __future__ import annotations

import base64
import io
import json
import time
import urllib.error
from email.message import Message

import pytest
from rdp_launcher.auth import (
    AuthError,
    TokenValidationError,
    build_authorize_url,
    decode_jwt_claims,
    generate_pkce_pair,
    get_valid_token,
    parse_redirect_code,
    validate_access_token,
)
from rdp_launcher.avd_feed import (
    FeedAuthError,
    discover_avd_resources,
    parse_feed_discovery_urls,
    parse_resource_collection_xml,
)
from rdp_launcher.clouds import get_cloud, guess_cloud_for_upn
from rdp_launcher.config import (
    AccountProfile,
    AvdResource,
    get_account_profiles,
    load_config,
    remove_account_profile,
    save_config,
    upsert_account_profile,
)
from rdp_launcher.keyring import MemoryTokenStore, TokenBundle


@pytest.mark.parametrize(
    ("upn", "expected"),
    [
        ("alice@example.mil", "usgov"),
        ("bob@agency.gov", "usgov"),
        ("carol@contoso.com", "commercial"),
    ],
)
def test_guess_cloud_for_upn(upn, expected):
    assert guess_cloud_for_upn(upn) == expected


def test_pkce_and_authorize_url():
    verifier, challenge = generate_pkce_pair()
    assert len(verifier) >= 40
    assert verifier != challenge

    url = build_authorize_url(
        get_cloud("usgov"),
        state="sess123.nonce",
        code_challenge=challenge,
        login_hint="user@example.mil",
    )
    assert url.startswith(
        "https://login.microsoftonline.us/organizations/oauth2/v2.0/authorize?"
    )
    assert "code_challenge_method=S256" in url
    assert "login_hint=user%40example.mil" in url


def test_parse_redirect_code():
    url = "ms-appx-web://Microsoft.AAD.BrokerPlugin/cid?code=secretcode&state=s1.n1"
    assert parse_redirect_code(url, expected_state="s1.n1") == "secretcode"

    with pytest.raises(AuthError):
        parse_redirect_code(url, expected_state="wrong")

    with pytest.raises(AuthError):
        parse_redirect_code(
            "ms-appx-web://Microsoft.AAD.BrokerPlugin/cid?error=access_denied&error_description=Cancelled",
            expected_state="s1.n1",
        )


def test_token_bundle_expiry_and_memory_store():
    store = MemoryTokenStore()
    valid = TokenBundle(
        access_token="tok1", refresh_token="ref1", expires_at=time.time() + 3600
    )
    expired = TokenBundle(
        access_token="tok2", refresh_token="ref2", expires_at=time.time() - 10
    )
    assert not valid.is_expired()
    assert expired.is_expired()

    store.save("User@Example.MIL", "usgov", valid)
    loaded = store.load("user@example.mil", "usgov")
    assert loaded is not None and loaded.access_token == "tok1"
    assert store.delete("user@example.mil", "usgov")
    assert store.load("user@example.mil", "usgov") is None


def test_config_migration_and_account_crud(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        '{"accounts": ["legacy@example.mil"], "scale": 150}\n', encoding="utf-8"
    )

    cfg = load_config(cfg_path)
    profiles = get_account_profiles(cfg)
    assert [(p.upn, p.cloud) for p in profiles] == [("legacy@example.mil", "usgov")]

    prof = AccountProfile(
        upn="work@contoso.com",
        cloud="commercial",
        resources=[
            AvdResource(
                resource_id="res1",
                title="Dev Desktop",
                workspace="Engineering",
                rdp_url="https://rdweb.wvd.microsoft.com/rdp/res1.rdp",
            )
        ],
    )
    upsert_account_profile(cfg, prof)
    save_config(cfg, cfg_path)
    reloaded = load_config(cfg_path)
    assert len(get_account_profiles(reloaded)) == 2

    remove_account_profile(reloaded, "legacy@example.mil")
    assert [p.upn for p in get_account_profiles(reloaded)] == ["work@contoso.com"]


def test_parse_feed_discovery_xml():
    xml = (
        '\ufeff<?xml version="1.0" encoding="utf-8"?>'
        '<TenantFeedURLs xmlns="http://schemas.microsoft.com/ts/2014/03/tswfdiscovery">'
        '<TenantFeedURL WorkspaceName="WS1" FeedURL="https://rdweb.wvd.azure.us/api/arm/feeddiscovery/tenants/1/webfeed?geo=USG" />'
        '<TenantFeedURL WorkspaceName="WS2" FeedURL="/api/arm/feeddiscovery/tenants/2/webfeed?geo=USG" />'
        "</TenantFeedURLs>"
    )
    urls = parse_feed_discovery_urls(
        xml, "https://rdweb.wvd.azure.us/api/arm/feeddiscovery"
    )
    assert urls == [
        "https://rdweb.wvd.azure.us/api/arm/feeddiscovery/tenants/1/webfeed?geo=USG",
        "https://rdweb.wvd.azure.us/api/arm/feeddiscovery/tenants/2/webfeed?geo=USG",
    ]


def test_parse_resource_collection_xml():
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ResourceCollection xmlns="http://schemas.microsoft.com/ts/2007/05/tswf">'
        '<Publisher ID="ws1" Name="Production Workspace"><Resources>'
        '<Resource ID="desk-1" Alias="desk1" Title="Primary Desktop" Type="Desktop">'
        "<HostingTerminalServers><HostingTerminalServer>"
        '<ResourceFile FileExtension=".rdp" URL="/api/arm/v2/rdp/desk-1.rdp" />'
        "</HostingTerminalServer></HostingTerminalServers>"
        "</Resource></Resources></Publisher></ResourceCollection>"
    )
    items = parse_resource_collection_xml(
        xml, "https://rdweb.wvd.azure.us/api/arm/feeddiscovery"
    )
    assert len(items) == 1
    assert (items[0].title, items[0].workspace, items[0].rdp_url) == (
        "Primary Desktop",
        "Production Workspace",
        "https://rdweb.wvd.azure.us/api/arm/v2/rdp/desk-1.rdp",
    )


def _make_jwt(payload: dict, *, alg: str = "RS256", sig: str = "sig123") -> str:
    def _enc(obj: dict) -> str:
        raw = json.dumps(obj).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    return f"{_enc({'alg': alg, 'typ': 'JWT'})}.{_enc(payload)}.{sig}"


@pytest.mark.parametrize(
    "bad_token",
    [
        "not-a-jwt",
        "only.two",
        "a.b.",
        "!!!.!!!.sig",
        _make_jwt({"exp": time.time() + 3600}, alg="none"),
        _make_jwt({"exp": time.time() + 3600}, alg=""),
    ],
)
def test_decode_jwt_rejects_malformed_and_unsigned_tokens(bad_token):
    with pytest.raises(TokenValidationError):
        decode_jwt_claims(bad_token)


def test_validate_access_token_lifetime_and_audience():
    now = 1_700_000_000.0
    usgov = get_cloud("usgov")

    valid_tok = _make_jwt(
        {"aud": "https://www.wvd.azure.us/", "nbf": now - 60, "exp": now + 3600}
    )
    claims = validate_access_token(
        valid_tok, expected_audience=usgov.avd_resource, now=now
    )
    assert claims["aud"] == "https://www.wvd.azure.us/"

    expired_tok = _make_jwt({"aud": usgov.avd_resource, "exp": now + 30})
    with pytest.raises(TokenValidationError, match="expired"):
        validate_access_token(
            expired_tok, expected_audience=usgov.avd_resource, now=now
        )

    future_nbf_tok = _make_jwt(
        {"aud": usgov.avd_resource, "nbf": now + 600, "exp": now + 3600}
    )
    with pytest.raises(TokenValidationError, match="nbf"):
        validate_access_token(
            future_nbf_tok, expected_audience=usgov.avd_resource, now=now
        )

    wrong_aud_tok = _make_jwt(
        {"aud": "https://www.wvd.microsoft.com", "exp": now + 3600}
    )
    with pytest.raises(TokenValidationError, match="audience"):
        validate_access_token(
            wrong_aud_tok, expected_audience=usgov.avd_resource, now=now
        )


def test_get_valid_token_refreshes_or_clears_invalid_cached_jwt(monkeypatch):
    from rdp_launcher import auth

    usgov = get_cloud("usgov")
    store = MemoryTokenStore()
    bad_jwt = _make_jwt({"aud": "https://wrong.audience", "exp": time.time() + 3600})
    good_jwt = _make_jwt({"aud": usgov.avd_resource, "exp": time.time() + 3600})

    store.save(
        "alice@example.mil",
        usgov.key,
        TokenBundle(access_token=bad_jwt, refresh_token="ref-1", expires_at=0),
    )
    monkeypatch.setattr(
        auth,
        "refresh_access_token",
        lambda cloud, rt: TokenBundle(
            access_token=good_jwt, refresh_token=rt, expires_at=time.time() + 3600
        ),
    )
    refreshed = get_valid_token(store, "alice@example.mil", usgov)
    assert refreshed is not None and refreshed.access_token == good_jwt

    store.save(
        "alice@example.mil",
        usgov.key,
        TokenBundle(access_token=bad_jwt, refresh_token="ref-bad", expires_at=0),
    )

    def _fail_refresh(cloud, rt):
        raise AuthError("invalid_grant")

    monkeypatch.setattr(auth, "refresh_access_token", _fail_refresh)
    assert get_valid_token(store, "alice@example.mil", usgov) is None
    assert store.load("alice@example.mil", usgov.key) is None


def test_avd_feed_raises_feed_auth_error_on_http_401(monkeypatch):
    def _raise_401(req, timeout=30):
        hdrs = Message()
        hdrs["WWW-Authenticate"] = (
            'Bearer error="invalid_token", error_description="IDX10223"'
        )
        raise urllib.error.HTTPError(
            req.full_url,
            401,
            "Unauthorized",
            hdrs,
            io.BytesIO(b"invalid_token"),
        )

    monkeypatch.setattr("urllib.request.urlopen", _raise_401)
    with pytest.raises(FeedAuthError, match="HTTP 401"):
        discover_avd_resources(get_cloud("usgov"), "bad.jwt.token")
