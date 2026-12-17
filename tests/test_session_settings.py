"""Unit tests for SessionSettings, sparse overrides, and config migration."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rdp_launcher import config, session_settings


class TestSessionSettings(unittest.TestCase):
    def test_defaults(self):
        s = session_settings.SessionSettings()
        self.assertEqual(s.scale, 175)
        self.assertFalse(s.fullscreen)
        self.assertFalse(s.multimon)
        self.assertEqual(s.monitors, [])
        self.assertFalse(s.dynamic_resolution)
        self.assertFalse(s.grab_keyboard)
        self.assertFalse(s.grab_mouse)
        self.assertFalse(s.sdl_hotkeys_enabled)
        self.assertEqual(s.sdl_hotkey_mod, "KMOD_RCTRL,KMOD_RALT")
        self.assertFalse(s.local_scroll_direction)
        self.assertEqual(s.clipboard_mode, "all")
        self.assertTrue(s.smartcard)
        self.assertTrue(s.audio_output)
        self.assertTrue(s.microphone)
        self.assertTrue(s.webcam)
        self.assertFalse(s.printers)
        self.assertEqual(s.usb_devices, [])
        self.assertEqual(s.shared_folders, [])
        self.assertEqual(s.extra_args, "")

    def test_from_dict_normalizes_and_ignores_unknown(self):
        raw = {
            "scale": "150",
            "fullscreen": True,
            "monitors": ["0", 2, "bad"],
            "clipboard_mode": "invalid",
            "usb_devices": ["046D:C52B", "  ", "054c:0268"],
            "shared_folders": [
                {"name": "Work", "path": "/tmp/work"},
                {"name": "", "path": "/tmp/skip"},
            ],
            "unknown_field": "ignored",
        }
        s = session_settings.SessionSettings.from_dict(raw)
        self.assertEqual(s.scale, 150)
        self.assertTrue(s.fullscreen)
        self.assertEqual(s.monitors, [0, 2])
        self.assertEqual(s.clipboard_mode, "all")
        self.assertEqual(s.usb_devices, ["046d:c52b", "054c:0268"])
        self.assertEqual(s.shared_folders, [{"name": "Work", "path": "/tmp/work"}])

    def test_sparse_override_resolution_and_cleanup(self):
        cfg = {
            "session_defaults": {"scale": 150, "multimon": False, "printers": True},
            "connection_overrides": {},
        }
        key = session_settings.avd_connection_key("User@Example.MIL", "res-1")
        self.assertEqual(key, "avd:user@example.mil:res-1")

        # Setting an override different from global stores only that key.
        session_settings.set_connection_override(cfg, key, "multimon", True)
        self.assertEqual(session_settings.get_connection_overrides(cfg, key), {"multimon": True})

        resolved = session_settings.resolve_session_settings(cfg, key)
        self.assertEqual(resolved.scale, 150)
        self.assertTrue(resolved.multimon)
        self.assertTrue(resolved.printers)

        # Updating a global default propagates to non-overridden fields.
        cfg["session_defaults"]["scale"] = 200
        resolved2 = session_settings.resolve_session_settings(cfg, key)
        self.assertEqual(resolved2.scale, 200)
        self.assertTrue(resolved2.multimon)

        # Setting override back to global default removes the override entry cleanly.
        session_settings.set_connection_override(cfg, key, "multimon", False)
        self.assertEqual(session_settings.get_connection_overrides(cfg, key), {})
        self.assertNotIn(key, cfg["connection_overrides"])

        # Clear overrides works even if multiple overrides exist.
        session_settings.set_connection_override(cfg, key, "fullscreen", True)
        session_settings.set_connection_override(cfg, key, "webcam", False)
        session_settings.clear_connection_overrides(cfg, key)
        self.assertEqual(session_settings.get_connection_overrides(cfg, key), {})

    def test_load_config_migrates_legacy_scale(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg_path.write_text(json.dumps({"scale": 225, "accounts": []}), encoding="utf-8")
            loaded = config.load_config(cfg_path)
            self.assertEqual(loaded["session_defaults"]["scale"], 225)
            self.assertEqual(loaded["connection_overrides"], {})
            resolved = session_settings.resolve_session_settings(loaded)
            self.assertEqual(resolved.scale, 225)


if __name__ == "__main__":
    unittest.main()
