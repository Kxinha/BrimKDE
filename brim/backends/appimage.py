"""AppImage backend, fed by the public AppImageHub catalog.

Catalog metadata is cached on disk for a day. Installing resolves the real
asset URL from the upstream GitHub release, drops the file in ~/Applications,
marks it executable and writes a desktop entry so it shows up in the launcher.
"""

from __future__ import annotations

import json
import os
import platform
import re
import time
import urllib.request
from pathlib import Path

from ..core.launcher import desktop_exec_path
from .base import Backend, Package, Source, State

FEED = "https://appimage.github.io/feed.json"
UA = {"User-Agent": "Brim (Linux package manager)"}
TIMEOUT = 20
CACHE_TTL = 86400

APPS_DIR = Path.home() / "Applications"
LOCAL_BIN_DIR = Path.home() / ".local/bin"
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
DESKTOP_DIR = DATA_HOME / "applications"
STATE_DIR = DATA_HOME / "brim"
MANIFEST = STATE_DIR / "appimages.json"
CACHE = STATE_DIR / "appimage-feed.json"
VERSION_RE = re.compile(r"(?:^|[_\-/v])(\d+\.\d+(?:\.\d+)*)", re.I)


def _slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "-", name).strip("-").lower()


def _github_from_url(url: str) -> str:
    """Pull owner/repo out of any github.com URL, releases page included."""
    m = re.search(r"github\.com/([^/\s]+)/([^/\s#?]+)", url or "")
    if not m:
        return ""
    owner, repo = m.group(1), m.group(2)
    return f"{owner}/{repo.removesuffix('.git')}"


class AppImageBackend(Backend):
    id = "appimage"
    label = "AppImage"
    icon = "application-x-executable"
    needs_root = False

    def __init__(self) -> None:
        self._catalog: list[dict] = []

    def _load_catalog(self) -> list[dict]:
        if self._catalog:
            return self._catalog
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if CACHE.exists() and time.time() - CACHE.stat().st_mtime < CACHE_TTL:
            try:
                self._catalog = json.loads(CACHE.read_text()).get("items", [])
                return self._catalog
            except Exception:
                pass
        try:
            req = urllib.request.Request(FEED, headers=UA)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                raw = r.read()
            CACHE.write_bytes(raw)
            self._catalog = json.loads(raw).get("items", [])
        except Exception:
            self._catalog = []
        return self._catalog

    @staticmethod
    def _manifest() -> dict:
        try:
            return json.loads(MANIFEST.read_text())
        except Exception:
            return {}

    def load(self) -> list[Package]:
        """Load Brim-managed AppImages plus unmanaged .AppImage files in ~/Applications and ~/.local/bin."""
        man = self._manifest()
        out: list[Package] = []
        tracked_paths: set[Path] = set()
        for key, rec in man.items():
            path = Path(rec.get("path", ""))
            if not path.exists():
                continue
            try:
                resolved = path.resolve()
                size = path.stat().st_size
            except OSError:
                continue
            tracked_paths.add(resolved)
            out.append(
                Package(
                    key=key,
                    name=rec.get("name", key),
                    version=rec.get("version", "installed"),
                    installed_version=rec.get("version", "installed"),
                    summary=rec.get("summary", "AppImage"),
                    source=self.id,
                    origin=rec.get("origin", "appimage"),
                    state=State.INSTALLED,
                    size=size,
                    url=rec.get("url", ""),
                    extra={"path": str(path), "sideloaded": True},
                )
            )

        # Detect unmanaged AppImages placed in ~/Applications or ~/.local/bin by hand.
        for folder in (APPS_DIR, LOCAL_BIN_DIR):
            if not folder.is_dir():
                continue
            try:
                entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for entry in entries:
                if not entry.is_file() or not entry.name.lower().endswith(".appimage"):
                    continue
                if entry.name.lower().startswith("brim-"):
                    continue
                try:
                    resolved = entry.resolve()
                    size = entry.stat().st_size
                except OSError:
                    continue
                if resolved in tracked_paths or size <= 0:
                    continue
                tracked_paths.add(resolved)
                stem = entry.stem
                m = VERSION_RE.search(stem)
                ver = m.group(1) if m else entry.name
                pretty = re.split(
                    r"[-_](?:v?\d|x86_64|amd64|arm64|aarch64|linux)",
                    stem,
                    maxsplit=1,
                    flags=re.I,
                )[0]
                pretty = pretty.replace("_", " ").replace("-", " ").strip() or stem
                key = f"unmanaged-{_slug(entry.stem)}"
                out.append(
                    Package(
                        key=key,
                        name=pretty,
                        version=ver,
                        installed_version=ver,
                        summary=f"Standalone AppImage detected in {folder.name}/ ({entry.name})",
                        source=self.id,
                        origin="unmanaged AppImage",
                        state=State.INSTALLED,
                        size=size,
                        extra={
                            "path": str(resolved),
                            "sideloaded": True,
                            "unmanaged_appimage": True,
                        },
                    )
                )
        return out

    def search_remote(self, query: str) -> list[Package]:
        if len(query) < 2:
            return []
        q = query.lower()
        man = self._manifest()
        out: list[Package] = []
        for item in self._load_catalog():
            name = item.get("name") or ""
            desc = (item.get("description") or "").strip()
            in_name = q in name.lower()
            if not in_name and q not in desc.lower():
                continue
            key = _slug(name)
            gh, dl = "", ""
            for link in item.get("links") or []:
                kind = (link.get("type") or "").lower()
                if kind == "github" and not gh:
                    gh = link.get("url") or ""
                elif kind in ("download", "install") and not dl:
                    dl = link.get("url") or ""
            if not gh and dl:
                gh = _github_from_url(dl)
            out.append(
                Package(
                    key=key,
                    name=name,
                    version="latest release",
                    summary=desc[:160] or "AppImage",
                    source=self.id,
                    origin="AppImageHub",
                    state=State.INSTALLED if key in man else State.AVAILABLE,
                    description=desc,
                    license=item.get("license") or "",
                    url=f"https://github.com/{gh}" if gh else "",
                    extra={
                        "github": gh,
                        "download": dl,
                        "catalog_name": name,
                        "installable": bool(gh),
                    },
                )
            )
            if len(out) >= 60:
                break
        def rank(p: Package) -> tuple:
            low = p.name.lower()
            return (
                0 if low == q else 1 if low.startswith(q) else 2 if q in low else 3,
                0 if p.extra.get("installable") else 1,
                low,
            )

        out.sort(key=rank)
        return out

    def sources(self) -> list[Source]:
        return [
            Source(
                key="appimagehub",
                name="AppImageHub catalog",
                backend=self.id,
                enabled=True,
                description=f"{len(self._load_catalog())} apps, community maintained",
                url=FEED,
                toggleable=False,
            )
        ]

    def set_source_enabled(self, key: str, enabled: bool) -> list[str]:
        raise NotImplementedError("The AppImage catalog cannot be disabled")

    def resolve_download(self, pkg: Package) -> tuple[str, str]:
        """Return (url, filename) for the newest AppImage asset upstream."""
        gh = pkg.extra.get("github") or ""
        if not gh:
            raise RuntimeError(
                f"{pkg.name} has no automatic download source in the catalog. "
                "Open its page and grab the AppImage by hand."
            )
        # Monorepos often ship the AppImage a few releases back, so walk the
        # recent list instead of trusting /releases/latest alone. Fall back to
        # the zero-rate-limit web release resolver when GitHub API is throttled.
        api = f"https://api.github.com/repos/{gh}/releases?per_page=15"
        releases = []
        try:
            req = urllib.request.Request(api, headers=UA)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                releases = json.load(r)
            if isinstance(releases, dict):
                releases = [releases]
        except Exception:
            releases = []

        machine = platform.machine().lower()
        if machine in ("aarch64", "arm64"):
            arch_pref = ("aarch64", "arm64")
            arch_skip = ("x86_64", "amd64", "i386", "i686", "armv7")
        else:
            arch_pref = ("x86_64", "amd64")
            arch_skip = ("arm", "aarch64", "i386", "i686")
        for rel in releases:
            if rel.get("draft"):
                continue
            assets = [
                a
                for a in rel.get("assets", [])
                if a.get("name", "").lower().endswith(".appimage")
                and not any(bad in a.get("name", "").lower() for bad in arch_skip)
            ]
            if not assets:
                continue
            assets.sort(
                key=lambda a: (
                    0 if any(x in a["name"].lower() for x in arch_pref) else 1,
                    -a.get("size", 0),
                )
            )
            best = assets[0]
            return best["browser_download_url"], best["name"]

        # Zero-rate-limit fallback via github.com/owner/repo/releases/latest
        from ..core.sideload import _assets_github_web, pick_asset

        _tag, web_assets, _url = _assets_github_web(gh)
        name, url = pick_asset(web_assets, "appimage", machine)
        if url:
            return url, name

        raise RuntimeError(
            f"No {machine} AppImage found in recent releases of {gh}"
        )

    def record_install(self, pkg: Package, path: Path, version: str) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        man = self._manifest()
        man[pkg.key] = {
            "name": pkg.name,
            "summary": pkg.summary,
            "version": version,
            "path": str(path),
            "origin": "AppImageHub",
            "url": pkg.url,
        }
        MANIFEST.write_text(json.dumps(man, indent=2))

    def forget(self, key: str) -> None:
        man = self._manifest()
        man.pop(key, None)
        MANIFEST.write_text(json.dumps(man, indent=2))

    def desktop_entry(self, pkg: Package, path: Path) -> Path:
        DESKTOP_DIR.mkdir(parents=True, exist_ok=True)
        dest = DESKTOP_DIR / f"brim-{pkg.key}.desktop"
        exec_target = desktop_exec_path(str(path))
        dest.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={pkg.name}\n"
            f"Comment={pkg.summary[:120]}\n"
            f'Exec="{exec_target}" %U\n'
            "Icon=application-x-executable\n"
            "Terminal=false\n"
            "Categories=Utility;\n"
            "X-Brim-Managed=true\n"
        )
        os.chmod(dest, 0o644)
        return dest

    def installed_files(self, pkg: Package) -> list[str]:
        path = pkg.extra.get("path", "")
        files = [path] if path else []
        entry = DESKTOP_DIR / f"brim-{pkg.key}.desktop"
        if entry.exists():
            files.append(str(entry))
        return files

    def install_cmd(self, pkgs: list[Package]) -> list[str]:
        """Handled natively by the transaction runner, not through a shell."""
        raise NotImplementedError("AppImage installs run in process")

    def remove_cmd(self, pkgs: list[Package]) -> list[str]:
        raise NotImplementedError("AppImage removals run in process")

    def upgrade_cmd(self, pkgs: list[Package]) -> list[str]:
        raise NotImplementedError("AppImage upgrades run in process")
