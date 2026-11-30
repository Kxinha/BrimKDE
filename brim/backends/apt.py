"""APT package cache and transactions on Debian-family systems."""

from __future__ import annotations

import subprocess
import tempfile

from .base import Backend, Package, Preview, PreviewItem, Source, State

DPKG_NONINTERACTIVE = (
    "-o", "Dpkg::Options::=--force-confdef",
    "-o", "Dpkg::Options::=--force-confold",
)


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
            summary = summaries.get((entry.name, version.architecture, version.version), "")
            if not summary and installed is not None:
                try:
                    summary = installed.summary or ""
                except Exception:
                    summary = ""
            packages.append(
                Package(
                    key=entry.fullname,
                    name=entry.name,
                    version=version.version,
                    summary=summary,
                    source=self.id,
                    origin=origin or ("installed" if installed else "repository"),
                    state=state,
                    arch=version.architecture,
                    installed_version=installed.version if installed else "",
                    size=version.installed_size if installed else version.size,
                )
            )
        return packages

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
