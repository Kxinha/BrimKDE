#!/usr/bin/env bash
# Standalone release installer, including when piped to bash.
set -euo pipefail

repo=Kxinha/Brim-KDE-Fedora-Package
method=auto
version=
uninstall=false
die() { echo "Brim: $*" >&2; exit 1; }

while (($#)); do
  case "$1" in
    --method|--version)
      [[ $# -ge 2 && -n $2 ]] || die "Missing value for $1"
      if [[ $1 == --method ]]; then method=$2; else version=$2; fi
      shift 2 ;;
    --uninstall) uninstall=true; shift ;;
    --help|-h) echo 'Usage: get-brim.sh [--method auto|rpm|deb|pacman|appimage] [--version TAG] [--uninstall]'; exit ;;
    *) die "Unknown option: $1" ;;
  esac
done

[[ $(uname -s) == Linux ]] || die 'Linux is required.'
# os-release is supplied by the operating system.
if [[ -r /etc/os-release ]]; then . /etc/os-release; else . /usr/lib/os-release; fi
native=
for family in "${ID:-}" ${ID_LIKE:-}; do
  case "${family,,}" in
    fedora|rhel|centos|rocky|almalinux|nobara|ultramarine) native=rpm; break ;;
    debian|ubuntu|linuxmint|pop|elementary|zorin|kali) native=deb; break ;;
    arch|archlinux|manjaro|endeavouros|cachyos|garuda|artix) native=pacman; break ;;
  esac
done
if [[ -e /run/ostree-booted ]]; then native=; fi
apps="$HOME/Applications"
bin="$HOME/.local/bin"
data_dir="${XDG_DATA_HOME:-$HOME/.local/share}"
desktops="$data_dir/applications"
icons="$data_dir/icons/hicolor/scalable/apps"

as_root() {
  if (( EUID == 0 )); then
    "$@"
  else
    command -v pkexec >/dev/null || die 'Install pkexec (polkit) or run as root.'
    pkexec "$@"
  fi
}
clear_user_launcher() {
  rm -f "$bin/brim" "$desktops/brim.desktop" "$icons/brim.svg"
  if command -v update-desktop-database >/dev/null && [[ -d $desktops ]]; then
    update-desktop-database "$desktops" || true
  fi
}

if $uninstall; then
  case "$native" in
    rpm) if rpm -q brim >/dev/null 2>&1; then as_root dnf5 remove -y brim; fi ;;
    deb) if [[ $(dpkg-query -W -f='${db:Status-Status}' brim 2>/dev/null || :) == installed ]]; then as_root apt-get remove -y brim; fi ;;
    pacman) if pacman -Q brim >/dev/null 2>&1; then as_root pacman -R --noconfirm brim; fi ;;
  esac
  rm -f "$apps"/Brim-*.AppImage "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/brim.desktop"
  clear_user_launcher
  echo 'Brim removed. Settings were kept.'
  exit
fi

[[ -n $native || $method == appimage ]] || die "Unsupported distribution: ${PRETTY_NAME:-$ID}"
[[ $method == auto || $method == "$native" || $method == appimage ]] ||
  die "Use --method $native or --method appimage on ${PRETTY_NAME:-$ID}."
case "$native" in
  rpm) manager=dnf5 ;;
  deb) manager=apt-get ;;
  pacman) manager=pacman ;;
  *) manager= ;;
esac
[[ $method == appimage ]] || command -v "$manager" >/dev/null || die "Missing native package manager: $manager"
[[ -x /usr/bin/python3 ]] || die 'Install the system Python 3 first.'
command -v curl >/dev/null || die 'Install curl first.'

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
release_url="https://api.github.com/repos/$repo/releases"
if [[ -n $version ]]; then
  [[ $version =~ ^[a-zA-Z0-9._-]+$ ]] || die 'Invalid release tag.'
  curl -fsSL --retry 2 "$release_url/tags/$version" -o "$stage/release.json" ||
    curl -fsSL --retry 2 "$release_url/tags/v$version" -o "$stage/release.json" ||
    die "Release $version unavailable on $repo."
else
  curl -fsSL --retry 2 "$release_url/latest" -o "$stage/release.json" ||
    die "No release available on $repo."
fi

can_auth=false
if (( EUID == 0 )) || command -v pkexec >/dev/null; then can_auth=true; fi
/usr/bin/python3 - "$stage/release.json" "$method" "$native" "$can_auth" > "$stage/asset" <<'PY'
import json, platform, re, sys
from fnmatch import fnmatchcase

path, method, native, auth = sys.argv[1:]
with open(path) as f:
    release = json.load(f)
patterns = {
    "rpm": "brim-*.noarch.rpm", "deb": "brim_*_all.deb",
    "pacman": "brim-*-any.pkg.tar.zst",
    "appimage": f"Brim-*-{platform.machine()}.AppImage",
}
methods = ([native, "appimage"] if auth == "true" else ["appimage", native]) if method == "auto" else [method]
for kind in methods:
    if kind == "appimage" and native != "rpm":
        version = re.match(r"^v?(\d+)\.(\d+)", release.get("tag_name", ""))
        if not version or tuple(map(int, version.groups())) < (1, 1):
            continue  # Earlier AppImages require Fedora's libdnf5.
    for asset in release.get("assets", []):
        name = asset.get("name", "")
        if re.fullmatch(r"[a-zA-Z0-9._+-]+", name) and fnmatchcase(name, patterns[kind]):
            print(kind, name, asset["browser_download_url"], sep="\n")
            sys.exit(0)
sys.exit(f"No matching {' or '.join(methods)} asset on release {release.get('tag_name', '')}.")
PY
mapfile -t asset < "$stage/asset"
method=${asset[0]}
name=${asset[1]}
curl -fL --retry 2 "${asset[2]}" -o "$stage/$name"
chmod 755 "$stage"
chmod 644 "$stage/$name"
apt_opts=(-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)
case "$method" in
  rpm) as_root dnf5 install -y "$stage/$name" ;;
  deb) as_root apt-get install -y "${apt_opts[@]}" "$stage/$name" ;;
  pacman) as_root pacman -U --noconfirm "$stage/$name" ;;
  appimage)
    deps=()
    if ! /usr/bin/python3 -c 'from PySide6 import QtWidgets' 2>/dev/null; then
      case "$native" in
        rpm) deps+=(python3-pyside6 qt6-qtsvg) ;;
        deb) deps+=(python3-pyside6.qtwidgets qt6-svg-plugins) ;;
        pacman) deps+=(pyside6 qt6-svg) ;;
        *) die 'Install PySide6.QtWidgets for the system Python before using this AppImage.' ;;
      esac
    fi
    if [[ $native == rpm ]] && ! /usr/bin/python3 -c 'import libdnf5' 2>/dev/null; then deps+=(python3-libdnf5); fi
    if [[ $native == deb ]] && ! /usr/bin/python3 -c 'import apt' 2>/dev/null; then deps+=(python3-apt); fi
    if (( ${#deps[@]} )); then
      case "$native" in
        rpm) as_root dnf5 install -y "${deps[@]}" ;;
        deb) as_root apt-get install -y "${apt_opts[@]}" "${deps[@]}" ;;
        pacman) as_root pacman -Syu --needed --noconfirm "${deps[@]}" ;;
      esac
    fi
    mkdir -p "$apps" "$bin" "$desktops" "$icons"
    target="$apps/$name"
    # Stage on the destination filesystem so replacement is atomic.
    image_tmp=$(mktemp "$apps/.Brim.XXXXXX")
    trap 'rm -rf "$stage"; rm -f "$image_tmp"' EXIT
    install -m755 "$stage/$name" "$image_tmp"
    mv -fT "$image_tmp" "$target"
    ln -sfn "$target" "$bin/brim"
    curl -fsSL "https://raw.githubusercontent.com/$repo/main/data/icons/brim.svg" \
      -o "$stage/icon" && install -m644 "$stage/icon" "$icons/brim.svg" || true
    /usr/bin/python3 - "$bin/brim" "$desktops/brim.desktop" <<'PY'
from pathlib import Path
import sys
target = sys.argv[1].replace("%", "%%")
for c in ('\\', '"', '`', '$'):
    target = target.replace(c, '\\' + c)
target = target.replace('\\', '\\\\')
Path(sys.argv[2]).write_text(f"""[Desktop Entry]
Type=Application
Name=Brim
GenericName=Package Manager
Comment=Search, install and update native packages, Flatpaks and AppImages
Exec="{target}"
Icon=brim
Terminal=false
Categories=System;PackageManager;Qt;
Keywords=package;dnf;rpm;apt;deb;pacman;flatpak;copr;appimage;install;update;software;
StartupNotify=true
StartupWMClass=brim
""")
PY
    for old in "$apps"/Brim-*.AppImage; do
      if [[ $old != "$target" && -f $old ]]; then rm -f "$old"; fi
    done
    if command -v update-desktop-database >/dev/null; then update-desktop-database "$desktops" || true; fi
    ;;
esac
if [[ $method != appimage ]]; then clear_user_launcher; fi
echo "Installed $name. Open Brim from your application menu."
