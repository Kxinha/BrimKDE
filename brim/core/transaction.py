"""Runs install, remove and upgrade work off the UI thread.

System package operations go through pkexec and stream the native manager's
output. Flatpak user installs and AppImage downloads run directly.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ..backends.appimage import APPS_DIR, DESKTOP_DIR, AppImageBackend, _slug
from ..backends.base import Backend, Package, State

UA = {"User-Agent": "Brim (Linux package manager)"}


class Action:
    INSTALL = "install"
    REMOVE = "remove"
    UPGRADE = "upgrade"


class TransactionRunner(QThread):
    """One run covers one action across however many backends are involved."""

    line = Signal(str)
    step = Signal(str)
    progress = Signal(int)
    finished_ok = Signal(bool, str)

    def __init__(
        self,
        action: str,
        packages: list[Package],
        backends: dict[str, Backend],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.action = action
        self.packages = packages
        self.backends = backends
        self._proc: subprocess.Popen | None = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def run(self) -> None:
        groups: dict[str, list[Package]] = {}
        for p in self.packages:
            groups.setdefault(p.source, []).append(p)

        failures: list[str] = []
        total = len(groups)

        for index, (source, pkgs) in enumerate(groups.items(), start=1):
            if self._cancelled:
                failures.append("cancelled")
                break
            backend = self.backends.get(source)
            if backend is None:
                failures.append(f"{source}: backend not loaded")
                continue

            names = ", ".join(p.name for p in pkgs[:4])
            if len(pkgs) > 4:
                names += f" and {len(pkgs) - 4} more"
            self.step.emit(f"{self.action.title()} via {backend.label}: {names}")

            try:
                if any(p.extra.get("local_file") for p in pkgs) and self.action in (
                    Action.INSTALL,
                    Action.UPGRADE,
                ):
                    ok = self._run_local_packages(backend, pkgs)
                elif source == "upstream":
                    ok = self._run_upstream(backend, pkgs)
                elif source == "appimage":
                    if self.action == Action.UPGRADE and any(p.extra.get("sideload") for p in pkgs):
                        ok = self._run_sideload(backend, pkgs)
                    else:
                        ok = self._run_appimage(backend, pkgs)
                elif source == "aur":
                    ok = self._run_aur(backend, pkgs)
                elif self.action == Action.UPGRADE and any(
                    p.extra.get("sideload") for p in pkgs
                ):
                    ok = self._run_sideload(backend, pkgs)
                else:
                    ok = self._run_command(backend, pkgs)
            except Exception as exc:
                self.line.emit(f"error: {exc}")
                ok = False

            if not ok:
                failures.append(backend.label)
            self.progress.emit(int(index / total * 100))

        if failures:
            self.finished_ok.emit(False, "Failed: " + ", ".join(failures))
        else:
            self.finished_ok.emit(True, f"{self.action.title()} finished")

    def _build(self, backend: Backend, pkgs: list[Package]) -> list[str]:
        if self.action == Action.INSTALL:
            return backend.install_cmd(pkgs)
        if self.action == Action.REMOVE:
            return backend.remove_cmd(pkgs)
        return backend.upgrade_cmd(pkgs)

    def _run_command(self, backend: Backend, pkgs: list[Package]) -> bool:
        cmd = self._build(backend, pkgs)
        if backend.needs_root and os.geteuid() != 0:
            if not shutil.which("pkexec"):
                self.line.emit("pkexec not found, cannot escalate")
                return False
            cmd = ["pkexec", *cmd]

        self.line.emit(f"$ {' '.join(cmd)}")
        env = dict(
            os.environ,
            LC_ALL="C.UTF-8",
            DNF5_FORCE_INTERACTIVE="0",
            DEBIAN_FRONTEND="noninteractive",
        )
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
        assert self._proc.stdout is not None
        for raw in self._proc.stdout:
            if self._cancelled:
                break
            text = raw.rstrip()
            if text:
                self.line.emit(text)
        code = self._proc.wait()
        if code == 126:
            self.line.emit("Authorization dismissed")
        elif code != 0:
            self.line.emit(f"exited with status {code}")
        return code == 0

    def _install_verified_files(self, fmt: str, files: list[Path]) -> bool:
        """Install downloaded or local package files with verification per format."""
        if not files:
            return True
        if fmt == "rpm":
            dnf = self.backends.get("dnf")
            verified: list[str] = []
            ok = True
            for target in files:
                if dnf is not None and hasattr(dnf, "verify_local_rpm"):
                    self.line.emit(f"  verifying {target.name} with libdnf5")
                    preview = dnf.verify_local_rpm(str(target))
                    if preview.problems:
                        for problem in preview.problems:
                            self.line.emit(f"  REFUSED: {problem}")
                        self.line.emit("  Skipping this package. Nothing was installed for it.")
                        ok = False
                        continue
                    changes = preview.install + preview.upgrade
                    if changes:
                        self.line.emit(
                            "  clean: " + ", ".join(f"{i.name} {i.version}" for i in changes[:6])
                        )
                verified.append(str(target))
            if not verified:
                return False
            cmd = ["dnf5", "install", "-y", *verified]
            if os.geteuid() != 0:
                if not shutil.which("pkexec"):
                    self.line.emit("pkexec not found, cannot escalate")
                    return False
                cmd = ["pkexec", *cmd]
            return self._stream(cmd) and ok

        if fmt == "deb":
            apt = self.backends.get("apt")
            verified_paths: list[Path] = []
            ok = True
            for target in files:
                if apt is not None and hasattr(apt, "verify_local_deb"):
                    self.line.emit(f"  verifying {target.name} with apt-get --simulate")
                    preview = apt.verify_local_deb(str(target))
                    if preview.problems:
                        for problem in preview.problems:
                            self.line.emit(f"  REFUSED: {problem}")
                        self.line.emit("  Skipping this package. Nothing was installed for it.")
                        ok = False
                        continue
                    changes = preview.install + preview.upgrade
                    if changes:
                        self.line.emit(
                            "  clean: " + ", ".join(f"{i.name} {i.version}" for i in changes[:6])
                        )
                verified_paths.append(target)
            if not verified_paths:
                return False
            with tempfile.TemporaryDirectory(prefix="brim-deb-") as temp:
                # World-traversable dir so APT's _apt sandbox can read the .deb files.
                os.chmod(temp, 0o755)
                staged_files: list[str] = []
                for src in verified_paths:
                    dest = Path(temp) / src.name
                    shutil.copy2(src, dest)
                    os.chmod(dest, 0o644)
                    staged_files.append(str(dest))
                cmd = [
                    "apt-get", "install", "-y",
                    "-o", "Dpkg::Options::=--force-confdef",
                    "-o", "Dpkg::Options::=--force-confold",
                    "--no-remove",
                    *staged_files,
                ]
                if os.geteuid() != 0:
                    if not shutil.which("pkexec"):
                        self.line.emit("pkexec not found, cannot escalate")
                        return False
                    cmd = ["pkexec", *cmd]
                return self._stream(cmd) and ok

        if fmt == "pacman":
            cmd = ["pacman", "-U", "--noconfirm", *(str(f) for f in files)]
            if os.geteuid() != 0:
                if not shutil.which("pkexec"):
                    self.line.emit("pkexec not found, cannot escalate")
                    return False
                cmd = ["pkexec", *cmd]
            return self._stream(cmd)

        if fmt == "appimage":
            app_backend = self.backends.get("appimage")
            if not isinstance(app_backend, AppImageBackend):
                app_backend = AppImageBackend()
            APPS_DIR.mkdir(parents=True, exist_ok=True)
            for src in files:
                dest = APPS_DIR / src.name
                if src.resolve() != dest.resolve():
                    shutil.copy2(src, dest)
                os.chmod(dest, 0o755)
                pretty = src.stem.split("-")[0].replace("_", " ").strip() or src.stem
                pkg = Package(
                    key=_slug(src.stem),
                    name=pretty,
                    version=src.name,
                    summary=f"AppImage ({src.name})",
                    source="appimage",
                    origin="upstream",
                    state=State.INSTALLED,
                )
                app_backend.record_install(pkg, dest, src.name)
                entry = app_backend.desktop_entry(pkg, dest)
                self.line.emit(f"Installed {dest}")
                self.line.emit(f"Desktop entry {entry}")
            return True

        self.line.emit(f"Unsupported package format: {fmt}")
        return False

    def _run_local_packages(self, backend: Backend, pkgs: list[Package]) -> bool:
        """Install or upgrade from downloaded local installer files."""
        local_pkgs = [p for p in pkgs if p.extra.get("local_file")]
        plain = [p for p in pkgs if not p.extra.get("local_file")]

        by_fmt: dict[str, list[Path]] = {}
        ok = True
        for pkg in local_pkgs:
            path = Path(str(pkg.extra["local_file"]))
            if not path.exists():
                self.line.emit(f"Local file no longer exists: {path}")
                ok = False
                continue
            fmt = pkg.extra.get("pkg_format", "")
            if not fmt:
                low = path.name.lower()
                fmt = (
                    "rpm" if low.endswith(".rpm")
                    else "deb" if low.endswith(".deb")
                    else "appimage" if low.endswith(".appimage")
                    else "pacman"
                )
            by_fmt.setdefault(fmt, []).append(path)

        for fmt, paths in by_fmt.items():
            ok = self._install_verified_files(fmt, paths) and ok

        if plain:
            if backend.id == "appimage":
                ok = self._run_appimage(backend, plain) and ok
            else:
                ok = self._run_command(backend, plain) and ok
        return ok

    def _run_upstream(self, backend: Backend, pkgs: list[Package]) -> bool:
        """Download, verify and install direct upstream .rpm/.deb/.pkg/.AppImage releases."""
        cache = Path.home() / ".cache/brim/sideload"
        cache.mkdir(parents=True, exist_ok=True)
        ok = True
        downloaded: dict[str, list[Path]] = {}
        cleanup: list[Path] = []

        for pkg in pkgs:
            if self._cancelled:
                return False
            self.line.emit(f"Resolving latest upstream release for {pkg.name}")
            try:
                ver, fmt, asset_name, asset_url = backend.resolve_asset(pkg)
            except Exception as exc:
                self.line.emit(f"  could not resolve release: {exc}")
                ok = False
                continue
            self.line.emit(f"  found {asset_name} ({ver})")
            target = cache / asset_name
            try:
                self._download(asset_url, target)
            except Exception as exc:
                self.line.emit(f"  download failed: {exc}")
                ok = False
                continue
            downloaded.setdefault(fmt, []).append(target)
            cleanup.append(target)

        for fmt, paths in downloaded.items():
            ok = self._install_verified_files(fmt, paths) and ok

        for path in cleanup:
            path.unlink(missing_ok=True)
        return ok

    def _run_sideload(self, backend: Backend, pkgs: list[Package]) -> bool:
        """Update out-of-supply-chain installed packages (.rpm, .deb, .pkg, AUR, AppImage).

        Downloaded first, verified second, installed only if resolution came back clean.
        """
        cache = Path.home() / ".cache/brim/sideload"
        cache.mkdir(parents=True, exist_ok=True)
        plain = [p for p in pkgs if not p.extra.get("sideload")]
        side = [p for p in pkgs if p.extra.get("sideload")]

        aur_pkgs = [p for p in side if p.extra["sideload"].get("kind") == "aur"]
        direct_pkgs = [p for p in side if p.extra["sideload"].get("kind") != "aur"]

        ok = True
        if aur_pkgs:
            aur_backend = self.backends.get("aur")
            if aur_backend is not None:
                ok = self._run_aur(aur_backend, aur_pkgs) and ok
            else:
                self.line.emit("AUR backend is not enabled; cannot rebuild AUR updates.")
                ok = False

        by_fmt: dict[str, list[Path]] = {}
        cleanup: list[Path] = []
        for pkg in direct_pkgs:
            info = pkg.extra["sideload"]
            asset_url = info.get("asset_url") or info.get("rpm_url") or ""
            asset_name = info.get("asset_name") or info.get("rpm_name") or ""
            fmt = info.get("pkg_format") or (
                "rpm" if backend.id == "dnf"
                else "deb" if backend.id == "apt"
                else "pacman" if backend.id == "pacman"
                else "appimage"
            )
            self.line.emit(
                f"{pkg.name}: {pkg.installed_version} to {pkg.version} "
                f"from {info.get('forge', 'upstream')}"
            )
            if not asset_url or not asset_name:
                self.line.emit("  no downloadable package asset recorded for this update")
                ok = False
                continue
            target = cache / asset_name
            try:
                self._download(asset_url, target)
            except Exception as exc:
                self.line.emit(f"  download failed: {exc}")
                ok = False
                continue

            if fmt == "appimage":
                # Swap AppImage directly and retire old file.
                app_backend = self.backends.get("appimage")
                if not isinstance(app_backend, AppImageBackend):
                    app_backend = AppImageBackend()
                APPS_DIR.mkdir(parents=True, exist_ok=True)
                dest = APPS_DIR / asset_name
                shutil.copy2(target, dest)
                os.chmod(dest, 0o755)
                old_path = Path(pkg.extra.get("path", "")) if pkg.extra.get("path") else None
                app_backend.record_install(pkg, dest, pkg.version)
                app_backend.desktop_entry(pkg, dest)
                if old_path and old_path.exists() and old_path.resolve() != dest.resolve():
                    old_path.unlink(missing_ok=True)
                    self.line.emit(f"  removed old {old_path.name}")
                self.line.emit(f"  updated {dest}")
                target.unlink(missing_ok=True)
            else:
                by_fmt.setdefault(fmt, []).append(target)
                cleanup.append(target)

        for fmt, paths in by_fmt.items():
            ok = self._install_verified_files(fmt, paths) and ok

        for path in cleanup:
            path.unlink(missing_ok=True)

        if plain:
            ok = self._run_command(backend, plain) and ok
        return ok

    def _download(self, url: str, dest: Path) -> None:
        req = urllib.request.Request(url, headers=UA)
        part = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(req, timeout=120) as response:
            size = int(response.headers.get("Content-Length") or 0)
            done = mark = 0
            with open(part, "wb") as handle:
                while True:
                    if self._cancelled:
                        part.unlink(missing_ok=True)
                        raise RuntimeError("cancelled")
                    chunk = response.read(262144)
                    if not chunk:
                        break
                    handle.write(chunk)
                    done += len(chunk)
                    if size:
                        pct = int(done / size * 100)
                        if pct >= mark + 25:
                            mark = pct
                            self.line.emit(f"  {pct}%  {done // 1048576} MiB")
        part.replace(dest)

    def _run_aur(self, backend: Backend, pkgs: list[Package]) -> bool:
        """Build and install AUR packages as the current user, escalating only pacman."""
        if self.action == Action.REMOVE:
            cmd = backend.remove_cmd(pkgs)
            if os.geteuid() != 0:
                if not shutil.which("pkexec"):
                    self.line.emit("pkexec not found, cannot escalate")
                    return False
                cmd = ["pkexec", *cmd]
            return self._stream(cmd)

        helper = backend.helper() if hasattr(backend, "helper") else None
        if helper in ("paru", "yay"):
            if os.geteuid() == 0:
                self.line.emit(f"{helper} must run as a regular user, not root.")
                return False
            return self._stream(backend.install_cmd(pkgs))

        if helper != "makepkg":
            self.line.emit(
                "To build AUR packages, install paru, yay, or git + base-devel (makepkg)."
            )
            return False

        if os.geteuid() == 0:
            self.line.emit("makepkg cannot run as root. Run Brim as a regular user.")
            return False

        pkexec = shutil.which("pkexec")
        if not pkexec:
            self.line.emit("pkexec not found, cannot install built AUR packages.")
            return False

        ok = True
        with tempfile.TemporaryDirectory(prefix="brim-aur-") as work:
            conf = Path(work) / "makepkg.conf"
            conf.write_text(
                "source /etc/makepkg.conf\n"
                f'PACMAN_AUTH=("{pkexec}")\n',
                encoding="utf-8",
            )
            for pkg in pkgs:
                if self._cancelled:
                    return False
                pkgbase = pkg.extra.get("pkgbase") or pkg.key
                repo_url = f"https://aur.archlinux.org/{pkgbase}.git"
                build_dir = Path(work) / pkgbase
                self.line.emit(f"Cloning {repo_url}")
                if not self._stream(["git", "clone", "--depth", "1", repo_url, str(build_dir)]):
                    ok = False
                    continue
                self.line.emit(f"Building and installing {pkg.name} via makepkg")
                cmd = ["makepkg", "--config", str(conf), "-si", "--noconfirm", "--needed"]
                if not self._stream(cmd, cwd=build_dir):
                    ok = False
        return ok

    def _stream(self, cmd: list[str], cwd: Path | None = None) -> bool:
        self.line.emit(f"$ {' '.join(cmd)}")
        env = dict(os.environ, LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive")
        self._proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
        assert self._proc.stdout is not None
        for raw in self._proc.stdout:
            if self._cancelled:
                break
            text = raw.rstrip()
            if text:
                self.line.emit(text)
        code = self._proc.wait()
        if code == 126:
            self.line.emit("Authorization dismissed")
        elif code != 0:
            self.line.emit(f"exited with status {code}")
        return code == 0

    def _run_appimage(self, backend: Backend, pkgs: list[Package]) -> bool:
        assert isinstance(backend, AppImageBackend)
        ok = True
        for pkg in pkgs:
            if self.action == Action.REMOVE:
                ok = self._appimage_remove(backend, pkg) and ok
            else:
                ok = self._appimage_install(backend, pkg) and ok
        return ok

    def _appimage_install(self, backend: AppImageBackend, pkg: Package) -> bool:
        self.line.emit(f"Resolving download for {pkg.name}")
        url, filename = backend.resolve_download(pkg)
        APPS_DIR.mkdir(parents=True, exist_ok=True)
        dest = APPS_DIR / filename
        tmp = dest.with_suffix(dest.suffix + ".part")
        self.line.emit(f"Downloading {url}")

        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=60) as response:
            size = int(response.headers.get("Content-Length") or 0)
            done = 0
            mark = 0
            with open(tmp, "wb") as handle:
                while True:
                    if self._cancelled:
                        tmp.unlink(missing_ok=True)
                        return False
                    chunk = response.read(262144)
                    if not chunk:
                        break
                    handle.write(chunk)
                    done += len(chunk)
                    if size:
                        pct = int(done / size * 100)
                        if pct >= mark + 10:
                            mark = pct
                            self.line.emit(f"  {pct}%  {done // 1048576} MiB")

        tmp.replace(dest)
        os.chmod(dest, 0o755)
        version = filename
        backend.record_install(pkg, dest, version)
        entry = backend.desktop_entry(pkg, dest)
        self.line.emit(f"Installed {dest}")
        self.line.emit(f"Desktop entry {entry}")
        return True

    def _appimage_remove(self, backend: AppImageBackend, pkg: Package) -> bool:
        path = Path(pkg.extra.get("path", ""))
        if path.exists():
            path.unlink()
            self.line.emit(f"Deleted {path}")
        entry = DESKTOP_DIR / f"brim-{pkg.key}.desktop"
        if entry.exists():
            entry.unlink()
            self.line.emit(f"Deleted {entry}")
        backend.forget(pkg.key)
        return True


class CommandRunner(QThread):
    """One off commands: toggling a repo, adding a remote, enabling a COPR."""

    line = Signal(str)
    finished_ok = Signal(bool, str)

    def __init__(self, cmd: list[str], needs_root: bool, parent=None) -> None:
        super().__init__(parent)
        self.cmd = cmd
        self.needs_root = needs_root

    def run(self) -> None:
        cmd = list(self.cmd)
        if self.needs_root and os.geteuid() != 0:
            if not shutil.which("pkexec"):
                self.line.emit("pkexec not found, cannot escalate")
                self.finished_ok.emit(False, "pkexec not found")
                return
            cmd = ["pkexec", *cmd]
        self.line.emit(f"$ {' '.join(cmd)}")
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=dict(os.environ, LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive"),
                timeout=300,
            )
        except Exception as exc:
            self.finished_ok.emit(False, str(exc))
            return
        for stream in (proc.stdout, proc.stderr):
            for raw in (stream or "").splitlines():
                if raw.strip():
                    self.line.emit(raw.rstrip())
        if proc.returncode == 0:
            self.finished_ok.emit(True, "Done")
        elif proc.returncode == 126:
            self.finished_ok.emit(False, "Authorization dismissed")
        else:
            self.finished_ok.emit(False, f"Exited with status {proc.returncode}")


class LocalFileRunner(QThread):
    """Install a local .rpm, .deb, .pkg.tar.* or .AppImage file cleanly."""

    line = Signal(str)
    step = Signal(str)
    finished_ok = Signal(bool, str)

    def __init__(self, path: Path, backends: dict[str, Backend], parent=None) -> None:
        super().__init__(parent)
        self.path = Path(path)
        self.backends = backends
        self._proc: subprocess.Popen | None = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def run(self) -> None:
        name = self.path.name
        low = name.lower()
        try:
            if low.endswith(".appimage"):
                self._install_appimage()
            elif low.endswith(".rpm"):
                self._install_rpm()
            elif low.endswith(".deb"):
                self._install_deb()
            elif low.endswith((".pkg.tar.zst", ".pkg.tar.xz", ".pkg.tar.gz")):
                self._install_pacman()
            else:
                self.finished_ok.emit(False, f"Unsupported package file: {name}")
        except Exception as exc:
            self.line.emit(f"error: {exc}")
            self.finished_ok.emit(False, str(exc)[:200])

    def _run_root(self, cmd: list[str]) -> bool:
        if os.geteuid() != 0:
            if not shutil.which("pkexec"):
                self.line.emit("pkexec not found, cannot escalate")
                return False
            cmd = ["pkexec", *cmd]
        self.line.emit(f"$ {' '.join(cmd)}")
        env = dict(os.environ, LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive")
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
        assert self._proc.stdout is not None
        for raw in self._proc.stdout:
            if self._cancelled:
                break
            text = raw.rstrip()
            if text:
                self.line.emit(text)
        code = self._proc.wait()
        if code == 126:
            self.line.emit("Authorization dismissed")
        elif code != 0:
            self.line.emit(f"exited with status {code}")
        return code == 0

    def _install_rpm(self) -> None:
        dnf = self.backends.get("dnf")
        if dnf is None:
            self.finished_ok.emit(False, "RPM packages require a DNF5 system.")
            return
        self.step.emit(f"Verifying {self.path.name}")
        preview = dnf.verify_local_rpm(str(self.path))
        if preview.problems:
            for problem in preview.problems:
                self.line.emit(f"REFUSED: {problem}")
            self.finished_ok.emit(False, "Package verification failed. Nothing was installed.")
            return
        self.step.emit(f"Installing {self.path.name} via DNF5")
        ok = self._run_root(["dnf5", "install", "-y", str(self.path)])
        self.finished_ok.emit(ok, f"Installed {self.path.name}" if ok else "RPM install failed")

    def _install_deb(self) -> None:
        apt = self.backends.get("apt")
        if apt is None:
            self.finished_ok.emit(False, "DEB packages require an APT system.")
            return
        if hasattr(apt, "verify_local_deb"):
            self.step.emit(f"Verifying {self.path.name}")
            preview = apt.verify_local_deb(str(self.path))
            if preview.problems:
                for problem in preview.problems:
                    self.line.emit(f"REFUSED: {problem}")
                self.finished_ok.emit(False, "Package verification failed. Nothing was installed.")
                return
        self.step.emit(f"Installing {self.path.name} via APT")
        with tempfile.TemporaryDirectory(prefix="brim-local-deb-") as temp:
            # Copy into a world-traversable dir so APT's _apt sandbox can read it cleanly.
            os.chmod(temp, 0o755)
            staged = Path(temp) / self.path.name
            shutil.copy2(self.path, staged)
            os.chmod(staged, 0o644)
            ok = self._run_root(
                [
                    "apt-get", "install", "-y",
                    "-o", "Dpkg::Options::=--force-confdef",
                    "-o", "Dpkg::Options::=--force-confold",
                    "--no-remove",
                    str(staged),
                ]
            )
        self.finished_ok.emit(ok, f"Installed {self.path.name}" if ok else "DEB install failed")

    def _install_pacman(self) -> None:
        if "pacman" not in self.backends:
            self.finished_ok.emit(False, "Pacman packages require an Arch-family system.")
            return
        self.step.emit(f"Installing {self.path.name} via Pacman")
        ok = self._run_root(["pacman", "-U", "--noconfirm", str(self.path)])
        self.finished_ok.emit(ok, f"Installed {self.path.name}" if ok else "Pacman install failed")

    def _install_appimage(self) -> None:
        backend = self.backends.get("appimage")
        if not isinstance(backend, AppImageBackend):
            backend = AppImageBackend()
        self.step.emit(f"Integrating {self.path.name}")
        APPS_DIR.mkdir(parents=True, exist_ok=True)
        dest = APPS_DIR / self.path.name
        if self.path.resolve() != dest.resolve():
            shutil.copy2(self.path, dest)
        os.chmod(dest, 0o755)
        pretty = self.path.stem.split("-")[0].replace("_", " ").strip() or self.path.stem
        pkg = Package(
            key=_slug(self.path.stem),
            name=pretty,
            version="local AppImage",
            summary=f"Local AppImage ({self.path.name})",
            source="appimage",
            origin="local file",
            state=State.INSTALLED,
        )
        backend.record_install(pkg, dest, self.path.name)
        entry = backend.desktop_entry(pkg, dest)
        self.line.emit(f"Installed {dest}")
        self.line.emit(f"Desktop entry {entry}")
        self.finished_ok.emit(True, f"Integrated {dest.name} into your application menu")
