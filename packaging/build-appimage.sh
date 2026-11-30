#!/usr/bin/env bash
# Build a thin AppImage against the running distribution's Python and native API.
set -euo pipefail
src=$(cd "$(dirname "$0")/.." && pwd)
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$src/brim/version.py")
tool=${APPIMAGETOOL:-appimagetool}
arch=$(uname -m)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
appdir=$work/Brim.AppDir
"$src/packaging/stage.sh" "$appdir"
rm "$appdir/usr/bin/brim"
ln -s ../../AppRun "$appdir/usr/bin/brim"
sed 's|BRIM_EXEC|brim|' "$src/data/brim.desktop" > "$appdir/brim.desktop"
cp "$appdir/brim.desktop" "$appdir/usr/share/applications/"
cp "$src/data/icons/brim.svg" "$appdir/brim.svg"
install -Dm644 "$src/LICENSE" "$appdir/usr/share/licenses/brim/LICENSE"
cat > "$appdir/AppRun" <<'LAUNCH'
#!/usr/bin/env bash
set -eu
here=$(dirname "$(readlink -f "$0")")
die() {
  echo "$1" >&2
  if command -v kdialog >/dev/null; then kdialog --error "$1" || true
  elif command -v zenity >/dev/null; then zenity --error --text="$1" || true
  fi
  exit 1
}
[[ -x /usr/bin/python3 ]] || die "Install Python 3 and PySide6 for this system."
# Use only system site-packages and the mounted source tree.
py=(/usr/bin/python3 -IB -c)
family=$("${py[@]}" 'import sys; sys.path.insert(0, sys.argv[1]); from brim.core.platform import native_backend; print(native_backend() or "")' "$here/usr/lib/brim")
case "$family" in
  apt) qt="python3-pyside6.qtwidgets qt6-svg-plugins"; "${py[@]}" 'import apt' 2>/dev/null || die 'Install python3-apt.' ;;
  dnf) qt=python3-pyside6; "${py[@]}" 'import libdnf5' 2>/dev/null || die 'Install python3-libdnf5.' ;;
  pacman) qt="pyside6 qt6-svg" ;;
  *) qt=PySide6 ;;
esac
"${py[@]}" 'from PySide6.QtWidgets import QApplication' 2>/dev/null || die "Install $qt for system Python."
exec "${py[@]}" 'import sys; sys.path.insert(0, sys.argv.pop(1)); sys.argv[0] = "brim"; from brim.app import main; sys.exit(main())' "$here/usr/lib/brim" "$@"
LAUNCH
chmod +x "$appdir/AppRun"
mkdir -p "$src/dist"
args=(--no-appstream)
if [[ -n ${APPIMAGE_RUNTIME:-} ]]; then args+=(--runtime-file "$APPIMAGE_RUNTIME"); fi
out="Brim-$version-$arch.AppImage"
ARCH="$arch" "$tool" "${args[@]}" "$appdir" "$work/$out"
chmod +x "$work/$out"
mv "$work/$out" "$src/dist/"
