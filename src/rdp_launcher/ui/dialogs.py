"""GNOME Adwaita dialogs for adding accounts, preferences, and per-desktop settings."""

from __future__ import annotations

import shlex
import threading
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from ..clouds import CLOUD_ORDER, CLOUDS, guess_cloud_for_upn
from ..devices import list_cameras, list_monitors, list_printers, list_usb_devices
from ..freerdp import detect_browsers, locate_freerdp
from ..session_settings import (
    SessionSettings,
    clear_connection_overrides,
    get_connection_overrides,
    resolve_session_settings,
    set_connection_override,
    set_global_session_setting,
)

CLIPBOARD_CHOICES: list[tuple[str, str]] = [
    ("Bidirectional (All)", "all"),
    ("Local → Remote Only", "remote"),
    ("Remote → Local Only", "local"),
    ("Disabled", "off"),
]


class AddAccountDialog(Adw.Dialog):
    """Dialog to add an AVD account (UPN + Azure Cloud) and optionally sign in."""

    def __init__(self, on_submit: Callable[[str, str, bool], None]) -> None:
        super().__init__(title="Add Account", content_width=420)
        self._on_submit = on_submit
        self._cloud_manually_changed = False

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(
            title="Azure Virtual Desktop Account",
            description="Sign in with your Entra ID account to discover workspaces and desktops.",
        )

        self.upn_row = Adw.EntryRow(title="Account (UPN / Email)")
        self.upn_row.connect("changed", self._on_upn_changed)
        self.upn_row.connect("entry-activated", lambda *_: self._submit(sign_in=True))
        group.add(self.upn_row)

        self._cloud_keys = list(CLOUD_ORDER)
        self.cloud_row = Adw.ComboRow(title="Azure Cloud")
        self.cloud_row.set_model(Gtk.StringList.new([CLOUDS[k].label for k in self._cloud_keys]))
        self.cloud_row.set_selected(0)
        self.cloud_row.connect("notify::selected", self._on_cloud_selected)
        group.add(self.cloud_row)

        page.add(group)

        actions_group = Adw.PreferencesGroup()
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, halign=Gtk.Align.CENTER)
        btn_box.set_margin_top(6)

        self.signin_btn = Gtk.Button(label="Sign In & Discover")
        self.signin_btn.add_css_class("suggested-action")
        self.signin_btn.add_css_class("pill")
        self.signin_btn.set_sensitive(False)
        self.signin_btn.connect("clicked", lambda *_: self._submit(sign_in=True))
        btn_box.append(self.signin_btn)

        self.offline_btn = Gtk.Button(label="Add Only")
        self.offline_btn.add_css_class("pill")
        self.offline_btn.set_sensitive(False)
        self.offline_btn.connect("clicked", lambda *_: self._submit(sign_in=False))
        btn_box.append(self.offline_btn)

        actions_group.add(btn_box)
        page.add(actions_group)

        toolbar.set_content(page)
        self.set_child(toolbar)

    def _on_upn_changed(self, *_args) -> None:
        text = self.upn_row.get_text().strip()
        has_text = bool(text)
        self.signin_btn.set_sensitive(has_text)
        self.offline_btn.set_sensitive(has_text)
        if not self._cloud_manually_changed and "@" in text:
            guessed = guess_cloud_for_upn(text)
            if guessed in self._cloud_keys:
                self.cloud_row.set_selected(self._cloud_keys.index(guessed))

    def _on_cloud_selected(self, *_args) -> None:
        if self.upn_row.get_text().strip():
            self._cloud_manually_changed = True

    def _submit(self, sign_in: bool) -> None:
        upn = self.upn_row.get_text().strip()
        if not upn:
            return
        idx = self.cloud_row.get_selected()
        cloud_key = self._cloud_keys[idx] if 0 <= idx < len(self._cloud_keys) else "commercial"
        self.close()
        self._on_submit(upn, cloud_key, sign_in)


class _SessionSettingsEditor:
    """Builds reusable Adwaita preference pages for FreeRDP SessionSettings."""

    def __init__(
        self,
        parent_dialog: Adw.PreferencesDialog,
        load_settings: Callable[[], SessionSettings],
        save_field: Callable[[str, Any], None],
    ) -> None:
        self._dialog = parent_dialog
        self._load_settings = load_settings
        self._save_field = save_field
        self._loading = False
        self._tracked_rows: dict[Adw.PreferencesGroup, list[Gtk.Widget]] = {}

        self.display_page = self._build_display_page()
        self.input_page = self._build_input_page()
        self.devices_page = self._build_devices_page()
        self.advanced_group = self._build_advanced_group()

        self.reload()

    def _clear_group(self, group: Adw.PreferencesGroup) -> None:
        for row in self._tracked_rows.pop(group, []):
            group.remove(row)

    def _add_tracked_row(self, group: Adw.PreferencesGroup, row: Gtk.Widget) -> None:
        group.add(row)
        self._tracked_rows.setdefault(group, []).append(row)

    def _emit(self, field_name: str, value: Any) -> None:
        if self._loading:
            return
        self._save_field(field_name, value)

    # ── Display Page ──────────────────────────────────────────────────────

    def _build_display_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage(title="Display", icon_name="video-display-symbolic")

        display_group = Adw.PreferencesGroup(title="Screen & Resolution")

        adj = Gtk.Adjustment(value=175, lower=100, upper=300, step_increment=25, page_increment=25)
        self.scale_row = Adw.SpinRow(
            title="Display Scale (%)",
            subtitle="Desktop scaling factor passed to FreeRDP (/scale-desktop).",
            adjustment=adj,
        )
        self.scale_row.connect(
            "notify::value",
            lambda *_: self._emit("scale", int(self.scale_row.get_value())),
        )
        display_group.add(self.scale_row)

        self.fullscreen_row = Adw.SwitchRow(
            title="Fullscreen",
            subtitle="Launch the session in fullscreen mode (/f).",
        )
        self.fullscreen_row.connect("notify::active", self._on_display_mode_changed)
        display_group.add(self.fullscreen_row)

        self.multimon_row = Adw.SwitchRow(
            title="Multi-Monitor",
            subtitle="Span the remote desktop across multiple monitors (/multimon:on).",
        )
        self.multimon_row.connect("notify::active", self._on_display_mode_changed)
        display_group.add(self.multimon_row)

        self.dynamic_res_row = Adw.SwitchRow(
            title="Dynamic Resolution",
            subtitle="Resize remote desktop automatically when resizing the window (+dynamic-resolution).",
        )
        self.dynamic_res_row.connect(
            "notify::active",
            lambda *_: self._emit("dynamic_resolution", self.dynamic_res_row.get_active()),
        )
        display_group.add(self.dynamic_res_row)

        page.add(display_group)

        self.monitors_group = Adw.PreferencesGroup(
            title="Monitors",
            description="Select specific monitors to use when Fullscreen or Multi-Monitor is enabled. Leave all unchecked to use FreeRDP's default.",
        )
        refresh_mon_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text="Refresh detected monitors",
        )
        refresh_mon_btn.add_css_class("flat")
        refresh_mon_btn.connect("clicked", lambda *_: self._populate_monitors())
        self.monitors_group.set_header_suffix(refresh_mon_btn)
        page.add(self.monitors_group)

        return page

    def _on_display_mode_changed(self, *_args) -> None:
        if self._loading:
            return
        self._emit("fullscreen", self.fullscreen_row.get_active())
        self._emit("multimon", self.multimon_row.get_active())
        self._sync_display_sensitivity()

    def _sync_display_sensitivity(self) -> None:
        fs = self.fullscreen_row.get_active()
        mm = self.multimon_row.get_active()
        self.dynamic_res_row.set_sensitive(not fs and not mm)
        self.monitors_group.set_sensitive(fs or mm)

    def _populate_monitors(self) -> None:
        self._clear_group(self.monitors_group)
        self._add_tracked_row(
            self.monitors_group,
            Adw.ActionRow(title="Detecting monitors…"),
        )
        freerdp_bin = locate_freerdp()

        def worker() -> None:
            detected = list_monitors(freerdp_bin)
            GLib.idle_add(self._render_monitors, detected)

        threading.Thread(target=worker, daemon=True).start()

    def _render_monitors(self, detected: list) -> bool:
        self._clear_group(self.monitors_group)
        selected = set(self._load_settings().monitors)
        if not detected:
            row = Adw.ActionRow(
                title="No monitors detected",
                subtitle="FreeRDP will use its default monitor selection.",
            )
            self._add_tracked_row(self.monitors_group, row)
            return False

        for mon in detected:
            row = Adw.ActionRow(title=mon.label, subtitle=f"Position +{mon.x}+{mon.y}")
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER, active=(mon.id in selected))
            check.connect("toggled", self._on_monitor_toggled, mon.id)
            row.add_prefix(check)
            row.set_activatable_widget(check)
            self._add_tracked_row(self.monitors_group, row)
        return False

    def _on_monitor_toggled(self, check: Gtk.CheckButton, mon_id: int) -> None:
        if self._loading:
            return
        current = list(self._load_settings().monitors)
        if check.get_active():
            if mon_id not in current:
                current.append(mon_id)
                current.sort()
        else:
            current = [m for m in current if m != mon_id]
        self._emit("monitors", current)

    # ── Input & Clipboard Page ────────────────────────────────────────────

    def _build_input_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage(title="Input & Clipboard", icon_name="input-keyboard-symbolic")

        input_group = Adw.PreferencesGroup(title="Keyboard & Mouse")

        self.grab_kbd_row = Adw.SwitchRow(
            title="Grab Keyboard",
            subtitle="Forward system shortcuts (Alt+Tab, Meta, Alt+F3) to the remote host instead of KDE.",
        )
        self.grab_kbd_row.connect(
            "notify::active",
            lambda *_: self._emit("grab_keyboard", self.grab_kbd_row.get_active()),
        )
        input_group.add(self.grab_kbd_row)

        self.grab_mouse_row = Adw.SwitchRow(
            title="Grab Mouse",
            subtitle="Capture pointer inside the RDP window (+grab-mouse).",
        )
        self.grab_mouse_row.connect(
            "notify::active",
            lambda *_: self._emit("grab_mouse", self.grab_mouse_row.get_active()),
        )
        input_group.add(self.grab_mouse_row)

        self.local_scroll_row = Adw.SwitchRow(
            title="Use Local Mouse Scroll Direction",
            subtitle="Keep your local desktop's natural/traditional scroll direction in sdl-freerdp.",
        )
        self.local_scroll_row.connect(
            "notify::active",
            lambda *_: self._emit("local_scroll_direction", self.local_scroll_row.get_active()),
        )
        input_group.add(self.local_scroll_row)

        self.sdl_hotkeys_row = Adw.SwitchRow(
            title="Enable FreeRDP Client Hotkeys",
            subtitle="Keep off so combinations like RShift+I type normally instead of opening overlays.",
        )
        self.sdl_hotkeys_row.connect("notify::active", self._on_sdl_hotkeys_changed)
        input_group.add(self.sdl_hotkeys_row)

        self.sdl_hotkey_mod_row = Adw.EntryRow(title="Hotkey Modifier(s) (comma-separated SDL_Keymod)")
        self.sdl_hotkey_mod_row.connect(
            "changed",
            lambda *_: self._emit("sdl_hotkey_mod", self.sdl_hotkey_mod_row.get_text().strip()),
        )
        input_group.add(self.sdl_hotkey_mod_row)

        page.add(input_group)

        clip_group = Adw.PreferencesGroup(title="Clipboard")
        self.clipboard_row = Adw.ComboRow(
            title="Clipboard Sharing",
            subtitle="Control copy/paste direction between local and remote desktops.",
        )
        self.clipboard_row.set_model(Gtk.StringList.new([lbl for lbl, _ in CLIPBOARD_CHOICES]))
        self.clipboard_row.connect("notify::selected", self._on_clipboard_changed)
        clip_group.add(self.clipboard_row)
        page.add(clip_group)

        return page

    def _on_sdl_hotkeys_changed(self, *_args) -> None:
        active = self.sdl_hotkeys_row.get_active()
        self.sdl_hotkey_mod_row.set_visible(active)
        self._emit("sdl_hotkeys_enabled", active)

    def _on_clipboard_changed(self, *_args) -> None:
        idx = self.clipboard_row.get_selected()
        if 0 <= idx < len(CLIPBOARD_CHOICES):
            self._emit("clipboard_mode", CLIPBOARD_CHOICES[idx][1])

    # ── Devices & Drives Page ─────────────────────────────────────────────

    def _build_devices_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage(title="Devices & Drives", icon_name="drive-removable-media-symbolic")

        periph_group = Adw.PreferencesGroup(title="Peripherals")

        self.smartcard_row = Adw.SwitchRow(
            title="Smartcard / CAC",
            subtitle="Redirect PC/SC smartcard readers (/smartcard).",
        )
        self.smartcard_row.connect(
            "notify::active",
            lambda *_: self._emit("smartcard", self.smartcard_row.get_active()),
        )
        periph_group.add(self.smartcard_row)

        self.audio_row = Adw.SwitchRow(
            title="Audio Playback",
            subtitle="Redirect remote audio to PulseAudio/PipeWire (/sound:sys:pulse).",
        )
        self.audio_row.connect(
            "notify::active",
            lambda *_: self._emit("audio_output", self.audio_row.get_active()),
        )
        periph_group.add(self.audio_row)

        self.mic_row = Adw.SwitchRow(
            title="Microphone",
            subtitle="Redirect local microphone input (/microphone:sys:pulse).",
        )
        self.mic_row.connect(
            "notify::active",
            lambda *_: self._emit("microphone", self.mic_row.get_active()),
        )
        periph_group.add(self.mic_row)

        self.webcam_row = Adw.SwitchRow(
            title="Webcam",
            subtitle="Redirect V4L2 webcams (/dvc:rdpecam,sys:v4l).",
        )
        self.webcam_row.connect(
            "notify::active",
            lambda *_: self._emit("webcam", self.webcam_row.get_active()),
        )
        periph_group.add(self.webcam_row)

        self.printers_row = Adw.SwitchRow(
            title="Printers",
            subtitle="Redirect local CUPS printers (/printer).",
        )
        self.printers_row.connect(
            "notify::active",
            lambda *_: self._emit("printers", self.printers_row.get_active()),
        )
        periph_group.add(self.printers_row)

        def _probe_peripherals() -> None:
            cams = list_cameras()
            printers = list_printers()

            def _apply() -> bool:
                if cams:
                    self.webcam_row.set_subtitle(f"Detected: {', '.join(c.name for c in cams)}")
                if printers:
                    self.printers_row.set_subtitle(f"Detected CUPS queues: {', '.join(printers)}")
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_probe_peripherals, daemon=True).start()

        page.add(periph_group)

        # Shared Folders
        self.folders_group = Adw.PreferencesGroup(
            title="Shared Folders",
            description="Folders selected here are shared as network drives (/drive) with read-write access via the desktop portal.",
        )
        add_folder_btn = Gtk.Button(label="Add Folder…", valign=Gtk.Align.CENTER)
        add_folder_btn.connect("clicked", self._on_add_folder_clicked)
        self.folders_group.set_header_suffix(add_folder_btn)
        page.add(self.folders_group)

        # USB Passthrough
        self.usb_group = Adw.PreferencesGroup(
            title="USB Device Passthrough (urbdrc)",
            description="Pass specific USB devices into the remote session (/usb:id:VID:PID).",
        )
        refresh_usb_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text="Refresh connected USB devices",
        )
        refresh_usb_btn.add_css_class("flat")
        refresh_usb_btn.connect("clicked", lambda *_: self._populate_usb_devices())
        self.usb_group.set_header_suffix(refresh_usb_btn)
        page.add(self.usb_group)

        return page

    def _populate_shared_folders(self) -> None:
        self._clear_group(self.folders_group)
        folders = self._load_settings().shared_folders
        if not folders:
            row = Adw.ActionRow(
                title="No shared folders configured",
                subtitle="Click Add Folder… to share a local directory.",
            )
            self._add_tracked_row(self.folders_group, row)
            return

        for entry in folders:
            name = entry.get("name", "")
            path = entry.get("path", "")
            row = Adw.ActionRow(title=name, subtitle=path)
            remove_btn = Gtk.Button(
                icon_name="user-trash-symbolic",
                valign=Gtk.Align.CENTER,
                tooltip_text="Remove shared folder",
            )
            remove_btn.add_css_class("flat")
            remove_btn.connect("clicked", self._on_remove_folder_clicked, path)
            row.add_suffix(remove_btn)
            self._add_tracked_row(self.folders_group, row)

    def _on_add_folder_clicked(self, *_args) -> None:
        dialog = Gtk.FileDialog(title="Select Folder to Share")

        def on_done(dlg, result) -> None:
            try:
                gfile = dlg.select_folder_finish(result)
            except GLib.Error:
                return
            if not gfile or not gfile.get_path():
                return
            folder_path = Path(gfile.get_path())
            share_name = folder_path.name or "Share"
            folders = list(self._load_settings().shared_folders)
            if not any(f.get("path") == str(folder_path) for f in folders):
                folders.append({"name": share_name, "path": str(folder_path)})
                self._emit("shared_folders", folders)
                self._populate_shared_folders()

        dialog.select_folder(self._dialog.get_root(), None, on_done)

    def _on_remove_folder_clicked(self, _btn: Gtk.Button, target_path: str) -> None:
        folders = [f for f in self._load_settings().shared_folders if f.get("path") != target_path]
        self._emit("shared_folders", folders)
        self._populate_shared_folders()

    def _populate_usb_devices(self) -> None:
        self._clear_group(self.usb_group)
        self._add_tracked_row(
            self.usb_group,
            Adw.ActionRow(title="Scanning USB devices…"),
        )

        def worker() -> None:
            detected = list_usb_devices()
            GLib.idle_add(self._render_usb_devices, detected)

        threading.Thread(target=worker, daemon=True).start()

    def _render_usb_devices(self, detected: list) -> bool:
        self._clear_group(self.usb_group)
        selected = set(self._load_settings().usb_devices)
        detected_ids = {d.vid_pid for d in detected}

        for dev in detected:
            row = Adw.SwitchRow(title=dev.label, subtitle=f"USB ID {dev.vid_pid}")
            row.set_active(dev.vid_pid in selected)
            row.connect("notify::active", self._on_usb_toggled, dev.vid_pid)
            self._add_tracked_row(self.usb_group, row)

        # Show any saved VID:PID entries that are not currently plugged in.
        for vid_pid in sorted(selected - detected_ids):
            row = Adw.SwitchRow(title=f"Unplugged USB Device ({vid_pid})", subtitle="Currently disconnected")
            row.set_active(True)
            row.connect("notify::active", self._on_usb_toggled, vid_pid)
            self._add_tracked_row(self.usb_group, row)

        if not detected and not selected:
            row = Adw.ActionRow(
                title="No USB devices detected",
                subtitle="Connect a device and click Refresh, or add a VID:PID below.",
            )
            self._add_tracked_row(self.usb_group, row)

        manual_row = Adw.EntryRow(title="Add USB ID manually (e.g. 046d:c52b)")
        add_btn = Gtk.Button(label="Add", valign=Gtk.Align.CENTER)
        add_btn.connect("clicked", self._on_add_manual_usb, manual_row)
        manual_row.connect("entry-activated", self._on_add_manual_usb, manual_row)
        manual_row.add_suffix(add_btn)
        self._add_tracked_row(self.usb_group, manual_row)
        return False

    def _on_usb_toggled(self, row: Adw.SwitchRow, _pspec, vid_pid: str) -> None:
        if self._loading:
            return
        current = list(self._load_settings().usb_devices)
        if row.get_active():
            if vid_pid not in current:
                current.append(vid_pid)
        else:
            current = [u for u in current if u != vid_pid]
        self._emit("usb_devices", current)

    def _on_add_manual_usb(self, _widget, entry_row: Adw.EntryRow) -> None:
        raw = entry_row.get_text().strip().lower()
        vid, sep, pid = raw.partition(":")
        if not sep or len(vid) != 4 or len(pid) != 4:
            return
        try:
            int(vid, 16)
            int(pid, 16)
        except ValueError:
            return
        current = list(self._load_settings().usb_devices)
        if raw not in current:
            current.append(raw)
            self._emit("usb_devices", current)
        entry_row.set_text("")
        self._populate_usb_devices()

    # ── Advanced Group ────────────────────────────────────────────────────

    def _build_advanced_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Advanced FreeRDP Arguments",
            description="Optional extra command-line flags appended to sdl-freerdp (shell-quoted).",
        )
        self.extra_args_row = Adw.EntryRow(title="Extra Arguments")
        self.extra_args_row.connect(
            "changed",
            lambda *_: self._emit("extra_args", self.extra_args_row.get_text()),
        )
        group.add(self.extra_args_row)
        return group

    # ── Reload state into widgets ─────────────────────────────────────────

    def reload(self) -> None:
        self._loading = True
        try:
            s = self._load_settings()
            self.scale_row.set_value(s.scale)
            self.fullscreen_row.set_active(s.fullscreen)
            self.multimon_row.set_active(s.multimon)
            self.dynamic_res_row.set_active(s.dynamic_resolution)
            self._sync_display_sensitivity()

            self.grab_kbd_row.set_active(s.grab_keyboard)
            self.grab_mouse_row.set_active(s.grab_mouse)
            self.local_scroll_row.set_active(s.local_scroll_direction)
            self.sdl_hotkeys_row.set_active(s.sdl_hotkeys_enabled)
            self.sdl_hotkey_mod_row.set_text(s.sdl_hotkey_mod)
            self.sdl_hotkey_mod_row.set_visible(s.sdl_hotkeys_enabled)

            clip_idx = 0
            for i, (_, val) in enumerate(CLIPBOARD_CHOICES):
                if val == s.clipboard_mode:
                    clip_idx = i
                    break
            self.clipboard_row.set_selected(clip_idx)

            self.smartcard_row.set_active(s.smartcard)
            self.audio_row.set_active(s.audio_output)
            self.mic_row.set_active(s.microphone)
            self.webcam_row.set_active(s.webcam)
            self.printers_row.set_active(s.printers)

            self.extra_args_row.set_text(s.extra_args)

            self._populate_monitors()
            self._populate_shared_folders()
            self._populate_usb_devices()
        finally:
            self._loading = False


class PreferencesDialog(Adw.PreferencesDialog):
    """Global preferences dialog for AAD browser and default FreeRDP session settings."""

    def __init__(self, cfg: dict, on_changed: Callable[[], None]) -> None:
        super().__init__(title="Preferences")
        self.cfg = cfg
        self._on_changed = on_changed
        self._loading = True
        self._browser_choices: list[tuple[str, str]] = []

        self._editor = _SessionSettingsEditor(
            parent_dialog=self,
            load_settings=lambda: resolve_session_settings(self.cfg, None),
            save_field=self._save_session_field,
        )

        # Page 1: General (AAD Auth + Advanced FreeRDP args)
        general_page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")
        auth_group = Adw.PreferencesGroup(
            title="AAD Authentication",
            description="Choose which browser handles Entra ID sign-in redirects.",
        )
        self.browser_row = Adw.ComboRow(title="Auth Browser")
        self.browser_row.connect("notify::selected", self._on_browser_changed)
        auth_group.add(self.browser_row)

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
        auth_group.add(self.custom_browser_row)
        general_page.add(auth_group)
        general_page.add(self._editor.advanced_group)

        self.add(general_page)
        self.add(self._editor.display_page)
        self.add(self._editor.input_page)
        self.add(self._editor.devices_page)

        self._populate_browsers()
        self._loading = False
        self._sync_custom_visibility()

    def _save_session_field(self, field_name: str, value: Any) -> None:
        set_global_session_setting(self.cfg, field_name, value)
        self._on_changed()

    def _populate_browsers(self) -> None:
        self._browser_choices = [("System Default (xdg-open)", "default")]
        for label, path in detect_browsers():
            self._browser_choices.append((label, path))
        self._browser_choices.append(("Custom executable…", "custom"))

        self.browser_row.set_model(Gtk.StringList.new([lbl for lbl, _ in self._browser_choices]))
        saved = self.cfg.get("browser_mode", "default")
        idx = 0
        for i, (_, val) in enumerate(self._browser_choices):
            if val == saved:
                idx = i
                break
        self.browser_row.set_selected(idx)

    def _selected_browser_mode(self) -> str:
        idx = self.browser_row.get_selected()
        if 0 <= idx < len(self._browser_choices):
            return self._browser_choices[idx][1]
        return "default"

    def _sync_custom_visibility(self) -> None:
        self.custom_browser_row.set_visible(self._selected_browser_mode() == "custom")

    def _on_browser_changed(self, *_args) -> None:
        if self._loading:
            return
        self.cfg["browser_mode"] = self._selected_browser_mode()
        self._sync_custom_visibility()
        self._on_changed()

    def _on_custom_browser_changed(self, *_args) -> None:
        if self._loading:
            return
        self.cfg["custom_browser"] = self.custom_browser_row.get_text()
        self._on_changed()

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

        dialog.open(self.get_root(), None, on_done)


class ConnectionSettingsDialog(Adw.PreferencesDialog):
    """Per-desktop FreeRDP settings dialog storing sparse overrides over global defaults."""

    def __init__(
        self,
        connection_title: str,
        cfg: dict,
        connection_key: str,
        on_changed: Callable[[], None],
    ) -> None:
        super().__init__(title=f"Settings — {connection_title}")
        self.cfg = cfg
        self._connection_key = connection_key
        self._on_changed = on_changed

        self._editor = _SessionSettingsEditor(
            parent_dialog=self,
            load_settings=lambda: resolve_session_settings(self.cfg, self._connection_key),
            save_field=self._save_override_field,
        )

        # Advanced page with Reset to Global Defaults
        adv_page = Adw.PreferencesPage(title="Advanced", icon_name="preferences-other-symbolic")
        adv_page.add(self._editor.advanced_group)

        reset_group = Adw.PreferencesGroup(
            title="Per-Desktop Overrides",
            description="Only settings changed here override your Global Preferences.",
        )
        self.reset_row = Adw.ActionRow(
            title="Reset to Global Defaults",
            subtitle="",
        )
        self.reset_btn = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER)
        self.reset_btn.add_css_class("destructive-action")
        self.reset_btn.connect("clicked", self._on_reset_clicked)
        self.reset_row.add_suffix(self.reset_btn)
        reset_group.add(self.reset_row)
        adv_page.add(reset_group)

        self.add(self._editor.display_page)
        self.add(self._editor.input_page)
        self.add(self._editor.devices_page)
        self.add(adv_page)

        self._refresh_override_status()

    def _save_override_field(self, field_name: str, value: Any) -> None:
        set_connection_override(self.cfg, self._connection_key, field_name, value)
        self._refresh_override_status()
        self._on_changed()

    def _refresh_override_status(self) -> None:
        overrides = get_connection_overrides(self.cfg, self._connection_key)
        count = len(overrides)
        self.reset_btn.set_sensitive(count > 0)
        self.reset_row.set_subtitle(
            f"{count} custom setting(s) active for this desktop."
            if count > 0
            else "Currently inheriting all global preferences."
        )

    def _on_reset_clicked(self, *_args) -> None:
        clear_connection_overrides(self.cfg, self._connection_key)
        self._editor.reload()
        self._refresh_override_status()
        self._on_changed()
