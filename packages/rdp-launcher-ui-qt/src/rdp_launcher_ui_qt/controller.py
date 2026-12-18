"""QObject controller bridging rdp_launcher core interfaces to QML views."""

from __future__ import annotations

import shlex
import subprocess
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from rdp_launcher.auth import AuthError, AvdAuthProvider
from rdp_launcher.avd_feed import (
    FeedError,
    discover_avd_resources,
    download_resource_rdp,
)
from rdp_launcher.clouds import CLOUD_ORDER, CLOUDS, get_cloud, guess_cloud_for_upn
from rdp_launcher.config import (
    AccountProfile,
    get_account_profiles,
    load_config,
    remove_account_profile,
    save_config,
    upsert_account_profile,
)
from rdp_launcher.devices import (
    list_cameras,
    list_monitors,
    list_printers,
    list_usb_devices,
)
from rdp_launcher.freerdp import (
    FreeRdpSessionHandler,
    detect_browsers,
    discover_rdp_files,
    locate_freerdp,
    which_host,
)
from rdp_launcher.protocols import AuthProvider, SessionError, SessionHandler
from rdp_launcher.session_settings import (
    avd_connection_key,
    clear_connection_overrides,
    get_connection_overrides,
    local_connection_key,
    resolve_session_settings,
    set_connection_override,
    set_global_session_setting,
)


class LauncherController(QObject):
    """Exposes accounts, desktops, sessions, hardware, and settings to QML."""

    stateChanged = Signal()
    hardwareChanged = Signal()
    settingsChanged = Signal()
    logChanged = Signal()
    toastRequested = Signal(str)

    # Internal signals for thread-safe marshaling onto the Qt main thread.
    _syncDone = Signal(object, object, str)
    _prepareFailed = Signal(str)
    _launchReady = Signal(str, str, object, str, str, str)
    _logChunk = Signal(str)
    _processExited = Signal(int, str)
    _hardwareReady = Signal(list, list, list, list, list)

    def __init__(
        self,
        auth: AuthProvider | None = None,
        session: SessionHandler | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.cfg = load_config()
        self.auth: AuthProvider = auth or AvdAuthProvider()
        self.session: SessionHandler = session or FreeRdpSessionHandler()
        self.proc: subprocess.Popen[str] | None = None
        self._busy = False
        self._status_text = ""
        self._active_session = ""
        self._log_lines: list[str] = []

        self._monitors: list[dict[str, Any]] = []
        self._cameras: list[str] = []
        self._printers: list[str] = []
        self._usb_devices: list[dict[str, str]] = []
        self._browsers: list[dict[str, str]] = [
            {"label": "System Default (xdg-open)", "value": "default"},
            {"label": "Custom executable…", "value": "custom"},
        ]

        self._syncDone.connect(self._on_sync_done)
        self._prepareFailed.connect(self._on_prepare_failed)
        self._launchReady.connect(self._launch_freerdp)
        self._logChunk.connect(self._append_log)
        self._processExited.connect(self._on_process_exit)
        self._hardwareReady.connect(self._on_hardware_ready)

        self.refreshHardware()

    # ── Read-only properties bound by QML ─────────────────────────────────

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

    @Property(bool, notify=stateChanged)
    def busy(self) -> bool:
        return self._busy

    @Property(bool, notify=stateChanged)
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @Property(str, notify=stateChanged)
    def statusText(self) -> str:
        return self._status_text

    @Property(str, notify=stateChanged)
    def activeSessionTitle(self) -> str:
        return self._active_session

    @Property(str, notify=logChanged)
    def logText(self) -> str:
        return "".join(self._log_lines)

    @Property(list, notify=stateChanged)
    def accounts(self) -> list[dict[str, str]]:
        return [
            {"upn": p.upn, "cloud": p.cloud, "cloudLabel": get_cloud(p.cloud).label}
            for p in get_account_profiles(self.cfg)
        ]

    @Property(str, notify=stateChanged)
    def selectedAccount(self) -> str:
        cur = self._current_account()
        return cur.upn if cur else ""

    @Property(str, notify=stateChanged)
    def selectedCloudLabel(self) -> str:
        cur = self._current_account()
        return get_cloud(cur.cloud).label if cur else ""

    @Property(bool, notify=stateChanged)
    def hasToken(self) -> bool:
        cur = self._current_account()
        return self.auth.has_token(cur.upn, get_cloud(cur.cloud)) if cur else False

    @Property(list, notify=stateChanged)
    def avdResources(self) -> list[dict[str, Any]]:
        cur = self._current_account()
        if not cur:
            return []
        result = []
        for res in cur.resources:
            conn_key = avd_connection_key(cur.upn, res.resource_id)
            result.append(
                {
                    "resourceId": res.resource_id,
                    "title": res.title,
                    "workspace": res.workspace,
                    "resourceType": res.resource_type,
                    "connectionKey": conn_key,
                    "hasOverrides": bool(get_connection_overrides(self.cfg, conn_key)),
                }
            )
        return result

    @Property(list, notify=stateChanged)
    def localFiles(self) -> list[dict[str, Any]]:
        files = discover_rdp_files(extra_paths=self.cfg.get("extra_rdp_files") or [])
        result = []
        for name, path in files:
            conn_key = local_connection_key(path)
            result.append(
                {
                    "title": name,
                    "fileName": path.name,
                    "path": str(path),
                    "connectionKey": conn_key,
                    "hasOverrides": bool(get_connection_overrides(self.cfg, conn_key)),
                }
            )
        return result

    @Property(list, constant=True)
    def cloudChoices(self) -> list[dict[str, str]]:
        return [{"key": k, "label": CLOUDS[k].label} for k in CLOUD_ORDER]

    @Property(list, notify=hardwareChanged)
    def detectedMonitors(self) -> list[dict[str, Any]]:
        return self._monitors

    @Property(str, notify=hardwareChanged)
    def cameraSummary(self) -> str:
        return (
            f"Detected: {', '.join(self._cameras)}"
            if self._cameras
            else "Redirect V4L2 webcams (/dvc:rdpecam,sys:v4l)."
        )

    @Property(str, notify=hardwareChanged)
    def printerSummary(self) -> str:
        return (
            f"Detected CUPS queues: {', '.join(self._printers)}"
            if self._printers
            else "Redirect local CUPS printers (/printer)."
        )

    @Property(list, notify=hardwareChanged)
    def detectedUsbDevices(self) -> list[dict[str, str]]:
        return self._usb_devices

    @Property(list, notify=hardwareChanged)
    def browserChoices(self) -> list[dict[str, str]]:
        return self._browsers

    @Property(str, notify=settingsChanged)
    def browserMode(self) -> str:
        return str(self.cfg.get("browser_mode", "default"))

    @Property(str, notify=settingsChanged)
    def customBrowser(self) -> str:
        return str(self.cfg.get("custom_browser", ""))

    # ── Helpers ───────────────────────────────────────────────────────────

    def _persist(self) -> None:
        save_config(self.cfg)

    def _resolved_browser_cmd(self) -> str:
        mode = self.cfg.get("browser_mode", "default")
        if mode == "default":
            return ""
        if mode == "custom":
            return str(self.cfg.get("custom_browser", "")).strip()
        return str(mode).strip()

    def _validate_browser_cmd(self) -> tuple[bool, str]:
        browser_cmd = self._resolved_browser_cmd()
        if browser_cmd:
            try:
                parts = shlex.split(browser_cmd)
            except ValueError as exc:
                self.toastRequested.emit(f"Invalid browser command: {exc}")
                return False, ""
            if not parts or not which_host(parts[0]):
                self.toastRequested.emit(f"Browser executable not found: {browser_cmd}")
                return False, ""
        return True, browser_cmd

    def _ensure_token(
        self,
        profile: AccountProfile,
        cloud,
        browser_cmd: str,
        force_login: bool = False,
    ):
        bundle = None if force_login else self.auth.get_valid_token(profile.upn, cloud)
        if bundle is None:
            bundle = self.auth.authenticate(profile.upn, cloud, browser_cmd=browser_cmd)
        return bundle

    # ── Account & Resource Slots ──────────────────────────────────────────

    @Slot(str, result=str)
    def guessCloud(self, upn: str) -> str:
        return guess_cloud_for_upn(upn)

    @Slot(str)
    def selectAccount(self, upn: str) -> None:
        self.cfg["selected_account"] = upn
        self._persist()
        self.stateChanged.emit()

    @Slot(str, str, bool)
    def addAccount(self, upn: str, cloud_key: str, sign_in: bool) -> None:
        cleaned = upn.strip()
        if not cleaned:
            return
        profile = AccountProfile(upn=cleaned, cloud=cloud_key)
        upsert_account_profile(self.cfg, profile)
        self.cfg["selected_account"] = cleaned
        self._persist()
        self.stateChanged.emit()
        if sign_in:
            self.refreshAccount(True)

    @Slot()
    def removeCurrentAccount(self) -> None:
        cur = self._current_account()
        if not cur:
            return
        self.auth.clear_token(cur.upn, get_cloud(cur.cloud))
        remove_account_profile(self.cfg, cur.upn)
        self._persist()
        self.stateChanged.emit()
        self.toastRequested.emit(f"Removed {cur.upn}")

    @Slot(bool)
    def refreshAccount(self, force_login: bool) -> None:
        cur = self._current_account()
        if not cur or self._busy or self.running:
            return
        ok, browser_cmd = self._validate_browser_cmd()
        if not ok:
            return

        self._busy = True
        self._status_text = (
            f"Signing in as {cur.upn}…"
            if force_login
            else f"Refreshing AVD workspaces for {cur.upn}…"
        )
        self.stateChanged.emit()

        def worker() -> None:
            cloud = get_cloud(cur.cloud)
            try:
                bundle = self._ensure_token(
                    cur, cloud, browser_cmd, force_login=force_login
                )
                resources = discover_avd_resources(cloud, bundle.access_token)
            except (AuthError, FeedError) as exc:
                self._syncDone.emit(cur, None, str(exc))
                return
            self._syncDone.emit(cur, resources, "")

        threading.Thread(target=worker, daemon=True).start()

    @Slot(object, object, str)
    def _on_sync_done(
        self, profile: AccountProfile, resources: Any, error: str
    ) -> None:
        self._busy = False
        if error:
            self._status_text = ""
            self.toastRequested.emit(error)
        elif resources is not None:
            profile.resources = resources
            upsert_account_profile(self.cfg, profile)
            self._persist()
            self._status_text = (
                f"Discovered {len(resources)} AVD resource(s) for {profile.upn}."
            )
            self.toastRequested.emit(f"Loaded {len(resources)} AVD resource(s)")
        self.stateChanged.emit()

    @Slot(str)
    def addLocalRdp(self, file_url: str) -> None:
        local = (
            QUrl(file_url).toLocalFile() if file_url.startswith("file://") else file_url
        )
        if not local:
            return
        try:
            chosen_path = self.session.prepare_local_rdp(Path(local).resolve())
        except OSError as exc:
            self.toastRequested.emit(f"Failed to import RDP file: {exc}")
            return
        extras = self.cfg.setdefault("extra_rdp_files", [])
        if str(chosen_path) not in extras:
            extras.append(str(chosen_path))
        self._persist()
        self.stateChanged.emit()

    @Slot(str)
    def removeLocalRdp(self, path_str: str) -> None:
        target = str(Path(path_str).resolve())
        self.cfg["extra_rdp_files"] = [
            p
            for p in self.cfg.get("extra_rdp_files") or []
            if str(Path(p).expanduser().resolve()) != target
        ]
        self._persist()
        self.stateChanged.emit()

    # ── Session Connection Slots ──────────────────────────────────────────

    @Slot(str)
    def connectAvd(self, resource_id: str) -> None:
        cur = self._current_account()
        if not cur or self._busy or self.running:
            return
        resource = next(
            (r for r in cur.resources if r.resource_id == resource_id), None
        )
        if resource is None:
            return
        ok, browser_cmd = self._validate_browser_cmd()
        if not ok:
            return

        self._busy = True
        self._status_text = f"Preparing {resource.title}…"
        self.stateChanged.emit()

        def worker() -> None:
            cloud = get_cloud(cur.cloud)
            try:
                bundle = self._ensure_token(cur, cloud, browser_cmd)
                rdp_path = download_resource_rdp(cur.upn, resource, bundle.access_token)
            except (AuthError, FeedError, OSError) as exc:
                self._prepareFailed.emit(str(exc))
                return
            self._launchReady.emit(
                resource.title,
                str(rdp_path),
                cur,
                bundle.access_token,
                browser_cmd,
                avd_connection_key(cur.upn, resource.resource_id),
            )

        threading.Thread(target=worker, daemon=True).start()

    @Slot(str, str)
    def connectLocal(self, display_name: str, path_str: str) -> None:
        cur = self._current_account()
        if self._busy or self.running:
            return
        if cur is None:
            self.toastRequested.emit("Add an account first before connecting.")
            return
        ok, browser_cmd = self._validate_browser_cmd()
        if not ok:
            return
        cloud = get_cloud(cur.cloud)
        bundle = self.auth.get_valid_token(cur.upn, cloud)
        access_token = bundle.access_token if bundle else ""
        self._launch_freerdp(
            display_name,
            path_str,
            cur,
            access_token,
            browser_cmd,
            local_connection_key(path_str),
        )

    @Slot(str)
    def _on_prepare_failed(self, error: str) -> None:
        self._busy = False
        self._status_text = ""
        self.toastRequested.emit(error)
        self.stateChanged.emit()

    @Slot(str, str, object, str, str, str)
    def _launch_freerdp(
        self,
        rdp_name: str,
        rdp_path_str: str,
        profile: AccountProfile,
        access_token: str,
        browser_cmd: str,
        connection_key: str,
    ) -> None:
        self._busy = False
        settings = resolve_session_settings(self.cfg, connection_key or None)
        cloud = get_cloud(profile.cloud)
        try:
            self.proc, cmd_display = self.session.launch(
                rdp_file=Path(rdp_path_str),
                account=profile.upn,
                cloud=cloud,
                settings=settings,
                access_token=access_token,
                browser_cmd=browser_cmd,
            )
        except SessionError as exc:
            self.proc = None
            self._status_text = ""
            self.toastRequested.emit(str(exc))
            self.stateChanged.emit()
            return

        self._log_lines = [f"$ {cmd_display}\n\n"]
        self.logChanged.emit()
        self._status_text = f"Connected to {rdp_name} as {profile.upn}"
        self._active_session = f"Active session: {rdp_name} ({profile.upn})"
        self.stateChanged.emit()

        threading.Thread(
            target=self._watch_process, args=(self.proc, rdp_name), daemon=True
        ).start()

    def _watch_process(self, proc: subprocess.Popen[str], rdp_name: str) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            self._logChunk.emit(line)
        self._processExited.emit(proc.wait(), rdp_name)

    @Slot(str)
    def _append_log(self, line: str) -> None:
        self._log_lines.append(line)
        if len(self._log_lines) > 2000:
            self._log_lines = self._log_lines[500:]
        self.logChanged.emit()

    @Slot(int, str)
    def _on_process_exit(self, rc: int, rdp_name: str) -> None:
        self.proc = None
        self._active_session = ""
        self._status_text = (
            f"Disconnected from {rdp_name}."
            if rc == 0
            else f"Session exited with code {rc}."
        )
        self.stateChanged.emit()

    @Slot()
    def disconnectSession(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            self._status_text = "Disconnecting…"
            self.stateChanged.emit()

    # ── Settings & Hardware Discovery Slots ───────────────────────────────

    @Slot()
    def refreshHardware(self) -> None:
        freerdp_bin = locate_freerdp()

        def worker() -> None:
            monitors = [
                {"id": m.id, "label": m.label, "pos": f"+{m.x}+{m.y}"}
                for m in list_monitors(freerdp_bin)
            ]
            cameras = [c.name for c in list_cameras()]
            printers = list_printers()
            usb = [{"vidPid": u.vid_pid, "label": u.label} for u in list_usb_devices()]
            browsers = [{"label": "System Default (xdg-open)", "value": "default"}]
            for label, path in detect_browsers():
                browsers.append({"label": label, "value": path})
            browsers.append({"label": "Custom executable…", "value": "custom"})
            self._hardwareReady.emit(monitors, cameras, printers, usb, browsers)

        threading.Thread(target=worker, daemon=True).start()

    @Slot(list, list, list, list, list)
    def _on_hardware_ready(self, monitors, cameras, printers, usb, browsers) -> None:
        self._monitors = monitors
        self._cameras = cameras
        self._printers = printers
        self._usb_devices = usb
        self._browsers = browsers
        self.hardwareChanged.emit()

    @Slot(str, result="QVariantMap")
    def getSettings(self, connection_key: str) -> dict[str, Any]:
        return resolve_session_settings(self.cfg, connection_key or None).to_dict()

    @Slot(str, str, "QVariant")
    def setSetting(self, connection_key: str, field_name: str, value: Any) -> None:
        if connection_key:
            set_connection_override(self.cfg, connection_key, field_name, value)
        else:
            set_global_session_setting(self.cfg, field_name, value)
        self._persist()
        self.settingsChanged.emit()
        self.stateChanged.emit()

    @Slot(str, result=int)
    def getOverrideCount(self, connection_key: str) -> int:
        return (
            len(get_connection_overrides(self.cfg, connection_key))
            if connection_key
            else 0
        )

    @Slot(str)
    def resetOverrides(self, connection_key: str) -> None:
        if not connection_key:
            return
        clear_connection_overrides(self.cfg, connection_key)
        self._persist()
        self.settingsChanged.emit()
        self.stateChanged.emit()

    @Slot(str)
    def setBrowserMode(self, mode: str) -> None:
        self.cfg["browser_mode"] = mode
        self._persist()
        self.settingsChanged.emit()

    @Slot(str)
    def setCustomBrowser(self, cmd: str) -> None:
        self.cfg["custom_browser"] = cmd
        self._persist()
        self.settingsChanged.emit()

    @Slot(str, int, bool)
    def toggleMonitor(self, connection_key: str, mon_id: int, enabled: bool) -> None:
        current = list(
            resolve_session_settings(self.cfg, connection_key or None).monitors
        )
        if enabled and mon_id not in current:
            current.append(mon_id)
            current.sort()
        elif not enabled:
            current = [m for m in current if m != mon_id]
        self.setSetting(connection_key, "monitors", current)

    @Slot(str, str)
    def addSharedFolder(self, connection_key: str, folder_url: str) -> None:
        local = (
            QUrl(folder_url).toLocalFile()
            if folder_url.startswith("file://")
            else folder_url
        )
        if not local:
            return
        p = Path(local)
        folders = list(
            resolve_session_settings(self.cfg, connection_key or None).shared_folders
        )
        if not any(f.get("path") == str(p) for f in folders):
            folders.append({"name": p.name or "Share", "path": str(p)})
            self.setSetting(connection_key, "shared_folders", folders)

    @Slot(str, str)
    def removeSharedFolder(self, connection_key: str, target_path: str) -> None:
        folders = [
            f
            for f in resolve_session_settings(
                self.cfg, connection_key or None
            ).shared_folders
            if f.get("path") != target_path
        ]
        self.setSetting(connection_key, "shared_folders", folders)

    @Slot(str, str, bool)
    def toggleUsbId(self, connection_key: str, vid_pid: str, enabled: bool) -> None:
        current = list(
            resolve_session_settings(self.cfg, connection_key or None).usb_devices
        )
        if enabled and vid_pid not in current:
            current.append(vid_pid)
        elif not enabled:
            current = [u for u in current if u != vid_pid]
        self.setSetting(connection_key, "usb_devices", current)

    @Slot(str, str)
    def addUsbId(self, connection_key: str, raw: str) -> None:
        text = raw.strip().lower()
        vid, sep, pid = text.partition(":")
        if not sep or len(vid) != 4 or len(pid) != 4:
            return
        try:
            int(vid, 16)
            int(pid, 16)
        except ValueError:
            return
        self.toggleUsbId(connection_key, text, True)
