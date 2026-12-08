"""Main window: browse, sources, settings, tray, and the update loop."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QStatusBar,
    QToolBar,
    QWidget,
)

from ..backends.base import Package
from ..core.platform import distro_info
from ..core.transaction import Action, CommandRunner, LocalFileRunner, TransactionRunner
from . import theme
from .browse_page import BrowsePage
from .help_page import HelpPage
from .output_dialog import OutputDialog
from .preview_dialog import PreviewDialog, full_system_upgrade
from .threads import Worker, stop_all
from .settings_page import SettingsPage
from .sources_page import SourcesPage

PAGE_BROWSE, PAGE_SOURCES, PAGE_SETTINGS, PAGE_HELP = range(4)


class CatalogLoader(Worker):
    done = Signal(list, dict)

    def __init__(self, catalog, enabled: set[str], scan_downloads: bool = True) -> None:
        super().__init__()
        self.catalog = catalog
        self.enabled = enabled
        self.scan_downloads = scan_downloads

    def run(self) -> None:
        packages = self.catalog.reload(self.enabled, scan_downloads=self.scan_downloads)
        dnf = self.catalog.backends.get("dnf")
        if dnf is not None and (
            "copr" in self.enabled or "fedora_extra" in self.enabled
        ):
            try:
                ids = {source.key for source in dnf.sources() if source.enabled}
            except Exception:
                ids = set()
            if "copr" in self.catalog.backends:
                self.catalog.backends["copr"].enabled_repo_ids = ids
            if "fedora_extra" in self.catalog.backends:
                self.catalog.backends["fedora_extra"].enabled_repo_ids = ids
        self.done.emit(packages, dict(self.catalog.errors))


class SideloadCheck(Worker):
    """Asks upstream about the RPMs that no repository is watching."""

    done = Signal(int, dict)

    def __init__(self, catalog, user_map: dict, excludes: list) -> None:
        super().__init__()
        self.catalog = catalog
        self.user_map = user_map
        self.excludes = excludes

    def run(self) -> None:
        try:
            marked, skipped = self.catalog.check_sideload(self.user_map, self.excludes)
        except Exception:
            marked, skipped = 0, {}
        self.done.emit(marked, skipped)


class MainWindow(QMainWindow):
    def __init__(self, catalog, config) -> None:
        super().__init__()
        self.catalog = catalog
        self.config = config
        self.tray = None
        self._loader: CatalogLoader | None = None
        self._sideload: SideloadCheck | None = None
        self._runner = None
        self.sideload_skipped: dict = {}

        self.setWindowTitle("Brim")
        self.setWindowIcon(theme.icon("brim", "system-software-install"))
        self.resize(1240, 780)

        self.browse = BrowsePage(catalog, config, self)
        self.sources = SourcesPage(catalog, config, self)
        self.settings = SettingsPage(catalog, config, self)
        self.help = HelpPage(catalog, self)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.browse)
        self.stack.addWidget(self.sources)
        self.stack.addWidget(self.settings)
        self.stack.addWidget(self.help)
        self.setCentralWidget(self.stack)

        self._build_toolbar()
        self._build_statusbar()
        self._wire()

        self.check_timer = QTimer(self)
        self.check_timer.timeout.connect(lambda: self.reload(quiet=True))
        self._arm_timer()

        self.self_update_timer = QTimer(self)
        self.self_update_timer.timeout.connect(
            lambda: self.settings.check_self_update(silent=True)
        )
        self._arm_self_update_timer()

    # construction

    def _build_toolbar(self) -> None:
        bar = QToolBar("Main")
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(bar)

        self.act_browse = QAction(theme.icon("search"), "Browse", self)
        self.act_browse.setCheckable(True)
        self.act_browse.setChecked(True)
        self.act_browse.triggered.connect(lambda: self.go(PAGE_BROWSE))
        bar.addAction(self.act_browse)

        self.act_sources = QAction(theme.icon("folder-remote"), "Sources", self)
        self.act_sources.setCheckable(True)
        self.act_sources.triggered.connect(lambda: self.go(PAGE_SOURCES))
        bar.addAction(self.act_sources)

        self.act_settings = QAction(theme.icon("configure"), "Settings", self)
        self.act_settings.setCheckable(True)
        self.act_settings.triggered.connect(lambda: self.go(PAGE_SETTINGS))
        bar.addAction(self.act_settings)

        self.act_help = QAction(theme.icon("help-contents"), "Help", self)
        self.act_help.setCheckable(True)
        self.act_help.setShortcut(QKeySequence("F1"))
        self.act_help.triggered.connect(lambda: self.go(PAGE_HELP))
        bar.addAction(self.act_help)

        spacer = QWidget()
        spacer.setSizePolicy(spacer.sizePolicy().horizontalPolicy().Expanding, spacer.sizePolicy().verticalPolicy())
        bar.addWidget(spacer)

        self.act_install_file = QAction(theme.icon("document-open"), "Install file…", self)
        self.act_install_file.setToolTip("Install a downloaded package (.rpm, .deb, .pkg.tar.zst or .AppImage)")
        self.act_install_file.triggered.connect(self.install_local_file)
        bar.addAction(self.act_install_file)

        self.act_updates = QAction(
            theme.icon("system-software-update"), "Updates", self
        )
        self.act_updates.setToolTip("Show only packages with an update pending")
        self.act_updates.triggered.connect(self._show_updates)
        bar.addAction(self.act_updates)

        self.act_apply_all = QAction(theme.icon("download"), "Update all", self)
        self.act_apply_all.setEnabled(False)
        self.act_apply_all.triggered.connect(self.apply_all_updates)
        bar.addAction(self.act_apply_all)

        self.act_reload = QAction(theme.icon("view-refresh"), "Reload", self)
        self.act_reload.setShortcut(QKeySequence("F5"))
        self.act_reload.triggered.connect(lambda: self.reload())
        bar.addAction(self.act_reload)

    def _build_statusbar(self) -> None:
        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.status_label = QLabel("Starting")
        self.status.addWidget(self.status_label, 1)
        info = distro_info()
        self.distro_label = QLabel(f"{info.pretty_name} · {info.desktop}")
        self.distro_label.setStyleSheet("opacity: 0.7; padding-right: 10px;")
        self.status.addPermanentWidget(self.distro_label)
        self.update_label = QLabel("")
        self.status.addPermanentWidget(self.update_label)

    def _wire(self) -> None:
        self.browse.install_requested.connect(
            lambda pkgs: self.run_transaction(Action.INSTALL, pkgs)
        )
        self.browse.remove_requested.connect(
            lambda pkgs: self.run_transaction(Action.REMOVE, pkgs)
        )
        self.browse.upgrade_requested.connect(
            lambda pkgs: self.run_transaction(Action.UPGRADE, pkgs)
        )
        self.sources.run_command.connect(self.run_command)
        self.sources.refresh_requested.connect(lambda: self.reload())
        self.sources.backends_changed.connect(self._on_backends_changed)
        self.browse.sources_changed.connect(self._sync_source_toggles)
        self.browse.reload_requested.connect(lambda: self.reload())
        self.browse.open_help_requested.connect(lambda: self.go(PAGE_HELP))
        self.browse.track_upstream_requested.connect(self._track_upstream)
        self.browse.integrate_appimage_requested.connect(self._integrate_appimage)
        self.settings.backends_changed.connect(self._on_backends_changed)
        self.settings.update_available.connect(self._on_brim_update)
        self.settings.update_mode_changed.connect(self._arm_self_update_timer)
        self.settings.check_sideload_requested.connect(
            lambda: self._start_sideload_check(quiet=False)
        )

    def attach_tray(self, tray) -> None:
        self.tray = tray
        tray.open_requested.connect(self.show_window)
        tray.updates_requested.connect(self._show_updates)
        tray.check_requested.connect(lambda: self.reload())
        tray.apply_all_requested.connect(self.apply_all_updates)
        tray.quit_requested.connect(self._really_quit)

    # navigation

    def go(self, page: int) -> None:
        self.stack.setCurrentIndex(page)
        self.act_browse.setChecked(page == PAGE_BROWSE)
        self.act_sources.setChecked(page == PAGE_SOURCES)
        self.act_settings.setChecked(page == PAGE_SETTINGS)
        self.act_help.setChecked(page == PAGE_HELP)
        if page == PAGE_SOURCES:
            self.sources.reload()
        elif page == PAGE_HELP:
            self.help.refresh()

    def _show_updates(self) -> None:
        self.show_window()
        self.go(PAGE_BROWSE)
        self.browse.search.clear()
        self.browse.set_status("updates")

    def show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    # loading

    def enabled_backends(self) -> set[str]:
        return {
            bid
            for bid, backend in self.catalog.backends.items()
            if self.config.backend_enabled(bid) and backend.available
        }

    def reload(self, quiet: bool = False) -> None:
        if self._loader and self._loader.isRunning():
            return
        self.act_reload.setEnabled(False)
        if not quiet:
            self.status_label.setText("Reading every enabled source")
        self._loader = CatalogLoader(
            self.catalog,
            self.enabled_backends(),
            scan_downloads=bool(self.config.get("scan_downloads", True)),
        )
        self._loader.done.connect(lambda pkgs, errs: self._on_loaded(pkgs, errs, quiet))
        self._loader.start()

    def _on_loaded(self, packages: list, errors: dict, quiet: bool) -> None:
        self.act_reload.setEnabled(True)
        self.browse.set_packages(packages)

        updates = self.catalog.upgradable()
        count = len(updates)
        self.act_apply_all.setEnabled(bool(count))

        counts = self.catalog.counts()
        bits = [
            f"{theme.SOURCE_LABELS.get(bid, bid)} {slot['total']}"
            for bid, slot in sorted(counts.items())
        ]
        self.status_label.setText(
            f"{len(packages)} packages across {len(counts)} sources"
            + (f"  ({', '.join(bits)})" if bits else "")
        )

        if count:
            plural = "s" if count != 1 else ""
            self.update_label.setText(f"{count} update{plural}")
            self.update_label.setStyleSheet(
                f"color: {theme.state_color('upgradable').name()}; font-weight: 600;"
            )
        else:
            self.update_label.setText("Up to date")
            self.update_label.setStyleSheet("opacity: 0.7;")

        if self.tray:
            self.tray.set_update_count(count)
            if quiet and count and self.config.get("notify_updates"):
                self.tray.notify_updates(count)
        elif quiet and count and self.config.get("notify_updates"):
            plural = "s" if count != 1 else ""
            theme.desktop_notify(
                "Brim",
                f"{count} update{plural} ready to install",
                "system-software-update",
            )

        if errors:
            detail = "; ".join(f"{k}: {v[:80]}" for k, v in errors.items())
            self.status.showMessage(f"Some sources failed: {detail}", 12000)

        if quiet and count and self.config.get("auto_apply_updates"):
            self.apply_all_updates(unattended=True)

        if self.config.get("check_sideloaded"):
            self._start_sideload_check(quiet)

    def _start_sideload_check(self, quiet: bool) -> None:
        if self._sideload and self._sideload.isRunning():
            return
        excludes: list[str] = []
        dnf = self.catalog.backends.get("dnf")
        if dnf is not None and hasattr(dnf, "excludes"):
            try:
                excludes = dnf.excludes()
            except Exception:
                excludes = []
        if not quiet:
            self.status.showMessage("Checking external & sideloaded packages upstream…", 6000)
        self._sideload = SideloadCheck(
            self.catalog, dict(self.config.get("sideload_map") or {}), excludes
        )
        self._sideload.done.connect(lambda n, s: self._on_sideload(n, s, quiet))
        self._sideload.start()

    def _on_sideload(self, marked: int, skipped: dict, quiet: bool) -> None:
        self.sideload_skipped = skipped
        if not marked:
            if not quiet:
                ext_count = len(self.catalog.external_packages())
                if ext_count:
                    self.status.showMessage(
                        f"Checked {ext_count} external package(s) — all tracked packages are up to date.",
                        8000,
                    )
            return

        self.browse.set_packages(self.catalog.packages)
        count = len(self.catalog.upgradable())
        self.act_apply_all.setEnabled(bool(count))
        self.update_label.setText(f"{count} update{'s' if count != 1 else ''}")
        self.update_label.setStyleSheet(
            f"color: {theme.state_color('upgradable').name()}; font-weight: 600;"
        )
        plural = "s" if marked != 1 else ""
        self.status.showMessage(
            f"{marked} external package{plural} has a newer build upstream. "
            "No repository was watching them.",
            18000,
        )
        if self.tray:
            self.tray.set_update_count(count)
            if quiet and self.config.get("notify_updates"):
                self.tray.notify_updates(count)
        elif quiet and self.config.get("notify_updates"):
            plural = "s" if count != 1 else ""
            theme.desktop_notify(
                "Brim",
                f"{count} update{plural} ready to install",
                "system-software-update",
            )

    def _track_upstream(self, pkg: Package) -> None:
        from ..core.sideload import resolve_source

        mapping = dict(self.config.get("sideload_map") or {})
        current = mapping.get(pkg.name) or resolve_source(pkg.name, pkg.url, mapping) or ""
        text, ok = QInputDialog.getText(
            self,
            f"Track upstream releases — {pkg.name}",
            f"Point <b>{pkg.name}</b> at its upstream project so Brim checks for new releases.<br><br>"
            "Accepted formats: <code>github:owner/repo</code>, <code>gitlab:owner/repo</code>, "
            "<code>codeberg:owner/repo</code>, or paste a full project URL.<br>"
            "Leave blank to remove a custom mapping.",
            text=current,
        )
        if not ok:
            return
        value = text.strip()
        if value:
            mapping[pkg.name] = value
        else:
            mapping.pop(pkg.name, None)
        self.config.set("sideload_map", mapping)
        self._start_sideload_check(quiet=False)

    def _integrate_appimage(self, pkg: Package) -> None:
        path_str = str(pkg.extra.get("path", ""))
        if not path_str or not Path(path_str).exists():
            QMessageBox.warning(self, "AppImage", "The AppImage file no longer exists on disk.")
            return
        dialog = OutputDialog(f"Integrating {pkg.name}", self)
        self._runner = LocalFileRunner(Path(path_str), self.catalog.backends, self)
        dialog.attach(self._runner)
        dialog.exec()
        self.reload()

    def _sync_source_toggles(self) -> None:
        """Chips changed: mirror them everywhere, without reloading."""
        for bid, box in getattr(self.settings, "backend_boxes", {}).items():
            box.blockSignals(True)
            box.setChecked(self.config.backend_enabled(bid))
            box.blockSignals(False)
        cid = getattr(self.sources, "_community_id", None)
        if cid and hasattr(self.sources, "chk_community"):
            self.sources.chk_community.blockSignals(True)
            self.sources.chk_community.setChecked(self.config.backend_enabled(cid))
            self.sources.chk_community.blockSignals(False)

    def _on_backends_changed(self) -> None:
        """Keep the chips, the settings boxes and the sources page in step."""
        for bid, chip in self.browse.chips.items():
            chip.blockSignals(True)
            chip.setChecked(self.config.backend_enabled(bid))
            chip.blockSignals(False)
        for bid, box in getattr(self.settings, "backend_boxes", {}).items():
            box.blockSignals(True)
            box.setChecked(self.config.backend_enabled(bid))
            box.blockSignals(False)
        cid = getattr(self.sources, "_community_id", None)
        if cid and hasattr(self.sources, "chk_community"):
            self.sources.chk_community.blockSignals(True)
            self.sources.chk_community.setChecked(self.config.backend_enabled(cid))
            self.sources.chk_community.blockSignals(False)
            self.sources._refresh_community_note()
        self.reload()

    def _arm_timer(self) -> None:
        minutes = int(self.config.get("check_interval_minutes") or 0)
        self.check_timer.stop()
        if minutes > 0:
            self.check_timer.start(minutes * 60 * 1000)

    def _arm_self_update_timer(self) -> None:
        """Only the interval mode ticks. Manual and startup never poll."""
        self.self_update_timer.stop()
        if self.config.get("self_update_mode") != "interval":
            return
        hours = max(1, int(self.config.get("self_update_interval_hours") or 24))
        self.self_update_timer.start(hours * 3600 * 1000)

    def _on_brim_update(self, available: bool, version: str) -> None:
        """A new Brim release exists. Surface it without stealing focus."""
        if not available:
            self.act_help.setIcon(theme.icon("help-contents"))
            return
        self.status.showMessage(
            f"Brim {version} is available. Open Settings to update.", 20000
        )
        self.act_settings.setIcon(theme.icon("system-software-update"))
        self.act_settings.setToolTip(f"Brim {version} is available")
        if self.config.get("self_update_notify"):
            if self.tray:
                self.tray.showMessage(
                    "Brim update",
                    f"Brim {version} is available. Open Settings to install it.",
                    theme.icon("system-software-update"),
                    9000,
                )
            else:
                theme.desktop_notify(
                    "Brim update",
                    f"Brim {version} is available. Open Settings to install it.",
                    "system-software-update",
                )

    # transactions

    def run_transaction(self, action: str, packages: list[Package]) -> None:
        packages = [p for p in packages if p]
        if not packages:
            return
        confirm = self.config.get("confirm_transactions") or full_system_upgrade(action, packages)
        if confirm and not self._confirm(action, packages):
            return

        dialog = OutputDialog(f"{action.title()} packages", self)
        self._runner = TransactionRunner(action, packages, self.catalog.backends, self)
        dialog.attach(self._runner)
        dialog.exec()
        self.browse.clear_selection()
        self.reload()

    def _confirm(self, action: str, packages: list[Package]) -> bool:
        dialog = PreviewDialog(action, packages, self.catalog, self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        if accepted and dialog.skip_future():
            self.config.set("confirm_transactions", False)
            self.settings.chk_confirm.setChecked(False)
        return accepted

    def apply_all_updates(self, unattended: bool = False) -> None:
        updates = self.catalog.upgradable()
        if not updates:
            return
        if unattended:
            updates = [p for p in updates if not self.catalog.backends[p.source].needs_root]
            if not updates:
                return
        self.run_transaction(Action.UPGRADE, updates)

    def run_command(self, cmd: list, needs_root: bool, title: str) -> None:
        dialog = OutputDialog(title, self)
        self._runner = CommandRunner(cmd, needs_root, self)
        dialog.attach(self._runner)
        dialog.exec()
        QTimer.singleShot(0, self.sources.reload)
        self.reload()

    def install_local_file(self) -> None:
        """Pick a local .rpm, .deb, .pkg.tar.zst or .AppImage file and install it cleanly."""
        filters = []
        if "dnf" in self.catalog.backends:
            filters.append("RPM packages (*.rpm)")
        if "apt" in self.catalog.backends:
            filters.append("Debian packages (*.deb)")
        if "pacman" in self.catalog.backends:
            filters.append("Pacman packages (*.pkg.tar.zst *.pkg.tar.xz *.pkg.tar.gz)")
        filters.append("AppImages (*.AppImage *.appimage)")
        filters.append("All supported packages (*.rpm *.deb *.pkg.tar.zst *.AppImage)")
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Install local package file", str(Path.home() / "Downloads"), ";;".join(filters)
        )
        if not path_str:
            return
        chosen = Path(path_str)
        confirm = QMessageBox.question(
            self,
            "Install local package",
            f"Install {chosen.name}?\n\n"
            "Brim will verify or stage the file safely and display the exact output.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        dialog = OutputDialog(f"Installing {chosen.name}", self)
        self._runner = LocalFileRunner(chosen, self.catalog.backends, self)
        dialog.attach(self._runner)
        dialog.exec()
        self.reload()

    # lifecycle

    def shutdown(self) -> None:
        """Stop every worker before Qt tears the window down."""
        self.browse.shutdown()
        stop_all(
            self._loader,
            self._sideload,
            self._runner,
            getattr(self.settings, "_check_thread", None),
            getattr(self.settings, "_apply_thread", None),
        )

    def changeEvent(self, event) -> None:
        if event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.ApplicationPaletteChange,
        ):
            for chip in self.browse.chips.values():
                chip.restyle()
            self.help.refresh()
        super().changeEvent(event)

    def closeEvent(self, event) -> None:
        if self.tray and self.config.get("close_to_tray") and self.tray.isVisible():
            event.ignore()
            self.hide()
            self.tray.showMessage(
                "Brim",
                "Still running in the tray. Quit from the tray menu to exit.",
                theme.icon("brim", "system-software-install"),
                4000,
            )
            return
        self.shutdown()
        event.accept()
        QApplication.quit()

    def _really_quit(self) -> None:
        self.shutdown()
        if self.tray:
            self.tray.hide()
        QApplication.quit()
