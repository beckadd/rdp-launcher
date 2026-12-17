"""Main GNOME GTK4 / Libadwaita application window for RDP Launcher."""

from __future__ import annotations

import os
import shlex
import subprocess
import threading
from collections import defaultdict
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from ..auth import AuthError, get_valid_token, interactive_login
from ..avd_feed import FeedError, discover_avd_resources, download_resource_rdp
from ..clouds import get_cloud
from ..config import (
    DEFAULT_SCALE,
    AccountProfile,
    AvdResource,
    get_account_profiles,
    load_config,
    remove_account_profile,
    save_config,
    upsert_account_profile,
)
from ..freerdp import (
    build_freerdp_command,
    discover_rdp_files,
    locate_bundled_helper,
    locate_freerdp,
    redact_command_for_log,
    stage_helper_for_host,
    stage_rdp_for_host,
    which_host,
    write_sdl_freerdp_config,
)
from ..keyring import TokenStore, create_default_token_store
from ..session_settings import (
    avd_connection_key,
    get_connection_overrides,
    local_connection_key,
    resolve_session_settings,
)
from .dialogs import AddAccountDialog, ConnectionSettingsDialog, PreferencesDialog


class RdpLauncherWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, token_store: TokenStore | None = None) -> None:
        super().__init__(
            application=app,
            title="RDP Launcher",
            default_width=680,
            default_height=600,
        )
        self.cfg = load_config()
        self.token_store = token_store or create_default_token_store()
        self.proc: subprocess.Popen | None = None
        self._busy = False
        self._workspace_groups: list[Adw.PreferencesGroup] = []

        self.toast_overlay = Adw.ToastOverlay()
        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(self._build_header_bar())

        self.session_banner = Adw.Banner(title="", button_label="Disconnect")
        self.session_banner.connect("button-clicked", self._on_disconnect_clicked)
        toolbar_view.add_top_bar(self.session_banner)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._build_empty_state(), "empty")
        self.stack.add_named(self._build_main_page(), "main")

        toolbar_view.set_content(self.stack)
        self.toast_overlay.set_child(toolbar_view)
        self.set_content(self.toast_overlay)

        self._refresh_ui()
        self.connect("close-request", self._on_close_request)

    def _build_header_bar(self) -> Adw.HeaderBar:
        header = Adw.HeaderBar()

        self.refresh_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text="Refresh AVD workspaces for current account",
        )
        self.refresh_btn.connect("clicked", self._on_refresh_clicked)
        header.pack_start(self.refresh_btn)

        open_btn = Gtk.Button(
            icon_name="document-open-symbolic",
            tooltip_text="Add local .rdpw or .rdp file",
        )
        open_btn.connect("clicked", self._on_add_rdp_clicked)
        header.pack_start(open_btn)

        # Center Account Switcher MenuButton (GNOME HIG pattern).
        self.account_btn_content = Adw.ButtonContent(
            icon_name="avatar-default-symbolic",
            label="Accounts",
        )
        self.account_popover = Gtk.Popover()
        self.account_menu_btn = Gtk.MenuButton(
            child=self.account_btn_content,
            popover=self.account_popover,
            tooltip_text="Switch or manage AVD accounts",
        )
        self.account_menu_btn.add_css_class("flat")
        header.set_title_widget(self.account_menu_btn)

        prefs_btn = Gtk.Button(
            icon_name="emblem-system-symbolic",
            tooltip_text="Preferences",
        )
        prefs_btn.connect("clicked", self._on_preferences_clicked)
        header.pack_end(prefs_btn)

        return header

    def _build_empty_state(self) -> Adw.StatusPage:
        status = Adw.StatusPage(
            icon_name="computer-symbolic",
            title="Connect to Azure Virtual Desktop",
            description="Sign in with an Entra ID account to enumerate your desktops, or open a local .rdpw file.",
        )
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, halign=Gtk.Align.CENTER)

        signin_btn = Gtk.Button(label="Sign In to AVD")
        signin_btn.add_css_class("suggested-action")
        signin_btn.add_css_class("pill")
        signin_btn.connect("clicked", lambda *_: self._open_add_account_dialog())
        btn_box.append(signin_btn)

        local_btn = Gtk.Button(label="Open .rdpw File")
        local_btn.add_css_class("pill")
        local_btn.connect("clicked", self._on_add_rdp_clicked)
        btn_box.append(local_btn)

        status.set_child(btn_box)
        return status

    def _build_main_page(self) -> Gtk.ScrolledWindow:
        self.prefs_page = Adw.PreferencesPage()

        # Dynamic workspace groups will be inserted before local_group & log_group.
        self.account_status_group = Adw.PreferencesGroup()
        self.prefs_page.add(self.account_status_group)

        self.local_group = Adw.PreferencesGroup(title="Local RDP Files")
        self.prefs_page.add(self.local_group)

        self.log_group = Adw.PreferencesGroup()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.status_label = Gtk.Label(label="", halign=Gtk.Align.START)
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
        self.log_group.add(box)
        self.prefs_page.add(self.log_group)

        outer = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        outer.set_child(self.prefs_page)
        return outer

    def _current_account(self) -> AccountProfile | None:
        profiles = get_account_profiles(self.cfg)
        if not profiles:
            return None
        selected = str(self.cfg.get("selected_account", "")).lower()
        for prof in profiles:
            if prof.upn.lower() == selected:
                return prof
        self.cfg["selected_account"] = profiles[0].upn
        return profiles[0]

    def _resolved_browser_cmd(self) -> str:
        mode = self.cfg.get("browser_mode", "default")
        if mode == "default":
            return ""
        if mode == "custom":
            return str(self.cfg.get("custom_browser", "")).strip()
        return str(mode).strip()

    def _toast(self, message: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast.new(message))

    def _persist(self) -> None:
        save_config(self.cfg)

    def _rebuild_account_popover(self) -> None:
        profiles = get_account_profiles(self.cfg)
        current = self._current_account()

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        box.set_size_request(280, -1)

        if profiles:
            for prof in profiles:
                cloud = get_cloud(prof.cloud)
                row_btn = Gtk.Button()
                row_btn.add_css_class("flat")
                inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                label_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
                upn_lbl = Gtk.Label(label=prof.upn, halign=Gtk.Align.START, ellipsize=3)
                cloud_lbl = Gtk.Label(label=cloud.label, halign=Gtk.Align.START)
                cloud_lbl.add_css_class("caption")
                cloud_lbl.add_css_class("dim-label")
                label_box.append(upn_lbl)
                label_box.append(cloud_lbl)
                inner.append(label_box)
                if current and prof.upn.lower() == current.upn.lower():
                    inner.append(Gtk.Image.new_from_icon_name("object-select-symbolic"))
                row_btn.set_child(inner)
                row_btn.connect("clicked", lambda _b, u=prof.upn: self._select_account(u))
                box.append(row_btn)

            box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        add_btn = Gtk.Button()
        add_btn.add_css_class("flat")
        add_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        add_box.append(Gtk.Image.new_from_icon_name("list-add-symbolic"))
        add_box.append(Gtk.Label(label="Add Account…", halign=Gtk.Align.START))
        add_btn.set_child(add_box)
        add_btn.connect("clicked", lambda *_: (self.account_popover.popdown(), self._open_add_account_dialog()))
        box.append(add_btn)

        if current is not None:
            signout_btn = Gtk.Button()
            signout_btn.add_css_class("flat")
            signout_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            signout_box.append(Gtk.Image.new_from_icon_name("user-trash-symbolic"))
            signout_box.append(Gtk.Label(label="Remove Current Account", halign=Gtk.Align.START))
            signout_btn.set_child(signout_box)
            signout_btn.connect("clicked", lambda *_: (self.account_popover.popdown(), self._remove_current_account()))
            box.append(signout_btn)

        self.account_popover.set_child(box)

    def _clear_group(self, group: Adw.PreferencesGroup) -> None:
        # Remove dynamically added rows tracked on the group.
        for child in getattr(group, "_dynamic_rows", []):
            group.remove(child)
        group._dynamic_rows = []

    def _add_tracked_row(self, group: Adw.PreferencesGroup, row: Gtk.Widget) -> None:
        if not hasattr(group, "_dynamic_rows"):
            group._dynamic_rows = []
        group.add(row)
        group._dynamic_rows.append(row)

    def _refresh_ui(self) -> None:
        current = self._current_account()
        local_files = discover_rdp_files(extra_paths=self.cfg.get("extra_rdp_files"))
        running = self.proc is not None and self.proc.poll() is None

        self.account_btn_content.set_label(current.upn if current else "Sign In to AVD")
        self._rebuild_account_popover()
        self.refresh_btn.set_sensitive(current is not None and not self._busy and not running)
        self.session_banner.set_revealed(running)

        if current is None and not local_files:
            self.stack.set_visible_child_name("empty")
            return
        self.stack.set_visible_child_name("main")

        # Clear old workspace groups.
        for grp in self._workspace_groups:
            self.prefs_page.remove(grp)
        self._workspace_groups.clear()

        # Account status / sign-in banner group.
        self._clear_group(self.account_status_group)
        if current is not None:
            cloud = get_cloud(current.cloud)
            has_token = self.token_store.load(current.upn, current.cloud) is not None
            self.account_status_group.set_title(current.upn)
            self.account_status_group.set_description(cloud.label)
            self.account_status_group.set_visible(True)

            if not has_token or not current.resources:
                action_row = Adw.ActionRow(
                    title="Sign in to enumerate AVD desktops" if not has_token else "No AVD desktops discovered yet",
                    subtitle="Authenticates via your browser and stores the token in the OS keyring."
                    if not has_token
                    else "Click Refresh to query your AVD workspaces.",
                )
                btn = Gtk.Button(
                    label="Sign In" if not has_token else "Refresh",
                    valign=Gtk.Align.CENTER,
                )
                btn.add_css_class("suggested-action")
                btn.set_sensitive(not self._busy and not running)
                btn.connect(
                    "clicked",
                    lambda *_, p=current, need_login=not has_token: self._start_account_sync(p, force_login=need_login),
                )
                action_row.add_suffix(btn)
                self._add_tracked_row(self.account_status_group, action_row)

            # Group AVD resources by workspace.
            grouped: dict[str, list[AvdResource]] = defaultdict(list)
            for res in current.resources:
                grouped[res.workspace].append(res)

            for workspace_name, items in grouped.items():
                grp = Adw.PreferencesGroup(title=workspace_name)
                for res in items:
                    icon = "computer-symbolic" if res.resource_type.lower() == "desktop" else "application-x-executable-symbolic"
                    conn_key = avd_connection_key(current.upn, res.resource_id)
                    has_overrides = bool(get_connection_overrides(self.cfg, conn_key))
                    subtitle = f"{res.resource_type} • Custom settings" if has_overrides else res.resource_type
                    row = Adw.ActionRow(
                        title=res.title,
                        subtitle=subtitle,
                        activatable=not running and not self._busy,
                    )
                    row.add_prefix(Gtk.Image.new_from_icon_name(icon))
                    settings_btn = Gtk.Button(
                        icon_name="emblem-system-symbolic",
                        valign=Gtk.Align.CENTER,
                        tooltip_text="Connection Settings",
                    )
                    settings_btn.add_css_class("flat")
                    settings_btn.connect(
                        "clicked",
                        lambda _b, t=res.title, k=conn_key: self._open_connection_settings(t, k),
                    )
                    connect_btn = Gtk.Button(label="Connect", valign=Gtk.Align.CENTER)
                    connect_btn.add_css_class("suggested-action")
                    connect_btn.set_sensitive(not running and not self._busy)
                    connect_btn.connect("clicked", lambda _b, p=current, r=res: self._connect_avd_resource(p, r))
                    row.connect("activated", lambda _r, p=current, r=res: self._connect_avd_resource(p, r))
                    row.add_suffix(settings_btn)
                    row.add_suffix(connect_btn)
                    grp.add(row)
                self.prefs_page.add(grp)
                self._workspace_groups.append(grp)
        else:
            self.account_status_group.set_visible(False)

        # Local RDP files group.
        self._clear_group(self.local_group)
        if local_files:
            self.local_group.set_visible(True)
            for display_name, path in local_files:
                conn_key = local_connection_key(path)
                has_overrides = bool(get_connection_overrides(self.cfg, conn_key))
                subtitle = f"{path.name} • Custom settings" if has_overrides else path.name
                row = Adw.ActionRow(
                    title=display_name,
                    subtitle=subtitle,
                    activatable=not running and not self._busy and current is not None,
                )
                row.add_prefix(Gtk.Image.new_from_icon_name("document-properties-symbolic"))
                settings_btn = Gtk.Button(
                    icon_name="emblem-system-symbolic",
                    valign=Gtk.Align.CENTER,
                    tooltip_text="Connection Settings",
                )
                settings_btn.add_css_class("flat")
                settings_btn.connect(
                    "clicked",
                    lambda _b, t=display_name, k=conn_key: self._open_connection_settings(t, k),
                )
                connect_btn = Gtk.Button(label="Connect", valign=Gtk.Align.CENTER)
                connect_btn.add_css_class("suggested-action")
                connect_btn.set_sensitive(not running and not self._busy and current is not None)
                connect_btn.connect("clicked", lambda _b, n=display_name, p=path: self._connect_local_rdp(n, p))
                row.connect("activated", lambda _r, n=display_name, p=path: self._connect_local_rdp(n, p))

                remove_btn = Gtk.Button(
                    icon_name="user-trash-symbolic",
                    valign=Gtk.Align.CENTER,
                    tooltip_text="Remove local file",
                )
                remove_btn.add_css_class("flat")
                remove_btn.connect("clicked", lambda _b, p=path: self._remove_local_rdp(p))

                row.add_suffix(settings_btn)
                row.add_suffix(connect_btn)
                row.add_suffix(remove_btn)
                self._add_tracked_row(self.local_group, row)
        else:
            self.local_group.set_visible(False)

        # Keep local_group and log_group below workspace groups.
        self.prefs_page.remove(self.local_group)
        self.prefs_page.add(self.local_group)
        self.prefs_page.remove(self.log_group)
        self.prefs_page.add(self.log_group)

    def _select_account(self, upn: str) -> None:
        self.account_popover.popdown()
        self.cfg["selected_account"] = upn
        self._persist()
        self._refresh_ui()

    def _open_add_account_dialog(self) -> None:
        dlg = AddAccountDialog(on_submit=self._on_account_added)
        dlg.present(self)

    def _on_account_added(self, upn: str, cloud_key: str, sign_in: bool) -> None:
        profile = AccountProfile(upn=upn, cloud=cloud_key)
        upsert_account_profile(self.cfg, profile)
        self.cfg["selected_account"] = upn
        self._persist()
        self._refresh_ui()
        if sign_in:
            self._start_account_sync(profile, force_login=True)

    def _remove_current_account(self) -> None:
        current = self._current_account()
        if current is None:
            return
        self.token_store.delete(current.upn, current.cloud)
        remove_account_profile(self.cfg, current.upn)
        self._persist()
        self._toast(f"Removed {current.upn}")
        self._refresh_ui()

    def _on_preferences_clicked(self, *_args) -> None:
        dlg = PreferencesDialog(self.cfg, on_changed=self._persist)
        dlg.present(self)

    def _on_refresh_clicked(self, *_args) -> None:
        current = self._current_account()
        if current is not None:
            self._start_account_sync(current, force_login=False)

    def _start_account_sync(self, profile: AccountProfile, force_login: bool) -> None:
        if self._busy:
            return
        self._busy = True
        self.status_label.set_label(
            f"Signing in as {profile.upn}…" if force_login else f"Refreshing AVD workspaces for {profile.upn}…"
        )
        self._refresh_ui()
        browser_cmd = self._resolved_browser_cmd()

        def worker() -> None:
            cloud = get_cloud(profile.cloud)
            try:
                bundle = None if force_login else get_valid_token(self.token_store, profile.upn, cloud)
                if bundle is None:
                    bundle = interactive_login(cloud, login_hint=profile.upn, browser_cmd=browser_cmd)
                    self.token_store.save(profile.upn, profile.cloud, bundle)
                resources = discover_avd_resources(cloud, bundle.access_token)
            except (AuthError, FeedError) as exc:
                GLib.idle_add(self._on_sync_finished, profile, None, str(exc))
                return
            GLib.idle_add(self._on_sync_finished, profile, resources, "")

        threading.Thread(target=worker, daemon=True).start()

    def _on_sync_finished(
        self,
        profile: AccountProfile,
        resources: list[AvdResource] | None,
        error: str,
    ) -> bool:
        self._busy = False
        if error:
            self.status_label.set_label("")
            self._toast(error)
        elif resources is not None:
            profile.resources = resources
            upsert_account_profile(self.cfg, profile)
            self._persist()
            self.status_label.set_label(f"Discovered {len(resources)} AVD resource(s) for {profile.upn}.")
            self._toast(f"Loaded {len(resources)} AVD resource(s)")
        self._refresh_ui()
        return False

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
                self._persist()
                self._refresh_ui()

        dialog.open(self, None, on_done)

    def _remove_local_rdp(self, path: Path) -> None:
        target = str(path.resolve())
        self.cfg["extra_rdp_files"] = [
            p for p in self.cfg.get("extra_rdp_files") or [] if str(Path(p).expanduser().resolve()) != target
        ]
        self._persist()
        self._refresh_ui()

    def _validate_browser_cmd(self) -> tuple[bool, str]:
        browser_cmd = self._resolved_browser_cmd()
        if self.cfg.get("browser_mode") == "custom":
            if not browser_cmd:
                self._toast("Configure a custom browser executable in Preferences.")
                return False, ""
            try:
                parts = shlex.split(browser_cmd)
            except ValueError as exc:
                self._toast(f"Invalid browser command: {exc}")
                return False, ""
            if not parts or not which_host(parts[0]):
                self._toast(f"Browser executable not found: {parts[0] if parts else ''}")
                return False, ""
        return True, browser_cmd

    def _open_connection_settings(self, title: str, connection_key: str) -> None:
        def on_changed() -> None:
            self._persist()
            self._refresh_ui()

        dlg = ConnectionSettingsDialog(
            connection_title=title,
            cfg=self.cfg,
            connection_key=connection_key,
            on_changed=on_changed,
        )
        dlg.present(self)

    def _connect_avd_resource(self, profile: AccountProfile, resource: AvdResource) -> None:
        if self._busy or (self.proc is not None and self.proc.poll() is None):
            return
        ok, browser_cmd = self._validate_browser_cmd()
        if not ok:
            return

        self._busy = True
        self.status_label.set_label(f"Preparing {resource.title}…")
        self._refresh_ui()

        def worker() -> None:
            cloud = get_cloud(profile.cloud)
            try:
                bundle = get_valid_token(self.token_store, profile.upn, cloud)
                if bundle is None:
                    bundle = interactive_login(cloud, login_hint=profile.upn, browser_cmd=browser_cmd)
                    self.token_store.save(profile.upn, profile.cloud, bundle)
                rdp_path = download_resource_rdp(profile.upn, resource, bundle.access_token)
            except (AuthError, FeedError, OSError) as exc:
                GLib.idle_add(self._on_prepare_failed, str(exc))
                return
            GLib.idle_add(
                self._launch_freerdp,
                resource.title,
                rdp_path,
                profile,
                bundle.access_token,
                browser_cmd,
                avd_connection_key(profile.upn, resource.resource_id),
            )

        threading.Thread(target=worker, daemon=True).start()

    def _connect_local_rdp(self, display_name: str, rdp_path: Path) -> None:
        if self._busy or (self.proc is not None and self.proc.poll() is None):
            return
        current = self._current_account()
        if current is None:
            self._toast("Add an account first before connecting.")
            return
        ok, browser_cmd = self._validate_browser_cmd()
        if not ok:
            return

        cloud = get_cloud(current.cloud)
        bundle = get_valid_token(self.token_store, current.upn, cloud)
        access_token = bundle.access_token if bundle else ""
        self._launch_freerdp(
            display_name,
            rdp_path,
            current,
            access_token,
            browser_cmd,
            local_connection_key(rdp_path),
        )

    def _on_prepare_failed(self, error: str) -> bool:
        self._busy = False
        self.status_label.set_label("")
        self._toast(error)
        self._refresh_ui()
        return False

    def _launch_freerdp(
        self,
        rdp_name: str,
        rdp_path: Path,
        profile: AccountProfile,
        access_token: str,
        browser_cmd: str,
        connection_key: str | None = None,
    ) -> bool:
        self._busy = False
        local_freerdp = locate_freerdp()
        bundled_helper = locate_bundled_helper()
        if not bundled_helper.is_file():
            self._toast(f"AAD helper not found: {bundled_helper}")
            self._refresh_ui()
            return False

        if local_freerdp:
            helper_path = bundled_helper
        else:
            try:
                helper_path = stage_helper_for_host(bundled_helper)
                rdp_path = stage_rdp_for_host(rdp_path)
            except OSError as exc:
                self._toast(f"Failed to prepare connection files: {exc}")
                self._refresh_ui()
                return False

        settings = resolve_session_settings(self.cfg, connection_key)
        cloud = get_cloud(profile.cloud)
        try:
            write_sdl_freerdp_config(settings)
        except OSError:
            pass
        try:
            cmd = build_freerdp_command(
                rdp_file=rdp_path,
                account=profile.upn,
                helper_path=helper_path,
                browser_cmd=browser_cmd,
                cloud=cloud,
                access_token=access_token,
                freerdp_bin=local_freerdp or "",
                settings=settings,
            )
        except ValueError as exc:
            self._toast(f"Invalid Extra FreeRDP Arguments: {exc}")
            self._refresh_ui()
            return False

        proc_env = os.environ.copy()
        if proc_env.get("WAYLAND_DISPLAY"):
            proc_env.setdefault("SDL_VIDEO_DRIVER", "wayland")
        if local_freerdp:
            if browser_cmd.strip():
                proc_env["FREERDP_AAD_BROWSER"] = browser_cmd.strip()
            else:
                proc_env.pop("FREERDP_AAD_BROWSER", None)

        self.log_buffer.set_text("")
        self._append_log(f"$ {shlex.join(redact_command_for_log(cmd))}\n\n")
        self.status_label.set_label(f"Connected to {rdp_name} as {profile.upn}")
        self.session_banner.set_title(f"Active session: {rdp_name} ({profile.upn})")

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
            self._refresh_ui()
            return False

        self._refresh_ui()
        threading.Thread(target=self._watch_process, args=(self.proc, rdp_name), daemon=True).start()
        return False

    def _append_log(self, text: str) -> bool:
        end = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end, text)
        return False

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
        self._refresh_ui()
        return False

    def _on_disconnect_clicked(self, *_args) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            self.status_label.set_label("Disconnecting…")

    def _on_close_request(self, *_args) -> bool:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
        return False
