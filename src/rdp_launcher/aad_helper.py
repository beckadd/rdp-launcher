"""XDG native-browser AAD authentication helper for FreeRDP."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

DEFAULT_TIMEOUT_MS = 180000
BROKER_SCHEME = "ms-appx-web://"
DESKTOP_FILE_NAME = "freerdp-aad-handler.desktop"


def locate_handler_path() -> str | None:
    if found := shutil.which("rdp-launcher"):
        return found
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("freerdp-aad-handler", "freerdp_aad_handler.py"):
        candidate = os.path.join(here, name)
        if os.path.isfile(candidate):
            return candidate
    return shutil.which("freerdp-aad-handler")


def build_desktop_entry(handler_path: str) -> bytes:
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=FreeRDP AAD redirect handler\n"
        f"Exec={handler_path} %u\n"
        "MimeType=x-scheme-handler/ms-appx-web;\n"
        "NoDisplay=true\n"
        "StartupNotify=false\n"
        "Terminal=false\n"
    ).encode()


def get_aad_socket_dir() -> str:
    """Returns the runtime directory for AAD helper Unix sockets.

    Inside Flatpak, $XDG_RUNTIME_DIR/app/$FLATPAK_ID is shared across all
    instances of the same app (so the ms-appx-web:// URI handler invocation
    can reach the running launcher's helper socket).
    """
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    flatpak_id = os.environ.get("FLATPAK_ID")
    if flatpak_id:
        sock_dir = os.path.join(runtime_dir, "app", flatpak_id)
        os.makedirs(sock_dir, exist_ok=True)
        return sock_dir
    return runtime_dir


def parse_stale_portal_apps(output: str, expected_app_id: str) -> list[str]:
    """Parses `flatpak permissions desktop-used-apps` for stale ms-appx-web overrides."""
    stale: list[str] = []
    expected_lower = expected_app_id.strip().lower()
    for line in output.splitlines():
        cols = line.split()
        if len(cols) < 4:
            continue
        table, obj, app, perms = cols[0], cols[1], cols[2], cols[3]
        if table != "desktop-used-apps" or obj != "x-scheme-handler/ms-appx-web":
            continue
        handler = perms.split(",", 1)[0].strip().lower()
        if (
            handler
            and handler not in (expected_lower, f"{expected_lower}.desktop")
            and app not in stale
        ):
            stale.append(app)
    return stale


def ensure_handler_installed() -> None:
    if os.path.exists("/.flatpak-info"):
        flatpak_id = os.environ.get("FLATPAK_ID")
        if flatpak_id and shutil.which("flatpak-spawn"):
            desktop_id = f"{flatpak_id}.desktop"
            try:
                query = subprocess.run(
                    [
                        "flatpak-spawn",
                        "--host",
                        "xdg-mime",
                        "query",
                        "default",
                        "x-scheme-handler/ms-appx-web",
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                if query.stdout.strip() != desktop_id:
                    subprocess.run(
                        [
                            "flatpak-spawn",
                            "--host",
                            "xdg-mime",
                            "default",
                            desktop_id,
                            "x-scheme-handler/ms-appx-web",
                        ],
                        check=False,
                        capture_output=True,
                    )
                # Clear stale xdg-desktop-portal overrides (issue #1) that bypass mimeapps.list.
                perms = subprocess.run(
                    [
                        "flatpak-spawn",
                        "--host",
                        "flatpak",
                        "permissions",
                        "desktop-used-apps",
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                for stale_app in parse_stale_portal_apps(perms.stdout, flatpak_id):
                    subprocess.run(
                        [
                            "flatpak-spawn",
                            "--host",
                            "flatpak",
                            "permission-remove",
                            "desktop-used-apps",
                            "x-scheme-handler/ms-appx-web",
                            stale_app,
                        ],
                        check=False,
                        capture_output=True,
                    )
            except OSError as exc:
                print(
                    f"[xdg-aad-helper] warning: could not register {desktop_id} as "
                    f"x-scheme-handler/ms-appx-web handler: {exc}",
                    file=sys.stderr,
                )
        return

    handler_path = locate_handler_path()
    if not handler_path:
        return

    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share"
    )
    apps_dir = os.path.join(data_home, "applications")
    dst = os.path.join(apps_dir, DESKTOP_FILE_NAME)
    desired = build_desktop_entry(handler_path)

    try:
        os.makedirs(apps_dir, exist_ok=True)
        current = None
        if os.path.isfile(dst):
            with open(dst, "rb") as f:
                current = f.read()
        if current != desired:
            with open(dst, "wb") as f:
                f.write(desired)
            subprocess.run(
                ["update-desktop-database", apps_dir], check=False, capture_output=True
            )
    except OSError as exc:
        print(
            f"[xdg-aad-helper] warning: could not install {dst!r}: {exc}",
            file=sys.stderr,
        )
        return

    try:
        query = subprocess.run(
            ["xdg-mime", "query", "default", "x-scheme-handler/ms-appx-web"],
            check=False,
            capture_output=True,
            text=True,
        )
        if query.stdout.strip() != DESKTOP_FILE_NAME:
            subprocess.run(
                [
                    "xdg-mime",
                    "default",
                    DESKTOP_FILE_NAME,
                    "x-scheme-handler/ms-appx-web",
                ],
                check=False,
            )
    except OSError as exc:
        print(
            f"[xdg-aad-helper] warning: could not register as the default handler for "
            f"x-scheme-handler/ms-appx-web: {exc}",
            file=sys.stderr,
        )


def import_handle(arg_value: str) -> int:
    if not arg_value.startswith("P"):
        raise ValueError(f"unsupported handle type tag in {arg_value!r}")
    return int(arg_value[1:], 16)


class JsonRpcChannel:
    def __init__(self, fd_in: int, fd_out: int):
        self._in = os.fdopen(fd_in, "rb", buffering=0)
        self._out = os.fdopen(fd_out, "wb", buffering=0)
        self._out_lock = threading.Lock()
        self._buf = b""

    def read_message(self):
        while b"\n" not in self._buf:
            chunk = self._in.read(4096)
            if not chunk:
                return None
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        if not line.strip():
            return {}
        try:
            return json.loads(line)
        except ValueError:
            return {}

    def send(self, message: dict) -> None:
        data = (json.dumps(message) + "\n").encode()
        with self._out_lock:
            self._out.write(data)


def make_result(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def make_error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def rewrite_state(url: str, freerdp_id: str) -> tuple[str, bool]:
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    had_state = False
    rewritten = []
    for key, value in qs:
        if key == "state":
            had_state = True
            rewritten.append((key, f"{freerdp_id}.{value}"))
        else:
            rewritten.append((key, value))
    if not had_state:
        rewritten.append(("state", freerdp_id))
    new_query = urllib.parse.urlencode(rewritten)
    return urllib.parse.urlunparse(parsed._replace(query=new_query)), had_state


def restore_state(redirect_url: str, freerdp_id: str, had_original_state: bool) -> str:
    parsed = urllib.parse.urlparse(redirect_url)
    qs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    prefix = freerdp_id + "."
    restored = []
    for key, value in qs:
        if key != "state":
            restored.append((key, value))
            continue
        if not had_original_state and value == freerdp_id:
            continue
        if value.startswith(prefix):
            restored.append((key, value[len(prefix) :]))
        else:
            print(
                f"[xdgopen-aad-helper] warning: state={value!r} missing expected "
                f"freerdp_id prefix {prefix!r}, passing through as-is",
                file=sys.stderr,
            )
            restored.append((key, value))
    new_query = urllib.parse.urlencode(restored)
    return urllib.parse.urlunparse(parsed._replace(query=new_query))


def build_browser_command(
    url: str,
    browser_env: str | None = None,
    in_flatpak: bool | None = None,
    which_fn=shutil.which,
) -> list[str]:
    raw = (
        os.environ.get("FREERDP_AAD_BROWSER", "")
        if browser_env is None
        else browser_env
    )
    cmd = shlex.split(raw.strip()) if raw and raw.strip() else []
    if not cmd:
        return ["xdg-open", url]
    inside = os.path.exists("/.flatpak-info") if in_flatpak is None else in_flatpak
    if inside and not which_fn(cmd[0]) and which_fn("flatpak-spawn"):
        return ["flatpak-spawn", "--host", *cmd, url]
    return [*cmd, url]


def wait_for_aad_redirect(
    session_id: str,
    browser_cmd: list[str],
    timeout_seconds: float = DEFAULT_TIMEOUT_MS / 1000.0,
    cancel_event: threading.Event | None = None,
    is_aborted=None,
) -> tuple[str | None, str | None]:
    """Binds a 0600 Unix socket, launches browser_cmd, and waits for the redirect URL."""
    sock_dir = get_aad_socket_dir()
    sock_path = os.path.join(sock_dir, f"freerdp_aad_{session_id}.sock")
    try:
        os.unlink(sock_path)
    except FileNotFoundError:
        pass

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    redirect_url: str | None = None
    error: str | None = None
    try:
        old_umask = os.umask(0o077)
        try:
            server.bind(sock_path)
        finally:
            os.umask(old_umask)
        os.chmod(sock_path, 0o600)
        server.listen(1)
        server.settimeout(0.5)

        subprocess.Popen(browser_cmd)

        deadline = time.monotonic() + timeout_seconds
        while redirect_url is None and error is None:
            if cancel_event is not None and cancel_event.is_set():
                error = "user_cancelled"
                break
            if is_aborted is not None and is_aborted():
                error = "shutting_down"
                break
            if time.monotonic() >= deadline:
                error = "timeout"
                break
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            with conn:
                conn.settimeout(2.0)
                chunks: list[bytes] = []
                try:
                    while True:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        chunks.append(chunk)
                except TimeoutError:
                    pass
            redirect_url = b"".join(chunks).decode("utf-8", errors="replace").strip()
    finally:
        server.close()
        try:
            os.unlink(sock_path)
        except FileNotFoundError:
            pass

    return redirect_url, error


class NavigateState:
    def __init__(self, freerdp_id: str):
        self.freerdp_id = freerdp_id
        self.had_original_state = False
        self.cancelled = threading.Event()


class Session:
    def __init__(self, channel: JsonRpcChannel):
        self.channel = channel
        self.lock = threading.Lock()
        self.current: NavigateState | None = None
        self.shutting_down = False

    def navigate(self, msg_id, params: dict) -> None:
        with self.lock:
            if self.shutting_down:
                self.channel.send(make_error(msg_id, 1, "shutting_down"))
                return
            if self.current is not None:
                self.channel.send(make_error(msg_id, 1, "navigate_already_in_progress"))
                return
            state = NavigateState(uuid.uuid4().hex[:12])
            self.current = state

        title = params.get("title", "")
        url = params.get("url", "")
        redirect_uri = params.get("redirect_uri", "")
        timeout_ms = params.get("timeout_ms") or DEFAULT_TIMEOUT_MS

        if not redirect_uri.lower().startswith(BROKER_SCHEME):
            with self.lock:
                self.current = None
            self.channel.send(make_error(msg_id, 1, "unsupported_redirect_scheme"))
            return

        effective_url, state.had_original_state = rewrite_state(url, state.freerdp_id)
        browser_cmd = build_browser_command(effective_url)
        print(
            f"[xdgopen-aad-helper] navigate: opening browser {browser_cmd[0]!r} for "
            f"{effective_url!r} (title={title!r})",
            file=sys.stderr,
        )

        def _is_shutting_down() -> bool:
            with self.lock:
                return self.shutting_down

        try:
            redirect_url, error = wait_for_aad_redirect(
                state.freerdp_id,
                browser_cmd,
                timeout_seconds=timeout_ms / 1000.0,
                cancel_event=state.cancelled,
                is_aborted=_is_shutting_down,
            )
        finally:
            with self.lock:
                self.current = None

        if error or redirect_url is None:
            self.channel.send(make_error(msg_id, 1, error or "empty_redirect"))
            return

        redirect_url = restore_state(
            redirect_url, state.freerdp_id, state.had_original_state
        )

        parsed = urllib.parse.urlparse(redirect_url)
        qs = urllib.parse.parse_qs(parsed.query)
        if "error" in qs:
            message = qs["error"][0]
            if "error_subcode" in qs:
                message += ": " + qs["error_subcode"][0]
            self.channel.send(make_error(msg_id, 1, message))
            return

        self.channel.send(
            make_result(msg_id, {"status": "ok", "redirect_url": redirect_url})
        )

    def cancel(self) -> None:
        with self.lock:
            if self.current:
                self.current.cancelled.set()

    def shutdown(self, msg_id) -> None:
        self.channel.send(make_result(msg_id, None))

    def prepare_exit(self) -> None:
        with self.lock:
            self.shutting_down = True
            if self.current:
                self.current.cancelled.set()


def reader_loop(channel: JsonRpcChannel, session: Session) -> None:
    while True:
        msg = channel.read_message()
        if msg is None:
            break
        if not msg:
            continue

        method = msg.get("method")
        msg_id = msg.get("id")

        if method == "hello":
            channel.send(
                make_result(
                    msg_id,
                    {"protocol_version": 1, "helper": "freerdp-xdgopen-aad-helper/1.0"},
                )
            )
        elif method == "navigate":
            threading.Thread(
                target=session.navigate,
                args=(msg_id, msg.get("params") or {}),
                daemon=True,
            ).start()
        elif method == "cancel":
            session.cancel()
        elif method == "shutdown":
            session.shutdown(msg_id)
        elif method == "exit":
            session.prepare_exit()
            break


def main() -> int:
    cmd_in_arg = None
    cmd_out_arg = None
    for arg in sys.argv[1:]:
        if arg.startswith("--cmdInFd="):
            cmd_in_arg = arg[len("--cmdInFd=") :]
        elif arg.startswith("--cmdOutFd="):
            cmd_out_arg = arg[len("--cmdOutFd=") :]

    if not cmd_in_arg or not cmd_out_arg:
        print(
            f"usage: {sys.argv[0]} --cmdInFd=<handle> --cmdOutFd=<handle>",
            file=sys.stderr,
        )
        return 1

    try:
        fd_in = import_handle(cmd_in_arg)
        fd_out = import_handle(cmd_out_arg)
    except ValueError as exc:
        print(f"[xdgopen-aad-helper] {exc}", file=sys.stderr)
        return 1

    ensure_handler_installed()

    channel = JsonRpcChannel(fd_in, fd_out)
    session = Session(channel)
    reader_loop(channel, session)
    return 0
