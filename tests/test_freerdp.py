"""Tests for FreeRDP command building, portal staging, SDL config, and AAD helper."""

from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path

import pytest
from rdp_launcher import aad_helper, freerdp
from rdp_launcher.clouds import get_cloud
from rdp_launcher.session_settings import SessionSettings


def test_discover_rdp_files(tmp_path):
    (tmp_path / "work.rdpw").write_text(
        "remotedesktopname:s:Work Desktop\n", encoding="utf-8"
    )
    (tmp_path / "dev.rdp").write_text("full address:s:example.com\n", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("ignore\n", encoding="utf-8")
    assert [name for name, _ in freerdp.discover_rdp_files(tmp_path)] == [
        "dev",
        "Work Desktop",
    ]


def test_build_command_bundled_and_redaction():
    cmd = freerdp.build_freerdp_command(
        rdp_file=Path("/tmp/Desktop.rdpw"),
        account="user@example.mil",
        scale=175,
        helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
        cloud=get_cloud("usgov"),
        access_token="eyJ.secret.token",
        in_flatpak=True,
        freerdp_bin="/app/bin/sdl-freerdp",
    )
    assert cmd[0] == "/app/bin/sdl-freerdp"
    assert "-grab-keyboard" in cmd
    assert "/gateway:type:arm,timeout:180000,access-token:eyJ.secret.token" in cmd
    assert any("ad:login.microsoftonline.us" in a for a in cmd)

    redacted = freerdp.redact_command_for_log(cmd)
    assert "/gateway:type:arm,timeout:180000,access-token:<redacted>" in redacted
    assert not any("eyJ.secret.token" in a for a in redacted)


def test_build_command_commercial_cloud():
    cmd = freerdp.build_freerdp_command(
        rdp_file=Path("/tmp/Desktop.rdpw"),
        account="user@contoso.com",
        scale=150,
        helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
        cloud=get_cloud("commercial"),
        in_flatpak=True,
        freerdp_bin="/app/bin/sdl-freerdp",
    )
    assert any("ad:login.microsoftonline.com" in a for a in cmd)
    assert any("www.wvd.microsoft.com" in a for a in cmd)


def test_build_command_with_full_session_settings():
    settings = SessionSettings(
        scale=200,
        fullscreen=True,
        multimon=True,
        monitors=[0, 2],
        dynamic_resolution=True,
        grab_keyboard=True,
        grab_mouse=True,
        clipboard_mode="local",
        smartcard=False,
        audio_output=False,
        microphone=False,
        webcam=False,
        printers=True,
        usb_devices=["046d:c52b", "1050:0407"],
        shared_folders=[{"name": "Projects", "path": "/tmp/projects"}],
        extra_args="/bpp:32 +compression",
    )
    cmd = freerdp.build_freerdp_command(
        rdp_file=Path("/tmp/Desktop.rdpw"),
        account="user@example.mil",
        settings=settings,
        helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
        in_flatpak=True,
        freerdp_bin="/app/bin/sdl-freerdp",
    )
    for expected in (
        "/scale-desktop:200",
        "/f",
        "/multimon:on",
        "/monitors:0,2",
        "+grab-keyboard",
        "+grab-mouse",
        "/clipboard:direction-to:local",
        "/printer",
        "/usb:id:046d:c52b#1050:0407",
        "/drive:Projects,/tmp/projects",
        "/bpp:32",
        "+compression",
    ):
        assert expected in cmd
    for omitted in (
        "+dynamic-resolution",
        "/smartcard",
        "/sound:sys:pulse",
        "/microphone:sys:pulse",
        "/dvc:rdpecam,sys:v4l",
    ):
        assert omitted not in cmd


def test_build_command_dynamic_resolution_and_smart_sizing_guard(tmp_path):
    plain_cmd = freerdp.build_freerdp_command(
        rdp_file=tmp_path / "plain.rdp",
        account="user@example.mil",
        settings=SessionSettings(dynamic_resolution=True, clipboard_mode="off"),
        helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
        in_flatpak=True,
        freerdp_bin="/app/bin/sdl-freerdp",
    )
    assert "+dynamic-resolution" in plain_cmd
    assert not any(a.startswith("/clipboard") for a in plain_cmd)

    avd_rdp = tmp_path / "avd.rdpw"
    avd_rdp.write_text("smart sizing:i:1\ndynamic resolution:i:1\n", encoding="utf-8")
    avd_cmd = freerdp.build_freerdp_command(
        rdp_file=avd_rdp,
        account="user@example.mil",
        settings=SessionSettings(dynamic_resolution=True),
        helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
        in_flatpak=True,
        freerdp_bin="/app/bin/sdl-freerdp",
    )
    assert "+dynamic-resolution" not in avd_cmd


def test_build_command_invalid_extra_args_raises():
    with pytest.raises(ValueError):
        freerdp.build_freerdp_command(
            rdp_file=Path("/tmp/Desktop.rdpw"),
            account="user@example.mil",
            settings=SessionSettings(extra_args='/drive:"unterminated'),
            helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
            in_flatpak=True,
            freerdp_bin="/app/bin/sdl-freerdp",
        )


def test_build_command_sanitizes_folder_name_and_rejects_comma_path():
    cmd = freerdp.build_freerdp_command(
        rdp_file=Path("/tmp/Desktop.rdpw"),
        account="user@example.mil",
        settings=SessionSettings(
            shared_folders=[{"name": "Reports, Q4", "path": "/tmp/reports"}]
        ),
        helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
        in_flatpak=True,
        freerdp_bin="/app/bin/sdl-freerdp",
    )
    assert "/drive:Reports_ Q4,/tmp/reports" in cmd

    with pytest.raises(ValueError):
        freerdp.build_freerdp_command(
            rdp_file=Path("/tmp/Desktop.rdpw"),
            account="user@example.mil",
            settings=SessionSettings(
                shared_folders=[{"name": "Bad", "path": "/tmp/a,b"}]
            ),
            helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
            in_flatpak=True,
            freerdp_bin="/app/bin/sdl-freerdp",
        )


def test_sdl_freerdp_config_write_and_preserve(tmp_path):
    target = tmp_path / "freerdp" / "sdl-freerdp.json"
    target.parent.mkdir(parents=True)
    target.write_text(
        json.dumps({"SDL_Fullscreen": "SDL_SCANCODE_F11"}), encoding="utf-8"
    )

    freerdp.write_sdl_freerdp_config(SessionSettings(), config_dir=tmp_path)
    data = json.loads(target.read_text())
    assert data["SDL_KeyModMask"] == ["KMOD_NONE"]
    assert data["UseLocalMouseScrollDirection"] is False
    assert data["SDL_Fullscreen"] == "SDL_SCANCODE_F11"

    freerdp.write_sdl_freerdp_config(
        SessionSettings(
            sdl_hotkeys_enabled=True,
            sdl_hotkey_mod="KMOD_RCTRL, KMOD_RALT",
            local_scroll_direction=True,
        ),
        config_dir=tmp_path,
    )
    data2 = json.loads(target.read_text())
    assert data2["SDL_KeyModMask"] == ["KMOD_RCTRL", "KMOD_RALT"]
    assert data2["UseLocalMouseScrollDirection"] is True
    assert data2["SDL_Fullscreen"] == "SDL_SCANCODE_F11"


def test_handle_aad_redirect_forwards_to_socket(tmp_path):
    sock_path = tmp_path / "freerdp_aad_abc123def456.sock"
    received: list[str] = []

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
    url = (
        "ms-appx-web://Microsoft.AAD.BrokerPlugin/cid?code=xyz&state=abc123def456.orig"
    )
    assert freerdp.handle_aad_redirect(url, socket_dir=tmp_path) == 0
    t.join(timeout=2)
    assert received == [url]


def test_stage_rdp_for_host(tmp_path, monkeypatch):
    src = tmp_path / "Work Desktop.rdpw"
    src.write_text("remotedesktopname:s:Work Desktop\n", encoding="utf-8")
    host_dir = tmp_path / "rdp-staged"

    assert freerdp.stage_rdp_for_host(src, host_dir=host_dir, in_flatpak=True) == src
    assert freerdp.is_portal_path(Path("/run/flatpak/doc/abc123/Work Desktop.rdpw"))

    monkeypatch.setattr(freerdp, "is_portal_path", lambda _p: True)
    staged = freerdp.stage_rdp_for_host(src, host_dir=host_dir, in_flatpak=True)
    assert staged == host_dir / "Work Desktop.rdpw"
    assert (staged.stat().st_mode & 0o777) == 0o600


def test_aad_helper_browser_commands():
    assert aad_helper.build_browser_command(
        "https://example.com/auth", browser_env="", in_flatpak=False
    ) == [
        "xdg-open",
        "https://example.com/auth",
    ]
    cmd = aad_helper.build_browser_command(
        "https://example.com/auth",
        browser_env="/usr/bin/google-chrome",
        in_flatpak=True,
        which_fn=lambda name: (
            "/usr/bin/flatpak-spawn" if name == "flatpak-spawn" else None
        ),
    )
    assert cmd == [
        "flatpak-spawn",
        "--host",
        "/usr/bin/google-chrome",
        "https://example.com/auth",
    ]


def test_aad_helper_state_roundtrip_and_handle_parsing():
    url_with_state = (
        "https://login.microsoftonline.us/auth?client_id=1&state=orig_state"
    )
    rewritten, had_state = aad_helper.rewrite_state(url_with_state, "abc123")
    assert had_state is True
    assert "state=abc123.orig_state" in rewritten
    restored = aad_helper.restore_state(
        "ms-appx-web://host/id?code=ok&state=abc123.orig_state", "abc123", True
    )
    assert "state=orig_state" in restored

    url_no_state = "https://login.microsoftonline.us/auth?client_id=1"
    rewritten2, had_state2 = aad_helper.rewrite_state(url_no_state, "abc123")
    assert had_state2 is False
    assert "state=abc123" in rewritten2
    restored2 = aad_helper.restore_state(
        "ms-appx-web://host/id?code=ok&state=abc123", "abc123", False
    )
    assert "state=" not in restored2

    assert aad_helper.import_handle("P1a") == 26
    with pytest.raises(ValueError):
        aad_helper.import_handle("X1a")


def test_aad_helper_json_rpc_channel():
    r_in, w_in = os.pipe()
    r_out, w_out = os.pipe()
    channel = aad_helper.JsonRpcChannel(r_in, w_out)
    try:
        os.write(w_in, b'{"jsonrpc":"2.0","id":1,"method":"hello"}\n')
        os.close(w_in)
        assert channel.read_message() == {"jsonrpc": "2.0", "id": 1, "method": "hello"}
        assert channel.read_message() is None

        channel.send(aad_helper.make_result(1, {"ok": True}))
        channel._out.close()
        channel._in.close()
        assert json.loads(os.read(r_out, 4096).decode()) == {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"ok": True},
        }
    finally:
        os.close(r_out)


def test_parse_stale_portal_apps_detects_other_handlers():
    sample = (
        "Table             Object                       App               Permissions             Data\n"
        "desktop-used-apps x-scheme-handler/ms-appx-web com.google.Chrome freerdp-aad-handler,3,3 0x00\n"
        "desktop-used-apps x-scheme-handler/ms-appx-web org.mozilla.firefox io.github.beckadd.RdpLauncher,3,3 0x00\n"
        "desktop-used-apps x-scheme-handler/https       com.google.Chrome firefox,3,3 0x00\n"
    )
    stale = aad_helper.parse_stale_portal_apps(sample, "io.github.beckadd.RdpLauncher")
    assert stale == ["com.google.Chrome"]


@pytest.mark.parametrize(
    ("cert_mode", "expected_flag"),
    [
        ("default", None),
        ("tofu", "/cert:tofu"),
        ("ignore", "/cert:ignore"),
    ],
)
def test_build_command_cert_mode_flags(cert_mode, expected_flag):
    cmd = freerdp.build_freerdp_command(
        rdp_file=Path("/tmp/Desktop.rdpw"),
        account="user@example.mil",
        settings=SessionSettings(cert_mode=cert_mode),
        helper_path=Path("/app/bin/freerdp-xdg-aad-helper"),
        in_flatpak=True,
        freerdp_bin="/app/bin/sdl-freerdp",
    )
    if expected_flag is None:
        assert not any(a.startswith("/cert:") for a in cmd)
    else:
        assert expected_flag in cmd
