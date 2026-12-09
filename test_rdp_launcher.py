#!/usr/bin/env python3
"""Unit tests for rdp-launcher.py and freerdp-xdg-aad-helper."""

import importlib.machinery
import importlib.util
import socket
import tempfile
import threading
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


launcher = load_module("rdp_launcher", BASE_DIR / "rdp-launcher.py")
helper = load_module("freerdp_xdg_aad_helper", BASE_DIR / "freerdp-xdg-aad-helper")


class TestRdpLauncher(unittest.TestCase):
    def test_discover_rdp_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "work.rdpw").write_text("remotedesktopname:s:Work Desktop\n", encoding="utf-8")
            (root / "dev.rdp").write_text("full address:s:example.com\n", encoding="utf-8")
            (root / "ignored.txt").write_text("ignore me\n", encoding="utf-8")
            items = launcher.discover_rdp_files(root)
            names = [name for name, _ in items]
            self.assertEqual(names, ["dev", "Work Desktop"])

    def test_parse_rdp_name_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "Fallback Desktop.rdp"
            p.write_text("full address:s:example.com\n", encoding="utf-8")
            self.assertEqual(launcher.parse_rdp_name(p), "Fallback Desktop")

    def test_build_command_bundled_sdl_freerdp(self):
        cmd = launcher.build_freerdp_command(
            rdp_file=Path("/tmp/Desktop.rdpw"),
            account="user@example.com",
            scale=175,
            helper_path=Path("/app/libexec/freerdp-xdg-aad-helper"),
            browser_cmd="/usr/bin/firefox",
            in_flatpak=True,
            freerdp_bin="/app/bin/sdl-freerdp",
        )
        self.assertEqual(cmd[0], "/app/bin/sdl-freerdp")
        self.assertEqual(cmd[1], "/tmp/Desktop.rdpw")
        self.assertIn("/u:user@example.com", cmd)
        self.assertIn("-multimon", cmd)
        self.assertIn("/scale-desktop:175", cmd)
        self.assertTrue(any("auth-helper:/app/libexec/freerdp-xdg-aad-helper" in a for a in cmd))

    def test_build_command_default_browser_host_fallback(self):
        cmd = launcher.build_freerdp_command(
            rdp_file=Path("/tmp/Desktop.rdpw"),
            account="user@example.com",
            scale=175,
            helper_path=BASE_DIR / "freerdp-xdg-aad-helper",
            browser_cmd="",
            in_flatpak=False,
            freerdp_bin="",
        )
        self.assertEqual(cmd[:3], ["flatpak", "run", "--command=sdl-freerdp"])
        self.assertIn("com.freerdp.FreeRDP", cmd)
        self.assertIn("/u:user@example.com", cmd)
        self.assertIn("-multimon", cmd)
        self.assertIn("/scale-desktop:175", cmd)
        self.assertFalse(any(a.startswith("--env=FREERDP_AAD_BROWSER=") for a in cmd))

    def test_build_command_in_flatpak_uses_host_spawn_fallback(self):
        cmd = launcher.build_freerdp_command(
            rdp_file=Path("/tmp/Desktop.rdpw"),
            account="user@example.com",
            scale=200,
            helper_path=Path("/home/user/.local/share/io.github.beckadd.RdpLauncher/freerdp-xdg-aad-helper"),
            browser_cmd="/usr/bin/firefox --new-window",
            in_flatpak=True,
            freerdp_bin="",
        )
        self.assertEqual(cmd[:5], ["flatpak-spawn", "--host", "flatpak", "run", "--command=sdl-freerdp"])
        self.assertIn("--filesystem=/home/user/.local/share/io.github.beckadd.RdpLauncher:ro", cmd)
        self.assertIn("--filesystem=/tmp:ro", cmd)
        self.assertIn("--env=FREERDP_AAD_BROWSER=/usr/bin/firefox --new-window", cmd)
        self.assertIn("--talk-name=org.freedesktop.Flatpak", cmd)
        self.assertIn("/scale-desktop:200", cmd)

    def test_handle_aad_redirect_forwards_to_socket(self):
        with tempfile.TemporaryDirectory() as td:
            sock_dir = Path(td)
            sock_path = sock_dir / "freerdp_aad_abc123def456.sock"
            received = []

            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(sock_path))
            server.listen(1)

            def accept_once():
                conn, _ = server.accept()
                with conn:
                    received.append(conn.recv(4096).decode().strip())
                server.close()

            t = threading.Thread(target=accept_once, daemon=True)
            t.start()
            url = "ms-appx-web://Microsoft.AAD.BrokerPlugin/cid?code=xyz&state=abc123def456.orig"
            rc = launcher.handle_aad_redirect(url, socket_dir=sock_dir)
            t.join(timeout=2)
            self.assertEqual(rc, 0)
            self.assertEqual(received, [url])

    def test_stage_helper_for_host(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src-helper"
            src.write_text("#!/usr/bin/env python3\nprint('ok')\n", encoding="utf-8")
            host_dir = Path(td) / "staged"

            # Outside Flatpak: returns bundled path unchanged.
            self.assertEqual(launcher.stage_helper_for_host(src, host_dir=host_dir, in_flatpak=False), src)
            self.assertFalse(host_dir.exists())

            # Inside Flatpak: stages an executable copy to host_dir.
            staged = launcher.stage_helper_for_host(src, host_dir=host_dir, in_flatpak=True)
            self.assertEqual(staged, host_dir / "freerdp-xdg-aad-helper")
            self.assertEqual(staged.read_text(encoding="utf-8"), src.read_text(encoding="utf-8"))
            self.assertTrue(staged.stat().st_mode & 0o111)

    def test_stage_rdp_for_host(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "Work Desktop.rdpw"
            src.write_text("remotedesktopname:s:Work Desktop\n", encoding="utf-8")
            host_dir = Path(td) / "rdp-staged"

            # Non-portal path inside Flatpak is returned unchanged.
            self.assertEqual(launcher.stage_rdp_for_host(src, host_dir=host_dir, in_flatpak=True), src)
            self.assertTrue(launcher.is_portal_path(Path("/run/flatpak/doc/abc123/Work Desktop.rdpw")))
            self.assertFalse(launcher.is_portal_path(Path("/home/user/Work Desktop.rdpw")))

            # Portal path inside Flatpak is copied to host_dir.
            orig_is_portal = launcher.is_portal_path
            try:
                launcher.is_portal_path = lambda _p: True
                staged = launcher.stage_rdp_for_host(src, host_dir=host_dir, in_flatpak=True)
            finally:
                launcher.is_portal_path = orig_is_portal

            self.assertEqual(staged, host_dir / "Work Desktop.rdpw")
            self.assertEqual(staged.read_text(encoding="utf-8"), src.read_text(encoding="utf-8"))
            self.assertEqual(staged.stat().st_mode & 0o777, 0o600)

    def test_config_round_trip(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg = launcher.load_config(cfg_path)
            self.assertEqual(cfg["accounts"], [])
            cfg["accounts"].append("other@example.com")
            cfg["browser_mode"] = "custom"
            cfg["custom_browser"] = "/usr/bin/chromium"
            launcher.save_config(cfg, cfg_path)
            reloaded = launcher.load_config(cfg_path)
            self.assertEqual(reloaded["accounts"], cfg["accounts"])
            self.assertEqual(reloaded["browser_mode"], "custom")
            self.assertEqual(reloaded["custom_browser"], "/usr/bin/chromium")


class TestAadHelperBrowser(unittest.TestCase):
    def test_default_uses_xdg_open(self):
        cmd = helper.build_browser_command("https://example.com/auth", browser_env="", in_flatpak=False)
        self.assertEqual(cmd, ["xdg-open", "https://example.com/auth"])

    def test_custom_browser_on_host(self):
        cmd = helper.build_browser_command(
            "https://example.com/auth",
            browser_env="/usr/bin/firefox --private-window",
            in_flatpak=False,
        )
        self.assertEqual(cmd, ["/usr/bin/firefox", "--private-window", "https://example.com/auth"])

    def test_custom_browser_inside_flatpak_uses_host_spawn(self):
        def fake_which(name):
            return "/usr/bin/flatpak-spawn" if name == "flatpak-spawn" else None

        cmd = helper.build_browser_command(
            "https://example.com/auth",
            browser_env="/usr/bin/google-chrome",
            in_flatpak=True,
            which_fn=fake_which,
        )
        self.assertEqual(cmd, ["flatpak-spawn", "--host", "/usr/bin/google-chrome", "https://example.com/auth"])


if __name__ == "__main__":
    unittest.main()
