"""Out-of-supply-chain package detection, upstream release checking, and local installer scanning.

Packages installed outside distro repositories — standalone .rpm on Fedora,
standalone .deb on Ubuntu/Debian, foreign/local .pkg.tar.zst on Arch, and
unmanaged .AppImage files — have no repository watching them. Brim detects
them across every supported distribution, checks upstream releases (GitHub,
GitLab, Codeberg, AUR, or direct vendor download redirects), and also spots
downloaded installer files waiting in ~/Downloads so the user can install or
update them with one click.

Where Brim looks for an installed package's upstream source, in order:

  1. a mapping the user set themselves (Settings or right-click menu), always wins
  2. the URL / Homepage recorded in the package metadata (GitHub, GitLab, Codeberg)
  3. a curated built-in map of popular independent Linux desktop apps

Nothing is installed without verification: RPMs are resolved through libdnf5
and DEBs are verified with apt-get --simulate --no-remove before anything
touches the system.
"""

from __future__ import annotations

import fnmatch
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from ..backends.base import Package, State
from .platform import distro_info

UA = {"User-Agent": "Mozilla/5.0 Brim/1.2.0 (Linux package manager)"}
TIMEOUT = 15
CACHE_TTL = 1800  # 30 minutes
CACHE_FILE = Path.home() / ".cache/brim/upstream-cache.json"
_CACHE_LOCK = threading.Lock()

# Origins that indicate a package has no active distribution repository behind it.
UNMANAGED_REPOS = frozenset(
    {
        "@commandline",
        "",
        "unknown",
        "<unknown>",
        "(none)",
        "@System",
        "@Local",
        "local",
        "local (.rpm)",
        "local (.deb)",
        "local (.pkg)",
        "installed",
        "unmanaged AppImage",
    }
)

# Never offered an upstream update automatically, whatever their URL says.
# Kernel modules are rebuilt by akmods/dkms against the running kernel; Brim
# has its own self-updater; gpg-pubkey is RPM's keyring pseudo-package.
SKIP_PREFIXES = (
    "kmod-",
    "akmod-",
    "kernel-",
    "linux-image-",
    "linux-headers-",
    "linux-modules-",
    "gpg-pubkey",
    "brim",
)

# Curated catalog of popular independent Linux apps shipped outside default repos.
# Shared by both SideloadChecker (detecting updates for already-installed apps)
# and UpstreamBackend (letting users search and install them directly).
CURATED_UPSTREAM: list[dict] = [
    {
        "id": "vesktop",
        "name": "Vesktop",
        "summary": "Custom Discord desktop app with Vencord and Wayland screen-share audio",
        "source": "github:Vencord/Vesktop",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("vesktop",),
        "keywords": ("discord", "chat", "vencord", "voice", "gaming"),
    },
    {
        "id": "discord",
        "name": "Discord",
        "summary": "Official Discord desktop client (direct upstream build)",
        "source": "redirect:https://discord.com/api/download?platform=linux&format=deb",
        "formats": ("deb",),
        "aliases": ("discord",),
        "keywords": ("chat", "voice", "gaming", "voip"),
    },
    {
        "id": "legcord",
        "name": "Legcord",
        "summary": "Lightweight custom Discord client with Wayland support",
        "source": "github:Legcord/Legcord",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("legcord", "armcord"),
        "keywords": ("discord", "chat", "voice"),
    },
    {
        "id": "equibop",
        "name": "Equibop",
        "summary": "Discord desktop client built with Equicord",
        "source": "github:Equicord/Equibop",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("equibop",),
        "keywords": ("discord", "chat", "equicord"),
    },
    {
        "id": "heroic",
        "name": "Heroic Games Launcher",
        "summary": "Open-source launcher for Epic Games, GOG and Amazon Prime Gaming",
        "source": "github:Heroic-Games-Launcher/HeroicGamesLauncher",
        "formats": ("rpm", "deb", "appimage", "pacman"),
        "aliases": ("heroic", "heroic-games-launcher"),
        "keywords": ("games", "epic", "gog", "amazon", "wine", "proton", "launcher"),
    },
    {
        "id": "obsidian",
        "name": "Obsidian",
        "summary": "Private, local-first Markdown knowledge base and note-taking app",
        "source": "github:obsidianmd/obsidian-releases",
        "formats": ("deb", "appimage"),
        "aliases": ("obsidian",),
        "keywords": ("notes", "markdown", "knowledge", "wiki", "writing"),
    },
    {
        "id": "rustdesk",
        "name": "RustDesk",
        "summary": "Open-source remote desktop client and self-hostable alternative to AnyDesk",
        "source": "github:rustdesk/rustdesk",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("rustdesk",),
        "keywords": ("remote", "desktop", "anydesk", "teamviewer", "rdp", "vnc"),
    },
    {
        "id": "localsend",
        "name": "LocalSend",
        "summary": "Open-source AirDrop alternative to share files over your local network",
        "source": "github:localsend/localsend",
        "formats": ("deb", "appimage"),
        "aliases": ("localsend",),
        "keywords": ("share", "files", "airdrop", "lan", "transfer"),
    },
    {
        "id": "bitwarden",
        "name": "Bitwarden Desktop",
        "summary": "Open-source password manager and vault desktop client",
        "source": "github:bitwarden/clients",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("bitwarden",),
        "keywords": ("password", "vault", "security", "2fa"),
    },
    {
        "id": "prismlauncher",
        "name": "Prism Launcher",
        "summary": "Custom Minecraft launcher with Modrinth, CurseForge and multi-instance support",
        "source": "github:PrismLauncher/PrismLauncher",
        "formats": ("appimage",),
        "aliases": ("prismlauncher", "prism-launcher"),
        "keywords": ("minecraft", "mods", "launcher", "gaming"),
    },
    {
        "id": "freetube",
        "name": "FreeTube",
        "summary": "Private open-source YouTube desktop player without ads or tracking",
        "source": "github:FreeTubeApp/FreeTube",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("freetube",),
        "keywords": ("youtube", "video", "privacy", "streaming"),
    },
    {
        "id": "sunshine",
        "name": "Sunshine",
        "summary": "Self-hosted game stream host for Moonlight (low-latency GPU streaming)",
        "source": "github:LizardByte/Sunshine",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("sunshine",),
        "keywords": ("streaming", "moonlight", "gamestream", "remote", "gaming"),
    },
    {
        "id": "moonlight",
        "name": "Moonlight",
        "summary": "Open-source game streaming client for Sunshine and NVIDIA GameStream",
        "source": "github:moonlight-stream/moonlight-qt",
        "formats": ("appimage",),
        "aliases": ("moonlight", "moonlight-qt"),
        "keywords": ("streaming", "sunshine", "gamestream", "remote", "gaming"),
    },
    {
        "id": "lact",
        "name": "LACT",
        "summary": "Linux GPU configuration, overclocking, fan curves and monitoring utility",
        "source": "github:ilya-zlobintsev/LACT",
        "formats": ("rpm", "deb"),
        "aliases": ("lact",),
        "keywords": ("gpu", "amd", "nvidia", "intel", "fan", "overclock", "hardware"),
    },
    {
        "id": "input-remapper",
        "name": "Input Remapper",
        "summary": "Remap keyboard, mouse and controller buttons with macros and profiles",
        "source": "github:sezanzeb/input-remapper",
        "formats": ("deb",),
        "aliases": ("input-remapper",),
        "keywords": ("keyboard", "mouse", "gamepad", "macro", "remap"),
    },
    {
        "id": "bruno",
        "name": "Bruno",
        "summary": "Fast, offline, Git-friendly open-source API client (Postman alternative)",
        "source": "github:usebruno/bruno",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("bruno",),
        "keywords": ("api", "rest", "graphql", "postman", "http", "developer"),
    },
    {
        "id": "yaak",
        "name": "Yaak",
        "summary": "Modern desktop API client for REST, GraphQL, gRPC and WebSockets",
        "source": "github:mountain-loop/yaak",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("yaak",),
        "keywords": ("api", "rest", "grpc", "postman", "developer"),
    },
    {
        "id": "vscodium",
        "name": "VSCodium",
        "summary": "Community-driven telemetry-free binary builds of VS Code",
        "source": "github:VSCodium/vscodium",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("codium", "vscodium"),
        "keywords": ("vscode", "editor", "ide", "code", "programming"),
    },
    {
        "id": "wezterm",
        "name": "WezTerm",
        "summary": "GPU-accelerated cross-platform terminal emulator and multiplexer in Rust",
        "source": "github:wezterm/wezterm",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("wezterm",),
        "keywords": ("terminal", "shell", "rust", "mux"),
    },
    {
        "id": "tabby",
        "name": "Tabby",
        "summary": "Modern configurable terminal, SSH and serial client",
        "source": "github:Eugeny/tabby",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("tabby", "tabby-terminal"),
        "keywords": ("terminal", "ssh", "serial", "sftp"),
    },
    {
        "id": "zen-browser",
        "name": "Zen Browser",
        "summary": "Privacy-focused Firefox-based browser with vertical tabs and workspaces",
        "source": "github:zen-browser/desktop",
        "formats": ("appimage",),
        "aliases": ("zen-browser", "zen"),
        "keywords": ("browser", "web", "firefox", "privacy"),
    },
    {
        "id": "floorp",
        "name": "Floorp",
        "summary": "Customizable privacy-oriented browser based on Firefox",
        "source": "github:Floorp-Projects/Floorp",
        "formats": ("appimage",),
        "aliases": ("floorp",),
        "keywords": ("browser", "web", "firefox"),
    },
    {
        "id": "ferdium",
        "name": "Ferdium",
        "summary": "All-in-one messaging workspace combining WhatsApp, Slack, Discord and email",
        "source": "github:ferdium/ferdium-app",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("ferdium",),
        "keywords": ("chat", "whatsapp", "telegram", "slack", "messaging"),
    },
    {
        "id": "ente-auth",
        "name": "Ente Auth",
        "summary": "Open-source encrypted 2FA authenticator with cross-device sync",
        "source": "github:ente-io/ente",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("ente-auth", "ente_auth"),
        "keywords": ("2fa", "totp", "auth", "security", "otp"),
    },
    {
        "id": "protonup-qt",
        "name": "ProtonUp-Qt",
        "summary": "Install and manage GE-Proton, Luxtorpeda and Wine-GE for Steam and Lutris",
        "source": "github:DavidoTek/ProtonUp-Qt",
        "formats": ("appimage",),
        "aliases": ("protonup-qt", "protonup"),
        "keywords": ("steam", "proton", "gaming", "wine", "lutris"),
    },
    {
        "id": "peazip",
        "name": "PeaZip",
        "summary": "Free cross-platform file archiver supporting 7z, rar, zip, zstd and tar",
        "source": "github:peazip/PeaZip",
        "formats": ("rpm", "deb"),
        "aliases": ("peazip",),
        "keywords": ("archive", "zip", "rar", "7z", "extract", "compress"),
    },
    {
        "id": "cryptomator",
        "name": "Cryptomator",
        "summary": "Client-side encryption for your cloud files (Google Drive, Dropbox, OneDrive)",
        "source": "github:cryptomator/cryptomator",
        "formats": ("appimage",),
        "aliases": ("cryptomator",),
        "keywords": ("encryption", "cloud", "privacy", "vault"),
    },
    {
        "id": "veracrypt",
        "name": "VeraCrypt",
        "summary": "Open-source disk and container encryption software",
        "source": "github:veracrypt/VeraCrypt",
        "formats": ("rpm", "deb"),
        "aliases": ("veracrypt",),
        "keywords": ("encryption", "disk", "security", "volume"),
    },
    {
        "id": "balena-etcher",
        "name": "balenaEtcher",
        "summary": "Flash OS images to SD cards and USB drives safely and easily",
        "source": "github:balena-io/etcher",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("balena-etcher", "balena-etcher-electron", "etcher"),
        "keywords": ("usb", "iso", "flash", "sd", "bootable"),
    },
    {
        "id": "ventoy",
        "name": "Ventoy",
        "summary": "Create multiboot USB drives simply by copying ISO files",
        "source": "github:ventoy/Ventoy",
        "formats": ("appimage",),
        "aliases": ("ventoy",),
        "keywords": ("usb", "iso", "bootable", "multiboot"),
    },
    {
        "id": "logseq",
        "name": "Logseq",
        "summary": "Privacy-first open-source outliner and personal knowledge graph",
        "source": "github:logseq/logseq",
        "formats": ("appimage",),
        "aliases": ("logseq",),
        "keywords": ("notes", "markdown", "outliner", "knowledge"),
    },
    {
        "id": "joplin",
        "name": "Joplin",
        "summary": "Open-source note-taking and to-do app with end-to-end encryption",
        "source": "github:laurent22/joplin",
        "formats": ("appimage",),
        "aliases": ("joplin",),
        "keywords": ("notes", "markdown", "todo", "sync"),
    },
    {
        "id": "anytype",
        "name": "Anytype",
        "summary": "Local-first, encrypted workspace for notes, docs and databases",
        "source": "github:anyproto/anytype-ts",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("anytype",),
        "keywords": ("notes", "notion", "workspace", "docs"),
    },
    {
        "id": "appflowy",
        "name": "AppFlowy",
        "summary": "Open-source Notion alternative for docs, wikis and projects",
        "source": "github:AppFlowy-IO/AppFlowy",
        "formats": ("deb", "appimage"),
        "aliases": ("appflowy",),
        "keywords": ("notes", "notion", "wiki", "project"),
    },
    {
        "id": "onlyoffice",
        "name": "ONLYOFFICE Desktop Editors",
        "summary": "MS Office-compatible document, spreadsheet and presentation suite",
        "source": "github:ONLYOFFICE/DesktopEditors",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("onlyoffice-desktopeditors", "onlyoffice"),
        "keywords": ("office", "word", "excel", "powerpoint", "docx", "xlsx"),
    },
    {
        "id": "orcaslicer",
        "name": "OrcaSlicer",
        "summary": "Advanced 3D printer slicer for Bambu, Voron, Prusa and Klipper printers",
        "source": "github:SoftFever/OrcaSlicer",
        "formats": ("appimage",),
        "aliases": ("orcaslicer", "orca-slicer"),
        "keywords": ("3d", "printer", "slicer", "bambu", "klipper"),
    },
    {
        "id": "prusaslicer",
        "name": "PrusaSlicer",
        "summary": "Open-source G-code generator for 3D printers",
        "source": "github:prusa3d/PrusaSlicer",
        "formats": ("appimage",),
        "aliases": ("prusaslicer", "prusa-slicer"),
        "keywords": ("3d", "printer", "slicer"),
    },
    {
        "id": "jellyfin-media-player",
        "name": "Jellyfin Media Player",
        "summary": "Desktop client for Jellyfin media servers with MPV playback",
        "source": "github:jellyfin/jellyfin-media-player",
        "formats": ("appimage",),
        "aliases": ("jellyfin-media-player",),
        "keywords": ("media", "movies", "tv", "streaming", "mpv"),
    },
    {
        "id": "feishin",
        "name": "Feishin",
        "summary": "Modern self-hosted music player for Navidrome, Jellyfin and Subsonic",
        "source": "github:jeffvli/feishin",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("feishin",),
        "keywords": ("music", "audio", "jellyfin", "navidrome", "subsonic"),
    },
    {
        "id": "stremio",
        "name": "Stremio",
        "summary": "Modern media center and video streaming hub",
        "source": "github:Stremio/stremio-shell-ng",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("stremio", "stremio-shell"),
        "keywords": ("movies", "tv", "streaming", "media", "video"),
    },
    {
        "id": "losslesscut",
        "name": "LosslessCut",
        "summary": "Ultra-fast lossless video and audio trimmer/cutter powered by FFmpeg",
        "source": "github:mifi/lossless-cut",
        "formats": ("appimage",),
        "aliases": ("losslesscut", "lossless-cut"),
        "keywords": ("video", "cut", "trim", "ffmpeg", "editor"),
    },
    {
        "id": "upscayl",
        "name": "Upscayl",
        "summary": "Free and open-source AI image upscaler using Vulkan",
        "source": "github:upscayl/upscayl",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("upscayl",),
        "keywords": ("ai", "image", "upscale", "photo", "vulkan"),
    },
    {
        "id": "gpu-screen-recorder",
        "name": "GPU Screen Recorder",
        "summary": "ShadowPlay-like low-overhead screen recorder for Linux",
        "source": "gitlab:dec05eba/gpu-screen-recorder-ui",
        "formats": ("appimage",),
        "aliases": ("gpu-screen-recorder", "gsr-ui"),
        "keywords": ("screen", "recorder", "shadowplay", "replay", "video", "gaming"),
    },
    {
        "id": "imhex",
        "name": "ImHex",
        "summary": "Feature-rich hex editor for reverse engineers and programmers",
        "source": "github:WerWolv/ImHex",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("imhex",),
        "keywords": ("hex", "editor", "binary", "reverse", "developer"),
    },
    {
        "id": "wireshark-rust-alt-term",
        "name": "FileZilla / WinSCP alt: WindTerm",
        "summary": "Fast C/C++ SSH, Telnet, Serial and Shell client",
        "source": "github:kingToolbox/WindTerm",
        "formats": ("appimage",),
        "aliases": ("windterm",),
        "keywords": ("ssh", "sftp", "terminal"),
    },
    {
        "id": "super-productivity",
        "name": "Super Productivity",
        "summary": "To-do list, time tracker and task manager with Jira/GitHub integration",
        "source": "github:johannesjo/super-productivity",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("superproductivity", "super-productivity"),
        "keywords": ("todo", "tasks", "pomodoro", "time", "productivity"),
    },
    {
        "id": "standard-notes",
        "name": "Standard Notes",
        "summary": "End-to-end encrypted notes app focused on privacy and longevity",
        "source": "github:standardnotes/app",
        "formats": ("appimage",),
        "aliases": ("standard-notes",),
        "keywords": ("notes", "encrypted", "privacy"),
    },
    {
        "id": "cider",
        "name": "Tauon Music Box",
        "summary": "Streamlined desktop music player for local libraries and streaming",
        "source": "github:Taiko2k/Tauon",
        "formats": ("appimage",),
        "aliases": ("tauon", "tauonmb"),
        "keywords": ("music", "audio", "flac", "player"),
    },
    {
        "id": "keepassxc",
        "name": "KeePassXC",
        "summary": "Cross-platform offline password manager (AppImage release)",
        "source": "github:keepassxreboot/keepassxc",
        "formats": ("appimage",),
        "aliases": ("keepassxc",),
        "keywords": ("password", "vault", "security", "keepass"),
    },
    {
        "id": "nekoray",
        "name": "FlClash",
        "summary": "Multi-platform proxy client based on ClashMeta",
        "source": "github:chen08209/FlClash",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("flclash",),
        "keywords": ("proxy", "vpn", "clash", "network"),
    },
    {
        "id": "mullvad-vpn",
        "name": "Mullvad VPN",
        "summary": "Privacy-focused WireGuard/OpenVPN client",
        "source": "github:mullvad/mullvadvpn-app",
        "formats": ("rpm", "deb"),
        "aliases": ("mullvad-vpn",),
        "keywords": ("vpn", "wireguard", "privacy", "network"),
    },
    {
        "id": "tailscale-systray",
        "name": "Trayscale",
        "summary": "Unofficial desktop GUI and tray interface for Tailscale",
        "source": "github:DeedleFake/trayscale",
        "formats": ("rpm", "deb"),
        "aliases": ("trayscale",),
        "keywords": ("tailscale", "vpn", "mesh", "tray"),
    },
    {
        "id": "nextcloud-desktop",
        "name": "Nextcloud Desktop",
        "summary": "Sync your files with your Nextcloud server",
        "source": "github:nextcloud-releases/desktop",
        "formats": ("appimage",),
        "aliases": ("nextcloud-desktop", "nextcloud"),
        "keywords": ("cloud", "sync", "files", "storage"),
    },
    {
        "id": "syncthingtray",
        "name": "Syncthing Tray",
        "summary": "Qt/KDE tray application and Dolphin integration for Syncthing",
        "source": "github:Martchus/syncthingtray",
        "formats": ("appimage",),
        "aliases": ("syncthingtray",),
        "keywords": ("sync", "files", "p2p", "kde", "tray"),
    },
    {
        "id": "mission-center",
        "name": "Deskflow",
        "summary": "Share one keyboard and mouse across multiple computers (Synergy fork)",
        "source": "github:deskflow/deskflow",
        "formats": ("rpm", "deb", "appimage"),
        "aliases": ("deskflow",),
        "keywords": ("kvm", "mouse", "keyboard", "synergy", "network"),
    },
]

# Remove the placeholder naming on WindTerm cleanly
for _item in CURATED_UPSTREAM:
    if _item["id"] == "wireshark-rust-alt-term":
        _item["id"] = "windterm"
        _item["name"] = "WindTerm"
    elif _item["id"] == "cider":
        _item["id"] = "tauon"
    elif _item["id"] == "mission-center":
        _item["id"] = "deskflow"
    elif _item["id"] == "nekoray":
        _item["id"] = "flclash"
    elif _item["id"] == "tailscale-systray":
        _item["id"] = "trayscale"

KNOWN_PROJECTS: dict[str, str] = {}
for _entry in CURATED_UPSTREAM:
    KNOWN_PROJECTS[_entry["id"].lower()] = _entry["source"]
    for _alias in _entry.get("aliases", ()):
        KNOWN_PROJECTS[_alias.lower()] = _entry["source"]

FORGE_RE = re.compile(
    r"(?P<host>github\.com|gitlab\.com|codeberg\.org)/(?P<owner>[^/\s]+)/(?P<repo>[^/\s#?]+)",
    re.I,
)
VERSION_IN_NAME_RE = re.compile(r"(?:^|[_\-/v])(\d+\.\d+(?:\.\d+)*(?:[._-]\d+)?)", re.I)


@dataclass
class Upstream:
    """A newer build found upstream for an out-of-supply-chain installed package."""

    name: str
    source_backend: str
    installed_version: str
    new_version: str
    asset_url: str
    asset_name: str
    release_url: str
    forge: str
    pkg_format: str = "rpm"   # "rpm", "deb", "pacman", "appimage", "aur"
    kind: str = "upstream"    # "upstream" or "aur"

    # Backward-compatible aliases used by earlier callers/tests.
    @property
    def rpm_url(self) -> str:
        return self.asset_url

    @property
    def rpm_name(self) -> str:
        return self.asset_name


def parse_forge(url: str) -> str | None:
    """Turn any forge URL into 'github:owner/repo', 'gitlab:owner/repo', or 'codeberg:owner/repo'."""
    raw = (url or "").strip()
    if raw.startswith(("github:", "gitlab:", "codeberg:", "redirect:")):
        return raw
    match = FORGE_RE.search(raw)
    if not match:
        return None
    host_raw = match.group("host").lower()
    if "github" in host_raw:
        host = "github"
    elif "gitlab" in host_raw:
        host = "gitlab"
    else:
        host = "codeberg"
    repo = match.group("repo").removesuffix(".git")
    return f"{host}:{match.group('owner')}/{repo}"


def resolve_source(name: str, url: str, user_map: dict) -> str | None:
    low = (name or "").lower()
    if name in user_map and user_map[name]:
        return parse_forge(user_map[name]) or user_map[name]
    if low in user_map and user_map[low]:
        return parse_forge(user_map[low]) or user_map[low]
    from_url = parse_forge(url)
    if from_url:
        return from_url
    return KNOWN_PROJECTS.get(low)


def _headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    hdrs = dict(UA)
    if extra:
        hdrs.update(extra)
    return hdrs


def _get_json(url: str, extra_headers: dict[str, str] | None = None) -> object:
    req = urllib.request.Request(url, headers=_headers(extra_headers))
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return json.load(response)


def _read_cache() -> dict:
    with _CACHE_LOCK:
        try:
            data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _write_cache(cache: dict) -> None:
    with _CACHE_LOCK:
        try:
            CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            # Prune stale entries so cache stays small.
            now = time.time()
            trimmed = {
                k: v for k, v in cache.items()
                if isinstance(v, dict) and now - float(v.get("ts", 0)) < CACHE_TTL * 2
            }
            CACHE_FILE.write_text(json.dumps(trimmed), encoding="utf-8")
        except Exception:
            pass


def _assets_github_web(slug: str) -> tuple[str, list[tuple[str, str]], str]:
    """Zero-rate-limit GitHub release lookup via releases/latest + expanded_assets."""
    latest_url = f"https://github.com/{slug}/releases/latest"
    req = urllib.request.Request(latest_url, headers=_headers())
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        final_url = response.geturl()
    if "/releases/tag/" not in final_url:
        return "", [], f"https://github.com/{slug}/releases"
    tag = urllib.parse.unquote(final_url.rsplit("/releases/tag/", 1)[-1].split("?")[0].split("#")[0])
    if not tag:
        return "", [], f"https://github.com/{slug}/releases"

    encoded_tag = urllib.parse.quote(tag, safe="")
    exp_url = f"https://github.com/{slug}/releases/expanded_assets/{encoded_tag}"
    req2 = urllib.request.Request(exp_url, headers=_headers())
    with urllib.request.urlopen(req2, timeout=TIMEOUT) as response:
        html = response.read().decode("utf-8", errors="replace")

    seen: set[str] = set()
    assets: list[tuple[str, str]] = []
    for href in re.findall(r'href="(/[^"#?]+/releases/download/[^"#?]+)"', html):
        full = f"https://github.com{href}"
        if full in seen:
            continue
        seen.add(full)
        name = urllib.parse.unquote(href.rsplit("/", 1)[-1])
        assets.append((name, full))
    return tag, assets, final_url


def _assets_github(slug: str) -> tuple[str, list[tuple[str, str]], str]:
    extra: dict[str, str] = {}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        extra["Authorization"] = f"Bearer {token}"
    try:
        data = _get_json(f"https://api.github.com/repos/{slug}/releases/latest", extra)
        if isinstance(data, dict) and data.get("tag_name"):
            tag = data.get("tag_name", "")
            assets = [
                (a.get("name", ""), a.get("browser_download_url", ""))
                for a in data.get("assets", [])
                if a.get("name") and a.get("browser_download_url")
            ]
            return tag, assets, data.get("html_url") or f"https://github.com/{slug}/releases"
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 429):
            # 404 or other hard errors may still have a web release or none at all; try web once.
            pass
    except Exception:
        pass
    return _assets_github_web(slug)


def _assets_gitlab(slug: str) -> tuple[str, list[tuple[str, str]], str]:
    encoded = urllib.parse.quote(slug, safe="")
    data = _get_json(f"https://gitlab.com/api/v4/projects/{encoded}/releases")
    if not isinstance(data, list) or not data:
        return "", [], f"https://gitlab.com/{slug}/-/releases"
    entry = data[0]
    links = entry.get("assets", {}).get("links", []) or []
    assets = [
        (l.get("name", "") or (l.get("url", "").rsplit("/", 1)[-1]), l.get("direct_asset_url") or l.get("url", ""))
        for l in links
        if l.get("url")
    ]
    return (
        entry.get("tag_name", ""),
        assets,
        (entry.get("_links") or {}).get("self") or f"https://gitlab.com/{slug}/-/releases",
    )


def _assets_codeberg(slug: str) -> tuple[str, list[tuple[str, str]], str]:
    data = _get_json(f"https://codeberg.org/api/v1/repos/{slug}/releases/latest")
    if not isinstance(data, dict) or not data.get("tag_name"):
        return "", [], f"https://codeberg.org/{slug}/releases"
    assets = [
        (a.get("name", ""), a.get("browser_download_url", ""))
        for a in data.get("assets", [])
        if a.get("name") and a.get("browser_download_url")
    ]
    return data.get("tag_name", ""), assets, data.get("html_url") or f"https://codeberg.org/{slug}/releases"


def _assets_redirect(url: str) -> tuple[str, list[tuple[str, str]], str]:
    """Follow a vendor 'latest download' URL to resolve the real filename and version."""
    req = urllib.request.Request(url, headers=_headers(), method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            final_url = response.geturl()
    except urllib.error.HTTPError as exc:
        if exc.code == 405:
            req_get = urllib.request.Request(url, headers=_headers(), method="GET")
            with urllib.request.urlopen(req_get, timeout=TIMEOUT) as response:
                final_url = response.geturl()
        else:
            raise
    parsed = urllib.parse.urlparse(final_url)
    filename = urllib.parse.unquote(Path(parsed.path).name)
    match = VERSION_IN_NAME_RE.search(parsed.path)
    tag = match.group(1) if match else ""
    if not filename:
        return "", [], url
    return tag, [(filename, final_url)], final_url


def fetch_release(source: str, use_cache: bool = True) -> tuple[str, list[tuple[str, str]], str]:
    """Fetch (tag, [(asset_name, url), ...], release_url) for a normalized source spec."""
    cache = _read_cache() if use_cache else {}
    cached = cache.get(source)
    if cached and time.time() - float(cached.get("ts", 0)) < CACHE_TTL:
        return (
            str(cached.get("tag", "")),
            [(str(n), str(u)) for n, u in cached.get("assets", [])],
            str(cached.get("release_url", "")),
        )

    if source.startswith("github:"):
        tag, assets, rel_url = _assets_github(source[7:])
    elif source.startswith("gitlab:"):
        tag, assets, rel_url = _assets_gitlab(source[7:])
    elif source.startswith("codeberg:"):
        tag, assets, rel_url = _assets_codeberg(source[9:])
    elif source.startswith("redirect:"):
        tag, assets, rel_url = _assets_redirect(source[9:])
    else:
        return "", [], ""

    if use_cache and (tag or assets):
        cache = _read_cache()
        cache[source] = {
            "ts": time.time(),
            "tag": tag,
            "assets": assets,
            "release_url": rel_url,
        }
        _write_cache(cache)
    return tag, assets, rel_url


def _machine_arch_tokens(arch: str = "") -> tuple[tuple[str, ...], tuple[str, ...]]:
    raw = (arch or platform.machine() or "x86_64").lower()
    if raw in ("aarch64", "arm64"):
        return ("aarch64", "arm64"), ("x86_64", "amd64", "x64", "i386", "i686", "armv7", "armhf")
    return ("x86_64", "amd64", "x64"), ("aarch64", "arm64", "armv7", "armhf", "armel", "i386", "i686", "ppc64", "s390x", "riscv")


def pick_asset(
    assets: list[tuple[str, str]],
    pkg_format: str,
    arch: str = "",
    distro_id: str = "",
) -> tuple[str, str]:
    """Pick the best matching upstream asset for the requested package format and CPU arch."""
    pref_arch, skip_arch = _machine_arch_tokens(arch)
    distro_low = (distro_id or "").lower()

    def valid(name: str) -> bool:
        low = name.lower()
        if any(low.endswith(bad) for bad in (".sha256", ".sha512", ".sig", ".asc", ".zsync", ".blockmap")):
            return False
        if pkg_format == "rpm":
            return low.endswith(".rpm") and ".src." not in low and "debuginfo" not in low and "debugsource" not in low
        if pkg_format == "deb":
            return low.endswith(".deb") and not low.endswith(".ddeb") and "dbgsym" not in low
        if pkg_format == "pacman":
            return low.endswith((".pkg.tar.zst", ".pkg.tar.xz")) and "-debug-" not in low
        if pkg_format == "appimage":
            return low.endswith(".appimage")
        return False

    candidates = [(n, u) for n, u in assets if valid(n)]
    if not candidates:
        return "", ""

    # Filter out clearly incompatible CPU architectures unless nothing else exists.
    compatible = [
        (n, u) for n, u in candidates
        if not any(re.search(rf"(?:^|[._\-]){tok}(?:$|[._\-])", n.lower()) for tok in skip_arch)
    ]
    pool = compatible or []
    if not pool:
        return "", ""

    neutral_tokens = {
        "rpm": ("noarch",),
        "deb": ("all",),
        "pacman": ("any",),
        "appimage": (),
    }.get(pkg_format, ())

    def score(pair: tuple[str, str]) -> tuple:
        low = pair[0].lower()
        has_pref_arch = any(tok in low for tok in pref_arch)
        has_neutral = any(re.search(rf"(?:^|[._\-]){tok}(?:$|[._\-])", low) for tok in neutral_tokens)
        arch_rank = 0 if has_pref_arch else (1 if has_neutral else 2)

        distro_rank = 1
        if pkg_format == "rpm":
            if "fedora" in low or re.search(r"fc\d+", low):
                distro_rank = 0
            elif any(other in low for other in ("suse", "opensuse", "mageia", "el8", "el9", "rhel")):
                distro_rank = 2
        elif pkg_format == "deb" and distro_low:
            if distro_low in low:
                distro_rank = 0
            elif distro_low == "ubuntu" and "debian" in low:
                distro_rank = 2
            elif distro_low == "debian" and "ubuntu" in low:
                distro_rank = 2

        return (arch_rank, distro_rank, len(low), low)

    pool.sort(key=score)
    return pool[0]


# Backward compatibility helper
def _pick_rpm(assets: list[tuple[str, str]], arch: str) -> tuple[str, str]:
    return pick_asset(assets, "rpm", arch, "fedora")


def version_of_tag(tag: str) -> str:
    text = (tag or "").strip()
    # Strip leading prefixes like 'v', 'V', 'release-', 'desktop-v', etc.
    text = re.sub(r"^[a-zA-Z]+[-_]?[vV]?(?=\d)", "", text)
    return text.lstrip("vV")


def _clean_installed_version(installed: str) -> str:
    """Strip epoch ('1:') and distro revision ('-1.fc44', '-1ubuntu1') cleanly."""
    ver = (installed or "").strip()
    if ":" in ver:
        ver = ver.split(":", 1)[1]
    base = ver.split("-", 1)[0]
    # Strip Debian repack suffixes like +dfsg, ~beta if needed only via comparator
    return base


def _natural_parts(text: str) -> list:
    parts: list = []
    for chunk in re.split(r"([0-9]+)", text or ""):
        if not chunk:
            continue
        if chunk.isdigit():
            parts.append((0, int(chunk)))
        else:
            cleaned = re.sub(r"[^a-zA-Z0-9]+", "", chunk).lower()
            if cleaned:
                parts.append((1, cleaned))
    return parts


def newer(candidate: str, current: str, pkg_format: str = "rpm") -> bool:
    """Compare upstream candidate version against installed version for the active format."""
    cand = (candidate or "").strip()
    curr = (current or "").strip()
    if not cand or not curr or cand == curr:
        return False

    if pkg_format == "rpm":
        try:
            import libdnf5

            return libdnf5.rpm.rpmvercmp(cand, curr) > 0
        except Exception:
            pass
    elif pkg_format == "deb":
        try:
            import apt_pkg

            apt_pkg.init_system()
            return apt_pkg.version_compare(cand, curr) > 0
        except Exception:
            pass
        if shutil.which("dpkg"):
            try:
                proc = subprocess.run(
                    ["dpkg", "--compare-versions", cand, "gt", curr],
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    timeout=5,
                )
                return proc.returncode == 0
            except (OSError, subprocess.SubprocessError):
                pass
    elif pkg_format == "pacman":
        if shutil.which("vercmp"):
            try:
                proc = subprocess.run(
                    ["vercmp", cand, curr],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    timeout=5,
                )
                if proc.returncode == 0:
                    return int(proc.stdout.strip() or "0") > 0
            except (OSError, subprocess.SubprocessError, ValueError):
                pass

    return _natural_parts(cand) > _natural_parts(curr)


def _source_to_format(source_backend: str) -> str:
    return {
        "dnf": "rpm",
        "apt": "deb",
        "pacman": "pacman",
        "appimage": "appimage",
    }.get(source_backend, "")


def _check_aur_batch(pkgs: list[Package]) -> tuple[list[Upstream], set[str]]:
    """Query AUR RPC v5 in one batch request for foreign/local Arch packages."""
    if not pkgs:
        return [], set()
    found: list[Upstream] = []
    aur_known: set[str] = set()
    # Chunk into groups of 100 to keep URL lengths well below limits.
    for start in range(0, len(pkgs), 100):
        chunk = pkgs[start : start + 100]
        params = "&".join(f"arg[]={urllib.parse.quote(p.name, safe='')}" for p in chunk)
        try:
            data = _get_json(f"https://aur.archlinux.org/rpc/v5/info?{params}")
        except Exception:
            continue
        by_name = {p.name: p for p in chunk}
        for item in (data.get("results") or []) if isinstance(data, dict) else []:
            name = item.get("Name") or ""
            pkg = by_name.get(name)
            if pkg is None:
                continue
            aur_known.add(name)
            cand = item.get("Version") or ""
            installed = pkg.installed_version or pkg.version
            if cand and newer(cand, installed, "pacman"):
                found.append(
                    Upstream(
                        name=name,
                        source_backend="pacman",
                        installed_version=installed,
                        new_version=cand,
                        asset_url="",
                        asset_name=name,
                        release_url=f"https://aur.archlinux.org/packages/{urllib.parse.quote(name, safe='')}",
                        forge="AUR",
                        pkg_format="aur",
                        kind="aur",
                    )
                )
    return found, aur_known


class SideloadChecker:
    """Checks every out-of-supply-chain installed package against its upstream release page."""

    def __init__(
        self, user_map: dict | None = None, excludes: list[str] | None = None
    ) -> None:
        self.user_map = user_map or {}
        self.excludes = list(excludes or [])
        self.skipped: dict[str, str] = {}
        self._distro = distro_info()

    def _excluded(self, name: str) -> bool:
        return any(fnmatch.fnmatchcase(name, pattern) for pattern in self.excludes)

    def candidates(self, packages: list[Package]) -> list[Package]:
        """Installed packages that no active distro repository is looking after."""
        out: list[Package] = []
        for pkg in packages:
            if not pkg.installed:
                continue
            if pkg.source not in ("dnf", "apt", "pacman", "appimage"):
                continue
            if pkg.extra.get("local_installer"):
                continue
            is_sideload = bool(pkg.extra.get("sideloaded")) or pkg.origin in UNMANAGED_REPOS
            # Managed AppImages also live outside distro repos and can track upstream.
            if pkg.source == "appimage":
                is_sideload = True
            if not is_sideload:
                continue
            if pkg.name.lower().startswith(SKIP_PREFIXES):
                continue
            if self._excluded(pkg.name):
                self.skipped[pkg.name] = (
                    "Held back by excludepkgs in your configuration. Brim respects that."
                )
                continue
            out.append(pkg)
        return out

    def check(self, packages: list[Package]) -> list[Upstream]:
        found: list[Upstream] = []
        self.skipped.clear()

        cands = self.candidates(packages)
        if not cands:
            return found

        # On Arch, check AUR first in a single batch call for all foreign packages.
        pacman_cands = [p for p in cands if p.source == "pacman"]
        aur_known: set[str] = set()
        if pacman_cands:
            aur_updates, aur_known = _check_aur_batch(pacman_cands)
            found.extend(aur_updates)

        targets: list[tuple[Package, str]] = []
        for pkg in cands:
            if pkg.source == "pacman" and pkg.name in aur_known:
                continue
            source = resolve_source(pkg.name, pkg.url, self.user_map)
            if not source:
                self.skipped[pkg.name] = (
                    "No upstream project page recorded. Right-click it or open Settings to track releases."
                )
                continue
            targets.append((pkg, source))

        if not targets:
            return found

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(self._one, p, s): p for p, s in targets}
            for future in as_completed(futures, timeout=TIMEOUT + 15):
                pkg = futures[future]
                try:
                    result = future.result()
                except Exception as exc:
                    self.skipped[pkg.name] = str(exc)[:120]
                    continue
                if result:
                    found.append(result)
        return found

    def _one(self, pkg: Package, source: str) -> Upstream | None:
        pkg_format = _source_to_format(pkg.source)
        if not pkg_format:
            return None

        tag, assets, rel_url = fetch_release(source)
        if not tag and not assets:
            self.skipped[pkg.name] = f"No releases published at {source}"
            return None

        upstream_version = version_of_tag(tag)
        if not upstream_version and assets:
            m = VERSION_IN_NAME_RE.search(assets[0][0])
            if m:
                upstream_version = m.group(1)
        if not upstream_version:
            self.skipped[pkg.name] = f"Could not determine release version from {source}"
            return None

        installed = pkg.installed_version or pkg.version
        installed_base = _clean_installed_version(installed)

        # For AppImages whose version is a filename, extract numeric version when possible.
        if pkg.source == "appimage":
            m = VERSION_IN_NAME_RE.search(installed)
            if m:
                installed_base = m.group(1)

        if not newer(upstream_version, installed_base, pkg_format):
            return None

        asset_name, asset_url = pick_asset(
            assets,
            pkg_format,
            arch=pkg.arch or platform.machine(),
            distro_id=self._distro.id,
        )
        if not asset_url:
            ext_label = {
                "rpm": ".rpm",
                "deb": ".deb",
                "pacman": ".pkg.tar.zst",
                "appimage": ".AppImage",
            }.get(pkg_format, pkg_format)
            self.skipped[pkg.name] = (
                f"{tag or upstream_version} is newer, but that release ships no {ext_label} for "
                f"{pkg.arch or platform.machine()}"
            )
            return None

        forge = source.split(":", 1)[0]
        if forge == "redirect":
            forge = "upstream"
        return Upstream(
            name=pkg.name,
            source_backend=pkg.source,
            installed_version=installed,
            new_version=upstream_version,
            asset_url=asset_url,
            asset_name=asset_name,
            release_url=rel_url,
            forge=forge,
            pkg_format=pkg_format,
            kind="upstream",
        )


# ------------------------------------------------------------ local installers


def _read_rpm_meta(path: Path) -> dict[str, str]:
    if not shutil.which("rpm"):
        return {}
    try:
        proc = subprocess.run(
            [
                "rpm", "-qp", "--nosignature", "--queryformat",
                "%{NAME}\t%{EVR}\t%{ARCH}\t%{SUMMARY}\t%{URL}\t%{LICENSE}",
                "--", str(path),
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )
        if proc.returncode != 0:
            return {}
        parts = proc.stdout.split("\t")
        if len(parts) < 4:
            return {}
        return {
            "name": parts[0].strip(),
            "version": parts[1].strip(),
            "arch": parts[2].strip(),
            "summary": parts[3].strip(),
            "url": "" if len(parts) < 5 or parts[4].strip() == "(none)" else parts[4].strip(),
            "license": "" if len(parts) < 6 or parts[5].strip() == "(none)" else parts[5].strip(),
        }
    except (OSError, subprocess.SubprocessError):
        return {}


def _read_deb_meta(path: Path) -> dict[str, str]:
    if not shutil.which("dpkg-deb"):
        return {}
    try:
        proc = subprocess.run(
            [
                "dpkg-deb", "-f", "--", str(path),
                "Package", "Version", "Architecture", "Homepage", "Description",
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )
        if proc.returncode != 0:
            return {}
        fields: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if not line or line[0].isspace():
                continue
            key, sep, val = line.partition(":")
            if sep:
                fields[key.strip().lower()] = val.strip()
        return {
            "name": fields.get("package", ""),
            "version": fields.get("version", ""),
            "arch": fields.get("architecture", ""),
            "summary": fields.get("description", ""),
            "url": fields.get("homepage", ""),
        }
    except (OSError, subprocess.SubprocessError):
        return {}


def _read_pacman_meta(path: Path) -> dict[str, str]:
    fields: dict[str, str] = {}
    if shutil.which("pacman"):
        try:
            proc = subprocess.run(
                ["pacman", "-Qpi", "--color", "never", "--", str(path)],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                env=dict(os.environ, LC_ALL="C"),
                timeout=10,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    key, sep, val = line.partition(":")
                    if sep:
                        fields[key.strip().lower()] = val.strip()
                if fields.get("name"):
                    return {
                        "name": fields.get("name", ""),
                        "version": fields.get("version", ""),
                        "arch": fields.get("architecture", ""),
                        "summary": fields.get("description", ""),
                        "url": "" if fields.get("url") == "None" else fields.get("url", ""),
                        "license": fields.get("licenses", ""),
                    }
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        with tarfile.open(path, "r:*") as tf:
            member = tf.getmember(".PKGINFO")
            raw = tf.extractfile(member)
            if raw:
                for line in raw.read().decode("utf-8", errors="replace").splitlines():
                    if "=" in line and not line.startswith("#"):
                        k, _, v = line.partition("=")
                        fields.setdefault(k.strip(), v.strip())
                return {
                    "name": fields.get("pkgname", ""),
                    "version": fields.get("pkgver", ""),
                    "arch": fields.get("arch", ""),
                    "summary": fields.get("pkgdesc", ""),
                    "url": fields.get("url", ""),
                    "license": fields.get("license", ""),
                }
    except Exception:
        pass
    return {}


def _guess_appimage_meta(path: Path) -> dict[str, str]:
    stem = path.stem
    m = VERSION_IN_NAME_RE.search(stem)
    ver = m.group(1) if m else "local AppImage"
    name = re.split(r"[-_](?:v?\d|x86_64|amd64|arm64|aarch64|linux)", stem, maxsplit=1, flags=re.I)[0]
    name = name.replace("_", " ").replace("-", " ").strip() or stem
    return {
        "name": name,
        "version": ver,
        "arch": platform.machine(),
        "summary": f"Downloaded AppImage ({path.name})",
        "url": "",
    }


def scan_local_installers(
    native_family: str | None,
    installed_packages: list[Package],
    dirs: list[Path] | None = None,
    max_files: int = 50,
) -> list[Package]:
    """Detect downloaded .rpm/.deb/.pkg.tar.*/.AppImage files ready to install or update."""
    scan_dirs = dirs if dirs is not None else [Path.home() / "Downloads"]
    installed_by_key: dict[tuple[str, str], Package] = {}
    installed_appimage_names: set[str] = set()
    for pkg in installed_packages:
        if not pkg.installed:
            continue
        installed_by_key[(pkg.source, pkg.name.lower())] = pkg
        if pkg.source == "appimage":
            path_str = str(pkg.extra.get("path", ""))
            if path_str:
                installed_appimage_names.add(Path(path_str).name.lower())

    out: list[Package] = []
    seen_paths: set[Path] = set()
    checked = 0

    for folder in scan_dirs:
        if not folder.is_dir():
            continue
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue

        for entry in entries:
            if checked >= max_files:
                break
            if not entry.is_file():
                continue
            low = entry.name.lower()
            target_backend = ""
            pkg_format = ""
            if native_family == "dnf" and low.endswith(".rpm") and not low.endswith(".src.rpm"):
                target_backend, pkg_format = "dnf", "rpm"
            elif native_family == "apt" and low.endswith(".deb"):
                target_backend, pkg_format = "apt", "deb"
            elif native_family == "pacman" and low.endswith((".pkg.tar.zst", ".pkg.tar.xz", ".pkg.tar.gz")):
                target_backend, pkg_format = "pacman", "pacman"
            elif low.endswith(".appimage"):
                target_backend, pkg_format = "appimage", "appimage"
            else:
                continue

            try:
                resolved = entry.resolve()
                size = entry.stat().st_size
            except OSError:
                continue
            if resolved in seen_paths or size <= 0:
                continue
            seen_paths.add(resolved)
            checked += 1

            if pkg_format == "appimage" and entry.name.lower() in installed_appimage_names:
                continue

            if pkg_format == "rpm":
                meta = _read_rpm_meta(entry)
            elif pkg_format == "deb":
                meta = _read_deb_meta(entry)
            elif pkg_format == "pacman":
                meta = _read_pacman_meta(entry)
            else:
                meta = _guess_appimage_meta(entry)

            name = meta.get("name") or entry.stem
            version = meta.get("version") or "local file"
            existing = installed_by_key.get((target_backend, name.lower()))

            state = State.AVAILABLE
            installed_ver = ""
            if existing is not None:
                cur_ver = existing.installed_version or existing.version
                if pkg_format != "appimage" and newer(
                    _clean_installed_version(version),
                    _clean_installed_version(cur_ver),
                    pkg_format,
                ):
                    state = State.UPGRADABLE
                    installed_ver = cur_ver
                else:
                    # Same or older installer already installed on the system.
                    continue

            ext_tag = {
                "rpm": ".rpm",
                "deb": ".deb",
                "pacman": ".pkg",
                "appimage": ".AppImage",
            }[pkg_format]

            out.append(
                Package(
                    key=f"local-file::{resolved}",
                    name=name,
                    version=version,
                    installed_version=installed_ver,
                    summary=meta.get("summary") or f"Local installer file ({entry.name})",
                    source=target_backend,
                    origin=f"Downloads ({ext_tag})",
                    state=state,
                    arch=meta.get("arch", ""),
                    size=size,
                    license=meta.get("license", ""),
                    url=meta.get("url", ""),
                    description=(
                        f"Downloaded installer detected on disk at {resolved}.\n\n"
                        f"{meta.get('summary', '')}"
                    ).strip(),
                    extra={
                        "sideloaded": True,
                        "local_installer": True,
                        "local_file": str(resolved),
                        "pkg_format": pkg_format,
                        "path": str(resolved),
                    },
                )
            )
    return out
