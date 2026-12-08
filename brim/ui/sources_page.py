"""Manage every source in one place: native repos, community sources, Flatpak remotes."""

from __future__ import annotations

import subprocess
from pathlib import Path

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..backends.apt import DPKG_NONINTERACTIVE
from . import theme

GROUP_NOTES = {
    "dnf": "Repositories dnf reads on this machine",
    "apt": "Repositories configured under /etc/apt/",
    "pacman": "Repositories configured in /etc/pacman.conf",
    "fedora_extra": "RPM Fusion & Terra (Fyra Labs) extra Fedora repos, searchable before enabling",
    "copr": "Community projects already enabled here. Search covers all of COPR.",
    "aur": "Arch User Repository community PKGBUILDs, searched live via RPC v5",
    "ppa": "Ubuntu Launchpad community PPAs, searched live via Launchpad API",
    "extrepo": "Curated external APT repositories managed by Debian Extrepo",
    "flatpak": "Remotes flatpak reads, user and system (plus live Flathub search)",
    "upstream": "Direct upstream .rpm / .deb / .pkg / .AppImage releases (GitHub, GitLab, Codeberg)",
    "appimage": "Community catalog, searched over the network",
}

RPMFUSION = (
    "https://mirrors.rpmfusion.org/free/fedora/"
    "rpmfusion-free-release-$(rpm -E %fedora).noarch.rpm "
    "https://mirrors.rpmfusion.org/nonfree/fedora/"
    "rpmfusion-nonfree-release-$(rpm -E %fedora).noarch.rpm"
)

FLATPAK_PRESETS = {
    "Flathub": "https://dl.flathub.org/repo/flathub.flatpakrepo",
    "Flathub beta": "https://dl.flathub.org/beta-repo/flathub-beta.flatpakrepo",
    "Fedora": "oci+https://registry.fedoraproject.org",
}


class AddCoprDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add a COPR project to dnf")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)

        intro = QLabel(
            "<b>You do not need to do this to use COPR.</b><br>"
            "Brim already searches every public COPR project, and installing "
            "from a search result enables that project for you.<br><br>"
            "Add one here only if you want it wired into dnf up front, so its "
            "packages show up in the normal DNF list.<br><br>"
            "Enter it as <b>owner/project</b>, for example <code>ilyaz/LACT</code>."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)
        self.field = QLineEdit()
        self.field.setPlaceholderText("owner/project")
        layout.addWidget(self.field)

        note = QLabel("COPR builds are community made and are not reviewed by Fedora.")
        note.setWordWrap(True)
        note.setStyleSheet("opacity: 0.7;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def value(self) -> str:
        return self.field.text().strip()


class AddPpaDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add an Ubuntu Launchpad PPA")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)

        intro = QLabel(
            "Add a Launchpad PPA to APT and refresh your package indexes.<br><br>"
            "Enter it as <b>ppa:owner/name</b> or <b>owner/name</b>, for example "
            "<code>ppa:obsproject/obs-studio</code>."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)

        self.field = QLineEdit()
        self.field.setPlaceholderText("ppa:owner/name")
        layout.addWidget(self.field)

        note = QLabel("PPAs are maintained by community users outside official Ubuntu archives.")
        note.setWordWrap(True)
        note.setStyleSheet("opacity: 0.7;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def value(self) -> str:
        return self.field.text().strip()


class AddExtrepoDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Enable a Debian Extrepo repository")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)

        intro = QLabel(
            "<b>Tip:</b> You can also search all 300+ curated external repositories "
            "directly from the Browse page using the <b>Extrepo</b> chip.<br><br>"
            "Enter a repository name such as <code>brave_release</code>, "
            "<code>vscodium</code>, <code>librewolf</code> or <code>docker</code>."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)

        self.field = QLineEdit()
        self.field.setPlaceholderText("brave_release")
        layout.addWidget(self.field)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def value(self) -> str:
        return self.field.text().strip()


class AddRemoteDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add a Flatpak remote")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.preset = QComboBox()
        self.preset.addItem("Custom")
        for name in FLATPAK_PRESETS:
            self.preset.addItem(name)
        self.preset.currentTextChanged.connect(self._apply_preset)
        form.addRow("Preset", self.preset)

        self.name = QLineEdit()
        self.name.setPlaceholderText("flathub")
        form.addRow("Name", self.name)

        self.url = QLineEdit()
        self.url.setPlaceholderText("https://dl.flathub.org/repo/flathub.flatpakrepo")
        form.addRow("URL", self.url)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _apply_preset(self, text: str) -> None:
        if text in FLATPAK_PRESETS:
            self.name.setText(text.split()[0].lower())
            self.url.setText(FLATPAK_PRESETS[text])

    def values(self) -> tuple[str, str]:
        return self.name.text().strip(), self.url.text().strip()


class SourcesPage(QWidget):
    run_command = Signal(list, bool, str)
    refresh_requested = Signal()
    backends_changed = Signal()

    def __init__(self, catalog, config, parent=None) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.config = config
        self._community_id: str | None = next(
            (cid for cid in ("copr", "aur", "ppa", "extrepo") if cid in self.catalog.backends),
            None,
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        header = QLabel(
            "Everything Brim can pull from. Official repositories and community sources for your "
            "distribution appear here.<br>"
            "<span style='opacity:0.75;'>Searching is controlled by the source "
            "chips on the Browse page. This page manages repositories and maintenance actions.</span>"
        )
        header.setTextFormat(Qt.TextFormat.RichText)
        header.setWordWrap(True)
        header.setStyleSheet("opacity: 0.9;")
        root.addWidget(header)

        if self._community_id is not None:
            panel = QFrame()
            panel.setFrameShape(QFrame.Shape.StyledPanel)
            panel_box = QVBoxLayout(panel)
            panel_box.setContentsMargins(12, 10, 12, 10)
            panel_box.setSpacing(8)

            self.community_note = QLabel("")
            self.community_note.setTextFormat(Qt.TextFormat.RichText)
            self.community_note.setWordWrap(True)
            panel_box.addWidget(self.community_note)

            titles = {
                "copr": "Search all of COPR",
                "aur": "Search the Arch User Repository (AUR)",
                "ppa": "Search Ubuntu Launchpad PPAs",
                "extrepo": "Search Debian Extrepo external repositories",
            }
            self.chk_community = QCheckBox(titles[self._community_id])
            self.chk_community.setIcon(theme.source_icon(self._community_id))
            self.chk_community.setChecked(self.config.backend_enabled(self._community_id))
            self.chk_community.toggled.connect(self._toggle_community)
            panel_box.addWidget(self.chk_community)
            if self._community_id == "copr":
                self.chk_copr = self.chk_community
            root.addWidget(panel)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Source", "Status", "Detail"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemChanged.connect(self._on_item_changed)
        root.addWidget(self.tree, 1)

        root.addWidget(self._build_quick_add())

        row = QHBoxLayout()
        self.show_disabled = QCheckBox("Show disabled repositories")
        self.show_disabled.setChecked(False)
        self.show_disabled.toggled.connect(self.reload)
        row.addWidget(self.show_disabled)
        row.addStretch(1)

        self.btn_remove = QPushButton("Remove source")
        self.btn_remove.setIcon(theme.icon("list-remove"))
        self.btn_remove.clicked.connect(self._remove_selected)
        row.addWidget(self.btn_remove)

        btn_refresh = QPushButton("Reload")
        btn_refresh.setIcon(theme.icon("view-refresh"))
        btn_refresh.clicked.connect(self.refresh_requested.emit)
        row.addWidget(btn_refresh)
        root.addLayout(row)

    def _build_quick_add(self) -> QWidget:
        box = QGroupBox("Source actions & maintenance")
        layout = QHBoxLayout(box)

        def button(label, icon, handler):
            btn = QPushButton(label)
            btn.setIcon(theme.icon(icon))
            btn.setMinimumHeight(32)
            btn.clicked.connect(handler)
            layout.addWidget(btn)
            return btn

        backends = self.catalog.backends
        if "copr" in backends:
            button("Add a COPR project", "applications-development", self._add_copr)
            if Path("/etc/fedora-release").exists():
                button("Install RPM Fusion", "package-x-generic", self._add_rpmfusion)
                button("Install Terra", "folder-remote", self._add_terra)
            button("Autoremove unused", "edit-clear", self._autoremove_dnf)
        if "apt" in backends:
            refresh = button("Refresh APT indexes", "view-refresh", self._refresh_apt)
            refresh.setEnabled(backends["apt"].available)
            if "ppa" in backends:
                button("Add a PPA", "applications-development", self._add_ppa)
            if "extrepo" in backends:
                button("Enable Extrepo repo", "applications-development", self._add_extrepo)
            auto_apt = button("Autoremove unused", "edit-clear", self._autoremove_apt)
            auto_apt.setEnabled(backends["apt"].available)
        if "pacman" in backends:
            upgrade = button("Update Arch system", "system-software-update", self._update_arch)
            upgrade.setEnabled(backends["pacman"].available)
            orphans = button("Clean unused orphans", "edit-clear", self._clean_arch_orphans)
            orphans.setEnabled(backends["pacman"].available)
        remote = button("Add a Flatpak remote", "flatpak", self._add_remote)
        remote.setEnabled(backends["flatpak"].available)
        layout.addStretch(1)
        return box

    def _refresh_apt(self) -> None:
        self.run_command.emit(["apt-get", "update"], True, "Refreshing APT indexes")

    def _autoremove_apt(self) -> None:
        confirm = QMessageBox.question(
            self,
            "Autoremove unused APT packages",
            "Run apt-get autoremove to remove packages that were installed as dependencies "
            "and are no longer needed?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if confirm == QMessageBox.StandardButton.Yes:
            self.run_command.emit(
                ["apt-get", "-y", *DPKG_NONINTERACTIVE, "autoremove"],
                True,
                "Removing unused APT packages",
            )

    def _autoremove_dnf(self) -> None:
        confirm = QMessageBox.question(
            self,
            "Autoremove unused DNF packages",
            "Run dnf5 autoremove to remove packages that are no longer needed by anything installed?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if confirm == QMessageBox.StandardButton.Yes:
            self.run_command.emit(["dnf5", "autoremove", "-y"], True, "Removing unused DNF packages")

    def _update_arch(self) -> None:
        confirm = QMessageBox.question(
            self, "Update Arch system",
            "Pacman will refresh its databases and upgrade every out-of-date system "
            "package (pacman -Syu). Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if confirm == QMessageBox.StandardButton.Yes:
            cmd = self.catalog.backends["pacman"].upgrade_cmd([])
            self.run_command.emit(cmd, True, "Upgrading the Arch system")

    def _clean_arch_orphans(self) -> None:
        try:
            proc = subprocess.run(
                ["pacman", "--color", "never", "-Qdtq"],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=15,
            )
            orphans = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        except (OSError, subprocess.SubprocessError):
            orphans = []
        if not orphans:
            QMessageBox.information(
                self, "Clean unused orphans", "No unused orphan packages were found."
            )
            return
        preview = ", ".join(orphans[:15])
        if len(orphans) > 15:
            preview += f", and {len(orphans) - 15} more"
        confirm = QMessageBox.question(
            self,
            "Clean unused orphans",
            f"Remove {len(orphans)} unused orphan package(s)?\n\n{preview}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if confirm == QMessageBox.StandardButton.Yes:
            self.run_command.emit(
                ["pacman", "-Rns", "--noconfirm", "--", *orphans],
                True,
                "Removing unused Arch orphan packages",
            )

    def _toggle_community(self, value: bool) -> None:
        if self._community_id is None:
            return
        self.config.set_backend_enabled(self._community_id, value)
        self._refresh_community_note()
        self.backends_changed.emit()

    def _refresh_copr_note(self) -> None:
        self._refresh_community_note()

    def _refresh_community_note(self) -> None:
        cid = self._community_id
        if cid is None:
            return
        on = self.config.backend_enabled(cid)
        colour = theme.source_color(cid).name()
        label = theme.SOURCE_LABELS.get(cid, cid)
        state = (
            f"<span style='color:{colour};font-weight:600;'>{label} search is on</span>"
            if on
            else f"<span style='opacity:0.7;'>{label} search is off</span>"
        )
        if cid == "copr":
            body = (
                f"{state}. Brim searches <b>every public COPR project</b> straight from Fedora's "
                "build service, and installing enables that project automatically.<br>"
                "<span style='opacity:0.75;'>COPR builds are community maintained and unreviewed by "
                "Fedora. Press F1 for the full breakdown.</span>"
            )
        elif cid == "aur":
            aur = self.catalog.backends.get("aur")
            builder = aur.helper_label() if aur and hasattr(aur, "helper_label") else "makepkg"
            body = (
                f"{state}. Brim searches the <b>Arch User Repository (AUR)</b> live, showing votes, "
                f"maintainer and a direct link to each PKGBUILD. Active builder: <code>{builder}</code>.<br>"
                "<span style='opacity:0.75;'>AUR scripts are community maintained and unreviewed by "
                "Arch Linux. Inspect the PKGBUILD before building. Press F1 for details.</span>"
            )
        elif cid == "ppa":
            body = (
                f"{state}. Brim searches public <b>Ubuntu Launchpad PPAs</b> (or enter "
                "<code>ppa:owner/name</code> directly in Browse) and configures APT automatically.<br>"
                "<span style='opacity:0.75;'>PPAs are maintained outside official Ubuntu archives. "
                "Check the maintainer on Launchpad before adding one. Press F1 for details.</span>"
            )
        else:
            body = (
                f"{state}. Brim searches <b>Debian Extrepo's curated catalog</b> of 300+ third-party "
                "APT repositories with GPG key verification (Brave, VSCodium, Docker, LibreWolf and more).<br>"
                "<span style='opacity:0.75;'>Enabling an entry adds the signed repository and refreshes "
                "APT so its packages appear in Browse. Press F1 for details.</span>"
            )
        self.community_note.setText(body)

    def reload(self) -> None:
        if self._community_id is not None:
            self.chk_community.blockSignals(True)
            self.chk_community.setChecked(self.config.backend_enabled(self._community_id))
            self.chk_community.blockSignals(False)
            self._refresh_community_note()
        self.tree.blockSignals(True)
        self.tree.clear()

        available = {
            bid for bid, b in self.catalog.backends.items() if b.available
        }
        sources = self.catalog.sources(available)

        grouped: dict[str, list] = {}
        for src in sources:
            bucket = "copr" if src.key.lower().startswith("copr:") else src.backend
            grouped.setdefault(bucket, []).append(src)

        order = [
            "dnf", "apt", "pacman", "fedora_extra", "copr",
            "aur", "ppa", "extrepo", "flatpak", "upstream", "appimage",
        ]
        for backend_id in sorted(grouped, key=lambda b: order.index(b) if b in order else 99):
            items = grouped[backend_id]
            backend = self.catalog.backends.get(backend_id)
            label = backend.label if backend else backend_id
            active = sum(1 for s in items if s.enabled)
            summary = f"{active} of {len(items)} on"
            note = GROUP_NOTES.get(backend_id, "")
            if backend_id in self.catalog.backends and not self.config.backend_enabled(
                backend_id
            ):
                note = f"Not searched right now. {note}"
            parent = QTreeWidgetItem([label, summary, note])
            parent.setIcon(0, theme.source_icon(backend_id))
            parent.setFlags(Qt.ItemFlag.ItemIsEnabled)
            font = parent.font(0)
            font.setBold(True)
            parent.setFont(0, font)
            self.tree.addTopLevelItem(parent)

            for src in items:
                if not src.enabled and not self.show_disabled.isChecked():
                    continue
                child = QTreeWidgetItem(
                    [src.key, "Enabled" if src.enabled else "Disabled", src.description]
                )
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if src.toggleable:
                    flags |= Qt.ItemFlag.ItemIsUserCheckable
                child.setFlags(flags)
                if src.toggleable:
                    child.setCheckState(
                        0,
                        Qt.CheckState.Checked if src.enabled else Qt.CheckState.Unchecked,
                    )
                child.setForeground(1, theme.state_color("installed" if src.enabled else ""))
                child.setToolTip(0, src.url or src.key)
                child.setData(0, Qt.ItemDataRole.UserRole, src)
                parent.addChild(child)
            parent.setExpanded(True)

        self.tree.blockSignals(False)

    def _on_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if column != 0:
            return
        src = item.data(0, Qt.ItemDataRole.UserRole)
        if src is None or not src.toggleable:
            return
        wanted = item.checkState(0) == Qt.CheckState.Checked
        if wanted == src.enabled:
            return
        backend = self.catalog.backends.get(src.backend)
        if backend is None:
            return
        # Never run modal dialogs or call tree.clear() synchronously inside
        # itemChanged: Qt is still inside QTreeWidgetItem::setData(), so
        # deleting the item here causes a use-after-free SIGSEGV on return.
        QTimer.singleShot(0, lambda b=backend, s=src, w=wanted: self._apply_source_toggle(b, s, w))

    def _apply_source_toggle(self, backend, src, wanted: bool) -> None:
        try:
            cmd = backend.set_source_enabled(src.key, wanted)
        except NotImplementedError as exc:
            QMessageBox.information(self, "Not supported", str(exc))
            self.reload()
            return
        verb = "Enabling" if wanted else "Disabling"
        self.run_command.emit(cmd, backend.needs_root, f"{verb} {src.key}")

    def _remove_selected(self) -> None:
        item = self.tree.currentItem()
        src = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if src is None:
            QMessageBox.information(self, "Remove source", "Pick a source first.")
            return
        if not src.removable:
            QMessageBox.information(
                self,
                "Remove source",
                f"{src.key} is managed by system configuration and cannot be removed here.",
            )
            return
        confirm = QMessageBox.question(
            self,
            "Remove source",
            f"Remove {src.key}?\n\nPackages already installed from it stay installed.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        backend = self.catalog.backends.get(src.backend)
        cmd = backend.remove_source(src.key)
        self.run_command.emit(cmd, backend.needs_root, f"Removing {src.key}")

    def _add_copr(self) -> None:
        dialog = AddCoprDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        value = dialog.value()
        if "/" not in value:
            QMessageBox.warning(self, "COPR", "Use the owner/project form.")
            return
        backend = self.catalog.backends.get("dnf")
        self.run_command.emit(backend.enable_copr(value), True, f"Enabling COPR {value}")

    def _add_ppa(self) -> None:
        dialog = AddPpaDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        value = dialog.value()
        if "/" not in value:
            QMessageBox.warning(self, "PPA", "Use the ppa:owner/name or owner/name form.")
            return
        backend = self.catalog.backends.get("ppa")
        self.run_command.emit(backend.enable_ppa_cmd(value), True, f"Adding PPA {value}")

    def _add_extrepo(self) -> None:
        dialog = AddExtrepoDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        value = dialog.value()
        if not value:
            return
        backend = self.catalog.backends.get("extrepo")
        self.run_command.emit(backend.enable_repo_cmd(value), True, f"Enabling Extrepo {value}")

    def _add_remote(self) -> None:
        dialog = AddRemoteDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name, url = dialog.values()
        if not name or not url:
            QMessageBox.warning(self, "Flatpak remote", "Name and URL are both required.")
            return
        backend = self.catalog.backends.get("flatpak")
        self.run_command.emit(backend.add_remote_cmd(name, url), False, f"Adding remote {name}")

    def _add_rpmfusion(self) -> None:
        confirm = QMessageBox.question(
            self,
            "RPM Fusion",
            "Install the RPM Fusion free and nonfree repositories?\n\n"
            "These carry codecs, Steam, emulators and NVIDIA drivers that Fedora "
            "cannot ship itself.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self.run_command.emit(
            ["sh", "-c", f"dnf5 install -y {RPMFUSION}"],
            True,
            "Installing RPM Fusion",
        )

    def _add_terra(self) -> None:
        from ..backends.fedora_extra import FedoraExtraBackend

        confirm = QMessageBox.question(
            self,
            "Terra (Fyra Labs)",
            "Install the Terra repository by Fyra Labs?\n\n"
            "Terra ships hundreds of modern Linux apps and CLI tools as native "
            "Fedora RPMs (Zed, Ghostty, Vesktop, CoolerControl, Starship, and more).",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self.run_command.emit(
            FedoraExtraBackend.enable_terra_cmd(),
            True,
            "Installing Terra (Fyra Labs)",
        )
