"""Adw.Application subclass and UiFrontend plugin for RDP Launcher."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")  # ty: ignore[missing-attribute]
gi.require_version("Adw", "1")  # ty: ignore[missing-attribute]
from gi.repository import Adw  # ty: ignore[missing-module-member]
from rdp_launcher import APP_ID
from rdp_launcher.protocols import AuthProvider, SessionHandler

from .window import RdpLauncherWindow


class RdpLauncherApp(Adw.Application):
    def __init__(self, auth: AuthProvider, session: SessionHandler) -> None:
        super().__init__(application_id=APP_ID)
        self._auth = auth
        self._session = session

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = RdpLauncherWindow(self, auth=self._auth, session=self._session)
        win.present()


class GtkUiFrontend:
    """Default UiFrontend implementation using GTK4 + Libadwaita."""

    def run(self, *, auth: AuthProvider, session: SessionHandler) -> int:
        return int(RdpLauncherApp(auth=auth, session=session).run(None))
