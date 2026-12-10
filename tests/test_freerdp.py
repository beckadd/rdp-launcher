"""Unit tests for FreeRDP command building, portal staging, and AAD helper."""

from __future__ import annotations

import socket
import tempfile
import threading
import unittest
from pathlib import Path

from rdp_launcher import aad_helper, freerdp
from rdp_launcher.clouds import get_cloud


class TestFreeRdp(unittest.TestCase):
    def test_discover_rdp_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "work.rdpw").write_text("remotedesktopname:s:Work Desktop\n", encoding="utf-8")
            (root / "dev.rdp").write_text("full address:s:example.com\n", encoding="utf-8")
            (root / "ignored.txt").write_text("ignore me\n", encoding="utf-8")
            items = freerdp.discover_rdp_files(root)
            self.assertEqual([name for name, _ in items], ["dev", "Work Desktop"])

    def test_build_command_bundled_sdl_freerdp_with_token(self):
        cmd = freerdp.build_freerdp_command(
            rdp_file=Path("/tmp/Desktop.rdpw"),
            account="user@example.mil",
            scale=175,
            helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
            browser_cmd="/usr/bin/firefox",
            cloud=get_cloud("usgov"),
            access_token="eyJ.secret.token",
            in_flatpak=True,
            freerdp_bin="/app/bin/sdl-freerdp",
        )
        self.assertEqual(cmd[0], "/app/bin/sdl-freerdp")
        self.assertIn("/gateway:type:arm,timeout:180000,access-token:eyJ.secret.token", cmd)
        self.assertTrue(any("ad:login.microsoftonline.us" in a for a in cmd))
        self.assertTrue(any("auth-helper:/app/bin/freerdp-xdg-aad-helper" in a for a in cmd))

        redacted = freerdp.redact_command_for_log(cmd)
        self.assertIn("/gateway:type:arm,timeout:180000,access-token:<redacted>", redacted)
        self.assertFalse(any("eyJ.secret.token" in a for a in redacted))

    def test_build_command_commercial_cloud(self):
        cmd = freerdp.build_freerdp_command(
            rdp_file=Path("/tmp/Desktop.rdpw"),
            account="user@contoso.com",
            scale=150,
            helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
            cloud=get_cloud("commercial"),
            in_flatpak=True,
            freerdp_bin="/app/bin/sdl-freerdp",
        )
        self.assertTrue(any("ad:login.microsoftonline.com" in a for a in cmd))
        self.assertTrue(any("www.wvd.microsoft.com" in a for a in cmd))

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
            rc = freerdp.handle_aad_redirect(url, socket_dir=sock_dir)
            t.join(timeout=2)
            self.assertEqual(rc, 0)
            self.assertEqual(received, [url])

    def test_stage_rdp_for_host(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "Work Desktop.rdpw"
            src.write_text("remotedesktopname:s:Work Desktop\n", encoding="utf-8")
            host_dir = Path(td) / "rdp-staged"

            self.assertEqual(freerdp.stage_rdp_for_host(src, host_dir=host_dir, in_flatpak=True), src)
            self.assertTrue(freerdp.is_portal_path(Path("/run/flatpak/doc/abc123/Work Desktop.rdpw")))

            orig = freerdp.is_portal_path
            try:
                freerdp.is_portal_path = lambda _p: True
                staged = freerdp.stage_rdp_for_host(src, host_dir=host_dir, in_flatpak=True)
            finally:
                freerdp.is_portal_path = orig

            self.assertEqual(staged, host_dir / "Work Desktop.rdpw")
            self.assertEqual(staged.stat().st_mode & 0o777, 0o600)


class TestAadHelperBrowser(unittest.TestCase):
    def test_default_uses_xdg_open(self):
        cmd = aad_helper.build_browser_command("https://example.com/auth", browser_env="", in_flatpak=False)
        self.assertEqual(cmd, ["xdg-open", "https://example.com/auth"])

    def test_custom_browser_inside_flatpak_uses_host_spawn(self):
        def fake_which(name):
            return "/usr/bin/flatpak-spawn" if name == "flatpak-spawn" else None

        cmd = aad_helper.build_browser_command(
            "https://example.com/auth",
            browser_env="/usr/bin/google-chrome",
            in_flatpak=True,
            which_fn=fake_which,
        )
        self.assertEqual(cmd, ["flatpak-spawn", "--host", "/usr/bin/google-chrome", "https://example.com/auth"])


if __name__ == "__main__":
    unittest.main()
