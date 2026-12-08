"""Update Brim from the project release matching its installation method."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from .launcher import AUTOSTART, USER_BIN, USER_DESKTOP, desktop_exec_path
from .platform import native_backend
from ..version import (
    GITHUB_API,
    GITHUB_REPO,
    GITLAB_REPO,
    __version__,
    is_newer,
)

ROOT = Path(__file__).resolve().parent.parent.parent
UA = {"User-Agent": f"Brim/{__version__}"}
TIMEOUT = 20

KIND_RPM = "rpm"
KIND_DEB = "deb"
KIND_PACMAN = "pacman"
KIND_APPIMAGE = "appimage"
KIND_GIT = "git"
KIND_UNKNOWN = "unknown"


@dataclass
class Release:
    version: str
    notes: str
    host: str
    url: str
    deb_url: str = ""
    deb_name: str = ""
    pacman_url: str = ""
    pacman_name: str = ""
    rpm_url: str = ""
    rpm_name: str = ""
    appimage_url: str = ""
    appimage_name: str = ""


def _get_json(url: str) -> object:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return json.load(response)


def _git(*args: str, cwd: Path = ROOT, timeout: int = 60) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout
        )
        return proc.returncode, (proc.stdout + proc.stderr).strip()
    except Exception as exc:
        return 1, str(exc)


def appimage_path() -> Path | None:
    """Set by the AppImage runtime when Brim runs from a bundle."""
    value = os.environ.get("APPIMAGE")
    return Path(value) if value and Path(value).exists() else None


def install_kind() -> str:
    if appimage_path():
        return KIND_APPIMAGE
    if (ROOT / ".git").exists():
        return KIND_GIT
    path = str(Path(__file__).resolve())
    manager = native_backend()
    queries = {
        "dnf": (KIND_RPM, ["rpm", "-qf", "--queryformat", "%{NAME}", path]),
        "apt": (KIND_DEB, ["dpkg-query", "--search", path]),
        "pacman": (KIND_PACMAN, ["pacman", "-Qqo", path]),
    }
    if manager in queries:
        kind, cmd = queries[manager]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return KIND_UNKNOWN
        owner = proc.stdout.strip().split(":", 1)[0]
        if proc.returncode == 0 and owner == "brim":
            return kind
    return KIND_UNKNOWN


def install_kind_label() -> str:
    return {
        KIND_RPM: "installed as an RPM package",
        KIND_DEB: "installed as a DEB package",
        KIND_PACMAN: "installed as a pacman package",
        KIND_APPIMAGE: "running from an AppImage",
        KIND_GIT: "running from a git checkout",
        KIND_UNKNOWN: "running from a plain directory",
    }[install_kind()]


def current_describe() -> str:
    if (ROOT / ".git").exists():
        code, out = _git("describe", "--tags", "--always", "--dirty")
        if code == 0 and out:
            return f"{__version__} ({out})"
    return __version__


def _pick_assets(names_urls: list[tuple[str, str]], release: Release) -> None:
    for name, url in names_urls:
        if not re.fullmatch(r"[A-Za-z0-9._+-]+", name):
            continue
        if name.startswith("brim-") and name.endswith(".noarch.rpm"):
            release.rpm_url, release.rpm_name = url, name
        elif name.startswith("brim_") and name.endswith("_all.deb"):
            release.deb_url, release.deb_name = url, name
        elif name.startswith("brim-") and name.endswith("-any.pkg.tar.zst"):
            release.pacman_url, release.pacman_name = url, name
        elif name.startswith("Brim-") and name.endswith(f"-{platform.machine()}.AppImage"):
            release.appimage_url, release.appimage_name = url, name


def fetch_github() -> Release | None:
    try:
        data = _get_json(f"{GITHUB_API}/repos/{GITHUB_REPO}/releases/latest")
        if isinstance(data, dict) and data.get("tag_name"):
            release = Release(
                version=data["tag_name"],
                notes=(data.get("body") or "").strip(),
                host="GitHub",
                url=data.get("html_url", ""),
            )
            _pick_assets(
                [(a.get("name", ""), a.get("browser_download_url", "")) for a in data.get("assets", [])],
                release,
            )
            return release
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 429):
            raise
    except Exception:
        pass

    # Fallback without API rate limits: follow /releases/latest + expanded_assets.
    from .sideload import _assets_github_web

    tag, assets, rel_url = _assets_github_web(GITHUB_REPO)
    if not tag:
        return None
    release = Release(
        version=tag,
        notes="",
        host="GitHub",
        url=rel_url,
    )
    _pick_assets(assets, release)
    return release


def fetch_gitlab() -> Release | None:
    import urllib.parse

    encoded = urllib.parse.quote(GITLAB_REPO, safe="")
    data = _get_json(f"https://gitlab.com/api/v4/projects/{encoded}/releases")
    if not isinstance(data, list) or not data:
        return None
    entry = data[0]
    tag = entry.get("tag_name") or ""
    if not tag:
        return None
    release = Release(
        version=tag,
        notes=(entry.get("description") or "").strip(),
        host="GitLab",
        url=(entry.get("_links") or {}).get("self") or f"https://gitlab.com/{GITLAB_REPO}/-/releases",
    )
    links = (entry.get("assets") or {}).get("links") or []
    _pick_assets(
        [(l.get("name", ""), l.get("direct_asset_url") or l.get("url", "")) for l in links],
        release,
    )
    return release


def latest_release() -> tuple[Release | None, str]:
    errors: list[str] = []
    for name, fn in (("GitHub", fetch_github), ("GitLab", fetch_gitlab)):
        try:
            release = fn()
            if release and release.version:
                return release, ""
        except urllib.error.HTTPError as exc:
            errors.append(f"{name}: HTTP {exc.code}")
        except Exception as exc:
            errors.append(f"{name}: {str(exc)[:80]}")
    return None, "; ".join(errors) or "No releases published yet"


class UpdateCheck(QThread):
    """Reports whether a newer release exists, without touching anything."""

    result = Signal(bool, object, str)

    def run(self) -> None:
        kind = install_kind()
        if kind == KIND_GIT:
            ok, behind, message = self._check_git()
            if ok and behind:
                release = Release(
                    version=f"{behind} new commit{'s' if behind > 1 else ''}",
                    notes=message,
                    host="git",
                    url="",
                )
                self.result.emit(True, release, "")
                return
            self.result.emit(ok, None, message)
            return

        release, error = latest_release()
        if release is None:
            self.result.emit(False, None, error or "Could not reach GitHub")
            return
        if is_newer(release.version):
            self.result.emit(True, release, "")
        else:
            self.result.emit(True, None, f"Brim {__version__} is the latest release")

    @staticmethod
    def _check_git() -> tuple[bool, int, str]:
        code, remotes = _git("remote")
        if code != 0 or not remotes.strip():
            return False, 0, "No git remote configured"
        code, out = _git("fetch", "--quiet", timeout=90)
        if code != 0:
            return False, 0, f"Fetch failed: {out[:160]}"
        code, branch = _git("rev-parse", "--abbrev-ref", "HEAD")
        if code != 0:
            return False, 0, "Could not read the current branch"
        code, out = _git("rev-list", "--count", f"HEAD..origin/{branch}")
        if code != 0:
            return False, 0, f"No upstream branch for {branch}"
        behind = int(out.strip() or "0")
        if not behind:
            return True, 0, "Brim is up to date"
        _, log = _git("log", "--oneline", f"HEAD..origin/{branch}", "-6")
        return True, behind, log


class UpdateApply(QThread):
    """Applies an update the right way for how Brim was installed."""

    line = Signal(str)
    finished_ok = Signal(bool, str)

    def __init__(self, release: Release | None = None, parent=None) -> None:
        super().__init__(parent)
        self.release = release

    def run(self) -> None:
        kind = install_kind()
        try:
            if kind == KIND_GIT:
                self._apply_git()
            elif kind == KIND_APPIMAGE:
                self._apply_appimage()
            elif kind in (KIND_RPM, KIND_DEB, KIND_PACMAN):
                self._apply_package(kind)
            else:
                self.finished_ok.emit(
                    False,
                    "Brim is running from a plain directory. Reinstall it with the "
                    "native package, the AppImage or a git clone to get automatic updates.",
                )
        except Exception as exc:
            self.line.emit(f"error: {exc}")
            self.finished_ok.emit(False, str(exc)[:200])

    def _download(self, url: str, dest: Path) -> None:
        self.line.emit(f"Downloading {url}")
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=120) as response:
            size = int(response.headers.get("Content-Length") or 0)
            done = mark = 0
            with open(dest, "wb") as handle:
                while True:
                    chunk = response.read(262144)
                    if not chunk:
                        break
                    handle.write(chunk)
                    done += len(chunk)
                    if size:
                        pct = int(done / size * 100)
                        if pct >= mark + 20:
                            mark = pct
                            self.line.emit(f"  {pct}%")
        self.line.emit(f"Saved {dest}")

    def _apply_git(self) -> None:
        code, dirty = _git("status", "--porcelain")
        if code == 0 and dirty.strip():
            self.finished_ok.emit(
                False, "Local changes present. Commit or stash them first."
            )
            return
        self.line.emit("Fast forwarding the checkout")
        code, out = _git("pull", "--ff-only", timeout=120)
        for raw in out.splitlines():
            if raw.strip():
                self.line.emit(raw)
        if code != 0:
            self.finished_ok.emit(False, "Pull failed, see the log above")
            return
        self.finished_ok.emit(True, f"Updated to {current_describe()}. Restart Brim.")

    def _apply_appimage(self) -> None:
        current = appimage_path()
        if not self.release or not self.release.appimage_url:
            self.finished_ok.emit(False, "That release has no AppImage attached.")
            return

        # The file name carries the version, so keeping the old name would
        # leave a 1.0.0 file holding 1.0.1. Land it under the new name and
        # repoint everything that referred to the old one.
        new_name = self.release.appimage_name or current.name
        target = current.parent / new_name
        with tempfile.TemporaryDirectory(prefix=".brim-", dir=target.parent) as temp:
            staged = Path(temp) / new_name
            self._download(self.release.appimage_url, staged)
            os.chmod(staged, 0o755)
            staged.replace(target)
            self._repoint(current, target)

        if current != target and current.exists():
            current.unlink()
            self.line.emit(f"Removed {current.name}")

        self.line.emit(f"Installed {target}")
        self.finished_ok.emit(
            True, f"Updated to {self.release.version}. Restart Brim to run it."
        )

    def _repoint(self, old: Path, new: Path) -> None:
        """Update links before retiring the old image; failures leave it runnable."""
        if old == new:
            return
        if USER_BIN.is_symlink() and USER_BIN.resolve() == old.resolve():
            with tempfile.TemporaryDirectory(dir=USER_BIN.parent) as temp:
                link = Path(temp) / "brim"
                link.symlink_to(new)
                link.replace(USER_BIN)
        for entry in (USER_DESKTOP, AUTOSTART):
            if entry.exists():
                content = entry.read_text()
                old_token = '"' + desktop_exec_path(str(old)) + '"'
                new_token = '"' + desktop_exec_path(str(new)) + '"'
                updated = content.replace(f"Exec={old_token}", f"Exec={new_token}")
                # Older entries had an unquoted executable path.
                if updated == content:
                    updated = content.replace(f"Exec={old}", f"Exec={new_token}")
                if updated != content:
                    with tempfile.TemporaryDirectory(dir=entry.parent) as temp:
                        replacement = Path(temp) / "brim.desktop"
                        replacement.write_text(updated)
                        replacement.chmod(entry.stat().st_mode & 0o777)
                        replacement.replace(entry)

    def _apply_package(self, kind: str) -> None:
        url = getattr(self.release, f"{kind}_url", "")
        if not url:
            self.finished_ok.emit(False, f"That release has no {kind} package attached.")
            return
        commands = {
            KIND_RPM: ["dnf5", "install", "-y"],
            KIND_DEB: [
                "apt-get", "install", "-y",
                "-o", "Dpkg::Options::=--force-confdef",
                "-o", "Dpkg::Options::=--force-confold",
            ],
            KIND_PACMAN: ["pacman", "-U", "--noconfirm"],
        }
        with tempfile.TemporaryDirectory(prefix="brim-update-") as temp:
            # Make the staging dir traversable so APT's _apt sandbox user can read the .deb.
            os.chmod(temp, 0o755)
            package = Path(temp) / getattr(self.release, f"{kind}_name")
            self._download(url, package)
            os.chmod(package, 0o644)
            self._install_package(commands[kind], package)

    def _install_package(self, command: list[str], package: Path) -> None:
        cmd = [*command, str(package)]
        if os.geteuid() != 0:
            if not shutil.which("pkexec"):
                self.line.emit("pkexec not found, cannot escalate")
                self.finished_ok.emit(False, "pkexec not found")
                return
            cmd = ["pkexec", *cmd]
        self.line.emit(f"$ {' '.join(cmd)}")
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=dict(os.environ, LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive"),
        )
        assert proc.stdout is not None
        for raw in proc.stdout:
            if raw.strip():
                self.line.emit(raw.rstrip())
        code = proc.wait()
        if code == 0:
            self.finished_ok.emit(
                True, f"Updated to {self.release.version}. Restart Brim."
            )
        elif code == 126:
            self.finished_ok.emit(False, "Authorization dismissed")
        else:
            self.finished_ok.emit(False, f"{command[0]} exited with status {code}")
