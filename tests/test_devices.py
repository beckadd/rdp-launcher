"""Unit tests for desktop hardware discovery (monitors, cameras, USB, printers)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rdp_launcher import devices


class TestDevices(unittest.TestCase):
    def test_parse_freerdp_monitors(self):
        sample = """
[18:00:00:000] [1] [INFO][com.freerdp.client.SDL] - [sdl_list_monitors]:
      * [0] 2560x1440\t+0+0
        [1] 1920x1080\t+2560+180
"""
        monitors = devices.parse_freerdp_monitors(sample)
        self.assertEqual(len(monitors), 2)
        self.assertEqual(monitors[0].id, 0)
        self.assertEqual((monitors[0].width, monitors[0].height), (2560, 1440))
        self.assertTrue(monitors[0].primary)
        self.assertIn("Primary", monitors[0].label)

        self.assertEqual(monitors[1].id, 1)
        self.assertEqual((monitors[1].width, monitors[1].height), (1920, 1080))
        self.assertFalse(monitors[1].primary)

    def test_list_cameras_from_sysfs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for dev, name in [
                ("video0", "Integrated Camera: Integrated C"),
                ("video1", "Integrated Camera: Integrated C"),
                ("video2", "Logitech BRIO"),
            ]:
                d = root / dev
                d.mkdir()
                (d / "name").write_text(name + "\n", encoding="utf-8")

            cams = devices.list_cameras(sysfs_root=root)
            self.assertEqual(len(cams), 2)
            self.assertEqual(cams[0].name, "Integrated Camera: Integrated C")
            self.assertEqual(cams[1].name, "Logitech BRIO")

            self.assertEqual(devices.list_cameras(sysfs_root=root / "missing"), [])

    def test_list_usb_devices_from_sysfs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Root hub should be skipped
            hub = root / "usb1"
            hub.mkdir()
            (hub / "idVendor").write_text("1d6b\n", encoding="utf-8")
            (hub / "idProduct").write_text("0002\n", encoding="utf-8")
            (hub / "product").write_text("xHCI Host Controller\n", encoding="utf-8")

            # Interface directory (contains ':') should be skipped
            iface = root / "1-3:1.0"
            iface.mkdir()
            (iface / "idVendor").write_text("046d\n", encoding="utf-8")
            (iface / "idProduct").write_text("c52b\n", encoding="utf-8")

            # Real USB device
            dev1 = root / "1-3"
            dev1.mkdir()
            (dev1 / "idVendor").write_text("046d\n", encoding="utf-8")
            (dev1 / "idProduct").write_text("c52b\n", encoding="utf-8")
            (dev1 / "manufacturer").write_text("Logitech\n", encoding="utf-8")
            (dev1 / "product").write_text("USB Receiver\n", encoding="utf-8")

            # Device without manufacturer
            dev2 = root / "2-1"
            dev2.mkdir()
            (dev2 / "idVendor").write_text("1050\n", encoding="utf-8")
            (dev2 / "idProduct").write_text("0407\n", encoding="utf-8")
            (dev2 / "product").write_text("YubiKey OTP+FIDO+CCID\n", encoding="utf-8")

            usb = devices.list_usb_devices(sysfs_root=root)
            self.assertEqual([u.vid_pid for u in usb], ["046d:c52b", "1050:0407"])
            self.assertIn("Logitech USB Receiver", usb[0].label)
            self.assertIn("YubiKey OTP+FIDO+CCID", usb[1].label)

    def test_parse_lpstat_printers(self):
        output = "HP_LaserJet_Pro\nBrother_MFC\n\n"
        printers = devices.parse_lpstat_printers(output)
        self.assertEqual(printers, ["Brother_MFC", "HP_LaserJet_Pro"])


if __name__ == "__main__":
    unittest.main()
