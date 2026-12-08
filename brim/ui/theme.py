"""Desktop-aware styling for KDE Plasma (Breeze) and GNOME (Adwaita).

Every colour is derived from the active Qt palette, so light and dark themes
render cleanly with no hardcoded surface colours. Icon lookups fall back across
Breeze and Freedesktop/Adwaita standard names so both desktops render sharp
icons.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication

SOURCE_ICONS = {
    "dnf": "package-x-generic",
    "apt": "package-x-generic",
    "pacman": "package-x-generic",
    "fedora_extra": "folder-remote",
    "copr": "applications-development",
    "aur": "applications-development",
    "ppa": "applications-development",
    "extrepo": "applications-development",
    "flatpak": "flatpak",
    "upstream": "download",
    "appimage": "application-x-executable",
}

SOURCE_LABELS = {
    "dnf": "DNF",
    "apt": "APT",
    "pacman": "Pacman",
    "fedora_extra": "Fusion & Terra",
    "copr": "COPR",
    "aur": "AUR",
    "ppa": "PPA",
    "extrepo": "Extrepo",
    "flatpak": "Flatpak",
    "upstream": "Upstream",
    "appimage": "AppImage",
}

COMMUNITY_SOURCES = frozenset({"copr", "aur", "ppa", "extrepo", "fedora_extra", "upstream"})

SOURCE_DESCRIPTIONS = {
    "dnf": "Official & configured RPM repositories via DNF5",
    "apt": "Official & configured DEB repositories via APT",
    "pacman": "Official Arch sync repositories via Pacman",
    "fedora_extra": "RPM Fusion (Free/Nonfree) & Terra (Fyra Labs) native RPMs — auto-enables on install",
    "copr": "Fedora community builds (unreviewed — inspect before installing)",
    "aur": "Arch User Repository community PKGBUILDs (unreviewed — inspect before building)",
    "ppa": "Ubuntu Launchpad community PPAs (unreviewed — check the maintainer)",
    "extrepo": "Debian Extrepo curated third-party APT repositories (signed upstream repos)",
    "flatpak": "Sandboxed desktop apps from Flathub (live search) and configured Flatpak remotes",
    "upstream": "Direct upstream .rpm / .deb / .pkg / .AppImage releases (supports owner/repo search)",
    "appimage": "Portable single-file upstream apps saved to ~/Applications",
}

# Hue per source, blended into the palette so it works in light and dark.
SOURCE_HUES = {
    "dnf": 210,
    "apt": 345,
    "pacman": 200,
    "fedora_extra": 185,
    "copr": 280,
    "aur": 265,
    "ppa": 25,
    "extrepo": 315,
    "flatpak": 145,
    "upstream": 165,
    "appimage": 35,
}

# Breeze icon names mapped to Freedesktop / Adwaita equivalents used on GNOME.
ICON_FALLBACKS: dict[str, tuple[str, ...]] = {
    "search": ("edit-find", "system-search"),
    "configure": ("preferences-system",),
    "download": ("folder-download", "document-save"),
    "view-list-details": ("view-list-symbolic", "view-list"),
    "dialog-ok": ("object-select-symbolic", "emblem-default"),
    "bookmarks": ("user-bookmarks",),
    "window": ("window-new", "brim", "system-software-install"),
    "flatpak": ("system-software-install", "package-x-generic"),
    "help-contents": ("help-browser", "help-about"),
    "document-open": ("folder-open", "package-x-generic"),
    "edit-copy": ("edit-copy-symbolic", "document-properties"),
    "internet-web-browser": ("web-browser", "applications-internet"),
}

_ROOT = Path(__file__).resolve().parent.parent.parent


def _bundled_brim_icon() -> QIcon:
    for candidate in (
        _ROOT / "data/icons/brim.svg",
        _ROOT.parent / "share/icons/hicolor/scalable/apps/brim.svg",
        Path("/usr/share/icons/hicolor/scalable/apps/brim.svg"),
    ):
        if candidate.exists():
            icon_obj = QIcon(str(candidate))
            if not icon_obj.isNull():
                return icon_obj
    return QIcon()


def is_dark() -> bool:
    palette = QApplication.palette()
    return palette.color(QPalette.ColorRole.Window).lightness() < 128


def source_color(source: str) -> QColor:
    hue = SOURCE_HUES.get(source, 0)
    if is_dark():
        return QColor.fromHsl(hue, 120, 175)
    return QColor.fromHsl(hue, 150, 95)


def source_tint(source: str) -> QColor:
    hue = SOURCE_HUES.get(source, 0)
    if is_dark():
        return QColor.fromHsl(hue, 110, 58)
    return QColor.fromHsl(hue, 160, 232)


def state_color(state: str) -> QColor:
    palette = QApplication.palette()
    if state == "upgradable":
        return QColor.fromHsl(35, 170, 130 if is_dark() else 90)
    if state == "installed":
        return QColor.fromHsl(140, 130, 150 if is_dark() else 85)
    return palette.color(QPalette.ColorRole.PlaceholderText)


def icon(name: str, fallback: str = "package-x-generic") -> QIcon:
    candidates = [name, *ICON_FALLBACKS.get(name, ()), fallback]
    for candidate in candidates:
        if not candidate:
            continue
        result = QIcon.fromTheme(candidate)
        if not result.isNull():
            return result
        if candidate == "brim":
            bundled = _bundled_brim_icon()
            if not bundled.isNull():
                return bundled
    return QIcon()


def source_icon(source: str) -> QIcon:
    return icon(SOURCE_ICONS.get(source, "package-x-generic"))


def desktop_notify(title: str, body: str, icon_name: str = "brim") -> None:
    """Send a Freedesktop desktop notification when no system tray exists (e.g. GNOME)."""
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(
                ["notify-send", "--app-name=Brim", f"--icon={icon_name}", title, body],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass


def human_size(num: int) -> str:
    if not num:
        return ""
    value = float(num)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return ""
