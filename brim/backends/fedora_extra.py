"""Extra Fedora repository search: RPM Fusion (Free & Nonfree) and Terra (Fyra Labs).

Stock Fedora ships without RPM Fusion (codecs, Steam, VLC, NVIDIA drivers, unrar)
and without Terra (hundreds of modern desktop apps and CLI tools packaged as native
RPMs: Zed, Ghostty, Vesktop, CoolerControl, Starship, Brave, and more).

This backend caches their lightweight repodata indexes locally so Fedora users can
discover and install packages from RPM Fusion and Terra straight from Browse — even
before enabling those repositories. Installing enables the matching repository and
pulls the native RPM in one transparent DNF5 transaction.
"""

from __future__ import annotations

import gzip
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..core.platform import distro_info
from .base import Backend, Package, Source, State

UA = {"User-Agent": "Brim/1.2.0 (Linux package manager)"}
TIMEOUT = 18
CACHE_TTL = 86400  # 24 hours

DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
CACHE_DIR = DATA_HOME / "brim/fedora-extra"
SRC_ARCHES = frozenset({"src", "nosrc"})

RPMFUSION_FREE_RPM = (
    "https://mirrors.rpmfusion.org/free/fedora/"
    "rpmfusion-free-release-$(rpm -E %fedora).noarch.rpm"
)
RPMFUSION_NONFREE_RPM = (
    "https://mirrors.rpmfusion.org/nonfree/fedora/"
    "rpmfusion-nonfree-release-$(rpm -E %fedora).noarch.rpm"
)
TERRA_INSTALL_SNIPPET = (
    "dnf5 install -y --nogpgcheck "
    "--repofrompath 'terra,https://repos.fyralabs.com/terra$releasever' terra-release"
)
TERRA_EXTRAS_SNIPPET = f"{TERRA_INSTALL_SNIPPET} && dnf5 install -y terra-release-extras"


def _decompress(data: bytes, filename: str) -> bytes:
    low = filename.lower()
    if low.endswith(".gz"):
        return gzip.decompress(data)
    if low.endswith(".zst") or low.endswith(".zstd"):
        # Python 3.14+ stdlib compression.zstd
        try:
            from compression import zstd  # type: ignore

            return zstd.decompress(data)
        except Exception:
            pass
        try:
            import zstandard  # type: ignore

            dctx = zstandard.ZstdDecompressor()
            with dctx.stream_reader(data) as reader:
                return reader.read()
        except Exception:
            pass
        if shutil.which("zstd"):
            proc = subprocess.run(
                ["zstd", "-dc"],
                input=data,
                capture_output=True,
                timeout=30,
            )
            if proc.returncode == 0:
                return proc.stdout
        raise RuntimeError("zstd decompression unavailable")
    if low.endswith(".xz"):
        import lzma

        return lzma.decompress(data)
    return data


def _fedora_release_tag() -> str:
    info = distro_info()
    ver = (info.version_id or "").strip()
    if ver.isdigit():
        return ver
    if "rawhide" in (info.pretty_name or "").lower():
        return "rawhide"
    return "44"


def _repo_specs() -> list[dict[str, str]]:
    ver = _fedora_release_tag()
    arch = platform.machine() or "x86_64"
    if ver == "rawhide":
        rf_free = f"https://download1.rpmfusion.org/free/fedora/development/rawhide/Everything/{arch}/os"
        rf_nonfree = f"https://download1.rpmfusion.org/nonfree/fedora/development/rawhide/Everything/{arch}/os"
        terra_base = "https://repos.fyralabs.com/terrarawhide"
        terra_extras = "https://repos.fyralabs.com/terrarawhide-extras"
    else:
        rf_free = f"https://download1.rpmfusion.org/free/fedora/releases/{ver}/Everything/{arch}/os"
        rf_nonfree = f"https://download1.rpmfusion.org/nonfree/fedora/releases/{ver}/Everything/{arch}/os"
        terra_base = f"https://repos.fyralabs.com/terra{ver}"
        terra_extras = f"https://repos.fyralabs.com/terra{ver}-extras"

    return [
        {
            "id": "rpmfusion-free",
            "label": "RPM Fusion Free",
            "base": rf_free,
            "match_prefix": "rpmfusion-free",
            "home": "https://rpmfusion.org/",
        },
        {
            "id": "rpmfusion-nonfree",
            "label": "RPM Fusion Nonfree",
            "base": rf_nonfree,
            "match_prefix": "rpmfusion-nonfree",
            "home": "https://rpmfusion.org/",
        },
        {
            "id": "terra",
            "label": "Terra (Fyra Labs)",
            "base": terra_base,
            "match_prefix": "terra",
            "home": "https://terra.fyralabs.com/",
        },
        {
            "id": "terra-extras",
            "label": "Terra Extras",
            "base": terra_extras,
            "match_prefix": "terra-extras",
            "home": "https://terra.fyralabs.com/",
        },
    ]


def _fetch_primary_index(repo: dict[str, str]) -> list[dict]:
    base = repo["base"].rstrip("/")
    req = urllib.request.Request(f"{base}/repodata/repomd.xml", headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        repomd = ET.fromstring(resp.read())

    ns = {"r": "http://linux.duke.edu/metadata/repo"}
    primary_href = ""
    for data_el in repomd.findall("r:data", ns):
        if data_el.attrib.get("type") == "primary":
            loc = data_el.find("r:location", ns)
            if loc is not None and loc.attrib.get("href"):
                primary_href = loc.attrib["href"]
                break
    if not primary_href:
        return []

    req2 = urllib.request.Request(f"{base}/{primary_href}", headers=UA)
    with urllib.request.urlopen(req2, timeout=TIMEOUT + 10) as resp:
        raw = resp.read()
    xml_bytes = _decompress(raw, primary_href)

    # Parse compact entries keeping newest EVR per package name.
    root = ET.fromstring(xml_bytes)
    pns = {"c": "http://linux.duke.edu/metadata/common"}
    seen: dict[str, dict] = {}
    machine = platform.machine() or "x86_64"
    preferred_arches = {machine, "noarch"}

    for pkg_el in root.findall("c:package", pns):
        name = (pkg_el.findtext("c:name", "", pns) or "").strip()
        arch = (pkg_el.findtext("c:arch", "", pns) or "").strip()
        if not name or arch in SRC_ARCHES:
            continue
        if arch not in preferred_arches and name in seen:
            continue
        if name in seen and seen[name]["arch"] in preferred_arches and arch not in preferred_arches:
            continue
        ver_el = pkg_el.find("c:version", pns)
        ver = ""
        if ver_el is not None:
            v = ver_el.attrib.get("ver", "")
            rel = ver_el.attrib.get("rel", "")
            ver = f"{v}-{rel}" if rel else v
        size_el = pkg_el.find("c:size", pns)
        size = 0
        if size_el is not None:
            raw_sz = size_el.attrib.get("package") or size_el.attrib.get("installed") or "0"
            if raw_sz.isdigit():
                size = int(raw_sz)
        summary = (pkg_el.findtext("c:summary", "", pns) or "").strip()
        desc = (pkg_el.findtext("c:description", "", pns) or "").strip()
        url = (pkg_el.findtext("c:url", "", pns) or "").strip()

        seen[name] = {
            "name": name,
            "version": ver,
            "arch": arch,
            "size": size,
            "summary": summary[:200],
            "description": desc[:600],
            "url": url,
            "repo_id": repo["id"],
            "repo_label": repo["label"],
        }
    return list(seen.values())


class FedoraExtraBackend(Backend):
    """Searchable RPM Fusion & Terra index for Fedora systems."""

    id = "fedora_extra"
    label = "Fusion & Terra"
    icon = "package-x-generic"
    needs_root = True

    def __init__(self, enabled_repo_ids: set[str] | None = None) -> None:
        self.enabled_repo_ids = enabled_repo_ids or set()
        self._indexes: dict[str, list[dict]] = {}

    @property
    def available(self) -> bool:
        return self.has("dnf5") and (
            Path("/etc/fedora-release").exists()
            or distro_info().id in ("fedora", "nobara", "ultramarine")
        )

    def load(self) -> list[Package]:
        """Nothing up front; indexes load lazily and cache on disk on first search."""
        return []

    def _repo_already_enabled(self, repo: dict[str, str]) -> bool:
        low_ids = {r.lower() for r in self.enabled_repo_ids}
        rid = repo["id"]
        if rid == "rpmfusion-free":
            return any(r == "rpmfusion-free" or r.startswith("rpmfusion-free-") for r in low_ids)
        if rid == "rpmfusion-nonfree":
            return any(r == "rpmfusion-nonfree" or r.startswith("rpmfusion-nonfree-") for r in low_ids)
        if rid == "terra":
            return "terra" in low_ids
        if rid == "terra-extras":
            return "terra-extras" in low_ids
        return False

    def _load_one(self, repo: dict[str, str]) -> list[dict]:
        rid = repo["id"]
        if rid in self._indexes:
            return self._indexes[rid]

        ver = _fedora_release_tag()
        cache_path = CACHE_DIR / f"{rid}-{ver}.json"
        if cache_path.exists() and time.time() - cache_path.stat().st_mtime < CACHE_TTL:
            try:
                data = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(data, list) and data:
                    self._indexes[rid] = data
                    return data
            except Exception:
                pass

        try:
            entries = _fetch_primary_index(repo)
            if entries:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps(entries), encoding="utf-8")
                self._indexes[rid] = entries
                return entries
        except Exception:
            pass
        return []

    def search_remote(self, query: str) -> list[Package]:
        query = query.strip()
        if not self.available or len(query) < 2:
            return []

        specs = [r for r in _repo_specs() if not self._repo_already_enabled(r)]
        if not specs:
            return []

        all_entries: list[dict] = []
        with ThreadPoolExecutor(max_workers=len(specs)) as pool:
            for chunk in pool.map(self._load_one, specs):
                all_entries.extend(chunk)

        low = query.lower()
        tokens = [t for t in low.split() if t]
        norm = re.sub(r"[-_.\s]+", "", low)

        hits: list[tuple[tuple, dict]] = []
        for entry in all_entries:
            name = entry["name"]
            name_low = name.lower()
            name_norm = re.sub(r"[-_.\s]+", "", name_low)
            summary_low = entry.get("summary", "").lower()
            desc_low = entry.get("description", "").lower()
            hay = f"{name_low} {summary_low} {desc_low}"

            matched = (
                (norm and norm in name_norm)
                or all(tok in hay for tok in tokens)
            )
            if not matched:
                continue

            is_dev = name_low.endswith(("-devel", "-debuginfo", "-debugsource", "-doc", "-static"))
            if name_low == low or name_norm == norm:
                rank_bucket = 0
            elif name_low.startswith(low) or name_norm.startswith(norm):
                rank_bucket = 1
            elif low in name_low or norm in name_norm:
                rank_bucket = 2
            elif all(tok in f"{name_low} {summary_low}" for tok in tokens):
                rank_bucket = 3
            else:
                rank_bucket = 4

            hits.append(((rank_bucket, 1 if is_dev else 0, name_low), entry))

        hits.sort(key=lambda pair: pair[0])
        out: list[Package] = []
        seen_names: set[str] = set()
        for _, entry in hits:
            name = entry["name"]
            if name in seen_names:
                continue
            seen_names.add(name)
            rid = entry["repo_id"]
            label = entry["repo_label"]
            out.append(
                Package(
                    key=f"{rid}::{name}",
                    name=name,
                    version=entry.get("version", ""),
                    summary=entry.get("summary", "") or f"Available in {label}",
                    source=self.id,
                    origin=label,
                    state=State.AVAILABLE,
                    arch=entry.get("arch", ""),
                    size=int(entry.get("size") or 0),
                    url=entry.get("url", ""),
                    description=(
                        f"{entry.get('description') or entry.get('summary') or ''}\n\n"
                        f"Installing enables the {label} repository automatically and installs "
                        "this native RPM via DNF5."
                    ).strip(),
                    extra={
                        "repo_id": rid,
                        "repo_label": label,
                        "pkg": name,
                    },
                )
            )
            if len(out) >= 45:
                break
        return out

    def sources(self) -> list[Source]:
        if not self.available:
            return []
        out: list[Source] = []
        for spec in _repo_specs():
            enabled = self._repo_already_enabled(spec)
            out.append(
                Source(
                    key=spec["id"],
                    name=spec["label"],
                    backend=self.id,
                    enabled=enabled,
                    description=(
                        "Enabled in DNF5"
                        if enabled
                        else "Searchable in Browse — auto-enables on first install"
                    ),
                    url=spec["home"],
                    removable=False,
                    toggleable=False,
                )
            )
        return out

    @staticmethod
    def enable_terra_cmd() -> list[str]:
        return ["sh", "-c", TERRA_INSTALL_SNIPPET]

    def install_cmd(self, pkgs: list[Package]) -> list[str]:
        repo_ids = {p.extra.get("repo_id", "") for p in pkgs}
        parts: list[str] = []
        rf_rpms: list[str] = []
        if "rpmfusion-free" in repo_ids and not self._repo_already_enabled({"id": "rpmfusion-free"}):
            rf_rpms.append(RPMFUSION_FREE_RPM)
        if "rpmfusion-nonfree" in repo_ids and not self._repo_already_enabled({"id": "rpmfusion-nonfree"}):
            rf_rpms.append(RPMFUSION_NONFREE_RPM)
        if rf_rpms:
            parts.append("dnf5 install -y " + " ".join(rf_rpms))

        if "terra-extras" in repo_ids and not self._repo_already_enabled({"id": "terra-extras"}):
            parts.append(TERRA_EXTRAS_SNIPPET)
        elif "terra" in repo_ids and not self._repo_already_enabled({"id": "terra"}):
            parts.append(TERRA_INSTALL_SNIPPET)

        names = " ".join(shlex.quote(p.extra.get("pkg") or p.name) for p in pkgs)
        parts.append(f"dnf5 install -y {names}")
        return ["sh", "-c", " && ".join(parts)]

    def remove_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["dnf5", "remove", "-y", *(p.extra.get("pkg") or p.name for p in pkgs)]

    def upgrade_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["dnf5", "upgrade", "-y", *(p.extra.get("pkg") or p.name for p in pkgs)]
