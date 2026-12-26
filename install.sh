#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UDEV_SRC="$REPO_DIR/udev/70-amazon-basics-pro-8000.rules"
UDEV_DST="/etc/udev/rules.d/70-amazon-basics-pro-8000.rules"
BIN_DIR="$HOME/.local/bin"
DESKTOP_DIR="$HOME/.local/share/applications"

echo "==> Marking entry scripts executable"
chmod +x "$REPO_DIR/abpro8000-ctl" "$REPO_DIR/abpro8000-gui"

echo "==> Linking CLI & GUI into $BIN_DIR"
mkdir -p "$BIN_DIR"
ln -sf "$REPO_DIR/abpro8000-ctl" "$BIN_DIR/abpro8000-ctl"
ln -sf "$REPO_DIR/abpro8000-gui" "$BIN_DIR/abpro8000-gui"

echo "==> Installing desktop entry into $DESKTOP_DIR"
mkdir -p "$DESKTOP_DIR"
sed "s|__REPO_DIR__|$REPO_DIR|g" \
    "$REPO_DIR/desktop/abpro8000.desktop" > "$DESKTOP_DIR/abpro8000.desktop"

echo "==> Installing udev rule to $UDEV_DST (requires sudo)"
sudo install -m 0644 "$UDEV_SRC" "$UDEV_DST"
sudo udevadm control --reload-rules
sudo udevadm trigger --action=add --subsystem-match=hidraw

echo ""
echo "Done! If you get a permission error right away, unplug and replug the USB receiver once."
echo "First safe check (read-only):"
echo "  abpro8000-ctl list"
echo "  abpro8000-ctl dump"
echo "  abpro8000-gui"
