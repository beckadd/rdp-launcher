"""Adw.Application subclass for RDP Launcher."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw  # noqa: E402

from .. import APP_ID
from .window import RdpLauncherWindow


class RdpLauncherApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID)

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = RdpLauncherWindow(self)
        win.present()
