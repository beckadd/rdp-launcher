"""FreeRDP invocation, host browser detection, and local RDP file discovery."""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import urllib.parse
from pathlib import Path

from . import APP_ID
from .aad_helper import get_aad_socket_dir
from .clouds import AVD_CLIENT_ID, AzureCloud, get_cloud

KNOWN_BROWSERS = [
    ("Firefox", "firefox"),
    ("Google Chrome", "google-chrome"),
    ("Google Chrome", "google-chrome-stable"),
    ("Chromium", "chromium"),
    ("Chromium", "chromium-browser"),
    ("Brave", "brave-browser"),
    ("Microsoft Edge", "microsoft-edge"),
    ("GNOME Web", "epiphany"),
    ("Vivaldi", "vivaldi"),
]


def is_flatpak() -> bool:
    return Path("/.flatpak-info").exists()


def is_portal_path(path: Path) -> bool:
    s = str(path)
    return s.startswith("/run/flatpak/doc/") or ("/doc/" in s and s.startswith("/run/user/"))


def parse_rdp_name(path: Path) -> str:
    """Reads remotedesktopname from an .rdpw/.rdp file, falling back to its stem."""
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.lower().startswith("remotedesktopname:s:"):
                    name = line.split(":", 2)[2].strip()
                    if name:
                        return name
    except OSError:
        pass
    return path.stem


def discover_rdp_files(
    directory: Path | None = None,
    extra_paths: list[str] | None = None,
) -> list[tuple[str, Path]]:
    """Returns sorted (display_name, path) pairs for local .rdpw/.rdp files."""
    seen: dict[Path, str] = {}
    if directory is not None and directory.is_dir():
        for entry in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_file() and entry.suffix.lower() in (".rdpw", ".rdp"):
                resolved = entry.resolve()
                seen[resolved] = parse_rdp_name(resolved)
    for raw in extra_paths or []:
        p = Path(raw).expanduser()
        if p.is_file():
            resolved = p.resolve()
            seen.setdefault(resolved, parse_rdp_name(resolved))
    return sorted(((name, path) for path, name in seen.items()), key=lambda x: x[0].lower())


def handle_aad_redirect(url: str, socket_dir: Path | None = None) -> int:
    """Forwards a ms-appx-web:// AAD redirect URL to the active helper's Unix socket."""
    parsed = urllib.parse.urlparse(url)
    if parsed.netloc.lower() != "microsoft.aad.brokerplugin":
        return 0

    state_values = urllib.parse.parse_qs(parsed.query).get("state")
    if not state_values:
        print(f"[rdp-launcher] no state parameter found in {url!r}", file=sys.stderr)
        return 1

    freerdp_id = state_values[0].split(".", 1)[0]
    sock_dir = socket_dir if socket_dir is not None else Path(get_aad_socket_dir())
    sock_path = sock_dir / f"freerdp_aad_{freerdp_id}.sock"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect(str(sock_path))
            sock.sendall(url.encode() + b"\n")
    except OSError as exc:
        print(f"[rdp-launcher] could not reach {sock_path}: {exc}", file=sys.stderr)
        return 1
    return 0


def locate_freerdp(which_fn=shutil.which) -> str | None:
    """Finds a bundled or local SDL3 FreeRDP (sdl-freerdp) binary."""
    for candidate in ("/app/bin/sdl-freerdp", "/app/bin/sdl3-freerdp"):
        if Path(candidate).is_file():
            return candidate
    return which_fn("sdl-freerdp") or which_fn("sdl3-freerdp")


def locate_bundled_helper(which_fn=shutil.which) -> Path:
    """Finds the freerdp-xdg-aad-helper executable installed alongside the package."""
    for candidate in (
        Path("/app/bin/freerdp-xdg-aad-helper"),
        Path("/app/libexec/freerdp-xdg-aad-helper"),
    ):
        if candidate.is_file():
            return candidate
    found = which_fn("freerdp-xdg-aad-helper")
    if found:
        return Path(found)
    return Path(sys.executable).resolve().parent / "freerdp-xdg-aad-helper"


def stage_helper_for_host(
    bundled_helper: Path,
    host_dir: Path | None = None,
    in_flatpak: bool | None = None,
) -> Path:
    inside = is_flatpak() if in_flatpak is None else in_flatpak
    if not inside:
        return bundled_helper

    target_dir = host_dir or (Path.home() / ".local" / "share" / APP_ID)
    target = target_dir / "freerdp-xdg-aad-helper"
    target_dir.mkdir(parents=True, exist_ok=True)
    content = bundled_helper.read_bytes()
    if not target.is_file() or target.read_bytes() != content:
        target.write_bytes(content)
        target.chmod(0o755)
    return target


def stage_rdp_for_host(
    rdp_file: Path,
    host_dir: Path | None = None,
    in_flatpak: bool | None = None,
) -> Path:
    inside = is_flatpak() if in_flatpak is None else in_flatpak
    if not inside or not is_portal_path(rdp_file):
        return rdp_file

    target_dir = host_dir or (Path.home() / ".local" / "share" / APP_ID / "rdp")
    target = target_dir / rdp_file.name
    target_dir.mkdir(parents=True, exist_ok=True)
    content = rdp_file.read_bytes()
    if not target.is_file() or target.read_bytes() != content:
        target.write_bytes(content)
        target.chmod(0o600)
    return target


def which_host(binary: str, in_flatpak: bool | None = None) -> str | None:
    inside = is_flatpak() if in_flatpak is None else in_flatpak
    if not inside:
        return shutil.which(binary)
    try:
        res = subprocess.run(
            ["flatpak-spawn", "--host", "sh", "-c", 'command -v "$1"', "_", binary],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        out = res.stdout.strip()
        return out if res.returncode == 0 and out else None
    except (OSError, subprocess.SubprocessError):
        return None


def detect_browsers(which_fn=None, in_flatpak: bool | None = None) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen_paths: set[str] = set()

    if which_fn is not None:
        for label, binary in KNOWN_BROWSERS:
            resolved = which_fn(binary)
            if resolved and resolved not in seen_paths:
                seen_paths.add(resolved)
                found.append((f"{label} ({resolved})", resolved))
        return found

    inside = is_flatpak() if in_flatpak is None else in_flatpak
    if not inside:
        return detect_browsers(which_fn=shutil.which, in_flatpak=False)

    binaries = [binary for _, binary in KNOWN_BROWSERS]
    resolved_map: dict[str, str] = {}
    try:
        res = subprocess.run(
            [
                "flatpak-spawn",
                "--host",
                "sh",
                "-c",
                'for b in "$@"; do p=$(command -v "$b" 2>/dev/null || true); printf "%s\t%s\n" "$b" "$p"; done',
                "_",
                *binaries,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                name, _, path = line.partition("\t")
                if path:
                    resolved_map[name] = path
    except (OSError, subprocess.SubprocessError):
        pass

    for label, binary in KNOWN_BROWSERS:
        resolved = resolved_map.get(binary)
        if resolved and resolved not in seen_paths:
            seen_paths.add(resolved)
            found.append((f"{label} ({resolved})", resolved))
    return found


def build_freerdp_command(
    rdp_file: Path,
    account: str,
    scale: int,
    helper_path: Path | None = None,
    browser_cmd: str = "",
    cloud: AzureCloud | None = None,
    access_token: str = "",
    in_flatpak: bool | None = None,
    freerdp_bin: str | None = None,
) -> list[str]:
    inside = is_flatpak() if in_flatpak is None else in_flatpak
    resolved_helper = helper_path if helper_path is not None else locate_bundled_helper()
    local_freerdp = freerdp_bin if freerdp_bin is not None else locate_freerdp()
    target_cloud = cloud or get_cloud("usgov")

    gateway_parts = ["type:arm", "timeout:180000"]
    if access_token.strip():
        gateway_parts.append(f"access-token:{access_token.strip()}")

    encoded_scope = urllib.parse.quote(target_cloud.avd_scope, safe="")
    avd_access = f"ms-appx-web%%3A%%2F%%2FMicrosoft.AAD.BrokerPlugin%%2F{AVD_CLIENT_ID}"

    freerdp_args = [
        str(rdp_file),
        f"/u:{account}",
        f"/gateway:{','.join(gateway_parts)}",
        "/sec:aad",
        "/timeout:180000",
        (
            f"/azure:ad:{target_cloud.login_host},use-tenantid:on,"
            f"avd-scope:{encoded_scope},"
            f"avd-access:{avd_access},"
            f"auth-helper:{resolved_helper}"
        ),
        "/smartcard",
        "/clipboard",
        "/sound:sys:pulse",
        "/microphone:sys:pulse",
        "/dvc:rdpecam,sys:v4l",
        "-multimon",
        f"/scale-desktop:{scale}",
    ]

    if local_freerdp:
        return [local_freerdp, *freerdp_args]

    cmd: list[str] = []
    if inside:
        cmd.extend(["flatpak-spawn", "--host"])
    cmd.extend(["flatpak", "run", "--command=sdl-freerdp"])
    cmd.append(f"--filesystem={resolved_helper.parent}:ro")
    cmd.append(f"--filesystem={rdp_file.parent}:ro")
    if browser_cmd.strip():
        cmd.append(f"--env=FREERDP_AAD_BROWSER={browser_cmd.strip()}")
        cmd.append("--talk-name=org.freedesktop.Flatpak")
    cmd.append("com.freerdp.FreeRDP")
    cmd.extend(freerdp_args)
    return cmd


def redact_command_for_log(cmd: list[str]) -> list[str]:
    """Masks gateway access-token values before printing commands to the session log."""
    redacted: list[str] = []
    for arg in cmd:
        if arg.startswith("/gateway:") and "access-token:" in arg:
            prefix, _, rest = arg.partition("access-token:")
            _, sep, tail = rest.partition(",")
            redacted.append(f"{prefix}access-token:<redacted>{sep}{tail}")
        else:
            redacted.append(arg)
    return redacted
