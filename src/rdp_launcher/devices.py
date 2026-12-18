"""Fault-tolerant desktop hardware discovery (monitors, cameras, USB, printers)."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

_MONITOR_RE = re.compile(r"^\s*(\*)?\s*\[(\d+)\]\s+(\d+)x(\d+)\s+([+-]\d+)([+-]\d+)")


@dataclass(frozen=True)
class MonitorInfo:
    id: int
    width: int
    height: int
    x: int = 0
    y: int = 0
    primary: bool = False
    name: str = ""

    @property
    def label(self) -> str:
        parts = [f"Monitor {self.id}"]
        if self.name:
            parts.append(f"({self.name})")
        parts.append(f"— {self.width}×{self.height}")
        if self.primary:
            parts.append("(Primary)")
        return " ".join(parts)


@dataclass(frozen=True)
class CameraInfo:
    device: str
    name: str


@dataclass(frozen=True)
class UsbDeviceInfo:
    vid_pid: str
    manufacturer: str
    product: str

    @property
    def label(self) -> str:
        name = " ".join(p for p in (self.manufacturer, self.product) if p).strip()
        return f"{name} ({self.vid_pid})" if name else self.vid_pid


def parse_freerdp_monitors(output: str) -> list[MonitorInfo]:
    monitors: list[MonitorInfo] = []
    for line in output.splitlines():
        m = _MONITOR_RE.match(line)
        if not m:
            continue
        primary = bool(m.group(1))
        monitors.append(
            MonitorInfo(
                id=int(m.group(2)),
                width=int(m.group(3)),
                height=int(m.group(4)),
                x=int(m.group(5)),
                y=int(m.group(6)),
                primary=primary,
            )
        )
    return monitors


def _list_monitors_gdk() -> list[MonitorInfo]:
    try:
        import gi

        gi.require_version("Gdk", "4.0")  # ty: ignore[missing-attribute]
        from gi.repository import Gdk  # ty: ignore[missing-module-member]

        display = Gdk.Display.get_default()
        if display is None:
            return []
        model = display.get_monitors()
        result: list[MonitorInfo] = []
        for idx in range(model.get_n_items()):
            mon = model.get_item(idx)
            geom = mon.get_geometry()
            desc = mon.get_description() or mon.get_model() or mon.get_connector() or ""
            result.append(
                MonitorInfo(
                    id=idx,
                    width=geom.width,
                    height=geom.height,
                    x=geom.x,
                    y=geom.y,
                    primary=(idx == 0),
                    name=desc.strip(),
                )
            )
        return result
    except (ImportError, ValueError, RuntimeError):
        return []


def list_monitors(freerdp_bin: str | None = None) -> list[MonitorInfo]:
    """Lists monitors using `sdl-freerdp /list:monitor`, falling back to GDK."""
    if freerdp_bin:
        try:
            res = subprocess.run(
                [freerdp_bin, "/list:monitor"],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            combined = f"{res.stdout}\n{res.stderr}"
            parsed = parse_freerdp_monitors(combined)
            if parsed:
                return parsed
        except (OSError, subprocess.SubprocessError):
            pass
    return _list_monitors_gdk()


def list_cameras(sysfs_root: Path | None = None) -> list[CameraInfo]:
    """Lists V4L2 video capture devices from sysfs."""
    root = sysfs_root if sysfs_root is not None else Path("/sys/class/video4linux")
    if not root.is_dir():
        return []

    cameras: list[CameraInfo] = []
    seen_names: set[str] = set()
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []

    for entry in entries:
        if not entry.name.startswith("video"):
            continue
        name_file = entry / "name"
        try:
            name = name_file.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            name = entry.name
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        cameras.append(CameraInfo(device=f"/dev/{entry.name}", name=name))
    return cameras


def _read_sysfs_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def list_usb_devices(sysfs_root: Path | None = None) -> list[UsbDeviceInfo]:
    """Lists connected non-hub USB devices from /sys/bus/usb/devices."""
    root = sysfs_root if sysfs_root is not None else Path("/sys/bus/usb/devices")
    if not root.is_dir():
        return []

    devices_found: list[UsbDeviceInfo] = []
    seen_ids: set[str] = set()
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []

    for entry in entries:
        if ":" in entry.name:
            continue
        vid = _read_sysfs_text(entry / "idVendor").lower()
        pid = _read_sysfs_text(entry / "idProduct").lower()
        if len(vid) != 4 or len(pid) != 4:
            continue
        # Skip Linux Foundation virtual root hubs.
        if vid == "1d6b":
            continue
        vid_pid = f"{vid}:{pid}"
        if vid_pid in seen_ids:
            continue
        seen_ids.add(vid_pid)
        manufacturer = _read_sysfs_text(entry / "manufacturer")
        product = _read_sysfs_text(entry / "product")
        devices_found.append(
            UsbDeviceInfo(vid_pid=vid_pid, manufacturer=manufacturer, product=product)
        )

    return sorted(devices_found, key=lambda d: d.label.lower())


def parse_lpstat_printers(output: str) -> list[str]:
    printers = [line.strip() for line in output.splitlines() if line.strip()]
    return sorted(set(printers), key=str.lower)


def list_printers() -> list[str]:
    """Lists CUPS printer queue names via `lpstat -e` when available."""
    lpstat = shutil.which("lpstat")
    if not lpstat:
        return []
    try:
        res = subprocess.run(
            [lpstat, "-e"],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )
        if res.returncode == 0:
            return parse_lpstat_printers(res.stdout)
    except (OSError, subprocess.SubprocessError):
        pass
    return []
