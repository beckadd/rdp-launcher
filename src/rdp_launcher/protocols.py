"""Abstract Protocol interfaces for pluggable auth, session, and UI modules."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Protocol, runtime_checkable

from .clouds import AzureCloud
from .keyring import TokenBundle
from .session_settings import SessionSettings


class SessionError(RuntimeError):
    """Raised when an RDP session cannot be prepared or started."""


@runtime_checkable
class AuthProvider(Protocol):
    """Handles account authentication, token lifecycle, and OAuth redirects."""

    def has_token(self, upn: str, cloud: AzureCloud) -> bool: ...

    def get_valid_token(self, upn: str, cloud: AzureCloud) -> TokenBundle | None: ...

    def authenticate(
        self,
        upn: str,
        cloud: AzureCloud,
        *,
        browser_cmd: str = "",
    ) -> TokenBundle: ...

    def clear_token(self, upn: str, cloud: AzureCloud) -> None: ...

    def handle_redirect(self, url: str) -> int: ...


@runtime_checkable
class SessionHandler(Protocol):
    """Prepares and launches an RDP client session process."""

    def prepare_local_rdp(self, rdp_file: Path) -> Path: ...

    def launch(
        self,
        *,
        rdp_file: Path,
        account: str,
        cloud: AzureCloud,
        settings: SessionSettings,
        access_token: str = "",
        browser_cmd: str = "",
    ) -> tuple[subprocess.Popen[str], str]: ...


@runtime_checkable
class UiFrontend(Protocol):
    """Runs the user interface wired to an AuthProvider and SessionHandler."""

    def run(self, *, auth: AuthProvider, session: SessionHandler) -> int: ...
