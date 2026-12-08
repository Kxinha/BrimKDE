"""Aggregates every backend into one searchable view."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from ..backends.base import Backend, Package, Source, State


class Catalog:
    """Holds the merged package set and fans queries out to the backends."""

    def __init__(self, backends: list[Backend]) -> None:
        self.backends = {b.id: b for b in backends}
        self.packages: list[Package] = []
        self.errors: dict[str, str] = {}

    def active(self, enabled_ids: set[str]) -> list[Backend]:
        return [
            b
            for bid, b in self.backends.items()
            if bid in enabled_ids and b.available
        ]

    def reload(self, enabled_ids: set[str], scan_downloads: bool = True) -> list[Package]:
        """Load every enabled backend at once. Slowest one sets the pace."""
        self.errors.clear()
        backends = self.active(enabled_ids)
        results: list[Package] = []

        def run(b: Backend) -> list[Package]:
            try:
                return b.load()
            except Exception as exc:
                self.errors[b.id] = str(exc)
                return []

        with ThreadPoolExecutor(max_workers=max(1, len(backends))) as pool:
            for chunk in pool.map(run, backends):
                results.extend(chunk)

        if scan_downloads:
            from .platform import native_backend
            from .sideload import scan_local_installers

            try:
                local_files = scan_local_installers(native_backend(), results)
                results.extend(local_files)
            except Exception as exc:
                self.errors["downloads"] = str(exc)

        self.packages = results
        return results

    def search_remote(self, query: str, enabled_ids: set[str]) -> list[Package]:
        """Network catalogs that are too big to hold locally: COPR, AppImage, Flatpak."""
        backends = self.active(enabled_ids)
        found: list[Package] = []

        def run(b: Backend) -> list[Package]:
            try:
                return b.search_remote(query)
            except Exception as exc:
                self.errors[b.id] = str(exc)
                return []

        with ThreadPoolExecutor(max_workers=max(1, len(backends))) as pool:
            for chunk in pool.map(run, backends):
                found.extend(chunk)
        return found

    def search_deep(self, query: str, enabled_ids: set[str]) -> list[Package]:
        """Local index lookups past the name. Fast enough to run while typing."""
        backends = self.active(enabled_ids)
        found: list[Package] = []

        def run(b: Backend) -> list[Package]:
            try:
                return b.search_deep(query)
            except Exception as exc:
                self.errors[b.id] = str(exc)
                return []

        with ThreadPoolExecutor(max_workers=max(1, len(backends))) as pool:
            for chunk in pool.map(run, backends):
                found.extend(chunk)
        return found

    def sources(self, enabled_ids: set[str]) -> list[Source]:
        out: list[Source] = []
        for b in self.active(enabled_ids):
            try:
                out.extend(b.sources())
            except Exception as exc:
                self.errors[b.id] = str(exc)
        return out

    def check_sideload(self, user_map: dict, excludes: list) -> tuple[int, dict]:
        """Mark out-of-supply-chain installed packages that have a newer build upstream.

        Works across Fedora (.rpm), Ubuntu/Debian (.deb), Arch (AUR / .pkg.tar.zst),
        and AppImage. Rather than inventing a parallel package list, the existing
        installed entry is promoted to upgradable and told where the new build lives.
        """
        from .sideload import SideloadChecker

        checker = SideloadChecker(user_map, excludes)
        try:
            found = checker.check(self.packages)
        except Exception as exc:
            self.errors["sideload"] = str(exc)
            return 0, {}

        by_src_name = {
            (p.source, p.name): p
            for p in self.packages
            if p.installed and not p.extra.get("local_installer")
        }
        marked = 0
        for upstream in found:
            pkg = by_src_name.get((upstream.source_backend, upstream.name))
            if pkg is None:
                continue
            pkg.state = State.UPGRADABLE
            pkg.installed_version = upstream.installed_version
            pkg.version = upstream.new_version
            pkg.origin = (
                "AUR update"
                if upstream.kind == "aur"
                else f"upstream, {upstream.forge}"
            )
            pkg.extra = dict(pkg.extra)
            pkg.extra["sideloaded"] = True
            pkg.extra["sideload"] = {
                "rpm_url": upstream.asset_url,
                "rpm_name": upstream.asset_name,
                "asset_url": upstream.asset_url,
                "asset_name": upstream.asset_name,
                "release_url": upstream.release_url,
                "forge": upstream.forge,
                "pkg_format": upstream.pkg_format,
                "kind": upstream.kind,
            }
            marked += 1
        return marked, dict(checker.skipped)

    def external_packages(self) -> list[Package]:
        """All out-of-supply-chain packages: sideloaded installed apps and downloaded installers."""
        from .sideload import UNMANAGED_REPOS

        return [
            p
            for p in self.packages
            if p.extra.get("sideloaded")
            or p.extra.get("local_installer")
            or (p.installed and p.origin in UNMANAGED_REPOS)
        ]

    def upgradable(self) -> list[Package]:
        return [p for p in self.packages if p.state is State.UPGRADABLE]

    def counts(self) -> dict[str, dict[str, int]]:
        """Per backend tallies for the source chips at the top of the window."""
        out: dict[str, dict[str, int]] = {}
        for p in self.packages:
            slot = out.setdefault(p.source, {"total": 0, "installed": 0, "updates": 0})
            slot["total"] += 1
            if p.installed:
                slot["installed"] += 1
            if p.upgradable:
                slot["updates"] += 1
        return out
