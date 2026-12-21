"""Tests for SessionSettings, sparse overrides, and legacy config migration."""

from __future__ import annotations

import json

from rdp_launcher import config, session_settings


def test_defaults():
    s = session_settings.SessionSettings()
    assert s.scale == 175
    assert not s.fullscreen and not s.multimon and not s.dynamic_resolution
    assert not s.grab_keyboard and not s.grab_mouse and not s.sdl_hotkeys_enabled
    assert s.clipboard_mode == "all"
    assert s.cert_mode == "default"
    assert s.smartcard and s.audio_output and s.microphone and s.webcam
    assert not s.printers and s.usb_devices == [] and s.shared_folders == []


def test_from_dict_normalizes_and_ignores_unknown():
    s = session_settings.SessionSettings.from_dict(
        {
            "scale": "150",
            "fullscreen": True,
            "monitors": ["0", 2, "bad"],
            "clipboard_mode": "invalid",
            "usb_devices": ["046D:C52B", " ", "054c:0268"],
            "shared_folders": [
                {"name": "Work", "path": "/tmp/work"},
                {"name": "", "path": "/tmp/skip"},
            ],
            "unknown_field": "ignored",
        }
    )
    assert (s.scale, s.fullscreen, s.monitors, s.clipboard_mode) == (
        150,
        True,
        [0, 2],
        "all",
    )
    assert s.usb_devices == ["046d:c52b", "054c:0268"]
    assert s.shared_folders == [{"name": "Work", "path": "/tmp/work"}]


def test_sparse_override_resolution_and_cleanup():
    cfg = {
        "session_defaults": {"scale": 150, "multimon": False, "printers": True},
        "connection_overrides": {},
    }
    key = session_settings.avd_connection_key("User@Example.MIL", "res-1")
    assert key == "avd:user@example.mil:res-1"

    session_settings.set_connection_override(cfg, key, "multimon", True)
    assert session_settings.get_connection_overrides(cfg, key) == {"multimon": True}

    cfg["session_defaults"]["scale"] = 200
    resolved = session_settings.resolve_session_settings(cfg, key)
    assert (resolved.scale, resolved.multimon, resolved.printers) == (200, True, True)

    session_settings.set_connection_override(cfg, key, "multimon", False)
    assert key not in cfg["connection_overrides"]

    session_settings.set_connection_override(cfg, key, "fullscreen", True)
    session_settings.clear_connection_overrides(cfg, key)
    assert session_settings.get_connection_overrides(cfg, key) == {}


def test_load_config_migrates_legacy_scale(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"scale": 225, "accounts": []}), encoding="utf-8")
    loaded = config.load_config(cfg_path)
    assert loaded["session_defaults"]["scale"] == 225
    assert session_settings.resolve_session_settings(loaded).scale == 225
