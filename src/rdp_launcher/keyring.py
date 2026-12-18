"""OS keyring token storage backed by libsecret (GNOME Keyring / XDG Secret Portal)."""

from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict, dataclass

from . import APP_ID


@dataclass
class TokenBundle:
    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0
    scope: str = ""
    token_type: str = "Bearer"

    def is_expired(self, leeway_seconds: int = 120) -> bool:
        if not self.access_token:
            return True
        if self.expires_at <= 0:
            return False
        return time.time() >= (self.expires_at - leeway_seconds)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str) -> TokenBundle | None:
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or not data.get("access_token"):
                return None
            return cls(
                access_token=str(data["access_token"]),
                refresh_token=str(data.get("refresh_token") or ""),
                expires_at=float(data.get("expires_at") or 0.0),
                scope=str(data.get("scope") or ""),
                token_type=str(data.get("token_type") or "Bearer"),
            )
        except (ValueError, TypeError):
            return None


class TokenStore:
    """Abstract interface for storing per-account OAuth tokens."""

    def load(self, upn: str, cloud: str) -> TokenBundle | None:
        raise NotImplementedError

    def save(self, upn: str, cloud: str, bundle: TokenBundle) -> bool:
        raise NotImplementedError

    def delete(self, upn: str, cloud: str) -> bool:
        raise NotImplementedError


class MemoryTokenStore(TokenStore):
    """In-memory store used for tests or when no OS keyring is available."""

    def __init__(self) -> None:
        self._data: dict[tuple[str, str], TokenBundle] = {}

    def load(self, upn: str, cloud: str) -> TokenBundle | None:
        return self._data.get((upn.lower(), cloud))

    def save(self, upn: str, cloud: str, bundle: TokenBundle) -> bool:
        self._data[(upn.lower(), cloud)] = bundle
        return True

    def delete(self, upn: str, cloud: str) -> bool:
        return self._data.pop((upn.lower(), cloud), None) is not None


class LibsecretTokenStore(TokenStore):
    """Stores per-account AVD OAuth tokens in the OS keyring via libsecret."""

    def __init__(self) -> None:
        import gi

        gi.require_version("Secret", "1")  # ty: ignore[missing-attribute]
        from gi.repository import Secret  # ty: ignore[missing-module-member]

        self._Secret = Secret
        self._schema = Secret.Schema.new(
            f"{APP_ID}.AvdToken",
            Secret.SchemaFlags.NONE,
            {
                "upn": Secret.SchemaAttributeType.STRING,
                "cloud": Secret.SchemaAttributeType.STRING,
            },
        )

    def _attrs(self, upn: str, cloud: str) -> dict[str, str]:
        return {"upn": upn.strip().lower(), "cloud": cloud.strip().lower()}

    def load(self, upn: str, cloud: str) -> TokenBundle | None:
        try:
            raw = self._Secret.password_lookup_sync(
                self._schema, self._attrs(upn, cloud), None
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[rdp-launcher] keyring lookup failed: {exc}", file=sys.stderr)
            return None
        return TokenBundle.from_json(raw) if raw else None

    def save(self, upn: str, cloud: str, bundle: TokenBundle) -> bool:
        label = f"AVD Token ({upn} - {cloud})"
        try:
            return bool(
                self._Secret.password_store_sync(
                    self._schema,
                    self._attrs(upn, cloud),
                    self._Secret.COLLECTION_DEFAULT,
                    label,
                    bundle.to_json(),
                    None,
                )
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[rdp-launcher] keyring store failed: {exc}", file=sys.stderr)
            return False

    def delete(self, upn: str, cloud: str) -> bool:
        try:
            return bool(
                self._Secret.password_clear_sync(
                    self._schema, self._attrs(upn, cloud), None
                )
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[rdp-launcher] keyring clear failed: {exc}", file=sys.stderr)
            return False


def create_default_token_store() -> TokenStore:
    try:
        return LibsecretTokenStore()
    except Exception as exc:  # noqa: BLE001
        print(
            f"[rdp-launcher] libsecret unavailable, falling back to in-memory tokens: {exc}",
            file=sys.stderr,
        )
        return MemoryTokenStore()
