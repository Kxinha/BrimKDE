#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")/.." && pwd)
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$src/brim/version.py")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
root=$work/brim
"$src/packaging/stage.sh" "$root"
install -Dm644 "$src/LICENSE" "$root/usr/share/doc/brim/copyright"
if command -v desktop-file-validate >/dev/null; then
  desktop-file-validate "$root/usr/share/applications/brim.desktop"
fi
installed_size=$(du -sk "$root/usr" | cut -f1)
mkdir -p "$root/DEBIAN" "$src/dist"
cat > "$root/DEBIAN/control" <<CONTROL
Package: brim
Version: $version-1
Architecture: all
Section: admin
Priority: optional
Installed-Size: $installed_size
Maintainer: Kxinha <kxinha@users.noreply.github.com>
Homepage: https://github.com/Kxinha/Brim-KDE-Fedora-Package
Depends: python3 (>= 3.10), python3-apt, python3-pyside6.qtwidgets, qt6-svg-plugins, apt, pkexec, hicolor-icon-theme
Recommends: qt6-wayland, qt6-gtk-platformtheme
Suggests: flatpak, extrepo, software-properties-common
Description: Graphical package manager for Linux desktops
 Browse, install and update native packages, Flatpaks and AppImages
 on GNOME and KDE Plasma.
CONTROL
dpkg-deb --root-owner-group --build "$root" "$work/brim.deb"
mv "$work/brim.deb" "$src/dist/brim_${version}-1_all.deb"
