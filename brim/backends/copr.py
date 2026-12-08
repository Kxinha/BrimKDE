"""COPR backend.

Searches across every public COPR project, ranks by name match and active
Fedora chroot compatibility for this machine, supports direct owner/project
lookup, and enables the selected repo automatically when installing.
"""

from __future__ import annotations

import json
import platform
import re
import shlex
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from ..core.platform import distro_info
from .base import Backend, Package, Source, State

API = "https://copr.fedorainfracloud.org/api_3"
UA = {"User-Agent": "Brim/1.2.0 (Linux package manager)"}
TIMEOUT = 18
MAX_PROJECTS = 16
COPR_REF_RE = re.compile(r"^([a-zA-Z0-9._@-]+)/([a-zA-Z0-9._-]+)$")


def _get(path: str, **params) -> dict:
    qs = urllib.parse.urlencode(params)
    url = f"{API}/{path}?{qs}" if qs else f"{API}/{path}"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.load(r)


def _target_chroots() -> tuple[str, str]:
    """Return (exact_fedora_chroot, rawhide_chroot) for this machine."""
    arch = platform.machine() or "x86_64"
    info = distro_info()
    ver = info.version_id
    exact = f"fedora-{ver}-{arch}" if ver.isdigit() else ""
    rawhide = f"fedora-rawhide-{arch}"
    return exact, rawhide


class CoprBackend(Backend):
    id = "copr"
    label = "COPR"
    icon = "applications-development"
    needs_root = True

    def __init__(self, enabled_repo_ids: set[str] | None = None) -> None:
        self.enabled_repo_ids = enabled_repo_ids or set()

    @property
    def available(self) -> bool:
        return self.has("dnf5")

    def load(self) -> list[Package]:
        """Nothing up front. COPR is far too large to mirror locally."""
        return []

    def _is_enabled(self, owner: str, project: str) -> bool:
        needle = f"copr:copr.fedorainfracloud.org:{owner}:{project}".lower()
        return needle in {r.lower() for r in self.enabled_repo_ids}

    def _lookup_direct(self, owner: str, project: str) -> list[Package]:
        try:
            proj = _get("project", ownername=owner, projectname=project)
        except Exception:
            return []
        if not proj or not proj.get("name"):
            return []
        return self._build_packages_for(proj, project, self._packages_of(proj), max_pkgs=12)

    def search_remote(self, query: str) -> list[Package]:
        query = query.strip()
        if len(query) < 2:
            return []

        direct = COPR_REF_RE.match(query)
        if direct:
            return self._lookup_direct(direct.group(1), direct.group(2))

        if len(query) < 3:
            return []
        try:
            data = _get("project/search", query=query)
        except Exception:
            return []

        items = data.get("items", []) or []
        if not items:
            return []

        exact_chroot, rawhide_chroot = _target_chroots()
        low = query.lower()
        norm = re.sub(r"[-_\s]+", "", low)

        def rank_project(proj: dict) -> tuple:
            owner = (proj.get("ownername") or "").lower()
            name = (proj.get("name") or "").lower()
            name_norm = re.sub(r"[-_\s]+", "", name)
            chroots = set((proj.get("chroot_repos") or {}).keys())
            enabled = self._is_enabled(owner, name)

            if name == low or name_norm == norm:
                name_rank = 0
            elif name.startswith(low) or name_norm.startswith(norm):
                name_rank = 1
            elif low in name or norm in name_norm:
                name_rank = 2
            elif low in owner:
                name_rank = 3
            else:
                name_rank = 4

            if exact_chroot and exact_chroot in chroots:
                chroot_rank = 0
            elif rawhide_chroot in chroots:
                chroot_rank = 1
            elif any(c.startswith("fedora-") for c in chroots):
                chroot_rank = 2
            else:
                chroot_rank = 3

            return (
                0 if enabled else 1,
                chroot_rank,
                name_rank,
                -len(chroots),
                name,
            )

        items.sort(key=rank_project)
        projects = items[:MAX_PROJECTS]

        out: list[Package] = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(self._packages_of, p): p for p in projects}
            for fut in as_completed(futures, timeout=TIMEOUT + 6):
                proj = futures[fut]
                try:
                    names = fut.result()
                except Exception:
                    names = []
                out.extend(self._build_packages_for(proj, query, names, max_pkgs=5))

        out.sort(
            key=lambda p: (
                not p.extra.get("repo_enabled"),
                not p.extra.get("fedora_match"),
                0 if p.name.lower() == low else 1 if low in p.name.lower() else 2,
                p.name.lower(),
            )
        )
        return out[:50]

    def _build_packages_for(
        self, proj: dict, query: str, names: list[str], max_pkgs: int = 4
    ) -> list[Package]:
        owner = proj.get("ownername", "")
        name = proj.get("name", "")
        desc = (proj.get("description") or "").strip().replace("\n", " ")
        chroots = sorted((proj.get("chroot_repos") or {}).keys())
        exact_chroot, rawhide_chroot = _target_chroots()
        fedora_match = (exact_chroot in chroots) if exact_chroot else (rawhide_chroot in chroots)
        fedora_chroots = [c for c in chroots if c.startswith("fedora-")]
        enabled = self._is_enabled(owner, name)

        low = query.lower()
        hits = [n for n in names if low in n.lower()] or names[:2]
        if not hits:
            return []

        chroot_note = ""
        if fedora_match and exact_chroot:
            chroot_note = f"Builds for {exact_chroot}"
        elif fedora_chroots:
            chroot_note = f"Chroots: {', '.join(fedora_chroots[:3])}"

        summary = desc[:160] if desc else f"From COPR {owner}/{name}"
        full_desc = desc
        if chroot_note:
            full_desc = f"{full_desc}\n\n{chroot_note}".strip()

        results: list[Package] = []
        for pkg_name in hits[:max_pkgs]:
            results.append(
                Package(
                    key=f"{owner}/{name}#{pkg_name}",
                    name=pkg_name,
                    version="copr build",
                    summary=summary,
                    source=self.id,
                    origin=f"{owner}/{name}",
                    state=State.AVAILABLE,
                    description=full_desc,
                    url=f"https://copr.fedorainfracloud.org/coprs/{owner}/{name}/",
                    extra={
                        "owner": owner,
                        "project": name,
                        "pkg": pkg_name,
                        "repo_enabled": enabled,
                        "fedora_match": fedora_match,
                        "chroots": fedora_chroots[:8],
                    },
                )
            )
        return results

    @staticmethod
    def _packages_of(project: dict) -> list[str]:
        try:
            data = _get(
                "package/list",
                ownername=project.get("ownername", ""),
                projectname=project.get("name", ""),
            )
            return [i["name"] for i in data.get("items", []) if i.get("name")]
        except Exception:
            return []

    def sources(self) -> list[Source]:
        """Enabled COPRs are reported by the dnf backend, not duplicated here."""
        return []

    def install_cmd(self, pkgs: list[Package]) -> list[str]:
        """Enable each project, then install the packages in one dnf call."""
        parts: list[str] = []
        projects = {f"{p.extra['owner']}/{p.extra['project']}" for p in pkgs}
        for proj in sorted(projects):
            parts.append(f"dnf5 copr enable -y {shlex.quote(proj)}")
        names = " ".join(shlex.quote(name) for name in sorted({p.extra["pkg"] for p in pkgs}))
        parts.append(f"dnf5 install -y {names}")
        return ["sh", "-c", " && ".join(parts)]

    def remove_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["dnf5", "remove", "-y", *[p.extra["pkg"] for p in pkgs]]

    def upgrade_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["dnf5", "upgrade", "-y", *[p.extra["pkg"] for p in pkgs]]
