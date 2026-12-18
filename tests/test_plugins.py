"""Tests for plugin Protocols, entry-point discovery, and CLI wiring."""

from __future__ import annotations

import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path
from unittest import mock

import pytest
from rdp_launcher import auth, cli, freerdp, plugins
from rdp_launcher.clouds import get_cloud
from rdp_launcher.keyring import MemoryTokenStore
from rdp_launcher.protocols import (
    AuthProvider,
    SessionError,
    SessionHandler,
    UiFrontend,
)
from rdp_launcher.session_settings import SessionSettings


class _FakeAuth:
    def __init__(self) -> None:
        self.redirects: list[str] = []

    def has_token(self, upn, cloud):
        return False

    def get_valid_token(self, upn, cloud):
        return None

    def authenticate(self, upn, cloud, *, browser_cmd=""):
        raise NotImplementedError

    def clear_token(self, upn, cloud):
        pass

    def handle_redirect(self, url: str) -> int:
        self.redirects.append(url)
        return 0


class _FakeSession:
    def prepare_local_rdp(self, rdp_file: Path) -> Path:
        return rdp_file

    def launch(
        self, *, rdp_file, account, cloud, settings, access_token="", browser_cmd=""
    ):
        raise NotImplementedError


class _FakeUi:
    def __init__(self) -> None:
        self.ran_with: tuple | None = None

    def run(self, *, auth: AuthProvider, session: SessionHandler) -> int:
        self.ran_with = (auth, session)
        return 42


def test_builtin_implementations_satisfy_protocols():
    assert isinstance(auth.AvdAuthProvider(MemoryTokenStore()), AuthProvider)
    assert isinstance(freerdp.FreeRdpSessionHandler(), SessionHandler)
    assert isinstance(_FakeUi(), UiFrontend)

    from rdp_launcher_ui_gtk.app import GtkUiFrontend

    assert isinstance(GtkUiFrontend(), UiFrontend)

    ui_pyproject = (
        Path(__file__).resolve().parent.parent
        / "packages"
        / "rdp-launcher-ui-gtk"
        / "pyproject.toml"
    )
    ui_meta = tomllib.loads(ui_pyproject.read_text(encoding="utf-8"))
    assert (
        ui_meta["project"]["entry-points"]["rdp_launcher.ui"]["gtk"]
        == "rdp_launcher_ui_gtk.app:GtkUiFrontend"
    )


def test_load_plugin_uses_entry_points_and_fallback(monkeypatch):
    fake_ep = mock.Mock(spec=EntryPoint, name="custom")
    fake_ep.name = "custom"
    fake_ep.load.return_value = _FakeAuth

    monkeypatch.setattr(plugins, "entry_points", lambda **_: [fake_ep])
    assert isinstance(plugins.load_plugin(plugins.AUTH_GROUP), _FakeAuth)
    assert isinstance(plugins.load_plugin(plugins.AUTH_GROUP, name="custom"), _FakeAuth)

    monkeypatch.setattr(plugins, "entry_points", lambda **_: [])
    assert isinstance(
        plugins.load_plugin(plugins.AUTH_GROUP, fallback=_FakeAuth), _FakeAuth
    )
    with pytest.raises(LookupError):
        plugins.load_plugin(plugins.AUTH_GROUP)


def test_cli_routes_redirect_and_startup_via_plugins(monkeypatch):
    fake_auth, fake_session, fake_ui = _FakeAuth(), _FakeSession(), _FakeUi()
    mapping = {
        plugins.AUTH_GROUP: fake_auth,
        plugins.SESSION_GROUP: fake_session,
        plugins.UI_GROUP: fake_ui,
    }
    monkeypatch.setattr(cli, "load_plugin", lambda g, **_: mapping[g])

    url = "ms-appx-web://Microsoft.AAD.BrokerPlugin/id?code=1"
    assert cli.main([url]) == 0
    assert fake_auth.redirects == [url]
    assert fake_ui.ran_with is None

    assert cli.main([]) == 42
    assert fake_ui.ran_with == (fake_auth, fake_session)


def test_freerdp_session_handler_raises_on_missing_helper(monkeypatch):
    monkeypatch.setattr(
        freerdp, "locate_bundled_helper", lambda: Path("/nonexistent/helper")
    )
    with pytest.raises(SessionError):
        freerdp.FreeRdpSessionHandler().launch(
            rdp_file=Path("/tmp/test.rdp"),
            account="user@example.mil",
            cloud=get_cloud("usgov"),
            settings=SessionSettings(),
        )
