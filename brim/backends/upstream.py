"""Upstream direct-release backend (.rpm, .deb, .pkg.tar.zst, .AppImage).

Lets users discover and install popular independent Linux apps that publish
official builds outside distribution repositories — on Fedora, Ubuntu, Debian,
and Arch — and also supports searching any GitHub, GitLab, or Codeberg repo
directly using `owner/repo` (for example `Vencord/Vesktop` or `rustdesk/rustdesk`).

Installing downloads the matching native package for this machine, verifies it
through libdnf5 (Fedora) or apt-get --simulate (Debian/Ubuntu), and installs it
cleanly. Once installed, Brim's sideload checker keeps watching it for updates.
"""

from __future__ import annotations

import platform
import re

from ..core.platform import distro_info
from ..core.sideload import (
    CURATED_UPSTREAM,
    fetch_release,
    parse_forge,
    pick_asset,
    version_of_tag,
)
from .base import Backend, Package, Source, State

DIRECT_REPO_RE = re.compile(
    r"^(?:(github|gitlab|codeberg):)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$"
)

FORMAT_LABELS = {
    "rpm": ".rpm",
    "deb": ".deb",
    "pacman": ".pkg.tar.zst",
    "appimage": ".AppImage",
}


def _preferred_formats() -> tuple[str, ...]:
    native = distro_info().native
    if native == "dnf":
        return ("rpm", "appimage")
    if native == "apt":
        return ("deb", "appimage")
    if native == "pacman":
        return ("pacman", "appimage")
    return ("appimage",)


def _forge_homepage(source_spec: str) -> str:
    if source_spec.startswith("github:"):
        return f"https://github.com/{source_spec[7:]}/releases"
    if source_spec.startswith("gitlab:"):
        return f"https://gitlab.com/{source_spec[7:]}/-/releases"
    if source_spec.startswith("codeberg:"):
        return f"https://codeberg.org/{source_spec[9:]}/releases"
    if source_spec.startswith("redirect:"):
        return source_spec[9:]
    return ""


class UpstreamBackend(Backend):
    id = "upstream"
    label = "Upstream"
    icon = "folder-download"
    needs_root = False  # Root escalation happens per asset format in TransactionRunner.

    @property
    def available(self) -> bool:
        return True

    def load(self) -> list[Package]:
        """Search-driven catalog so startup stays instant."""
        return []

    def _pick_format_for(self, formats: tuple[str, ...]) -> str:
        for wanted in _preferred_formats():
            if wanted in formats:
                return wanted
        return ""

    def search_remote(self, query: str) -> list[Package]:
        query = query.strip()
        if len(query) < 2:
            return []

        # Direct forge lookup: "owner/repo", "github:owner/repo", "gitlab:owner/repo",
        # "codeberg:owner/repo", or full forge URL.
        direct_spec = parse_forge(query)
        if not direct_spec:
            m = DIRECT_REPO_RE.match(query)
            if m and not query.lower().startswith("ppa:"):
                forge = (m.group(1) or "github").lower()
                direct_spec = f"{forge}:{m.group(2)}/{m.group(3)}"
        if direct_spec:
            direct_hit = self._resolve_direct(direct_spec)
            if direct_hit:
                return [direct_hit]

        low = query.lower()
        tokens = [t for t in low.split() if t]
        norm = re.sub(r"[-_.\s]+", "", low)

        scored: list[tuple[tuple, Package]] = []
        for entry in CURATED_UPSTREAM:
            fmt = self._pick_format_for(entry.get("formats", ()))
            if not fmt:
                continue
            name = entry["name"]
            eid = entry["id"]
            aliases = entry.get("aliases", ())
            keywords = entry.get("keywords", ())
            summary = entry.get("summary", "")

            name_low = name.lower()
            name_norm = re.sub(r"[-_.\s]+", "", name_low)
            id_norm = re.sub(r"[-_.\s]+", "", eid.lower())
            hay = " ".join([name_low, eid.lower(), *aliases, *keywords, summary.lower()])

            if not ((norm and (norm in name_norm or norm in id_norm)) or all(tok in hay for tok in tokens)):
                continue

            if low in (name_low, eid.lower()) or norm in (name_norm, id_norm) or low in aliases:
                rank_bucket = 0
            elif name_low.startswith(low) or name_norm.startswith(norm):
                rank_bucket = 1
            elif low in name_low or any(low in a for a in aliases):
                rank_bucket = 2
            else:
                rank_bucket = 3

            src_spec = entry["source"]
            forge_name = src_spec.split(":", 1)[0]
            forge_label = {
                "github": "GitHub",
                "gitlab": "GitLab",
                "codeberg": "Codeberg",
                "redirect": "Vendor",
            }.get(forge_name, "Upstream")

            pkg = Package(
                key=f"{eid}::{fmt}",
                name=name,
                version="latest release",
                summary=summary,
                source=self.id,
                origin=f"{forge_label} ({FORMAT_LABELS[fmt]})",
                state=State.AVAILABLE,
                arch=platform.machine(),
                url=_forge_homepage(src_spec),
                description=(
                    f"{summary}\n\n"
                    f"Direct upstream {FORMAT_LABELS[fmt]} release from {forge_label}. "
                    "Brim verifies native packages before installing and tracks future "
                    "releases automatically."
                ),
                extra={
                    "upstream_source": src_spec,
                    "pkg_format": fmt,
                    "pkg_id": eid,
                    "sideloaded": True,
                },
            )
            scored.append(((rank_bucket, 0 if fmt != "appimage" else 1, name_low), pkg))

        scored.sort(key=lambda pair: pair[0])
        return [pkg for _, pkg in scored[:25]]

    def _resolve_direct(self, source_spec: str) -> Package | None:
        try:
            tag, assets, rel_url = fetch_release(source_spec)
        except Exception:
            return None
        if not assets:
            return None
        info = distro_info()
        machine = platform.machine()
        chosen_fmt = ""
        asset_name = ""
        asset_url = ""
        for fmt in _preferred_formats():
            n, u = pick_asset(assets, fmt, arch=machine, distro_id=info.id)
            if u:
                chosen_fmt, asset_name, asset_url = fmt, n, u
                break
        if not asset_url:
            return None

        forge, slug = source_spec.split(":", 1)
        forge_label = {
            "github": "GitHub",
            "gitlab": "GitLab",
            "codeberg": "Codeberg",
            "redirect": "Vendor",
        }.get(forge, forge.title())
        repo_name = slug.rsplit("/", 1)[-1]
        ver = version_of_tag(tag) or "latest"
        return Package(
            key=f"direct::{source_spec}::{chosen_fmt}",
            name=repo_name,
            version=ver,
            summary=f"Direct upstream {FORMAT_LABELS[chosen_fmt]} release ({asset_name})",
            source=self.id,
            origin=f"{forge_label} ({FORMAT_LABELS[chosen_fmt]})",
            state=State.AVAILABLE,
            arch=machine,
            url=rel_url or _forge_homepage(source_spec),
            description=(
                f"Release {tag or ver} from {slug}.\n"
                f"Asset: {asset_name}\n\n"
                "Brim verifies native packages before installing and tracks future releases."
            ),
            extra={
                "upstream_source": source_spec,
                "pkg_format": chosen_fmt,
                "asset_url": asset_url,
                "asset_name": asset_name,
                "release_url": rel_url,
                "sideloaded": True,
            },
        )

    def resolve_asset(self, pkg: Package) -> tuple[str, str, str, str]:
        """Return (version, pkg_format, asset_name, asset_url) for an upstream package."""
        if pkg.extra.get("asset_url") and pkg.extra.get("asset_name"):
            return (
                pkg.version,
                pkg.extra.get("pkg_format", "appimage"),
                pkg.extra["asset_name"],
                pkg.extra["asset_url"],
            )
        source_spec = pkg.extra.get("upstream_source", "")
        if not source_spec:
            raise RuntimeError(f"No upstream source configured for {pkg.name}")

        tag, assets, _rel = fetch_release(source_spec)
        info = distro_info()
        machine = platform.machine()
        preferred = pkg.extra.get("pkg_format", "")
        order = [preferred] + [f for f in _preferred_formats() if f != preferred]
        for fmt in order:
            if not fmt:
                continue
            name, url = pick_asset(assets, fmt, arch=machine, distro_id=info.id)
            if url:
                return version_of_tag(tag) or pkg.version, fmt, name, url

        raise RuntimeError(
            f"No compatible package ({', '.join(order)}) found in the latest release of {source_spec}"
        )

    def details(self, pkg: Package) -> dict:
        try:
            ver, fmt, asset_name, asset_url = self.resolve_asset(pkg)
            return {
                "description": (
                    f"{pkg.summary}\n\n"
                    f"Latest upstream version: {ver}\n"
                    f"Package file: {asset_name}\n\n"
                    f"Source: {pkg.extra.get('upstream_source', '')}"
                ),
                "url": pkg.url,
                "packager": f"Upstream ({FORMAT_LABELS.get(fmt, fmt)})",
            }
        except Exception:
            return {}

    def sources(self) -> list[Source]:
        formats = ", ".join(FORMAT_LABELS[f] for f in _preferred_formats())
        return [
            Source(
                key="upstream-releases",
                name="Upstream direct releases",
                backend=self.id,
                enabled=True,
                description=f"{len(CURATED_UPSTREAM)} curated apps + live owner/repo lookup ({formats})",
                url="https://github.com",
                removable=False,
                toggleable=False,
            )
        ]

    def install_cmd(self, pkgs: list[Package]) -> list[str]:
        raise NotImplementedError("Upstream releases are downloaded and verified by Brim")

    def remove_cmd(self, pkgs: list[Package]) -> list[str]:
        raise NotImplementedError("Remove installed packages from their native source")

    def upgrade_cmd(self, pkgs: list[Package]) -> list[str]:
        raise NotImplementedError("Upstream updates are handled by Brim's sideload updater")
