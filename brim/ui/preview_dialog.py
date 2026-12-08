"""Confirmation that shows what a transaction will really do.

Nobody should have to guess what comes along with a package. This resolves
the transaction first and lists every extra, so the answer to "will it pull
the dependencies" is visible instead of assumed.
"""

from __future__ import annotations

import os
import shlex
from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QTextBrowser,
    QVBoxLayout,
)

from ..backends.base import Package, Preview
from . import theme
from .threads import Worker, stop_thread


def full_system_upgrade(action: str, packages: list[Package]) -> bool:
    return action in ("install", "upgrade") and any(
        p.source == "pacman"
        and not p.extra.get("local_file")
        and not p.extra.get("sideload")
        for p in packages
    )


class PreviewLoader(Worker):
    done = Signal(object)

    def __init__(self, backend, action: str, pkgs: list) -> None:
        super().__init__()
        self.backend = backend
        self.action = action
        self.pkgs = pkgs

    def run(self) -> None:
        try:
            self.done.emit(self.backend.preview(self.action, self.pkgs))
        except Exception:
            self.done.emit(None)


class PreviewDialog(QDialog):
    def __init__(self, action: str, packages: list[Package], catalog, parent=None):
        super().__init__(parent)
        self.action = action
        self.packages = packages
        self.catalog = catalog
        self._loader: PreviewLoader | None = None

        self.setWindowTitle(f"{action.title()} {len(packages)} package(s)")
        self.setMinimumSize(640, 460)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        self.heading = QLabel(self._heading())
        font = self.heading.font()
        font.setPointSize(font.pointSize() + 2)
        font.setBold(True)
        self.heading.setFont(font)
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)

        self.subtitle = QLabel("Working out what this needs")
        self.subtitle.setWordWrap(True)
        self.subtitle.setStyleSheet("opacity: 0.8;")
        layout.addWidget(self.subtitle)

        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        self.bar.setMaximumHeight(4)
        layout.addWidget(self.bar)

        self.body = QTextBrowser()
        self.body.setOpenExternalLinks(True)
        self.body.document().setDocumentMargin(12)
        layout.addWidget(self.body, 1)

        bottom = QHBoxLayout()
        self.chk_skip = QCheckBox("Do not ask again")
        arch_upgrade = full_system_upgrade(action, packages)
        self.chk_skip.setHidden(arch_upgrade)
        self.chk_skip.setToolTip(
            "Transactions will run straight away. You can turn this back on in Settings."
        )
        bottom.addWidget(self.chk_skip)
        bottom.addStretch(1)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            "Upgrade entire system" if arch_upgrade else action.title()
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        bottom.addWidget(self.buttons)
        layout.addLayout(bottom)

        self.body.setHtml(self._static_html())
        self._start()

    def skip_future(self) -> bool:
        return self.chk_skip.isChecked()

    def closeEvent(self, event) -> None:
        stop_thread(self._loader)
        super().closeEvent(event)

    def done(self, result: int) -> None:
        stop_thread(self._loader)
        super().done(result)

    def _heading(self) -> str:
        names = ", ".join(p.name for p in self.packages[:3])
        if len(self.packages) > 3:
            names += f" and {len(self.packages) - 3} more"
        return f"{self.action.title()} {names}"

    def _start(self) -> None:
        if full_system_upgrade(self.action, self.packages):
            self.bar.hide()
            self.subtitle.setText(
                "Pacman will refresh its databases and upgrade every out-of-date system package "
                "(pacman -Syu), including packages outside this selection."
            )
            return
        for source_id in ("dnf", "apt", "pacman"):
            native_pkgs = [
                p for p in self.packages
                if p.source == source_id
                and not p.extra.get("local_file")
                and not p.extra.get("sideload")
            ]
            backend = self.catalog.backends.get(source_id)
            if native_pkgs and backend is not None:
                if source_id == "pacman" and self.action != "remove":
                    continue
                self._loader = PreviewLoader(backend, self.action, native_pkgs)
                self._loader.done.connect(self._on_preview)
                self._loader.start()
                return

        # Local .rpm or .deb installer files can also be verified in advance.
        local_verify = [
            p for p in self.packages
            if p.extra.get("local_file") and p.extra.get("pkg_format") in ("rpm", "deb")
        ]
        if len(local_verify) == 1:
            p = local_verify[0]
            fmt = p.extra["pkg_format"]
            backend = self.catalog.backends.get("dnf" if fmt == "rpm" else "apt")
            method = "verify_local_rpm" if fmt == "rpm" else "verify_local_deb"
            if backend is not None and hasattr(backend, method):
                class _LocalVerify(Worker):
                    done = Signal(object)

                    def __init__(self, fn, path):
                        super().__init__()
                        self._fn = fn
                        self._path = path

                    def run(self):
                        try:
                            self.done.emit(self._fn(self._path))
                        except Exception:
                            self.done.emit(None)

                self._loader = _LocalVerify(getattr(backend, method), str(p.extra["local_file"]))
                self._loader.done.connect(self._on_preview)
                self._loader.start()
                return

        self.bar.hide()
        self.subtitle.setText(self._other_sources_note())

    def _other_sources_note(self) -> str:
        kinds = sorted({theme.SOURCE_LABELS.get(p.source, p.source) for p in self.packages})
        return (
            f"{', '.join(kinds)} resolves its own dependencies while it runs. "
            "The live output will show everything it pulls in."
        )

    def _on_preview(self, preview: Preview | None) -> None:
        self.bar.hide()
        if preview is None:
            self.subtitle.setText(
                "Could not resolve this in advance. The live output will show what happens."
            )
            return

        if preview.problems:
            warn = theme.state_color("upgradable").name()
            self.subtitle.setText("Resolved with problems, see below")
            self.subtitle.setStyleSheet(f"color: {warn}; font-weight: 600;")
        else:
            extra = preview.extra_count
            bits = []
            if preview.install:
                bits.append(f"{len(preview.install)} to install")
            if preview.upgrade:
                bits.append(f"{len(preview.upgrade)} to upgrade")
            if preview.remove:
                bits.append(f"{len(preview.remove)} to remove")
            note = ", ".join(bits) or "nothing to do"
            if extra:
                note += f", {extra} pulled in automatically"
            if preview.download_size:
                note += f". {theme.human_size(preview.download_size)} to download"
            self.subtitle.setText(note)

        self.body.setHtml(self._static_html() + self._preview_html(preview))

    def _commands_html(self) -> str:
        """Spell out the exact CLI command(s) Brim will run, so nothing is a black box."""
        groups: dict[str, list[Package]] = {}
        for pkg in self.packages:
            groups.setdefault(pkg.source, []).append(pkg)

        lines: list[str] = []
        for source, pkgs in groups.items():
            local_pkgs = [p for p in pkgs if p.extra.get("local_file")]
            side_pkgs = [p for p in pkgs if p.extra.get("sideload") and self.action == "upgrade"]
            plain_pkgs = [p for p in pkgs if p not in local_pkgs and p not in side_pkgs]

            for p in local_pkgs:
                path = shlex.quote(str(p.extra["local_file"]))
                fmt = p.extra.get("pkg_format", "")
                if fmt == "rpm":
                    lines.append(f"pkexec dnf5 install -y {path}")
                elif fmt == "deb":
                    lines.append(f"pkexec apt-get install -y --no-remove {path}")
                elif fmt == "pacman":
                    lines.append(f"pkexec pacman -U --noconfirm {path}")
                elif fmt == "appimage":
                    lines.append(f"Copy {p.name} to ~/Applications and create desktop launcher")

            for p in side_pkgs:
                info = p.extra["sideload"]
                if info.get("kind") == "aur":
                    aur_b = self.catalog.backends.get("aur")
                    if aur_b is not None:
                        lines.append(" ".join(shlex.quote(a) for a in aur_b.install_cmd([p])))
                else:
                    asset = info.get("asset_name") or info.get("rpm_name") or p.name
                    fmt = info.get("pkg_format", "")
                    if fmt == "rpm":
                        lines.append(f"Download {asset}, verify with libdnf5, then: pkexec dnf5 install -y {shlex.quote(asset)}")
                    elif fmt == "deb":
                        lines.append(f"Download {asset}, verify with apt-get --simulate, then: pkexec apt-get install -y --no-remove {shlex.quote(asset)}")
                    elif fmt == "pacman":
                        lines.append(f"Download {asset}, then: pkexec pacman -U --noconfirm {shlex.quote(asset)}")
                    else:
                        lines.append(f"Download {asset} to ~/Applications and update desktop launcher")

            if not plain_pkgs:
                continue

            if source == "upstream":
                for p in plain_pkgs:
                    fmt = p.extra.get("pkg_format", "")
                    lines.append(
                        f"Download latest upstream {fmt or 'package'} for {p.name}, verify, and install"
                    )
                continue

            if source == "appimage":
                verb = "Remove from ~/Applications" if self.action == "remove" else "Download to ~/Applications and create launcher"
                lines.append(f"{verb}: {', '.join(p.name for p in plain_pkgs)}")
                continue
            backend = self.catalog.backends.get(source)
            if backend is None:
                continue
            try:
                if self.action == "install":
                    cmd = backend.install_cmd(plain_pkgs)
                elif self.action == "remove":
                    cmd = backend.remove_cmd(plain_pkgs)
                else:
                    cmd = backend.upgrade_cmd(plain_pkgs)
            except NotImplementedError:
                continue
            needs_root = backend.needs_root or (source == "aur" and self.action == "remove")
            if needs_root and os.geteuid() != 0:
                cmd = ["pkexec", *cmd]
            if source == "aur" and self.action != "remove" and getattr(backend, "helper", lambda: None)() == "makepkg":
                names = " ".join(shlex.quote(p.key) for p in plain_pkgs)
                lines.append(f"git clone AUR repo && makepkg -si --noconfirm (PACMAN_AUTH=pkexec)  # {names}")
            else:
                lines.append(" ".join(shlex.quote(arg) for arg in cmd))

        if not lines:
            return ""
        joined = "<br>".join(escape(line) for line in lines)
        return (
            "<p style='margin-top:14px;opacity:0.7;'><b>Command that will run</b></p>"
            f"<p style='margin:3px 0 0 0;padding:8px 10px;background:rgba(127,127,127,0.12);"
            f"border-radius:6px;font-family:monospace;font-size:small;'>{joined}</p>"
        )

    def _static_html(self) -> str:
        rows = []
        for pkg in self.packages:
            colour = theme.source_color(pkg.source).name()
            label = theme.SOURCE_LABELS.get(pkg.source, pkg.source)
            version = pkg.version_diff
            rows.append(
                f"<tr><td style='padding:3px 14px 3px 0;'><b>{escape(pkg.name)}</b></td>"
                f"<td style='padding:3px 14px 3px 0;opacity:0.8;'>{escape(version)}</td>"
                f"<td style='padding:3px 0;color:{colour};'>{escape(label)}</td></tr>"
            )
        html = (
            "<p style='opacity:0.7;margin:0 0 4px 0;'><b>You asked for</b></p>"
            f"<table style='border-collapse:collapse;'>{''.join(rows)}</table>"
        )

        warn = theme.state_color("upgradable").name()
        coprs = sorted({p.origin for p in self.packages if p.source == "copr"})
        if coprs and self.action == "install":
            html += (
                f"<p style='margin-top:14px;color:{warn};'><b>This enables a "
                f"community COPR repository: {escape(', '.join(coprs))}</b></p>"
                "<p style='margin:2px 0 0 0;opacity:0.8;'>COPR builds are not "
                "reviewed by Fedora. Nobody audits the code or the packaging, and "
                "security updates arrive only if the owner keeps maintaining it. "
                "Press F1 for the full picture.</p>"
            )

        aurs = [p for p in self.packages if p.source == "aur"]
        if aurs and self.action in ("install", "upgrade"):
            links = " &middot; ".join(
                f"<a href='{escape(p.extra['pkgbuild_url'])}'>{escape(p.name)} PKGBUILD</a>"
                for p in aurs[:4]
                if p.extra.get("pkgbuild_url")
            )
            html += (
                f"<p style='margin-top:14px;color:{warn};'><b>This builds a community AUR package</b></p>"
                "<p style='margin:2px 0 0 0;opacity:0.8;'>AUR PKGBUILDs are maintained by community "
                "users and are not reviewed by Arch Linux. Inspect the PKGBUILD before building"
                + (f": {links}" if links else ".")
                + "</p>"
            )

        ppas = sorted({p.origin for p in self.packages if p.source == "ppa"})
        if ppas and self.action == "install":
            html += (
                f"<p style='margin-top:14px;color:{warn};'><b>This adds a community Ubuntu PPA: "
                f"{escape(', '.join(ppas))}</b></p>"
                "<p style='margin:2px 0 0 0;opacity:0.8;'>Launchpad PPAs are maintained outside "
                "official Ubuntu archives. Packages run with root privileges during installation. "
                "Press F1 for details.</p>"
            )

        extrepos = [p for p in self.packages if p.source == "extrepo"]
        if extrepos and self.action == "install":
            names = ", ".join(p.name for p in extrepos)
            html += (
                f"<p style='margin-top:14px;color:{warn};'><b>This enables Debian Extrepo "
                f"third-party repository: {escape(names)}</b></p>"
                "<p style='margin:2px 0 0 0;opacity:0.8;'>Extrepo installs the vendor's verified "
                "signing key and refreshes APT so you can install and update packages from it.</p>"
            )

        fedora_extras = sorted({p.origin for p in self.packages if p.source == "fedora_extra"})
        if fedora_extras and self.action == "install":
            html += (
                f"<p style='margin-top:14px;color:{warn};'><b>This enables extra Fedora "
                f"repository: {escape(', '.join(fedora_extras))}</b></p>"
                "<p style='margin:2px 0 0 0;opacity:0.8;'>Once enabled, DNF5 manages updates "
                "for packages from this repository automatically.</p>"
            )

        if any(p.source == "upstream" or p.extra.get("local_file") for p in self.packages):
            html += (
                f"<p style='margin-top:14px;color:{warn};'><b>External package outside "
                "official distro repositories</b></p>"
                "<p style='margin:2px 0 0 0;opacity:0.8;'>Brim verifies native packages "
                "before installing and tracks future upstream releases automatically.</p>"
            )

        if any(p.source == "appimage" for p in self.packages) and self.action == "install":
            html += (
                "<p style='margin-top:14px;opacity:0.8;'>AppImages come straight "
                "from upstream with no distribution in between and no sandbox.</p>"
            )

        html += self._commands_html()
        return html

    def _preview_html(self, preview: Preview) -> str:
        html = ""

        if preview.problems:
            warn = theme.state_color("upgradable").name()
            html += f"<p style='margin-top:16px;color:{warn};'><b>Problems</b></p>"
            for problem in preview.problems[:8]:
                safe = problem.replace("<", "&lt;").replace(">", "&gt;")
                html += f"<p style='margin:2px 0;font-size:small;'>{safe}</p>"

        def section(title: str, items: list, colour: str) -> str:
            if not items:
                return ""
            extras = [i for i in items if not i.wanted]
            head = (
                f"<p style='margin-top:16px;color:{colour};'><b>{title}</b> "
                f"<span style='opacity:0.7;font-weight:400;'>{len(items)} package"
                f"{'s' if len(items) != 1 else ''}"
                + (f", {len(extras)} pulled in automatically" if extras else "")
                + "</span></p>"
            )
            rows = []
            for item in items:
                tag = ""
                if not item.wanted:
                    tag = (
                        "<span style='opacity:0.55;'>optional</span>"
                        if item.weak
                        else "<span style='opacity:0.55;'>dependency</span>"
                    )
                rows.append(
                    f"<tr><td style='padding:2px 14px 2px 0;'>{item.name}</td>"
                    f"<td style='padding:2px 14px 2px 0;opacity:0.75;'>{item.version}</td>"
                    f"<td style='padding:2px 14px 2px 0;opacity:0.65;'>{item.origin}</td>"
                    f"<td style='padding:2px 14px 2px 0;opacity:0.75;text-align:right;'>"
                    f"{theme.human_size(item.size)}</td>"
                    f"<td style='padding:2px 0;'>{tag}</td></tr>"
                )
            return head + f"<table style='border-collapse:collapse;'>{''.join(rows)}</table>"

        html += section("Install", preview.install, theme.state_color("installed").name())
        html += section("Upgrade", preview.upgrade, theme.state_color("upgradable").name())
        html += section("Remove", preview.remove, theme.state_color("upgradable").name())

        if preview.empty:
            html += (
                "<p style='margin-top:16px;opacity:0.8;'>Nothing to do. "
                "Everything requested is already in the state you asked for.</p>"
            )
        return html
