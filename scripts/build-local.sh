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

# Recompile GTK Blueprints if blueprint-compiler is available on the host.
UI_PKG_DIR="$ROOT_DIR/packages/rdp-launcher-ui-gtk/src/rdp_launcher_ui_gtk"
if command -v blueprint-compiler >/dev/null 2>&1; then
  blueprint-compiler batch-compile \
    "$UI_PKG_DIR/compiled" \
    "$UI_PKG_DIR/blueprints" \
    "$UI_PKG_DIR/blueprints"/*.blp
fi

# Install both core and GTK UI workspace packages (with dist-info entry points).
mkdir -p "$BUILD_DIR/files/lib/rdp-launcher" "$BUILD_DIR/files/bin"
pip3 install --no-deps --no-build-isolation --target="$BUILD_DIR/files/lib/rdp-launcher" "$ROOT_DIR" "$ROOT_DIR/packages/rdp-launcher-ui-gtk"

cat > "$BUILD_DIR/files/bin/rdp-launcher" <<'EOF'
#!/usr/bin/python3
import sys
sys.path.insert(0, "/app/lib/rdp-launcher")
from rdp_launcher.cli import main
raise SystemExit(main())
EOF
chmod 755 "$BUILD_DIR/files/bin/rdp-launcher"

cat > "$BUILD_DIR/files/bin/freerdp-xdg-aad-helper" <<'EOF'
#!/usr/bin/python3
import sys
sys.path.insert(0, "/app/lib/rdp-launcher")
from rdp_launcher.aad_helper import main
raise SystemExit(main())
EOF
chmod 755 "$BUILD_DIR/files/bin/freerdp-xdg-aad-helper"

install -Dm644 "$ROOT_DIR/data/$APP_ID.desktop" "$BUILD_DIR/files/share/applications/$APP_ID.desktop"
install -Dm644 "$ROOT_DIR/data/$APP_ID.metainfo.xml" "$BUILD_DIR/files/share/metainfo/$APP_ID.metainfo.xml"
install -Dm644 "$ROOT_DIR/data/$APP_ID.svg" "$BUILD_DIR/files/share/icons/hicolor/scalable/apps/$APP_ID.svg"

flatpak build-finish "$BUILD_DIR" \
  --command=rdp-launcher \
  --share=ipc \
  --share=network \
  --socket=wayland \
  --socket=fallback-x11 \
  --socket=pulseaudio \
  --socket=pcsc \
  --socket=cups \
  --device=all \
  --talk-name=org.freedesktop.Flatpak \
  --filesystem=home:ro \
  --filesystem="xdg-data/$APP_ID:create"

flatpak build-export "$REPO_DIR" "$BUILD_DIR" stable
flatpak build-bundle "$REPO_DIR" "$BUNDLE" "$APP_ID" stable
flatpak install --user --reinstall -y "$BUNDLE"

echo "Installed $APP_ID locally. Run with: flatpak run $APP_ID"
