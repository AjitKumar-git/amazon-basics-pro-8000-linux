#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARCH="$(uname -m)"
OUT_DIR="$REPO_DIR/dist"
BUILD_DIR="$(mktemp -d)"
trap 'rm -rf "$BUILD_DIR"' EXIT

APPDIR="$BUILD_DIR/AppDir"
OUT_IMAGE="$OUT_DIR/AmazonBasicsPro8000-${ARCH}.AppImage"
TOOL_CACHE="$HOME/.cache/appimagetool"
APPIMAGETOOL=""

if command -v appimagetool >/dev/null 2>&1; then
    APPIMAGETOOL="$(command -v appimagetool)"
else
    mkdir -p "$TOOL_CACHE"
    CACHED="$TOOL_CACHE/appimagetool-${ARCH}.AppImage"
    if [[ ! -x "$CACHED" ]]; then
        echo "==> Downloading appimagetool (${ARCH})..."
        curl -fSL -o "$CACHED" \
            "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-${ARCH}.AppImage"
        chmod +x "$CACHED"
    fi
    APPIMAGETOOL="$CACHED"
fi

echo "==> Staging AppDir..."
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib" "$APPDIR/usr/share/abpro8000" "$APPDIR/usr/share/icons/hicolor/scalable/apps" "$OUT_DIR"

cp -r "$REPO_DIR/abpro8000" "$APPDIR/usr/lib/abpro8000"
find "$APPDIR/usr/lib/abpro8000" -name "__pycache__" -type d -exec rm -rf {} +

cp "$REPO_DIR/abpro8000-ctl" "$APPDIR/usr/bin/abpro8000-ctl"
cp "$REPO_DIR/abpro8000-gui" "$APPDIR/usr/bin/abpro8000-gui"
chmod +x "$APPDIR/usr/bin/abpro8000-ctl" "$APPDIR/usr/bin/abpro8000-gui"

cp "$REPO_DIR/udev/70-amazon-basics-pro-8000.rules" "$APPDIR/usr/share/abpro8000/70-amazon-basics-pro-8000.rules"
cp "$REPO_DIR/desktop/abpro8000.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/abpro8000.svg"

# AppImage requires a PNG .DirIcon for file managers/thumbnailers.
if command -v rsvg-convert >/dev/null 2>&1; then
    rsvg-convert -w 256 -h 256 "$REPO_DIR/desktop/abpro8000.svg" -o "$APPDIR/abpro8000.png"
else
    python3 - "$REPO_DIR/desktop/abpro8000.svg" "$APPDIR/abpro8000.png" <<'PY'
import sys, gi
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf
pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(sys.argv[1], 256, 256, True)
pb.savev(sys.argv[2], "png", [], [])
PY
fi

cat > "$APPDIR/abpro8000.desktop" <<'EOF'
[Desktop Entry]
Name=Amazon Basics Pro 8000 Companion
Comment=Configure DPI, polling rate, RGB lighting, buttons, and battery for Amazon Basics Pro 8000 Mouse (ABKY-M610)
Exec=abpro8000-gui
Icon=abpro8000
Terminal=false
Type=Application
Categories=Settings;HardwareSettings;
Keywords=mouse;dpi;polling;rgb;amazon;basics;abky-m610;
EOF

cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(dirname "$(readlink -f "${0}")")"
export PYTHONPATH="$HERE/usr/lib${PYTHONPATH:+:$PYTHONPATH}"

if [[ "${1:-}" == "--cli" ]]; then
    shift
    exec python3 -m abpro8000.cli "$@"
fi

if [[ "${1:-}" == "--install-udev" ]]; then
    RULE="$HERE/usr/share/abpro8000/70-amazon-basics-pro-8000.rules"
    DEST="/etc/udev/rules.d/70-amazon-basics-pro-8000.rules"
    CMD="install -m 0644 '$RULE' '$DEST' && udevadm control --reload-rules && udevadm trigger --action=add --subsystem-match=hidraw"
    if command -v pkexec >/dev/null 2>&1 && [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then
        exec pkexec sh -c "$CMD"
    else
        exec sudo sh -c "$CMD"
    fi
fi

exec python3 -m abpro8000.gui "$@"
EOF
chmod +x "$APPDIR/AppRun"

echo "==> Building $OUT_IMAGE..."
ARCH="$ARCH" "$APPIMAGETOOL" --appimage-extract-and-run "$APPDIR" "$OUT_IMAGE"
chmod +x "$OUT_IMAGE"

echo "==> Built: $OUT_IMAGE"
ls -lh "$OUT_IMAGE"
