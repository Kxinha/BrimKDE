"""AUR (Arch User Repository) community backend for Arch-family systems.

Searches the official AUR RPC v5 API live without requiring a third-party helper.
Building and installing uses paru or yay when present (escalating through pkexec),
or falls back to Arch's built-in git + makepkg with PACMAN_AUTH=(pkexec).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.parse
import urllib.request

from .base import Backend, Package, Source, State

RPC = "https://aur.archlinux.org/rpc/v5"
UA = {"User-Agent": "Brim (Linux package manager)"}
TIMEOUT = 12
MAX_RESULTS = 40


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return json.load(response)


def _installed_versions() -> dict[str, str]:
    try:
        proc = subprocess.run(
            ["pacman", "--color", "never", "-Q"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=dict(os.environ, LC_ALL="C"),
            timeout=15,
        )
        if proc.returncode != 0:
            return {}
        out: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                out[parts[0]] = parts[1]
        return out
    except (OSError, subprocess.SubprocessError):
        return {}


def _is_newer(candidate: str, installed: str) -> bool:
    if not candidate or not installed or candidate == installed:
        return False
    if shutil.which("vercmp"):
        try:
            proc = subprocess.run(
                ["vercmp", candidate, installed],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=5,
            )
            if proc.returncode == 0:
                return int(proc.stdout.strip() or "0") > 0
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return candidate != installed


class AurBackend(Backend):
    id = "aur"
    label = "AUR"
    icon = "applications-development"
    # Builds must run as a regular user; escalation happens only for pacman via pkexec.
    needs_root = False

    @property
    def available(self) -> bool:
        return self.has("pacman")

    def helper(self) -> str | None:
        if self.has("paru"):
            return "paru"
        if self.has("yay"):
            return "yay"
        if self.has("git") and self.has("makepkg"):
            return "makepkg"
        return None

    def helper_label(self) -> str:
        found = self.helper()
        if found == "paru":
            return "paru (with pkexec)"
        if found == "yay":
            return "yay (with pkexec)"
        if found == "makepkg":
            return "built-in git + makepkg (with pkexec)"
        return "missing git or makepkg (install base-devel and git)"

    def load(self) -> list[Package]:
        """Nothing up front. AUR is far too large to mirror locally."""
        return []

    def search_remote(self, query: str) -> list[Package]:
        if len(query) < 2:
            return []
        try:
            encoded = urllib.parse.quote(query, safe="")
            data = _get(f"{RPC}/search/{encoded}?by=name-desc")
        except Exception:
            return []

        results = data.get("results") or []
        if not results:
            return []

        installed = _installed_versions()
        low = query.lower()

        def rank(item: dict) -> tuple:
            name = (item.get("Name") or "").lower()
            exact = 0 if name == low else 1 if name.startswith(low) else 2 if low in name else 3
            return (
                exact,
                1 if item.get("OutOfDate") else 0,
                -float(item.get("Popularity") or 0.0),
                -int(item.get("NumVotes") or 0),
                name,
            )

        results.sort(key=rank)
        out: list[Package] = []
        for item in results[:MAX_RESULTS]:
            name = item.get("Name") or ""
            if not name:
                continue
            pkgbase = item.get("PackageBase") or name
            version = item.get("Version") or ""
            desc = (item.get("Description") or "").strip()
            votes = int(item.get("NumVotes") or 0)
            pop = float(item.get("Popularity") or 0.0)
            maintainer = item.get("Maintainer") or "Orphan (unmaintained)"
            out_of_date = bool(item.get("OutOfDate"))

            current = installed.get(name, "")
            if current and _is_newer(version, current):
                state = State.UPGRADABLE
            elif current:
                state = State.INSTALLED
            else:
                state = State.AVAILABLE

            origin = f"AUR · {votes} votes"
            if out_of_date:
                origin += " · out of date"

            out.append(
                Package(
                    key=name,
                    name=name,
                    version=version,
                    installed_version=current,
                    summary=desc[:160] or "Arch User Repository package",
                    source=self.id,
                    origin=origin,
                    state=state,
                    description=desc,
                    url=f"https://aur.archlinux.org/packages/{urllib.parse.quote(name, safe='')}",
                    extra={
                        "pkgbase": pkgbase,
                        "votes": votes,
                        "popularity": pop,
                        "maintainer": maintainer,
                        "out_of_date": out_of_date,
                        "upstream_url": item.get("URL") or "",
                        "pkgbuild_url": f"https://aur.archlinux.org/cgit/aur.git/tree/PKGBUILD?h={urllib.parse.quote(pkgbase, safe='')}",
                    },
                )
            )
        return out

    def details(self, pkg: Package) -> dict:
        info: dict = {
            "packager": pkg.extra.get("maintainer", ""),
            "pkgbuild_url": pkg.extra.get("pkgbuild_url", ""),
            "votes": pkg.extra.get("votes", 0),
            "popularity": pkg.extra.get("popularity", 0.0),
            "out_of_date": pkg.extra.get("out_of_date", False),
            "upstream_url": pkg.extra.get("upstream_url", ""),
        }
        try:
            encoded = urllib.parse.quote(pkg.key, safe="")
            data = _get(f"{RPC}/info?arg[]={encoded}")
            entries = data.get("results") or []
            if entries:
                item = entries[0]
                deps = list(item.get("Depends") or []) + list(item.get("MakeDepends") or [])
                opt = [entry.split(":", 1)[0].strip() for entry in (item.get("OptDepends") or [])]
                licenses = item.get("License") or []
                info.update(
                    {
                        "description": item.get("Description") or pkg.description,
                        "packager": item.get("Maintainer") or "Orphan (unmaintained)",
                        "license": ", ".join(licenses) if isinstance(licenses, list) else str(licenses),
                        "requires": deps,
                        "recommends": [o for o in opt if o],
                        "upstream_url": item.get("URL") or "",
                        "votes": int(item.get("NumVotes") or 0),
                        "popularity": float(item.get("Popularity") or 0.0),
                        "out_of_date": bool(item.get("OutOfDate")),
                    }
                )
        except Exception:
            pass
        return info

    def sources(self) -> list[Source]:
        return [
            Source(
                key="aur",
                name="Arch User Repository (AUR)",
                backend=self.id,
                enabled=True,
                description=f"Community PKGBUILDs · builder: {self.helper_label()}",
                url="https://aur.archlinux.org/",
                removable=False,
                toggleable=False,
            )
        ]

    def set_source_enabled(self, key: str, enabled: bool) -> list[str]:
        raise NotImplementedError("Use the AUR switch above or the AUR chip on Browse.")

    def install_cmd(self, pkgs: list[Package]) -> list[str]:
        pkexec = shutil.which("pkexec") or "pkexec"
        names = [p.key for p in pkgs]
        found = self.helper()
        if found == "paru":
            return ["paru", "-S", "--needed", "--noconfirm", "--sudo", pkexec, "--", *names]
        if found == "yay":
            return ["yay", "-S", "--needed", "--noconfirm", "--sudo", pkexec, "--nosudoloop", "--", *names]
        # Displayed in PreviewDialog; TransactionRunner runs git clone + makepkg natively.
        return ["makepkg", "-si", "--noconfirm", "--needed", *names]

    def remove_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["pacman", "-R", "--noconfirm", "--", *(p.key for p in pkgs)]

    def upgrade_cmd(self, pkgs: list[Package]) -> list[str]:
        return self.install_cmd(pkgs)
