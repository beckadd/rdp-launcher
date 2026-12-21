"""Typed FreeRDP session configuration and sparse per-desktop override helpers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_SCALE = 175
VALID_CLIPBOARD_MODES = ("all", "local", "remote", "off")
VALID_CERT_MODES = ("default", "tofu", "ignore")


def _normalize_monitors(raw: Any) -> list[int]:
    result: list[int] = []
    if not isinstance(raw, (list, tuple)):
        return result
    for item in raw:
        try:
            val = int(item)
        except (TypeError, ValueError):
            continue
        if val >= 0 and val not in result:
            result.append(val)
    return result


def _normalize_usb_devices(raw: Any) -> list[str]:
    result: list[str] = []
    if not isinstance(raw, (list, tuple)):
        return result
    for item in raw:
        text = str(item).strip().lower()
        if ":" in text:
            vid, _, pid = text.partition(":")
            if len(vid) == 4 and len(pid) == 4:
                try:
                    int(vid, 16)
                    int(pid, 16)
                except ValueError:
                    continue
                norm = f"{vid}:{pid}"
                if norm not in result:
                    result.append(norm)
    return result


def _normalize_shared_folders(raw: Any) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    if not isinstance(raw, (list, tuple)):
        return result
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        path = str(item.get("path", "")).strip()
        if name and path and path not in seen:
            seen.add(path)
            result.append({"name": name, "path": path})
    return result


@dataclass
class SessionSettings:
    """FreeRDP session configuration options."""

    # Display
    scale: int = DEFAULT_SCALE
    fullscreen: bool = False
    multimon: bool = False
    monitors: list[int] = field(default_factory=list)
    dynamic_resolution: bool = False

    # Input & Desktop
    grab_keyboard: bool = False
    grab_mouse: bool = False
    sdl_hotkeys_enabled: bool = False
    sdl_hotkey_mod: str = "KMOD_RCTRL,KMOD_RALT"
    local_scroll_direction: bool = False
    clipboard_mode: str = "all"

    # Peripherals
    smartcard: bool = True
    audio_output: bool = True
    microphone: bool = True
    webcam: bool = True
    printers: bool = False
    usb_devices: list[str] = field(default_factory=list)

    # Shared Folders & Advanced
    shared_folders: list[dict[str, str]] = field(default_factory=list)
    cert_mode: str = "default"
    extra_args: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> SessionSettings:
        if not isinstance(raw, dict):
            return cls()
        defaults = cls()

        def _int(key: str, default: int, lo: int, hi: int) -> int:
            try:
                val = int(raw.get(key, default))
            except (TypeError, ValueError):
                return default
            return max(lo, min(hi, val))

        def _bool(key: str, default: bool) -> bool:
            return bool(raw[key]) if key in raw else default

        clipboard = (
            str(raw.get("clipboard_mode", defaults.clipboard_mode)).strip().lower()
        )
        if clipboard not in VALID_CLIPBOARD_MODES:
            clipboard = defaults.clipboard_mode

        cert_mode = str(raw.get("cert_mode", defaults.cert_mode)).strip().lower()
        if cert_mode not in VALID_CERT_MODES:
            cert_mode = defaults.cert_mode

        hotkey_mod = str(raw.get("sdl_hotkey_mod", defaults.sdl_hotkey_mod)).strip()
        if not hotkey_mod:
            hotkey_mod = defaults.sdl_hotkey_mod

        return cls(
            scale=_int("scale", defaults.scale, 100, 300),
            fullscreen=_bool("fullscreen", defaults.fullscreen),
            multimon=_bool("multimon", defaults.multimon),
            monitors=_normalize_monitors(raw.get("monitors", defaults.monitors)),
            dynamic_resolution=_bool("dynamic_resolution", defaults.dynamic_resolution),
            grab_keyboard=_bool("grab_keyboard", defaults.grab_keyboard),
            grab_mouse=_bool("grab_mouse", defaults.grab_mouse),
            sdl_hotkeys_enabled=_bool(
                "sdl_hotkeys_enabled", defaults.sdl_hotkeys_enabled
            ),
            sdl_hotkey_mod=hotkey_mod,
            local_scroll_direction=_bool(
                "local_scroll_direction", defaults.local_scroll_direction
            ),
            clipboard_mode=clipboard,
            smartcard=_bool("smartcard", defaults.smartcard),
            audio_output=_bool("audio_output", defaults.audio_output),
            microphone=_bool("microphone", defaults.microphone),
            webcam=_bool("webcam", defaults.webcam),
            printers=_bool("printers", defaults.printers),
            usb_devices=_normalize_usb_devices(
                raw.get("usb_devices", defaults.usb_devices)
            ),
            shared_folders=_normalize_shared_folders(
                raw.get("shared_folders", defaults.shared_folders)
            ),
            cert_mode=cert_mode,
            extra_args=str(raw.get("extra_args", defaults.extra_args)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def avd_connection_key(upn: str, resource_id: str) -> str:
    return f"avd:{upn.strip().lower()}:{resource_id.strip()}"


def local_connection_key(path: Path | str) -> str:
    return f"local:{Path(path).resolve()}"


def get_connection_overrides(
    cfg: dict[str, Any], connection_key: str
) -> dict[str, Any]:
    overrides_map = cfg.get("connection_overrides")
    if not isinstance(overrides_map, dict):
        return {}
    entry = overrides_map.get(connection_key)
    return dict(entry) if isinstance(entry, dict) else {}


def resolve_session_settings(
    cfg: dict[str, Any],
    connection_key: str | None = None,
) -> SessionSettings:
    merged: dict[str, Any] = {}
    if isinstance(cfg.get("session_defaults"), dict):
        merged.update(cfg["session_defaults"])
    elif "scale" in cfg:
        merged["scale"] = cfg["scale"]

    if connection_key:
        overrides = get_connection_overrides(cfg, connection_key)
        merged.update(overrides)

    return SessionSettings.from_dict(merged)


def set_global_session_setting(
    cfg: dict[str, Any], field_name: str, value: Any
) -> None:
    defaults = cfg.setdefault("session_defaults", {})
    if not isinstance(defaults, dict):
        defaults = {}
        cfg["session_defaults"] = defaults
    defaults[field_name] = value


def set_connection_override(
    cfg: dict[str, Any],
    connection_key: str,
    field_name: str,
    value: Any,
) -> None:
    global_settings = resolve_session_settings(cfg, connection_key=None).to_dict()
    overrides_map = cfg.setdefault("connection_overrides", {})
    if not isinstance(overrides_map, dict):
        overrides_map = {}
        cfg["connection_overrides"] = overrides_map

    conn_overrides = overrides_map.get(connection_key)
    if not isinstance(conn_overrides, dict):
        conn_overrides = {}

    if global_settings.get(field_name) == value:
        conn_overrides.pop(field_name, None)
    else:
        conn_overrides[field_name] = value

    if conn_overrides:
        overrides_map[connection_key] = conn_overrides
    else:
        overrides_map.pop(connection_key, None)


def clear_connection_overrides(cfg: dict[str, Any], connection_key: str) -> None:
    overrides_map = cfg.get("connection_overrides")
    if isinstance(overrides_map, dict):
        overrides_map.pop(connection_key, None)
