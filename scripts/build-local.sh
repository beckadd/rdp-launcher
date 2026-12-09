#!/usr/bin/env bash
# Fast local Flatpak build & user install (no flatpak-builder or SDK required).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_ID="io.github.beckadd.RdpLauncher"
BUILD_DIR="$ROOT_DIR/build-dir"
REPO_DIR="$ROOT_DIR/repo"
BUNDLE="$ROOT_DIR/rdp-launcher-local.flatpak"

rm -rf "$BUILD_DIR" "$REPO_DIR" "$BUNDLE"

flatpak build-init "$BUILD_DIR" "$APP_ID" org.gnome.Platform org.gnome.Platform 50

install -Dm755 "$ROOT_DIR/rdp-launcher.py" "$BUILD_DIR/files/bin/rdp-launcher"
install -Dm755 "$ROOT_DIR/freerdp-xdg-aad-helper" "$BUILD_DIR/files/libexec/freerdp-xdg-aad-helper"
install -Dm644 "$ROOT_DIR/data/$APP_ID.desktop" "$BUILD_DIR/files/share/applications/$APP_ID.desktop"
install -Dm644 "$ROOT_DIR/data/$APP_ID.metainfo.xml" "$BUILD_DIR/files/share/metainfo/$APP_ID.metainfo.xml"
install -Dm644 "$ROOT_DIR/data/$APP_ID.svg" "$BUILD_DIR/files/share/icons/hicolor/scalable/apps/$APP_ID.svg"

flatpak build-finish "$BUILD_DIR" \
  --command=rdp-launcher \
  --share=ipc \
  --socket=fallback-x11 \
  --socket=wayland \
  --device=dri \
  --talk-name=org.freedesktop.Flatpak \
  --filesystem=home:ro \
  --filesystem="xdg-data/$APP_ID:create"

flatpak build-export "$REPO_DIR" "$BUILD_DIR" stable
flatpak build-bundle "$REPO_DIR" "$BUNDLE" "$APP_ID" stable
flatpak install --user --reinstall -y "$BUNDLE"

echo "Installed $APP_ID locally. Run with: flatpak run $APP_ID"
