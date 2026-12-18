"""Tests for desktop hardware discovery (monitors, cameras, USB, printers)."""

from __future__ import annotations

from rdp_launcher import devices


def test_parse_freerdp_monitors():
    sample = (
        "[INFO] - [sdl_list_monitors]:\n"
        "      * [0] 2560x1440\t+0+0\n"
        "        [1] 1920x1080\t+2560+180\n"
    )
    monitors = devices.parse_freerdp_monitors(sample)
    assert [(m.id, m.width, m.height, m.primary) for m in monitors] == [
        (0, 2560, 1440, True),
        (1, 1920, 1080, False),
    ]
    assert "Primary" in monitors[0].label


def test_list_cameras_from_sysfs(tmp_path):
    for dev, name in [
        ("video0", "Integrated Camera"),
        ("video1", "Integrated Camera"),
        ("video2", "Logitech BRIO"),
    ]:
        (tmp_path / dev).mkdir()
        (tmp_path / dev / "name").write_text(f"{name}\n", encoding="utf-8")

    cams = devices.list_cameras(sysfs_root=tmp_path)
    assert [c.name for c in cams] == ["Integrated Camera", "Logitech BRIO"]
    assert devices.list_cameras(sysfs_root=tmp_path / "missing") == []


def test_list_usb_devices_from_sysfs(tmp_path):
    for name, files in {
        "usb1": {"idVendor": "1d6b", "idProduct": "0002", "product": "xHCI Hub"},
        "1-3:1.0": {"idVendor": "046d", "idProduct": "c52b"},
        "1-3": {
            "idVendor": "046d",
            "idProduct": "c52b",
            "manufacturer": "Logitech",
            "product": "USB Receiver",
        },
        "2-1": {"idVendor": "1050", "idProduct": "0407", "product": "YubiKey"},
    }.items():
        (tmp_path / name).mkdir()
        for k, v in files.items():
            (tmp_path / name / k).write_text(f"{v}\n", encoding="utf-8")

    usb = devices.list_usb_devices(sysfs_root=tmp_path)
    assert [u.vid_pid for u in usb] == ["046d:c52b", "1050:0407"]
    assert "Logitech USB Receiver" in usb[0].label
    assert "YubiKey" in usb[1].label


def test_parse_lpstat_printers():
    assert devices.parse_lpstat_printers("HP_LaserJet\nBrother_MFC\n\n") == [
        "Brother_MFC",
        "HP_LaserJet",
    ]
