"""Select native and community backends from the installed distribution."""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import Path


FAMILIES = {
    "fedora": "dnf",
    "rhel": "dnf",
    "centos": "dnf",
    "rocky": "dnf",
    "almalinux": "dnf",
    "nobara": "dnf",
    "ultramarine": "dnf",
    "debian": "apt",
    "ubuntu": "apt",
    "linuxmint": "apt",
    "pop": "apt",
    "elementary": "apt",
    "zorin": "apt",
    "kali": "apt",
    "arch": "pacman",
    "archlinux": "pacman",
    "manjaro": "pacman",
    "endeavouros": "pacman",
    "cachyos": "pacman",
    "garuda": "pacman",
    "artix": "pacman",
}

UBUNTU_FAMILIES = frozenset({"ubuntu", "linuxmint", "pop", "elementary", "zorin"})


@dataclass(frozen=True)
class DistroInfo:
    id: str
    pretty_name: str
    id_like: tuple[str, ...]
    codename: str
    native: str | None
    community: str | None
    desktop: str
    version_id: str = ""


def detect_desktop() -> str:
    raw = (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").strip()
    low = raw.lower()
    if "kde" in low or "plasma" in low:
        return "KDE Plasma"
    if "gnome" in low:
        return "GNOME"
    return raw.split(":")[0] if raw else "Linux Desktop"


def distro_info(os_release: Path | None = None) -> DistroInfo:
    if os_release is None:
        os_release = Path("/etc/os-release")
        if not os_release.exists():
            os_release = Path("/usr/lib/os-release")

    identity: dict[str, str] = {}
    try:
        for line in os_release.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key in {
                "ID", "ID_LIKE", "PRETTY_NAME", "NAME",
                "VERSION_CODENAME", "UBUNTU_CODENAME", "VERSION_ID",
            }:
                identity[key] = " ".join(shlex.split(value, comments=True))
    except (OSError, ValueError):
        pass

    distro_id = identity.get("ID", "").lower()
    id_like = tuple(tok.lower() for tok in identity.get("ID_LIKE", "").split() if tok)
    pretty = identity.get("PRETTY_NAME") or identity.get("NAME") or (distro_id.title() if distro_id else "Linux")
    codename = (identity.get("UBUNTU_CODENAME") or identity.get("VERSION_CODENAME") or "").lower()
    version_id = identity.get("VERSION_ID", "").strip()

    native: str | None = None
    # OSTree releases need a deployment-aware manager such as rpm-ostree.
    if not Path("/run/ostree-booted").exists():
        for token in (distro_id, *id_like):
            if token in FAMILIES:
                native = FAMILIES[token]
                break

    community: str | None = None
    if native == "dnf":
        community = "copr"
    elif native == "pacman":
        community = "aur"
    elif native == "apt":
        if distro_id in UBUNTU_FAMILIES or any(tok in UBUNTU_FAMILIES for tok in id_like):
            community = "ppa"
        else:
            community = "extrepo"

    return DistroInfo(
        id=distro_id,
        pretty_name=pretty,
        id_like=id_like,
        codename=codename,
        native=native,
        community=community,
        desktop=detect_desktop(),
        version_id=version_id,
    )


def native_backend(os_release: Path | None = None) -> str | None:
    return distro_info(os_release).native


def community_backend(os_release: Path | None = None) -> str | None:
    return distro_info(os_release).community


if __name__ == "__main__":
    print(native_backend() or "unsupported")
