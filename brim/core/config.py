"""Persisted settings, kept in plain JSON under the XDG config dir."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .launcher import desktop_exec_path

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
CONFIG_DIR = CONFIG_HOME / "brim"
CONFIG_FILE = CONFIG_DIR / "config.json"
AUTOSTART_DIR = CONFIG_HOME / "autostart"
AUTOSTART_FILE = AUTOSTART_DIR / "brim.desktop"

DEFAULTS: dict = {
    "backends": {
        "dnf": True,
        "apt": True,
        "pacman": True,
        "fedora_extra": True,
        "copr": True,
        "aur": True,
        "ppa": True,
        "extrepo": True,
        "upstream": True,
        "flatpak": True,
        "appimage": True,
    },
    "hide_welcome_tip": False,
    "start_in_tray": False,
    "close_to_tray": True,
    "check_updates_on_start": True,
    "check_interval_minutes": 180,
    "notify_updates": True,
    "auto_apply_updates": False,
    # manual, startup, or interval. The user picks; Brim never decides.
    "self_update_mode": "startup",
    "self_update_interval_hours": 24,
    "self_update_notify": True,
    "confirm_transactions": True,
    # Hand installed packages (.rpm, .deb, .pkg.tar.zst, unmanaged AppImages)
    # have no repo watching them, so Brim checks upstream across every distro.
    "check_sideloaded": True,
    "scan_downloads": True,
    "sideload_map": {},
    # Search options persisted across sessions.
    "search_options": {
        "descriptions": True,
        "deep": True,
        "remote": True,
        "exact_name": False,
        "hide_dev": False,
        "hide_i686": False,
    },
    # Table layout: widths, order, and hidden columns, keyed by column index.
    "columns": {},
}

SELF_UPDATE_MODES = [
    ("manual", "Only when I click Check"),
    ("startup", "When Brim starts"),
    ("interval", "On a schedule"),
]


class Config:
    def __init__(self) -> None:
        self._data = dict(DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            stored = json.loads(CONFIG_FILE.read_text())
            for key, value in stored.items():
                if key in DEFAULTS and isinstance(value, type(DEFAULTS[key])):
                    if isinstance(DEFAULTS[key], dict) and key in ("backends", "search_options"):
                        merged = dict(DEFAULTS[key])
                        merged.update(value)
                        self._data[key] = merged
                    else:
                        self._data[key] = value
        except Exception:
            pass

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(self._data, indent=2))

    def get(self, key: str, default=None):
        return self._data.get(key, DEFAULTS.get(key, default))

    def set(self, key: str, value) -> None:
        self._data[key] = value
        self.save()

    def search_options(self) -> dict:
        merged = dict(DEFAULTS["search_options"])
        merged.update(self.get("search_options", {}) or {})
        return merged

    def set_search_option(self, key: str, value: bool) -> None:
        opts = self.search_options()
        opts[key] = bool(value)
        self.set("search_options", opts)

    def backend_enabled(self, backend_id: str) -> bool:
        return bool(self.get("backends", {}).get(backend_id, True))

    def set_backend_enabled(self, backend_id: str, value: bool) -> None:
        backends = dict(self.get("backends", {}))
        backends[backend_id] = value
        self.set("backends", backends)

    @property
    def autostart(self) -> bool:
        return AUTOSTART_FILE.exists()

    def set_autostart(self, enabled: bool, exec_path: str) -> None:
        if not enabled:
            AUTOSTART_FILE.unlink(missing_ok=True)
            return
        exec_value = desktop_exec_path(exec_path)
        AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
        AUTOSTART_FILE.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Brim\n"
            "Comment=Unified Linux package manager\n"
            f'Exec="{exec_value}" --tray\n'
            "Icon=brim\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n"
        )
