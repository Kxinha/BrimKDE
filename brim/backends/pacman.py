"""Pacman package indexes and transactions on Arch-family systems."""

from __future__ import annotations

import os
import subprocess
import tarfile
from pathlib import Path

from .base import Backend, Package, Preview, PreviewItem, Source, State


def _parse_desc_sections(text: str) -> dict[str, list[str]]:
    """Parse a Pacman local/sync 'desc' file into {SECTION: [lines...]}."""
    sections: dict[str, list[str]] = {}
    current = ""
    for line in text.splitlines():
        if line.startswith("%") and line.endswith("%") and len(line) > 2:
            current = line[1:-1]
            sections.setdefault(current, [])
        elif line and current:
            sections[current].append(line)
    return sections


def _first(sections: dict[str, list[str]], key: str) -> str:
    vals = sections.get(key)
    return vals[0] if vals else ""


def _int_field(sections: dict[str, list[str]], key: str) -> int:
    raw = _first(sections, key)
    return int(raw) if raw.isdigit() else 0


def _parse_size(text: str) -> int:
    text = (text or "").strip()
    if not text:
        return 0
    units = {"b": 1, "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4}
    parts = text.split()
    try:
        value = float(parts[0].replace(",", "."))
    except (ValueError, IndexError):
        return 0
    unit = parts[1].lower() if len(parts) > 1 else "b"
    return int(value * units.get(unit, 1))


def _parse_info_blocks(output: str) -> list[dict[str, str]]:
    blocks: list[dict[str, str]] = []
    current: dict[str, str] = {}
    last_key = ""
    for line in output.splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = {}
                last_key = ""
            continue
        if line[0].isspace():
            if last_key:
                sep = "\n" if last_key == "Optional Deps" else " "
                current[last_key] = f"{current[last_key]}{sep}{line.strip()}"
            continue
        key, sep, value = line.partition(":")
        if sep:
            last_key = key.strip()
            current[last_key] = value.strip()
    if current:
        blocks.append(current)
    return blocks


class PacmanBackend(Backend):
    id = "pacman"
    label = "Pacman"
    needs_root = True

    def __init__(self) -> None:
        self._deep_index: list[tuple[Package, str]] = []

    @property
    def available(self) -> bool:
        return self.has("pacman")

    def _db_path(self) -> Path:
        if self.has("pacman-conf"):
            try:
                proc = subprocess.run(
                    ["pacman-conf", "DBPath"],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    timeout=10,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return Path(proc.stdout.strip())
            except (OSError, subprocess.SubprocessError):
                pass
        return Path("/var/lib/pacman")

    def _repo_order(self) -> list[str]:
        if self.has("pacman-conf"):
            try:
                proc = subprocess.run(
                    ["pacman-conf", "--repo-list"],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    timeout=10,
                )
                if proc.returncode == 0:
                    repos = [r.strip() for r in proc.stdout.splitlines() if r.strip()]
                    if repos:
                        return repos
            except (OSError, subprocess.SubprocessError):
                pass
        conf = Path("/etc/pacman.conf")
        repos: list[str] = []
        if conf.exists():
            for line in conf.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped.startswith("[") and stripped.endswith("]"):
                    section = stripped[1:-1].strip()
                    if section and section != "options":
                        repos.append(section)
        return repos

    def _read_local_descs(self, db_path: Path) -> dict[str, dict[str, list[str]]]:
        local_dir = db_path / "local"
        meta: dict[str, dict[str, list[str]]] = {}
        if not local_dir.is_dir():
            return meta
        try:
            for entry in local_dir.iterdir():
                desc_file = entry / "desc"
                if not desc_file.is_file():
                    continue
                try:
                    sec = _parse_desc_sections(desc_file.read_text(encoding="utf-8", errors="replace"))
                    name = _first(sec, "NAME")
                    if name:
                        meta[name] = sec
                except OSError:
                    continue
        except OSError:
            pass
        return meta

    def _read(self, *args: str, empty_ok: bool = False) -> str:
        proc = subprocess.run(
            ["pacman", "--color", "never", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=dict(os.environ, LC_ALL="C"),
            timeout=45,
        )
        if proc.returncode:
            if empty_ok and proc.returncode == 1 and not proc.stdout:
                err_lines = [
                    line.strip()
                    for line in proc.stderr.splitlines()
                    if line.strip() and not line.strip().lower().startswith("warning:")
                ]
                if not err_lines:
                    return ""
            raise RuntimeError(proc.stderr.strip() or f"pacman exited with {proc.returncode}")
        return proc.stdout

    def load(self) -> list[Package]:
        db_path = self._db_path()
        local_descs = self._read_local_descs(db_path)

        installed: dict[str, str] = {}
        if local_descs:
            for name, sec in local_descs.items():
                ver = _first(sec, "VERSION")
                if ver:
                    installed[name] = ver
        else:
            for line in self._read("-Q", empty_ok=True).splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    installed[parts[0]] = parts[1]

        upgrades: dict[str, str] = {}
        for line in self._read("-Qu", empty_ok=True).splitlines():
            parts = line.split()
            # Format: "name old -> new" or "name old -> new [ignored]"
            if len(parts) >= 4 and "[ignored]" not in parts[4:]:
                upgrades[parts[0]] = parts[3]

        packages: dict[str, Package] = {}
        deep_index: list[tuple[Package, str]] = []

        # Read sync databases directly to obtain exact package sizes, URLs,
        # architectures, groups and provides in a single pass (~450ms).
        sync_dir = db_path / "sync"
        loaded_from_db = False
        if sync_dir.is_dir():
            repos = self._repo_order()
            for repo in repos:
                db_file = sync_dir / f"{repo}.db"
                if not db_file.is_file():
                    continue
                try:
                    with tarfile.open(db_file, "r:*") as tf:
                        for member in tf:
                            if not member.name.endswith("/desc"):
                                continue
                            fh = tf.extractfile(member)
                            if fh is None:
                                continue
                            sec = _parse_desc_sections(fh.read().decode("utf-8", errors="replace"))
                            name = _first(sec, "NAME")
                            if not name or name in packages:
                                continue
                            version = _first(sec, "VERSION")
                            summary = _first(sec, "DESC")
                            current = installed.get(name, "")
                            state = State.AVAILABLE
                            if name in upgrades:
                                state = State.UPGRADABLE
                                version = upgrades[name]
                            elif current:
                                state = State.INSTALLED
                                version = current

                            loc = local_descs.get(name)
                            if current and loc:
                                size = _int_field(loc, "SIZE") or _int_field(sec, "ISIZE")
                            else:
                                size = _int_field(sec, "CSIZE") or _int_field(sec, "ISIZE")

                            pkg = Package(
                                key=name,
                                name=name,
                                version=version,
                                summary=summary,
                                source=self.id,
                                origin=repo,
                                state=state,
                                arch=_first(sec, "ARCH"),
                                installed_version=current,
                                size=size,
                                license=", ".join(sec.get("LICENSE", [])),
                                url=_first(sec, "URL"),
                            )
                            packages[name] = pkg
                            extra_tokens = " ".join(
                                sec.get("GROUPS", []) + sec.get("PROVIDES", [])
                            ).lower()
                            if extra_tokens:
                                deep_index.append((pkg, extra_tokens))
                    loaded_from_db = True
                except Exception:
                    continue

        if not loaded_from_db:
            lines = iter(self._read("-Ss", "--", ".", empty_ok=True).splitlines())
            for line in lines:
                parts = line.split()
                if len(parts) < 2 or "/" not in parts[0]:
                    continue
                target, version = parts[0], parts[1]
                repo, name = target.split("/", 1)
                summary = next(lines, "").strip()
                if name in packages:
                    continue
                current = installed.get(name, "")
                state = State.AVAILABLE
                if name in upgrades:
                    state = State.UPGRADABLE
                    version = upgrades[name]
                elif current:
                    state = State.INSTALLED
                    version = current
                loc = local_descs.get(name)
                size = _int_field(loc, "SIZE") if (current and loc) else 0
                packages[name] = Package(
                    key=name, name=name, version=version, summary=summary,
                    source=self.id, origin=repo, state=state,
                    installed_version=current, size=size,
                )

        local_only = [name for name in installed if name not in packages]
        local_meta: dict[str, dict[str, str]] = {}
        missing_descs = [name for name in local_only if name not in local_descs]
        if missing_descs:
            try:
                raw = self._read("-Qi", "--", *missing_descs)
                for block in _parse_info_blocks(raw):
                    if block.get("Name"):
                        local_meta[block["Name"]] = block
            except Exception:
                pass

        for name in local_only:
            version = installed[name]
            loc = local_descs.get(name)
            if loc:
                summary = _first(loc, "DESC")
                arch = _first(loc, "ARCH")
                size = _int_field(loc, "SIZE")
                lic = ", ".join(loc.get("LICENSE", []))
                url = _first(loc, "URL")
            else:
                meta = local_meta.get(name, {})
                summary = meta.get("Description", "")
                arch = meta.get("Architecture", "")
                size = _parse_size(meta.get("Installed Size", ""))
                lic = meta.get("Licenses", "")
                url = meta.get("URL", "")
            packages[name] = Package(
                key=name,
                name=name,
                version=version,
                summary=summary,
                source=self.id,
                origin="local (.pkg)",
                state=State.INSTALLED,
                arch=arch,
                installed_version=version,
                size=size,
                license=lic,
                url="" if url == "None" else url,
                extra={"sideloaded": True},
            )

        self._deep_index = deep_index
        return list(packages.values())

    def search_deep(self, query: str) -> list[Package]:
        """Match Pacman package groups and provided capabilities."""
        query = query.strip().lower()
        if len(query) < 2 or not self._deep_index:
            return []
        tokens = [t for t in query.split() if len(t) >= 2] or [query]
        out: list[Package] = []
        for pkg, hay in self._deep_index:
            if query in pkg.name.lower() or query in pkg.summary.lower():
                continue
            if all(tok in hay for tok in tokens):
                out.append(
                    Package(
                        key=pkg.key,
                        name=pkg.name,
                        version=pkg.version,
                        summary=pkg.summary,
                        source=pkg.source,
                        origin=pkg.origin,
                        state=pkg.state,
                        arch=pkg.arch,
                        installed_version=pkg.installed_version,
                        size=pkg.size,
                        license=pkg.license,
                        url=pkg.url,
                        extra={"match_reason": "provides or group matches this"},
                    )
                )
                if len(out) >= 60:
                    break
        return out

    def details(self, pkg: Package) -> dict:
        flag = "-Qi" if pkg.state == State.INSTALLED else "-Si"
        target = pkg.key if flag == "-Qi" else f"{pkg.origin}/{pkg.key}"
        blocks = _parse_info_blocks(self._read(flag, "--", target))
        fields = blocks[0] if blocks else {}
        requires = fields.get("Depends On", "")
        opt_raw = fields.get("Optional Deps", "")
        recommends = []
        if opt_raw and opt_raw != "None":
            for entry in opt_raw.splitlines():
                head = entry.split(":", 1)[0].strip()
                if head:
                    recommends.append(head)
        size = _parse_size(fields.get("Installed Size", "") or fields.get("Download Size", ""))
        return {
            "description": fields.get("Description", ""),
            "url": "" if fields.get("URL", "") == "None" else fields.get("URL", ""),
            "packager": fields.get("Packager", ""),
            "license": fields.get("Licenses", ""),
            "arch": fields.get("Architecture", ""),
            "install_size": size,
            "requires": requires.split() if requires and requires != "None" else [],
            "recommends": recommends,
        }

    def preview(self, action: str, pkgs: list[Package]) -> Preview | None:
        # Install/upgrade runs a full system upgrade (pacman -Syu), which
        # cannot be resolved accurately without refreshing sync databases first.
        if action != "remove" or not pkgs:
            return None
        proc = subprocess.run(
            [
                "pacman", "--color", "never", "-Rp",
                "--print-format", "%n\t%v\t%s",
                "--", *(p.key for p in pkgs),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=dict(os.environ, LC_ALL="C"),
            timeout=30,
        )
        preview = Preview()
        if proc.returncode != 0:
            lines = [line.strip() for line in proc.stderr.splitlines() if line.strip()]
            preview.problems.extend(lines or [f"pacman exited with {proc.returncode}"])
            return preview
        wanted = {p.key for p in pkgs}
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            name, version = parts[0], parts[1]
            size = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            preview.remove.append(
                PreviewItem(
                    name=name,
                    version=version,
                    size=size,
                    origin="installed",
                    wanted=name in wanted,
                )
            )
        preview.remove.sort(key=lambda i: (not i.wanted, i.name.lower()))
        return preview

    def sources(self) -> list[Source]:
        repos: list[str] = []
        if self.has("pacman-conf"):
            try:
                proc = subprocess.run(
                    ["pacman-conf", "--repo-list"],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    timeout=15,
                )
                if proc.returncode == 0:
                    repos = [r.strip() for r in proc.stdout.splitlines() if r.strip()]
            except (OSError, subprocess.SubprocessError):
                repos = []
        if not repos:
            conf = Path("/etc/pacman.conf")
            if conf.exists():
                for line in conf.read_text(encoding="utf-8", errors="replace").splitlines():
                    stripped = line.strip()
                    if stripped.startswith("[") and stripped.endswith("]"):
                        section = stripped[1:-1].strip()
                        if section and section != "options":
                            repos.append(section)

        out: list[Source] = []
        for repo in repos:
            server = ""
            if self.has("pacman-conf"):
                try:
                    proc = subprocess.run(
                        ["pacman-conf", f"--repo={repo}", "Server"],
                        capture_output=True,
                        text=True,
                        stdin=subprocess.DEVNULL,
                        timeout=15,
                    )
                    if proc.returncode == 0:
                        server = next((s.strip() for s in proc.stdout.splitlines() if s.strip()), "")
                except (OSError, subprocess.SubprocessError):
                    server = ""
            out.append(
                Source(
                    key=repo,
                    name=repo,
                    backend=self.id,
                    enabled=True,
                    description=server or "Configured in /etc/pacman.conf",
                    url=server,
                    removable=False,
                    toggleable=False,
                )
            )
        return out

    def set_source_enabled(self, key: str, enabled: bool) -> list[str]:
        raise NotImplementedError("Edit /etc/pacman.conf to enable or disable Pacman repositories.")

    def installed_files(self, pkg: Package) -> list[str]:
        if not pkg.installed:
            return []
        try:
            out = self._read("-Qlq", "--", pkg.key)
            return [line for line in out.splitlines() if line.startswith("/") and not line.endswith("/")]
        except Exception:
            return []

    def install_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["pacman", "-Syu", "--needed", "--noconfirm", "--", *(p.key for p in pkgs)]

    def remove_cmd(self, pkgs: list[Package]) -> list[str]:
        return ["pacman", "-R", "--noconfirm", "--", *(p.key for p in pkgs)]

    def upgrade_cmd(self, pkgs: list[Package]) -> list[str]:
        # Sync and upgrade the entire system to avoid a partial upgrade.
        return ["pacman", "-Syu", "--noconfirm"]
