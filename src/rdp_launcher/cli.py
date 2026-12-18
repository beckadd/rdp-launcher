"""CLI entry point for rdp-launcher."""

from __future__ import annotations

import os
import sys

from .plugins import AUTH_GROUP, SESSION_GROUP, UI_GROUP, load_plugin
from .protocols import AuthProvider, SessionHandler, UiFrontend


def _default_auth() -> AuthProvider:
    from .auth import AvdAuthProvider

    return AvdAuthProvider()


def _default_session() -> SessionHandler:
    from .freerdp import FreeRdpSessionHandler

    return FreeRdpSessionHandler()


def _default_ui(name: str | None = None) -> UiFrontend:
    if name == "qt":
        from rdp_launcher_ui_qt.app import QtUiFrontend

        return QtUiFrontend()
    from rdp_launcher_ui_gtk.app import GtkUiFrontend

    return GtkUiFrontend()


def _parse_ui_arg(args: list[str]) -> str | None:
    for i, arg in enumerate(args):
        if arg.startswith("--ui="):
            return arg.split("=", 1)[1].strip() or None
        if arg == "--ui" and i + 1 < len(args):
            return args[i + 1].strip() or None
    return os.environ.get("RDP_LAUNCHER_UI", "").strip() or None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    auth = load_plugin(AUTH_GROUP, fallback=_default_auth)
    if args and args[0].lower().startswith("ms-appx-web://"):
        return auth.handle_redirect(args[0])

    ui_name = _parse_ui_arg(args)
    session = load_plugin(SESSION_GROUP, fallback=_default_session)
    ui = load_plugin(UI_GROUP, name=ui_name, fallback=lambda: _default_ui(ui_name))
    return ui.run(auth=auth, session=session)
