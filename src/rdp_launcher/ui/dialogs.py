"""GNOME Adwaita dialogs for adding accounts and editing preferences."""

from __future__ import annotations

import shlex
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from ..clouds import CLOUD_ORDER, CLOUDS, guess_cloud_for_upn
from ..config import DEFAULT_SCALE
from ..freerdp import detect_browsers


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


class PreferencesDialog(Adw.PreferencesDialog):
    """Preferences dialog for display scaling and AAD browser selection."""

    def __init__(self, cfg: dict, on_changed: Callable[[], None]) -> None:
        super().__init__(title="Preferences")
        self.cfg = cfg
        self._on_changed = on_changed
        self._loading = True
        self._browser_choices: list[tuple[str, str]] = []

        page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")

        display_group = Adw.PreferencesGroup(title="Display")
        adj = Gtk.Adjustment(
            value=int(self.cfg.get("scale", DEFAULT_SCALE)),
            lower=100,
            upper=300,
            step_increment=25,
            page_increment=25,
        )
        self.scale_row = Adw.SpinRow(
            title="Display Scale (%)",
            subtitle="Desktop scaling factor passed to FreeRDP.",
            adjustment=adj,
        )
        self.scale_row.connect("notify::value", self._on_scale_changed)
        display_group.add(self.scale_row)
        page.add(display_group)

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
        page.add(auth_group)

        self.add(page)
        self._populate_browsers()
        self._loading = False
        self._sync_custom_visibility()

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

    def _on_scale_changed(self, *_args) -> None:
        if self._loading:
            return
        self.cfg["scale"] = int(self.scale_row.get_value())
        self._on_changed()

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
