"""Debian Extrepo external repository backend.

Uses Debian's official extrepo-data catalog (300+ curated third-party APT
repositories with GPG key verification) and manages them through `extrepo`.
"""

from __future__ import annotations

import os
import shlex
import time
import urllib.request
from pathlib import Path

from ..core.platform import distro_info
from .apt import DPKG_NONINTERACTIVE
from .base import Backend, Package, Source, State

INDEX_BASE = "https://extrepo-team.pages.debian.net/extrepo-data/debian"
FALLBACK_CODENAME = "trixie"
UA = {"User-Agent": "Brim (Linux package manager)"}
TIMEOUT = 15
CACHE_TTL = 86400

DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
STATE_DIR = DATA_HOME / "brim"
CACHE = STATE_DIR / "extrepo-index.yaml"
SOURCES_DIR = Path("/etc/apt/sources.list.d")


def _parse_extrepo_yaml(text: str) -> list[dict[str, str]]:
    """Parse Debian extrepo's flat index.yaml without requiring PyYAML."""
    entries: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    in_source = False

    for raw in text.splitlines():
        if not raw or raw.startswith("#") or raw == "---":
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 0 and line.endswith(":"):
            if current:
                entries.append(current)
            name = line[:-1].strip().strip("'\"")
            current = {"name": name, "description": "", "policy": "main", "uri": "", "suites": ""}
            in_source = False
        elif current is not None and indent == 2:
            in_source = line == "source:"
            key, sep, val = line.partition(":")
            if sep:
                val = val.strip().strip("'\"")
                if key == "description":
                    current["description"] = val
                elif key == "policy":
                    current["policy"] = val
        elif current is not None and in_source and indent >= 4:
            key, sep, val = line.partition(":")
            if sep:
                val = val.strip().strip("'\"")
                if key == "URIs" and not current["uri"]:
                    current["uri"] = val
                elif key == "Suites" and not current["suites"]:
                    current["suites"] = val

    if current:
        entries.append(current)
    return entries


def _enabled_repos() -> set[str]:
    found: set[str] = set()
    if not SOURCES_DIR.exists():
        return found
    for path in SOURCES_DIR.glob("extrepo_*.sources"):
        stem = path.stem
        if stem.startswith("extrepo_"):
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "Enabled: no" not in content:
                found.add(stem[len("extrepo_"):])
    return found


class ExtrepoBackend(Backend):
    id = "extrepo"
    label = "Extrepo"
    icon = "applications-development"
    needs_root = True

    def __init__(self) -> None:
        self._catalog: list[dict[str, str]] = []

    @property
    def available(self) -> bool:
        return self.has("apt-get")

    def _codename(self) -> str:
        code = distro_info().codename
        if code in {"bookworm", "trixie", "forky", "sid"}:
            return code
        return FALLBACK_CODENAME

    def _load_catalog(self) -> list[dict[str, str]]:
        if self._catalog:
            return self._catalog
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if CACHE.exists() and time.time() - CACHE.stat().st_mtime < CACHE_TTL:
            try:
                self._catalog = _parse_extrepo_yaml(CACHE.read_text(encoding="utf-8", errors="replace"))
                if self._catalog:
                    return self._catalog
            except OSError:
                pass
        for codename in (self._codename(), FALLBACK_CODENAME):
            url = f"{INDEX_BASE}/{codename}/index.yaml"
            try:
                req = urllib.request.Request(url, headers=UA)
                with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
                    raw = response.read().decode("utf-8", errors="replace")
                CACHE.write_text(raw, encoding="utf-8")
                self._catalog = _parse_extrepo_yaml(raw)
                if self._catalog:
                    return self._catalog
            except Exception:
                continue
        return self._catalog

    def load(self) -> list[Package]:
        """Nothing up front. Search triggers catalog lookup."""
        return []

    def search_remote(self, query: str) -> list[Package]:
        query = query.strip()
        if len(query) < 2:
            return []
        low = query.lower()
        enabled = _enabled_repos()
        out: list[Package] = []
        for item in self._load_catalog():
            name = item["name"]
            desc = item["description"]
            if low not in name.lower() and low not in desc.lower():
                continue
            policy = item["policy"] or "main"
            is_on = name in enabled
            out.append(
                Package(
                    key=name,
                    name=name,
                    version=policy,
                    summary=desc[:160] or f"Debian Extrepo repository ({policy})",
                    source=self.id,
                    origin=f"extrepo · {policy}",
                    state=State.INSTALLED if is_on else State.AVAILABLE,
                    description=(
                        f"{desc}\n\nEnabling this curated external repository adds its signed APT "
                        f"source ({item['uri'] or 'upstream'}) and refreshes APT so its packages "
                        "appear in Browse."
                    ).strip(),
                    url=item["uri"] or f"https://salsa.debian.org/extrepo-team/extrepo-data/-/blob/master/repos/debian/{name}.yaml",
                    extra={
                        "policy": policy,
                        "uri": item["uri"],
                        "repo_enabled": is_on,
                    },
                )
            )

        out.sort(
            key=lambda p: (
                0 if p.name.lower() == low else 1 if p.name.lower().startswith(low) else 2,
                p.name.lower(),
            )
        )
        return out[:40]

    def sources(self) -> list[Source]:
        out: list[Source] = []
        for name in sorted(_enabled_repos()):
            out.append(
                Source(
                    key=name,
                    name=name,
                    backend=self.id,
                    enabled=True,
                    description="Enabled via Debian Extrepo",
                    url=f"https://salsa.debian.org/extrepo-team/extrepo-data/-/blob/master/repos/debian/{name}.yaml",
                    removable=True,
                    toggleable=False,
                )
            )
        if not out:
            out.append(
                Source(
                    key="extrepo-catalog",
                    name="Debian Extrepo catalog",
                    backend=self.id,
                    enabled=True,
                    description="Curated third-party APT repositories (search in Browse to enable)",
                    url="https://salsa.debian.org/extrepo-team/extrepo-data",
                    removable=False,
                    toggleable=False,
                )
            )
        return out

    def remove_source(self, key: str) -> list[str]:
        return ["sh", "-c", f"extrepo disable {shlex.quote(key)} && apt-get update"]

    def set_source_enabled(self, key: str, enabled: bool) -> list[str]:
        raise NotImplementedError("Enable or remove Extrepo repositories from Browse or Remove source.")

    @staticmethod
    def _ensure_extrepo_snippet(policies: set[str]) -> list[str]:
        opts = " ".join(shlex.quote(o) for o in DPKG_NONINTERACTIVE)
        parts = [
            f"command -v extrepo >/dev/null || (apt-get update && apt-get -y {opts} install extrepo)"
        ]
        for policy in sorted(policies):
            if policy in {"contrib", "non-free"}:
                parts.append(
                    f"sed -i 's/^[[:space:]]*#[[:space:]]*-[[:space:]]*{policy}/- {policy}/' /etc/extrepo/config.yaml"
                )
        return parts

    def enable_repo_cmd(self, name: str, policy: str = "non-free") -> list[str]:
        parts = self._ensure_extrepo_snippet({policy})
        parts.append(f"extrepo enable {shlex.quote(name.strip())}")
        parts.append("apt-get update")
        return ["sh", "-c", " && ".join(parts)]

    def install_cmd(self, pkgs: list[Package]) -> list[str]:
        policies = {p.extra.get("policy", "main") for p in pkgs}
        parts = self._ensure_extrepo_snippet(policies)
        for pkg in pkgs:
            parts.append(f"extrepo enable {shlex.quote(pkg.key)}")
        parts.append("apt-get update")
        return ["sh", "-c", " && ".join(parts)]

    def remove_cmd(self, pkgs: list[Package]) -> list[str]:
        parts = [f"extrepo disable {shlex.quote(pkg.key)}" for pkg in pkgs]
        parts.append("apt-get update")
        return ["sh", "-c", " && ".join(parts)]

    def upgrade_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["apt-get", "update"]
