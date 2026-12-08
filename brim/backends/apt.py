"""APT package cache and transactions on Debian-family systems."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .base import Backend, Package, Preview, PreviewItem, Source, State

DPKG_NONINTERACTIVE = (
    "-o", "Dpkg::Options::=--force-confdef",
    "-o", "Dpkg::Options::=--force-confold",
)
SYSTEM_SKIP_PREFIXES = ("linux-image-", "linux-headers-", "linux-modules-")


def _record_summary(record) -> str:
    text = record.get("Description") or record.get("Description-en") or ""
    if not text:
        for key in record.keys():
            if key.startswith("Description-"):
                text = record.get(key) or ""
                if text:
                    break
    return text.partition("\n")[0]


def _summaries() -> dict[tuple[str, str, str], str]:
    import apt_pkg

    # Reading Version.summary for every entry repeatedly seeks inside the
    # compressed package lists. Stream APT's available records in one pass.
    with tempfile.TemporaryFile() as index:
        subprocess.run(
            ["apt-cache", "dumpavail"],
            stdout=index,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=45,
        )
        index.seek(0)
        return {
            (record["Package"], record["Architecture"], record["Version"]):
                _record_summary(record)
            for record in apt_pkg.TagFile(index)
        }


class AptBackend(Backend):
    id = "apt"
    label = "APT"
    needs_root = True

    @property
    def available(self) -> bool:
        try:
            import apt
        except ImportError:
            return False
        return self.has("apt-get") and self.has("apt-cache")

    def load(self) -> list[Package]:
        import apt

        cache = apt.Cache()
        summaries = _summaries()
        packages = []
        for entry in cache:
            installed = entry.installed
            candidate = entry.candidate
            version = candidate or installed
            if version is None:
                continue
            if entry.is_upgradable:
                state = State.UPGRADABLE
            elif installed is not None:
                state = State.INSTALLED
                version = installed
            else:
                state = State.AVAILABLE
            origins = version.origins
            origin = next((o.archive or o.origin for o in origins if o.site), "")
            has_remote = bool(origin) or any(
                o.site for ver in entry.versions for o in ver.origins
            )
            is_local = (
                installed is not None
                and not has_remote
                and not entry.name.startswith(SYSTEM_SKIP_PREFIXES)
            )
            summary = summaries.get((entry.name, version.architecture, version.version), "")
            url = ""
            description = ""
            if not summary and installed is not None:
                try:
                    summary = installed.summary or ""
                except Exception:
                    summary = ""
            if is_local and installed is not None:
                try:
                    url = installed.homepage or ""
                except Exception:
                    url = ""
                try:
                    description = installed.description or ""
                except Exception:
                    description = ""

            display_origin = (
                "local (.deb)"
                if is_local
                else (origin or ("installed" if installed else "repository"))
            )
            extra = {"sideloaded": True} if is_local else {}
            packages.append(
                Package(
                    key=entry.fullname,
                    name=entry.name,
                    version=version.version,
                    summary=summary,
                    source=self.id,
                    origin=display_origin,
                    state=state,
                    arch=version.architecture,
                    installed_version=installed.version if installed else "",
                    size=version.installed_size if installed else version.size,
                    url=url,
                    description=description,
                    extra=extra,
                )
            )
        return packages

    def search_deep(self, query: str) -> list[Package]:
        """Search full APT package descriptions via apt-cache."""
        query = query.strip()
        if len(query) < 3 or not self.has("apt-cache"):
            return []
        tokens = [t for t in query.split() if len(t) >= 2]
        if not tokens:
            return []
        try:
            proc = subprocess.run(
                ["apt-cache", "search", "--", *tokens],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                env=dict(os.environ, LC_ALL="C"),
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if proc.returncode != 0:
            return []

        low = query.lower()
        hits: list[tuple[str, str]] = []
        for line in proc.stdout.splitlines():
            name, sep, summary = line.partition(" - ")
            name = name.strip()
            if not sep or not name:
                continue
            if low in name.lower():
                continue
            hits.append((name, summary.strip()))
            if len(hits) >= 80:
                break
        if not hits:
            return []

        try:
            import apt

            cache = apt.Cache()
        except Exception:
            cache = None

        out: list[Package] = []
        for name, summary in hits:
            ver_str = ""
            arch = ""
            size = 0
            origin = "repository"
            state = State.AVAILABLE
            key = name
            if cache is not None and name in cache:
                entry = cache[name]
                installed = entry.installed
                cand = entry.candidate
                ver = cand or installed
                if ver is not None:
                    key = entry.fullname
                    ver_str = ver.version
                    arch = ver.architecture
                    size = ver.installed_size if installed else ver.size
                    origins = ver.origins
                    origin = next((o.archive or o.origin for o in origins if o.site), "") or (
                        "installed" if installed else "repository"
                    )
                    if entry.is_upgradable:
                        state = State.UPGRADABLE
                    elif installed is not None:
                        state = State.INSTALLED
                        ver_str = installed.version
            out.append(
                Package(
                    key=key,
                    name=name,
                    version=ver_str,
                    summary=summary,
                    source=self.id,
                    origin=origin,
                    state=state,
                    arch=arch,
                    size=size,
                    extra={"match_reason": "description mentions this"},
                )
            )
        return out

    def verify_local_deb(self, path: str) -> Preview:
        """Simulate installing a local .deb via apt-get without touching the system."""
        src = Path(path)
        if not src.exists():
            return Preview(problems=[f"File not found: {path}"])
        preview = Preview()
        try:
            with tempfile.TemporaryDirectory(prefix="brim-verify-deb-") as temp:
                os.chmod(temp, 0o755)
                staged = Path(temp) / src.name
                shutil.copy2(src, staged)
                os.chmod(staged, 0o644)
                proc = subprocess.run(
                    [
                        "apt-get", "--simulate", "--no-remove",
                        "-o", "Debug::NoLocking=1",
                        "install", "--", str(staged),
                    ],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    env=dict(os.environ, LC_ALL="C"),
                    timeout=30,
                )
            for raw in (proc.stdout or "").splitlines():
                line = raw.strip()
                if line.startswith("Inst "):
                    # Inst pkg [old] (new origin [arch])
                    m = re.match(r"^Inst\s+(\S+)(?:\s+\[[^\]]+\])?\s+\(([^\s)]+)", line)
                    if m:
                        name, ver = m.group(1), m.group(2)
                        is_up = "[" in line.split("(", 1)[0]
                        bucket = preview.upgrade if is_up else preview.install
                        bucket.append(
                            PreviewItem(name=name, version=ver, origin="local .deb")
                        )
                elif line.startswith("Remv "):
                    parts = line.split()
                    if len(parts) >= 2:
                        preview.remove.append(
                            PreviewItem(name=parts[1], version="", origin="installed")
                        )
            if proc.returncode != 0:
                errs = [
                    ln.strip()
                    for ln in ((proc.stderr or "") + "\n" + (proc.stdout or "")).splitlines()
                    if ln.strip().startswith(("E:", "The following packages have unmet"))
                    or "Depends:" in ln
                    or "Conflicts:" in ln
                ]
                preview.problems.extend(errs[:8] or [f"apt-get verification failed (exit {proc.returncode})"])
            if preview.remove:
                names = ", ".join(i.name for i in preview.remove[:6])
                preview.problems.append(
                    f"This would remove {len(preview.remove)} installed package(s): {names}"
                )
        except Exception as exc:
            preview.problems.append(f"Could not verify this .deb package: {exc}")
        return preview

    def details(self, pkg: Package) -> dict:
        import apt

        cache = apt.Cache()
        if pkg.key not in cache:
            return {}
        entry = cache[pkg.key]
        version = entry.installed if pkg.state == State.INSTALLED else entry.candidate
        if version is None:
            version = entry.installed or entry.candidate
        if version is None:
            return {}
        record = version.record or {}
        return {
            "description": version.description or record.get("Description", ""),
            "url": version.homepage or "",
            "packager": record.get("Maintainer", ""),
            "install_size": version.installed_size or 0,
            "requires": [dep.rawstr for dep in version.dependencies],
            "recommends": [dep.rawstr for dep in version.recommends],
        }

    def preview(self, action: str, pkgs: list[Package]) -> Preview | None:
        if not pkgs:
            return None
        try:
            import apt

            cache = apt.Cache()
            wanted = set()
            preview = Preview()
            for pkg in pkgs:
                if pkg.key not in cache:
                    preview.problems.append(f"Package not found in APT cache: {pkg.key}")
                    continue
                entry = cache[pkg.key]
                wanted.add(entry.fullname)
                try:
                    if action == "remove":
                        if entry.is_installed:
                            entry.mark_delete(auto_fix=True)
                    elif action == "upgrade":
                        if entry.is_upgradable:
                            entry.mark_upgrade()
                    else:
                        entry.mark_install(auto_fix=True, from_user=True)
                except SystemError as exc:
                    preview.problems.append(str(exc))

            for entry in cache.get_changes():
                if entry.marked_delete:
                    ver = entry.installed
                    preview.remove.append(
                        PreviewItem(
                            name=entry.name,
                            version=ver.version if ver else "",
                            size=ver.installed_size if ver else 0,
                            origin="installed",
                            wanted=entry.fullname in wanted,
                        )
                    )
                elif entry.is_installed and (entry.marked_upgrade or entry.marked_downgrade):
                    ver = entry.candidate
                    origins = ver.origins if ver else []
                    origin = next((o.archive or o.origin for o in origins if o.site), "")
                    preview.upgrade.append(
                        PreviewItem(
                            name=entry.name,
                            version=ver.version if ver else "",
                            size=ver.size if ver else 0,
                            origin=origin,
                            wanted=entry.fullname in wanted,
                        )
                    )
                elif entry.marked_install or entry.marked_reinstall:
                    ver = entry.candidate
                    origins = ver.origins if ver else []
                    origin = next((o.archive or o.origin for o in origins if o.site), "")
                    preview.install.append(
                        PreviewItem(
                            name=entry.name,
                            version=ver.version if ver else "",
                            size=ver.size if ver else 0,
                            origin=origin,
                            wanted=entry.fullname in wanted,
                        )
                    )

            preview.download_size = max(0, int(cache.required_download))
            if action in ("install", "upgrade") and preview.remove:
                names = ", ".join(i.name for i in preview.remove[:6])
                preview.problems.append(
                    f"APT would need to remove {len(preview.remove)} installed package(s) "
                    f"({names}). Brim runs with --no-remove and will refuse automatic removals."
                )
            for bucket in (preview.install, preview.upgrade, preview.remove):
                bucket.sort(key=lambda i: (not i.wanted, i.name.lower()))
            return preview
        except Exception as exc:
            return Preview(problems=[f"Could not resolve: {exc}"])

    def sources(self) -> list[Source]:
        try:
            from aptsources.sourceslist import SourcesList
        except ImportError:
            return []

        try:
            slist = SourcesList(deb822=True)
        except TypeError:
            slist = SourcesList()

        out: list[Source] = []
        seen: set[tuple[str, str, str, bool]] = set()
        for entry in slist.list:
            if getattr(entry, "invalid", False):
                continue
            types = getattr(entry, "types", None)
            if types:
                if "deb" not in types:
                    continue
            elif getattr(entry, "type", "") != "deb":
                continue

            uri = (getattr(entry, "uri", "") or "").strip()
            dist = (getattr(entry, "dist", "") or "").strip()
            comps = " ".join(getattr(entry, "comps", None) or [])
            enabled = not bool(getattr(entry, "disabled", False))
            if not uri:
                continue
            sig = (uri, dist, comps, enabled)
            if sig in seen:
                continue
            seen.add(sig)
            key = f"{dist} ({comps})" if dist and comps else (dist or uri)
            file_name = (getattr(entry, "file", "") or "").rsplit("/", 1)[-1]
            desc = f"{uri} [{file_name}]" if file_name else uri
            out.append(
                Source(
                    key=key,
                    name=key,
                    backend=self.id,
                    enabled=enabled,
                    description=desc,
                    url=uri,
                    removable=False,
                    toggleable=False,
                )
            )
        return sorted(out, key=lambda s: (not s.enabled, s.key.lower()))

    def set_source_enabled(self, key: str, enabled: bool) -> list[str]:
        raise NotImplementedError("Edit APT repository files under /etc/apt/ to toggle sources.")

    def installed_files(self, pkg: Package) -> list[str]:
        if not pkg.installed:
            return []
        targets = [pkg.name] if pkg.arch == "all" else [pkg.key, pkg.name]
        for target in dict.fromkeys(targets):
            try:
                proc = subprocess.run(
                    ["dpkg-query", "-L", "--", target],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    timeout=20,
                )
            except (OSError, subprocess.SubprocessError):
                return []
            if proc.returncode == 0:
                return [line for line in proc.stdout.splitlines() if line.startswith("/") and line != "/."]
        return []

    def install_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["apt-get", "-y", *DPKG_NONINTERACTIVE, "--no-remove", "install", "--", *(p.key for p in pkgs)]

    def remove_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["apt-get", "-y", *DPKG_NONINTERACTIVE, "remove", "--", *(p.key for p in pkgs)]

    def upgrade_cmd(self, pkgs: list[Package]) -> list[str]:
        if not pkgs:
            return ["apt-get", "-y", *DPKG_NONINTERACTIVE, "--no-remove", "upgrade"]
        return [
            "apt-get", "-y", *DPKG_NONINTERACTIVE, "--no-remove", "--only-upgrade", "install", "--",
            *(p.key for p in pkgs),
        ]
