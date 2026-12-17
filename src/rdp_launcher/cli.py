"""CLI entry point for rdp-launcher."""

from __future__ import annotations

import sys

from .plugins import AUTH_GROUP, SESSION_GROUP, UI_GROUP, load_plugin
from .protocols import AuthProvider, SessionHandler, UiFrontend


def _default_auth() -> AuthProvider:
    from .auth import AvdAuthProvider

    return AvdAuthProvider()


def _default_session() -> SessionHandler:
    from .freerdp import FreeRdpSessionHandler

    return FreeRdpSessionHandler()


def _default_ui() -> UiFrontend:
    from .ui.app import GtkUiFrontend

    return GtkUiFrontend()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    auth = load_plugin(AUTH_GROUP, fallback=_default_auth)
    if args and args[0].lower().startswith("ms-appx-web://"):
        return auth.handle_redirect(args[0])

    session = load_plugin(SESSION_GROUP, fallback=_default_session)
    ui = load_plugin(UI_GROUP, fallback=_default_ui)
    return ui.run(auth=auth, session=session)
