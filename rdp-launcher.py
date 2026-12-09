#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "PyGObject",
# ]
# ///
"""GNOME GTK4 / Libadwaita launcher for FreeRDP AVD connections."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import urllib.parse
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

APP_ID = "io.github.beckadd.RdpLauncher"
BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(
    os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
) / "rdp-launcher" / "config.json"

DEFAULT_SCALE = 175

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
    directory: Path = BASE_DIR, extra_paths: list[str] | None = None
) -> list[tuple[str, Path]]:
    """Returns sorted (display_name, path) pairs for .rdpw/.rdp files."""
    seen: dict[Path, str] = {}
    if directory.is_dir():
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


def is_flatpak() -> bool:
    """Returns True when running inside a Flatpak sandbox."""
    return Path("/.flatpak-info").exists()


def get_aad_socket_dir() -> Path:
    """Returns the runtime directory shared by the AAD helper and URI handler."""
    runtime_dir = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
    flatpak_id = os.environ.get("FLATPAK_ID")
    if flatpak_id:
        sock_dir = runtime_dir / "app" / flatpak_id
        sock_dir.mkdir(parents=True, exist_ok=True)
        return sock_dir
    return runtime_dir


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
    sock_dir = socket_dir if socket_dir is not None else get_aad_socket_dir()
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


def locate_bundled_helper(base_dir: Path = BASE_DIR) -> Path:
    """Finds the freerdp-xdg-aad-helper script bundled with the launcher."""
    candidates = [
        base_dir / "freerdp-xdg-aad-helper",
        Path("/app/libexec/freerdp-xdg-aad-helper"),
        base_dir.parent / "libexec" / "freerdp-xdg-aad-helper",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def stage_helper_for_host(
    bundled_helper: Path,
    host_dir: Path | None = None,
    in_flatpak: bool | None = None,
) -> Path:
    """Returns a helper path accessible to host com.freerdp.FreeRDP.

    Inside Flatpak, /app is private to this sandbox, so we mirror the helper
    into ~/.local/share/<APP_ID>/ where com.freerdp.FreeRDP can execute it.
    """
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


def is_portal_path(path: Path) -> bool:
    """Returns True if path is a Flatpak document-portal mount private to this sandbox."""
    s = str(path)
    return s.startswith("/run/flatpak/doc/") or "/doc/" in s and s.startswith("/run/user/")


def stage_rdp_for_host(
    rdp_file: Path,
    host_dir: Path | None = None,
    in_flatpak: bool | None = None,
) -> Path:
    """Returns an RDP file path accessible to host com.freerdp.FreeRDP.

    Inside Flatpak, Gtk.FileDialog returns a document-portal path under
    /run/flatpak/doc/<id>/... which is only mounted inside this sandbox.
    We mirror portal-backed files into ~/.local/share/<APP_ID>/rdp/ so
    com.freerdp.FreeRDP can open them.
    """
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
    """Resolves an executable on the host (via flatpak-spawn when sandboxed)."""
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
    """Returns detected (label, executable_path) pairs for installed browsers."""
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


def load_config(path: Path = CONFIG_PATH) -> dict:
    defaults = {
        "accounts": [],
        "selected_account": "",
        "selected_rdp": "",
        "extra_rdp_files": [],
        "scale": DEFAULT_SCALE,
        "browser_mode": "default",  # "default", a detected path, or "custom"
        "custom_browser": "",
    }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            defaults.update(data)
    except (OSError, ValueError):
        pass
    if not isinstance(defaults["accounts"], list):
        defaults["accounts"] = []
    return defaults


def save_config(cfg: dict, path: Path = CONFIG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")


def build_freerdp_command(
    rdp_file: Path,
    account: str,
    scale: int,
    helper_path: Path | None = None,
    browser_cmd: str = "",
    in_flatpak: bool | None = None,
    freerdp_bin: str | None = None,
) -> list[str]:
    inside = is_flatpak() if in_flatpak is None else in_flatpak
    resolved_helper = helper_path if helper_path is not None else locate_bundled_helper()
    local_freerdp = freerdp_bin if freerdp_bin is not None else locate_freerdp()

    freerdp_args = [
        str(rdp_file),
        f"/u:{account}",
        "/gateway:type:arm,timeout:180000",
        "/sec:aad",
        "/timeout:180000",
        (
            "/azure:ad:login.microsoftonline.us,use-tenantid:on,"
            "avd-scope:https%3A%2F%2Fwww.wvd.azure.us%2F.default%20openid%20profile%20offline_access,"
            "avd-access:ms-appx-web%%3A%%2F%%2FMicrosoft.AAD.BrokerPlugin%%2Fa85cf173-4192-42f8-81fa-777a763e6e2c,"
            f"auth-helper:{resolved_helper}"
        ),
        "/smartcard",
        "/clipboard",
        "/sound:sys:pulse",
        "/microphone:sys:pulse",
        "/dvc:rdpecam,sys:v4l",
        # Override use multimon:i:1 in signed .rdpw files; Wayland fractional scaling can leave a pixel gap FreeRDP rejects.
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
        # Allow freerdp-xdg-aad-helper inside Flatpak to launch a host browser.
        cmd.append("--talk-name=org.freedesktop.Flatpak")
    cmd.append("com.freerdp.FreeRDP")
    cmd.extend(freerdp_args)
    return cmd


class RdpLauncherWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="RDP Launcher", default_width=640, default_height=560)
        self.cfg = load_config()
        self.rdp_items: list[tuple[str, Path]] = []
        self.browser_choices: list[tuple[str, str]] = []  # (label, mode_value)
        self.proc: subprocess.Popen | None = None
        self._loading = True

        self.toast_overlay = Adw.ToastOverlay()
        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(Adw.HeaderBar())

        page = Adw.PreferencesPage()
        page.add(self._build_connection_group())
        page.add(self._build_auth_group())
        page.add(self._build_action_group())

        toolbar_view.set_content(page)
        self.toast_overlay.set_child(toolbar_view)
        self.set_content(self.toast_overlay)

        self._populate_rdp_files()
        self._populate_accounts()
        self._populate_browsers()
        self._loading = False
        self._sync_ui_state()

        self.connect("close-request", self._on_close_request)

    def _build_connection_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title="Connection")

        self.rdp_row = Adw.ComboRow(title="RDP Desktop")
        self.rdp_row.connect("notify::selected", self._on_rdp_changed)
        add_rdp_btn = Gtk.Button(
            icon_name="document-open-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text="Add .rdpw or .rdp file",
        )
        add_rdp_btn.add_css_class("flat")
        add_rdp_btn.connect("clicked", self._on_add_rdp_clicked)
        self.rdp_row.add_suffix(add_rdp_btn)
        group.add(self.rdp_row)

        self.account_row = Adw.ComboRow(title="Account", use_subtitle=True)
        self.account_row.connect("notify::selected", self._on_account_changed)
        add_acct_btn = Gtk.Button(
            icon_name="list-add-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text="Add account",
        )
        add_acct_btn.add_css_class("flat")
        add_acct_btn.connect("clicked", self._on_add_account_clicked)
        self.remove_acct_btn = Gtk.Button(
            icon_name="list-remove-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text="Remove selected account",
        )
        self.remove_acct_btn.add_css_class("flat")
        self.remove_acct_btn.connect("clicked", self._on_remove_account_clicked)
        self.account_row.add_suffix(add_acct_btn)
        self.account_row.add_suffix(self.remove_acct_btn)
        group.add(self.account_row)

        adj = Gtk.Adjustment(
            value=int(self.cfg.get("scale", DEFAULT_SCALE)),
            lower=100,
            upper=300,
            step_increment=25,
            page_increment=25,
        )
        self.scale_row = Adw.SpinRow(title="Display Scale (%)", adjustment=adj)
        self.scale_row.connect("notify::value", self._on_scale_changed)
        group.add(self.scale_row)

        return group

    def _build_auth_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="AAD Authentication",
            description="Choose which browser handles AAD sign-in redirects.",
        )

        self.browser_row = Adw.ComboRow(title="Auth Browser")
        self.browser_row.connect("notify::selected", self._on_browser_changed)
        group.add(self.browser_row)

        self.custom_browser_row = Adw.EntryRow(title="Browser Executable")
        self.custom_browser_row.set_text(self.cfg.get("custom_browser", ""))
        self.custom_browser_row.connect("changed", self._on_custom_browser_changed)
        browse_btn = Gtk.Button(
            icon_name="folder-open-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text="Browse for browser executable",
        )
        browse_btn.add_css_class("flat")
        browse_btn.connect("clicked", self._on_browse_browser_clicked)
        self.custom_browser_row.add_suffix(browse_btn)
        group.add(self.custom_browser_row)

        return group

    def _build_action_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.connect_btn = Gtk.Button(label="Connect", halign=Gtk.Align.CENTER)
        self.connect_btn.add_css_class("suggested-action")
        self.connect_btn.add_css_class("pill")
        self.connect_btn.connect("clicked", self._on_connect_clicked)
        box.append(self.connect_btn)

        self.status_label = Gtk.Label(label="", halign=Gtk.Align.CENTER)
        self.status_label.add_css_class("dim-label")
        box.append(self.status_label)

        self.log_buffer = Gtk.TextBuffer()
        log_view = Gtk.TextView(
            buffer=self.log_buffer,
            editable=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        scrolled = Gtk.ScrolledWindow(min_content_height=140, vexpand=True)
        scrolled.set_child(log_view)
        self.log_expander = Gtk.Expander(label="Session Output")
        self.log_expander.set_child(scrolled)
        box.append(self.log_expander)

        group.add(box)
        return group

    def _populate_rdp_files(self) -> None:
        self.rdp_items = discover_rdp_files(BASE_DIR, self.cfg.get("extra_rdp_files"))
        model = Gtk.StringList.new([name for name, _ in self.rdp_items])
        self.rdp_row.set_model(model)
        selected_path = self.cfg.get("selected_rdp", "")
        idx = 0
        for i, (_, path) in enumerate(self.rdp_items):
            if str(path) == selected_path:
                idx = i
                break
        if self.rdp_items:
            self.rdp_row.set_selected(idx)
            self.rdp_row.set_subtitle(self.rdp_items[idx][1].name)
        else:
            self.rdp_row.set_subtitle("No .rdpw or .rdp files found")

    def _populate_accounts(self) -> None:
        accounts = self.cfg["accounts"]
        self.account_row.set_model(Gtk.StringList.new(accounts))
        selected = self.cfg.get("selected_account", "")
        idx = accounts.index(selected) if selected in accounts else 0
        if accounts:
            self.account_row.set_selected(idx)
            self.account_row.set_tooltip_text(accounts[idx])
        else:
            self.account_row.set_tooltip_text("Add an account using the + button")

    def _populate_browsers(self) -> None:
        self.browser_choices = [("System Default (xdg-open)", "default")]
        for label, path in detect_browsers():
            self.browser_choices.append((label, path))
        self.browser_choices.append(("Custom executable…", "custom"))

        self.browser_row.set_model(Gtk.StringList.new([label for label, _ in self.browser_choices]))
        saved_mode = self.cfg.get("browser_mode", "default")
        idx = 0
        for i, (_, mode_val) in enumerate(self.browser_choices):
            if mode_val == saved_mode:
                idx = i
                break
        self.browser_row.set_selected(idx)

    def _selected_browser_mode(self) -> str:
        idx = self.browser_row.get_selected()
        if 0 <= idx < len(self.browser_choices):
            return self.browser_choices[idx][1]
        return "default"

    def _resolved_browser_cmd(self) -> str:
        mode = self._selected_browser_mode()
        if mode == "default":
            return ""
        if mode == "custom":
            return self.custom_browser_row.get_text().strip()
        return mode

    def _sync_ui_state(self) -> None:
        running = self.proc is not None and self.proc.poll() is None
        is_custom = self._selected_browser_mode() == "custom"
        self.custom_browser_row.set_visible(is_custom)
        self.remove_acct_btn.set_sensitive(bool(self.cfg["accounts"]) and not running)
        self.rdp_row.set_sensitive(not running)
        self.account_row.set_sensitive(not running)
        self.scale_row.set_sensitive(not running)
        self.browser_row.set_sensitive(not running)
        self.custom_browser_row.set_sensitive(not running)

        if running:
            self.connect_btn.set_label("Disconnect")
            self.connect_btn.remove_css_class("suggested-action")
            self.connect_btn.add_css_class("destructive-action")
            self.connect_btn.set_sensitive(True)
        else:
            self.connect_btn.set_label("Connect")
            self.connect_btn.remove_css_class("destructive-action")
            self.connect_btn.add_css_class("suggested-action")
            self.connect_btn.set_sensitive(bool(self.rdp_items and self.cfg["accounts"]))

    def _persist(self) -> None:
        if not self._loading:
            save_config(self.cfg)

    def _toast(self, message: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast.new(message))

    def _on_rdp_changed(self, *_args) -> None:
        idx = self.rdp_row.get_selected()
        if 0 <= idx < len(self.rdp_items):
            _, path = self.rdp_items[idx]
            self.rdp_row.set_subtitle(path.name)
            self.cfg["selected_rdp"] = str(path)
            self._persist()

    def _on_account_changed(self, *_args) -> None:
        idx = self.account_row.get_selected()
        accounts = self.cfg["accounts"]
        if 0 <= idx < len(accounts):
            self.cfg["selected_account"] = accounts[idx]
            self.account_row.set_tooltip_text(accounts[idx])
            self._persist()

    def _on_scale_changed(self, *_args) -> None:
        self.cfg["scale"] = int(self.scale_row.get_value())
        self._persist()

    def _on_browser_changed(self, *_args) -> None:
        self.cfg["browser_mode"] = self._selected_browser_mode()
        self._persist()
        if not self._loading:
            self._sync_ui_state()

    def _on_custom_browser_changed(self, *_args) -> None:
        self.cfg["custom_browser"] = self.custom_browser_row.get_text()
        self._persist()

    def _on_add_account_clicked(self, *_args) -> None:
        dialog = Adw.AlertDialog(
            heading="Add Account",
            body="Enter the username or UPN (e.g. user@example.com).",
        )
        entry = Gtk.Entry(placeholder_text="user@example.com")
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("add", "Add")
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("add")
        def on_response(_dlg, response: str) -> None:
            if response != "add":
                return
            acct = entry.get_text().strip()
            if not acct:
                return
            if acct not in self.cfg["accounts"]:
                self.cfg["accounts"].append(acct)
            self.cfg["selected_account"] = acct
            self._persist()
            self._populate_accounts()
            self._sync_ui_state()

        entry.connect("activate", lambda *_: (on_response(dialog, "add"), dialog.force_close()))
        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_remove_account_clicked(self, *_args) -> None:
        idx = self.account_row.get_selected()
        accounts = self.cfg["accounts"]
        if not (0 <= idx < len(accounts)):
            return
        accounts.pop(idx)
        self.cfg["selected_account"] = accounts[min(idx, len(accounts) - 1)] if accounts else ""
        self._persist()
        self._populate_accounts()
        self._sync_ui_state()

    def _on_add_rdp_clicked(self, *_args) -> None:
        dialog = Gtk.FileDialog(title="Select RDP File")
        rdp_filter = Gtk.FileFilter()
        rdp_filter.set_name("RDP Files (*.rdpw, *.rdp)")
        rdp_filter.add_pattern("*.rdpw")
        rdp_filter.add_pattern("*.rdp")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(rdp_filter)
        dialog.set_filters(filters)

        def on_done(dlg, result) -> None:
            try:
                gfile = dlg.open_finish(result)
            except GLib.Error:
                return
            if gfile and gfile.get_path():
                chosen_path = Path(gfile.get_path()).resolve()
                try:
                    chosen_path = stage_rdp_for_host(chosen_path)
                except OSError as exc:
                    self._toast(f"Failed to import RDP file: {exc}")
                    return
                chosen = str(chosen_path)
                extras = self.cfg.setdefault("extra_rdp_files", [])
                if chosen not in extras:
                    extras.append(chosen)
                self.cfg["selected_rdp"] = chosen
                self._persist()
                self._populate_rdp_files()
                self._sync_ui_state()

        dialog.open(self, None, on_done)

    def _on_browse_browser_clicked(self, *_args) -> None:
        dialog = Gtk.FileDialog(title="Select Browser Executable")
        dialog.set_initial_folder(Gio.File.new_for_path("/usr/bin"))

        def on_done(dlg, result) -> None:
            try:
                gfile = dlg.open_finish(result)
            except GLib.Error:
                return
            if gfile and gfile.get_path():
                self.custom_browser_row.set_text(shlex.quote(gfile.get_path()))

        dialog.open(self, None, on_done)

    def _append_log(self, text: str) -> bool:
        end = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end, text)
        return False

    def _on_connect_clicked(self, *_args) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            self.status_label.set_label("Disconnecting…")
            return

        rdp_idx = self.rdp_row.get_selected()
        acct_idx = self.account_row.get_selected()
        if not (0 <= rdp_idx < len(self.rdp_items)) or not (0 <= acct_idx < len(self.cfg["accounts"])):
            self._toast("Select both an RDP desktop and an account.")
            return

        browser_cmd = self._resolved_browser_cmd()
        if self._selected_browser_mode() == "custom":
            if not browser_cmd:
                self._toast("Enter or browse for a browser executable.")
                return
            try:
                parts = shlex.split(browser_cmd)
            except ValueError as exc:
                self._toast(f"Invalid browser command: {exc}")
                return
            if not parts or not which_host(parts[0]):
                self._toast(f"Browser executable not found: {parts[0] if parts else ''}")
                return

        local_freerdp = locate_freerdp()
        bundled_helper = locate_bundled_helper()
        if not bundled_helper.is_file():
            self._toast(f"AAD helper not found: {bundled_helper}")
            return

        rdp_name, rdp_path = self.rdp_items[rdp_idx]
        if local_freerdp:
            helper_path = bundled_helper
        else:
            try:
                helper_path = stage_helper_for_host(bundled_helper)
                rdp_path = stage_rdp_for_host(rdp_path)
            except OSError as exc:
                self._toast(f"Failed to prepare connection files: {exc}")
                return

        account = self.cfg["accounts"][acct_idx]
        scale = int(self.scale_row.get_value())
        cmd = build_freerdp_command(
            rdp_path, account, scale, helper_path, browser_cmd, freerdp_bin=local_freerdp or ""
        )

        proc_env = os.environ.copy()
        if proc_env.get("WAYLAND_DISPLAY"):
            proc_env.setdefault("SDL_VIDEO_DRIVER", "wayland")
        if local_freerdp:
            if browser_cmd.strip():
                proc_env["FREERDP_AAD_BROWSER"] = browser_cmd.strip()
            else:
                proc_env.pop("FREERDP_AAD_BROWSER", None)

        self.log_buffer.set_text("")
        self._append_log(f"$ {shlex.join(cmd)}\n\n")
        self.status_label.set_label(f"Connecting to {rdp_name} as {account}…")

        try:
            self.proc = subprocess.Popen(
                cmd,
                env=proc_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            self.proc = None
            self.status_label.set_label("")
            self._toast(f"Failed to start FreeRDP: {exc}")
            return

        self._sync_ui_state()
        threading.Thread(target=self._watch_process, args=(self.proc, rdp_name), daemon=True).start()

    def _watch_process(self, proc: subprocess.Popen, rdp_name: str) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            GLib.idle_add(self._append_log, line)
        rc = proc.wait()
        GLib.idle_add(self._on_process_exit, rc, rdp_name)

    def _on_process_exit(self, rc: int, rdp_name: str) -> bool:
        self.proc = None
        if rc == 0:
            self.status_label.set_label(f"Disconnected from {rdp_name}.")
        else:
            self.status_label.set_label(f"Session exited with code {rc}.")
            self.log_expander.set_expanded(True)
        self._sync_ui_state()
        return False

    def _on_close_request(self, *_args) -> bool:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
        return False


class RdpLauncherApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = RdpLauncherWindow(self)
        win.present()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0].lower().startswith("ms-appx-web://"):
        return handle_aad_redirect(args[0])
    return RdpLauncherApp().run(None)


if __name__ == "__main__":
    raise SystemExit(main())
