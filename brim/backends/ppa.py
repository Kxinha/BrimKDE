"""Launchpad PPA community backend for Ubuntu-family systems.

Searches public Ubuntu PPAs via Launchpad's REST API, shows the real PPA page
and published binary packages, and enables the selected PPA through
add-apt-repository before installing with apt-get.
"""

from __future__ import annotations

import json
import re
import shlex
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from .apt import DPKG_NONINTERACTIVE
from .base import Backend, Package, Source, State

API = "https://api.launchpad.net/1.0"
UA = {"User-Agent": "Brim (Linux package manager)"}
TIMEOUT = 12
MAX_OWNERS = 6
PPA_REF_RE = re.compile(r"^(?:ppa:)?([a-z0-9][a-z0-9.+_-]*)/([a-z0-9][a-z0-9.+_-]*)$", re.I)


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return json.load(response)


def _ppa_packages(archive_url: str, query: str) -> list[tuple[str, str]]:
    try:
        data = _get(f"{archive_url}?ws.op=getPublishedBinaries&status=Published&ws.size=30")
    except Exception:
        return []
    seen: dict[str, str] = {}
    for item in data.get("entries") or []:
        name = item.get("binary_package_name") or ""
        ver = item.get("binary_package_version") or ""
        if name and name not in seen:
            seen[name] = ver
    low = query.lower()
    hits = [(n, v) for n, v in seen.items() if low in n.lower()]
    return (hits or list(seen.items()))[:4]


class PpaBackend(Backend):
    id = "ppa"
    label = "PPA"
    icon = "applications-development"
    needs_root = True

    @property
    def available(self) -> bool:
        return self.has("apt-get")

    def load(self) -> list[Package]:
        """Nothing up front. Launchpad hosts tens of thousands of PPAs."""
        return []

    def search_remote(self, query: str) -> list[Package]:
        query = query.strip()
        if len(query) < 3:
            return []

        match = PPA_REF_RE.match(query)
        if match:
            owner, ppa_name = match.group(1).lower(), match.group(2).lower()
            return self._lookup_direct(owner, ppa_name)

        try:
            encoded = urllib.parse.quote(query, safe="")
            people = _get(f"{API}/people?ws.op=find&text={encoded}&ws.size={MAX_OWNERS}").get("entries") or []
        except Exception:
            return []

        if not people:
            return []

        archives: list[tuple[str, dict]] = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = {
                pool.submit(_get, f"{p['self_link']}/ppas"): p.get("name", "")
                for p in people
                if p.get("self_link") and p.get("name")
            }
            for fut in as_completed(futs, timeout=TIMEOUT + 4):
                owner = futs[fut]
                try:
                    entries = fut.result().get("entries") or []
                except Exception:
                    continue
                for ppa in entries[:3]:
                    archives.append((owner, ppa))

        if not archives:
            return []

        out: list[Package] = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {
                pool.submit(_ppa_packages, ppa.get("self_link", ""), query): (owner, ppa)
                for owner, ppa in archives[:10]
                if ppa.get("self_link")
            }
            for fut in as_completed(futs, timeout=TIMEOUT + 6):
                owner, ppa = futs[fut]
                ppa_name = ppa.get("name") or "ppa"
                display = (ppa.get("displayname") or f"{owner}/{ppa_name}").strip()
                desc = (ppa.get("description") or "").strip().replace("\n", " ")
                web_link = ppa.get("web_link") or f"https://launchpad.net/~{owner}/+archive/ubuntu/{ppa_name}"
                try:
                    bins = fut.result()
                except Exception:
                    bins = []
                if not bins:
                    out.append(
                        self._make_pkg(owner, ppa_name, "", "PPA repository", display, desc, web_link)
                    )
                    continue
                for bin_name, bin_ver in bins:
                    out.append(
                        self._make_pkg(owner, ppa_name, bin_name, bin_ver, display, desc, web_link)
                    )

        low = query.lower()
        out.sort(key=lambda p: (0 if low in p.name.lower() else 1, p.name.lower()))
        return out[:36]

    def _lookup_direct(self, owner: str, ppa_name: str) -> list[Package]:
        url = f"{API}/~{urllib.parse.quote(owner, safe='')}/+archive/ubuntu/{urllib.parse.quote(ppa_name, safe='')}"
        try:
            ppa = _get(url)
        except Exception:
            return []
        display = (ppa.get("displayname") or f"{owner}/{ppa_name}").strip()
        desc = (ppa.get("description") or "").strip().replace("\n", " ")
        web_link = ppa.get("web_link") or f"https://launchpad.net/~{owner}/+archive/ubuntu/{ppa_name}"
        bins = _ppa_packages(url, ppa_name)
        if not bins:
            return [self._make_pkg(owner, ppa_name, "", "PPA repository", display, desc, web_link)]
        return [
            self._make_pkg(owner, ppa_name, bin_name, bin_ver, display, desc, web_link)
            for bin_name, bin_ver in bins
        ]

    def _make_pkg(
        self,
        owner: str,
        ppa_name: str,
        bin_name: str,
        version: str,
        display: str,
        desc: str,
        web_link: str,
    ) -> Package:
        ref = f"ppa:{owner}/{ppa_name}"
        key = f"{owner}/{ppa_name}#{bin_name}" if bin_name else f"{owner}/{ppa_name}"
        name = bin_name or f"{owner}/{ppa_name}"
        summary = desc[:160] or f"From Launchpad {display} ({ref})"
        return Package(
            key=key,
            name=name,
            version=version,
            summary=summary,
            source=self.id,
            origin=ref,
            state=State.AVAILABLE,
            description=desc or f"Ubuntu Launchpad PPA {ref}",
            url=web_link,
            extra={
                "owner": owner,
                "ppa": ppa_name,
                "ppa_ref": ref,
                "pkg": bin_name,
            },
        )

    def sources(self) -> list[Source]:
        return [
            Source(
                key="launchpad-ppa",
                name="Ubuntu Launchpad PPAs",
                backend=self.id,
                enabled=True,
                description="Community PPAs searched via Launchpad API",
                url="https://launchpad.net/ubuntu/+ppas",
                removable=False,
                toggleable=False,
            )
        ]

    def set_source_enabled(self, key: str, enabled: bool) -> list[str]:
        raise NotImplementedError("Use the PPA switch above or the PPA chip on Browse.")

    @staticmethod
    def _ensure_tool_snippet() -> str:
        opts = " ".join(shlex.quote(o) for o in DPKG_NONINTERACTIVE)
        return (
            "command -v add-apt-repository >/dev/null || "
            f"(apt-get update && apt-get -y {opts} install software-properties-common)"
        )

    def enable_ppa_cmd(self, ppa_ref: str) -> list[str]:
        ref = ppa_ref.strip()
        if not ref.startswith("ppa:"):
            ref = f"ppa:{ref}"
        script = f"{self._ensure_tool_snippet()} && add-apt-repository -y {shlex.quote(ref)} && apt-get update"
        return ["sh", "-c", script]

    def remove_ppa_cmd(self, ppa_ref: str) -> list[str]:
        ref = ppa_ref.strip()
        if not ref.startswith("ppa:"):
            ref = f"ppa:{ref}"
        script = f"add-apt-repository -y --remove {shlex.quote(ref)} && apt-get update"
        return ["sh", "-c", script]

    def install_cmd(self, pkgs: list[Package]) -> list[str]:
        parts = [self._ensure_tool_snippet()]
        refs = sorted({p.extra["ppa_ref"] for p in pkgs if p.extra.get("ppa_ref")})
        for ref in refs:
            parts.append(f"add-apt-repository -y {shlex.quote(ref)}")
        parts.append("apt-get update")
        bin_names = sorted({p.extra["pkg"] for p in pkgs if p.extra.get("pkg")})
        if bin_names:
            opts = " ".join(shlex.quote(o) for o in DPKG_NONINTERACTIVE)
            quoted = " ".join(shlex.quote(n) for n in bin_names)
            parts.append(f"apt-get -y {opts} --no-remove install -- {quoted}")
        return ["sh", "-c", " && ".join(parts)]

    def remove_cmd(self, pkgs: list[Package]) -> list[str]:
        names = [p.extra.get("pkg") or p.name for p in pkgs]
        return ["apt-get", "-y", *DPKG_NONINTERACTIVE, "remove", "--", *names]

    def upgrade_cmd(self, pkgs: list[Package]) -> list[str]:
        names = [p.extra.get("pkg") or p.name for p in pkgs]
        return ["apt-get", "-y", *DPKG_NONINTERACTIVE, "--no-remove", "--only-upgrade", "install", "--", *names]
