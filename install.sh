#!/usr/bin/env bash
# Installs Brim for the current user. No root, nothing outside $HOME.
set -euo pipefail

SRC="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
BIN="$HOME/.local/bin"

echo "Installing Brim from $SRC"

mkdir -p "$APPS" "$ICONS" "$BIN"

install -m 644 "$SRC/data/icons/brim.svg" "$ICONS/brim.svg"

/usr/bin/python3 - "$SRC" "$APPS/brim.desktop" <<'PYTHON'
from pathlib import Path
import sys
source = Path(sys.argv[1])
sys.path.insert(0, str(source))
from brim.core.launcher import desktop_exec_path
target = desktop_exec_path(str(source / "brim.sh"))
template = (source / "data/brim.desktop").read_text()
Path(sys.argv[2]).write_text(template.replace("BRIM_EXEC", f'"{target}"'))
PYTHON
chmod 644 "$APPS/brim.desktop"

ln -sf "$SRC/brim.sh" "$BIN/brim"

command -v update-desktop-database >/dev/null && update-desktop-database "$APPS" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && \
  gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true

echo
echo "Done."
echo "  Launcher   $APPS/brim.desktop"
echo "  Icon       $ICONS/brim.svg"
echo "  Command    $BIN/brim"
echo
case ":$PATH:" in
  *":$BIN:"*) ;;
  *) echo "Note: $BIN is not on your PATH yet." ;;
esac
echo "Run it with: brim"
