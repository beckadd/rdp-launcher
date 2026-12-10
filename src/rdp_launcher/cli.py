"""CLI entry point for rdp-launcher."""

from __future__ import annotations

import sys

from .freerdp import handle_aad_redirect


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0].lower().startswith("ms-appx-web://"):
        return handle_aad_redirect(args[0])

    from .ui.app import RdpLauncherApp

    return RdpLauncherApp().run(None)
