"""The browse screen: search, options, source chips, sortable/resizable table, details."""

from __future__ import annotations

import os
import shlex

from PySide6.QtCore import QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..backends.base import Package, State
from ..core.platform import distro_info
from . import theme
from .details import DetailsPane
from .models import (
    COL_CHECK,
    COL_NAME,
    COL_ORIGIN,
    COL_SIZE,
    COL_SOURCE,
    COL_STATUS,
    COL_VERSION,
    COLUMNS,
    PackageModel,
    is_external,
    matches_query,
)
from .threads import Worker, stop_all

STATUSES = [
    ("all", "All", "view-list-details", "Show every package"),
    ("installed", "Installed", "dialog-ok", "Show packages installed on this system"),
    ("available", "Available", "list-add", "Show packages available to install"),
    ("updates", "Updates", "system-software-update", "Show packages with updates pending"),
    (
        "external",
        "External",
        "download",
        "Apps installed outside distro repositories (.rpm, .deb, .pkg, unmanaged AppImages) "
        "and downloaded installers in ~/Downloads",
    ),
]

# Which phase covers which source, so the chips can say what is still working.
DEEP_SOURCES = frozenset({"dnf", "apt", "pacman"})
REMOTE_SOURCES = frozenset(
    {"fedora_extra", "copr", "aur", "ppa", "extrepo", "flatpak", "upstream", "appimage"}
)
SEARCH_ONLY_SOURCES = frozenset({"fedora_extra", "copr", "aur", "ppa", "extrepo", "upstream"})


class DeepSearch(Worker):
    """Local index lookups: binaries, provided libraries, descriptions."""

    done = Signal(str, list)

    def __init__(self, catalog, query: str, sources: set[str]) -> None:
        super().__init__()
        self.catalog = catalog
        self.query = query
        self.sources = sources

    def run(self) -> None:
        try:
            found = self.catalog.search_deep(self.query, self.sources)
        except Exception:
            found = []
        self.done.emit(self.query, found)


class RemoteSearch(Worker):
    """Queries the network and extra catalogs without blocking typing."""

    done = Signal(str, list)

    def __init__(self, catalog, query: str, sources: set[str]) -> None:
        super().__init__()
        self.catalog = catalog
        self.query = query
        self.sources = sources

    def run(self) -> None:
        try:
            found = self.catalog.search_remote(self.query, self.sources)
        except Exception:
            found = []
        self.done.emit(self.query, found)


class SourceChip(QPushButton):
    """One toggleable source filter, tinted with that source's hue.

    The number is always what this source is contributing to the list in
    front of you, not a static catalogue size. During a search it counts
    matches; with no search it counts what the current filter shows.
    """

    def __init__(self, source_id: str, label: str, parent=None) -> None:
        super().__init__(parent)
        self.source_id = source_id
        self.base_label = label
        self.setCheckable(True)
        self.setChecked(True)
        self.setIcon(theme.source_icon(source_id))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(30)
        self._busy = False
        self._css = ""
        self.set_state(0, 0, False, False)
        self.restyle()

    def set_state(
        self, shown: int, updates: int, busy: bool, searching: bool
    ) -> None:
        self._busy = busy

        desc = theme.SOURCE_DESCRIPTIONS.get(self.source_id, "")
        suffix = f"\n{desc}" if desc else ""
        if not self.isChecked():
            self.setText(f"{self.base_label}  off")
            self.setToolTip(
                f"{self.base_label} is switched off. Click to include it.{suffix}"
            )
            return

        text = self.base_label
        if busy:
            text += "  ..."
        elif searching or shown:
            text += f"  {shown}"
        if updates and not searching:
            text += f"  ({updates} new)"
        self.setText(text)

        if searching:
            if busy:
                self.setToolTip(f"Still searching {self.base_label}{suffix}")
            elif shown:
                self.setToolTip(f"{shown} match(es) from {self.base_label}{suffix}")
            else:
                self.setToolTip(f"Searched {self.base_label}, nothing matched{suffix}")
        else:
            self.setToolTip(f"{shown} package(s) from {self.base_label}{suffix}")

    def set_unavailable(self, reason: str) -> None:
        self.setEnabled(False)
        self.setChecked(False)
        self.setToolTip(reason)

    def restyle(self) -> None:
        tint = theme.source_tint(self.source_id)
        fg = theme.source_color(self.source_id)
        css = f"""
            QPushButton {{
                border: 1px solid palette(mid);
                border-radius: 15px;
                padding: 4px 12px;
                background: transparent;
            }}
            QPushButton:checked {{
                background: {tint.name()};
                border-color: {fg.name()};
                color: {fg.name()};
                font-weight: 600;
            }}
            QPushButton:disabled {{ opacity: 0.4; }}
            """
        if css != self._css:
            self._css = css
            self.setStyleSheet(css)


class BrowsePage(QWidget):
    selection_changed = Signal(int)
    sources_changed = Signal()
    reload_requested = Signal()
    open_help_requested = Signal()
    install_requested = Signal(list)
    remove_requested = Signal(list)
    upgrade_requested = Signal(list)
    track_upstream_requested = Signal(object)
    integrate_appimage_requested = Signal(object)

    def __init__(self, catalog, config, parent=None) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.config = config
        self.status = "all"
        self._remote: list[Package] = []
        self._deep: list[Package] = []
        self._busy_deep = False
        self._busy_remote = False
        self._pending_deep = False
        self._pending_remote = False
        self._searched_remote = False
        self._search_thread: RemoteSearch | None = None
        self._deep_thread: DeepSearch | None = None
        self._external_banner_dismissed = False

        self._col_save_timer = QTimer(self)
        self._col_save_timer.setSingleShot(True)
        self._col_save_timer.setInterval(350)
        self._col_save_timer.timeout.connect(self._save_columns)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        self.welcome_banner = self._build_welcome()
        root.addWidget(self.welcome_banner)
        if self.config.get("hide_welcome_tip"):
            self.welcome_banner.hide()

        self.external_banner = self._build_external_banner()
        root.addWidget(self.external_banner)
        self.external_banner.hide()

        root.addLayout(self._build_search())
        root.addLayout(self._build_progress())
        root.addLayout(self._build_chips())
        root.addLayout(self._build_status())

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self._build_table())
        self.details = DetailsPane(self.catalog)
        self.splitter.addWidget(self.details)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([780, 420])
        root.addWidget(self.splitter, 1)

        root.addLayout(self._build_actions())

        self.details.install_requested.connect(lambda p: self.install_requested.emit([p]))
        self.details.remove_requested.connect(lambda p: self.remove_requested.emit([p]))
        self.details.upgrade_requested.connect(lambda p: self.upgrade_requested.emit([p]))
        self.details.track_upstream_requested.connect(self.track_upstream_requested.emit)
        self.details.integrate_appimage_requested.connect(self.integrate_appimage_requested.emit)

        QShortcut(QKeySequence("Ctrl+F"), self, self.search.setFocus)
        QShortcut(QKeySequence("Ctrl+L"), self, self.search.clear)

    # construction helpers

    def _build_welcome(self) -> QFrame:
        """Plain-English first-run guide so the user knows every source at a glance."""
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        row = QHBoxLayout(frame)
        row.setContentsMargins(12, 8, 10, 8)
        row.setSpacing(10)

        info = distro_info()
        source_names = [b.label for b in self.catalog.backends.values() if b.available]
        sources_text = " + ".join(source_names) if source_names else "Flatpak + AppImage"
        text = QLabel(
            f"<b>{info.pretty_name}</b> ({info.desktop}) &mdash; using <b>{sources_text}</b>. "
            "Type to search official, community &amp; direct upstream sources together (or type "
            "<code>owner/repo</code>), click any column header to sort, and use <b>External</b> "
            "to track apps installed outside repositories."
        )
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        row.addWidget(text, 1)

        btn_guide = QPushButton("Guide (F1)")
        btn_guide.setIcon(theme.icon("help-contents"))
        btn_guide.clicked.connect(self.open_help_requested.emit)
        row.addWidget(btn_guide)

        btn_hide = QPushButton("Got it")
        btn_hide.clicked.connect(self._dismiss_welcome)
        row.addWidget(btn_hide)
        return frame

    def _dismiss_welcome(self) -> None:
        self.welcome_banner.hide()
        self.config.set("hide_welcome_tip", True)

    def _build_external_banner(self) -> QFrame:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        row = QHBoxLayout(frame)
        row.setContentsMargins(12, 7, 10, 7)
        row.setSpacing(10)

        self.external_banner_label = QLabel("")
        self.external_banner_label.setWordWrap(True)
        self.external_banner_label.setTextFormat(Qt.TextFormat.RichText)
        row.addWidget(self.external_banner_label, 1)

        self.btn_ext_view = QPushButton("Show External")
        self.btn_ext_view.setIcon(theme.icon("download"))
        self.btn_ext_view.clicked.connect(lambda: self.set_status("external"))
        row.addWidget(self.btn_ext_view)

        btn_close = QPushButton("Dismiss")
        btn_close.clicked.connect(self._dismiss_external_banner)
        row.addWidget(btn_close)
        return frame

    def _dismiss_external_banner(self) -> None:
        self._external_banner_dismissed = True
        self.external_banner.hide()

    def update_external_banner(self, packages: list[Package]) -> None:
        if self._external_banner_dismissed:
            return
        local_files = [p for p in packages if p.extra.get("local_installer")]
        ext_updates = [
            p for p in packages if p.upgradable and (p.extra.get("sideload") or p.extra.get("local_installer"))
        ]
        if not local_files and not ext_updates:
            self.external_banner.hide()
            return
        parts: list[str] = []
        if local_files:
            n = len(local_files)
            parts.append(
                f"<b>{n} downloaded installer{'s' if n != 1 else ''}</b> found in ~/Downloads ready to install"
            )
        if ext_updates:
            n = len(ext_updates)
            parts.append(
                f"<b>{n} external package update{'s' if n != 1 else ''}</b> found upstream"
            )
        self.external_banner_label.setText(" &nbsp;&middot;&nbsp; ".join(parts))
        self.external_banner.show()

    def _build_search(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.search = QLineEdit()
        if "fedora_extra" in self.catalog.backends:
            placeholder = (
                "Search DNF, Fusion & Terra, COPR, Flathub, Upstream, AppImage — "
                "try steam, vesktop, obs studio, or owner/repo"
            )
        else:
            placeholder = (
                "Search every source at once — try steam, vesktop, obs studio, or owner/repo"
            )
        self.search.setPlaceholderText(placeholder)
        self.search.setClearButtonEnabled(True)
        self.search.addAction(
            theme.icon("search"), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search.setMinimumHeight(36)
        font = self.search.font()
        font.setPointSize(font.pointSize() + 1)
        self.search.setFont(font)
        row.addWidget(self.search, 1)

        self.btn_search_opts = QPushButton("Options")
        self.btn_search_opts.setIcon(theme.icon("configure"))
        self.btn_search_opts.setMinimumHeight(36)
        self.btn_search_opts.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_search_opts.setToolTip("Customize search scope and result filters")
        self._search_opts_menu = self._build_search_options_menu()
        self.btn_search_opts.setMenu(self._search_opts_menu)
        self._refresh_search_opts_label()
        row.addWidget(self.btn_search_opts)

        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(200)
        self.debounce.timeout.connect(self.refilter)
        self.search.textChanged.connect(lambda _: self.debounce.start())

        self.deep_timer = QTimer(self)
        self.deep_timer.setSingleShot(True)
        self.deep_timer.setInterval(340)
        self.deep_timer.timeout.connect(self._start_deep_search)
        self.search.textChanged.connect(lambda _: self.deep_timer.start())

        self.remote_timer = QTimer(self)
        self.remote_timer.setSingleShot(True)
        self.remote_timer.setInterval(520)
        self.remote_timer.timeout.connect(self._start_remote_search)
        self.search.textChanged.connect(lambda _: self.remote_timer.start())

        self.search.returnPressed.connect(self._trigger_immediate_search)
        return row

    def _build_search_options_menu(self) -> QMenu:
        menu = QMenu(self)
        opts = self.config.search_options()
        self._opt_actions: dict[str, QAction] = {}

        specs = [
            ("descriptions", "Search inside package descriptions"),
            ("deep", "Deep search (shipped binaries, commands & libraries)"),
            ("remote", "Search remote & extra catalogs (COPR, Fusion & Terra, Flathub, Upstream…)"),
            (None, None),
            ("exact_name", "Exact package name match only"),
            ("hide_dev", "Hide development, docs & debug packages (-devel, -dev, -doc)"),
            ("hide_i686", "Hide 32-bit compatibility packages (i686 / i386)"),
        ]
        for key, label in specs:
            if key is None:
                menu.addSeparator()
                continue
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(bool(opts.get(key, False)))
            act.toggled.connect(lambda val, k=key: self._on_search_option_toggled(k, val))
            self._opt_actions[key] = act
            menu.addAction(act)

        menu.addSeparator()
        act_reset = QAction("Reset search options", menu)
        act_reset.triggered.connect(self._reset_search_options)
        menu.addAction(act_reset)
        return menu

    def _on_search_option_toggled(self, key: str, value: bool) -> None:
        self.config.set_search_option(key, value)
        self._refresh_search_opts_label()
        if key == "deep" and not value:
            self._deep = []
        if key == "remote" and not value:
            self._remote = []
        self.refilter()
        if self.search.text().strip():
            if key == "deep" and value:
                self._start_deep_search()
            elif key == "remote" and value:
                self._start_remote_search()

    def _reset_search_options(self) -> None:
        defaults = {
            "descriptions": True,
            "deep": True,
            "remote": True,
            "exact_name": False,
            "hide_dev": False,
            "hide_i686": False,
        }
        for key, val in defaults.items():
            self.config.set_search_option(key, val)
            act = self._opt_actions.get(key)
            if act:
                act.blockSignals(True)
                act.setChecked(val)
                act.blockSignals(False)
        self._refresh_search_opts_label()
        self.refilter()
        if self.search.text().strip():
            self._start_deep_search()
            self._start_remote_search()

    def _refresh_search_opts_label(self) -> None:
        opts = self.config.search_options()
        active = sum(
            1
            for k, default in (
                ("descriptions", True),
                ("deep", True),
                ("remote", True),
                ("exact_name", False),
                ("hide_dev", False),
                ("hide_i686", False),
            )
            if bool(opts.get(k, default)) != default
        )
        self.btn_search_opts.setText(f"Options ({active})" if active else "Options")

    def _trigger_immediate_search(self) -> None:
        self.debounce.stop()
        self.deep_timer.stop()
        self.remote_timer.stop()
        self.refilter()
        self._start_deep_search()
        self._start_remote_search()

    def _build_progress(self) -> QVBoxLayout:
        """A visible finish line, so nobody wonders whether it is still going."""
        box = QVBoxLayout()
        box.setSpacing(3)
        box.setContentsMargins(0, 0, 0, 0)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.setVisible(False)
        box.addWidget(self.progress)

        self.search_status = QLabel("")
        self.search_status.setTextFormat(Qt.TextFormat.RichText)
        self.search_status.setWordWrap(True)
        self.search_status.setVisible(False)
        box.addWidget(self.search_status)
        return box

    def _build_chips(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        label = QLabel("Sources")
        label.setStyleSheet("opacity: 0.7;")
        row.addWidget(label)

        self.chips: dict[str, SourceChip] = {}
        for bid, backend in self.catalog.backends.items():
            chip = SourceChip(bid, backend.label)
            chip.setChecked(self.config.backend_enabled(bid))
            if not backend.available:
                chip.set_unavailable(f"{backend.label} is not installed on this system")
            chip.toggled.connect(self._on_chip_toggled)
            self.chips[bid] = chip
            row.addWidget(chip)

        row.addStretch(1)
        return row

    def _build_status(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        self.status_group = QButtonGroup(self)
        self.status_group.setExclusive(True)
        for key, label, icon_name, tip in STATUSES:
            btn = QPushButton(label)
            btn.setIcon(theme.icon(icon_name))
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("status_key", key)
            btn.setToolTip(tip)
            btn.setMinimumHeight(28)
            self.status_group.addButton(btn)
            row.addWidget(btn)
        self.status_group.buttonClicked.connect(self._on_status_clicked)

        row.addStretch(1)
        self.result_label = QLabel("")
        self.result_label.setStyleSheet("opacity: 0.7;")
        row.addWidget(self.result_label)
        return row

    def _build_table(self) -> QWidget:
        holder = QWidget()
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)

        self.model = PackageModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        # We manage column click sorting directly via header.sectionClicked so
        # Size defaults to largest-first and COL_CHECK never steals sorting.
        self.table.setSortingEnabled(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setFrameShape(QFrame.Shape.StyledPanel)
        self.table.setWordWrap(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._row_context_menu)

        header = self.table.horizontalHeader()
        # Every data column is freely resizable (Interactive). Never lock Name
        # to Stretch, which blocks dragging column dividers in Qt.
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeMode.Fixed)
        header.setStretchLastSection(False)
        header.setCascadingSectionResizes(False)
        header.setSectionsMovable(True)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        header.setMinimumSectionSize(28)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._column_menu)
        header.sectionResized.connect(self._on_section_resized)
        header.sectionMoved.connect(self._on_section_moved)
        header.sectionClicked.connect(self._on_header_clicked)
        self._apply_column_layout()

        self.table.selectionModel().selectionChanged.connect(self._on_row_selected)
        self.model.dataChanged.connect(self._emit_selection_count)
        box.addWidget(self.table)
        return holder

    def _build_actions(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.count_label = QLabel("Nothing selected")
        self.count_label.setStyleSheet("opacity: 0.8;")
        row.addWidget(self.count_label)
        row.addStretch(1)

        self.btn_clear = QPushButton("Clear")
        self.btn_clear.setIcon(theme.icon("edit-clear"))
        self.btn_clear.clicked.connect(self.clear_selection)

        self.btn_install = QPushButton("Install selected")
        self.btn_install.setIcon(theme.icon("download"))
        self.btn_install.clicked.connect(
            lambda: self.install_requested.emit(self._checked_by(installed=False))
        )

        self.btn_remove = QPushButton("Remove selected")
        self.btn_remove.setIcon(theme.icon("edit-delete"))
        self.btn_remove.clicked.connect(
            lambda: self.remove_requested.emit(self._checked_by(installed=True))
        )

        for btn in (self.btn_clear, self.btn_remove, self.btn_install):
            btn.setMinimumHeight(32)
            btn.setEnabled(False)
            row.addWidget(btn)
        self.btn_install.setDefault(True)
        return row

    # ---------------------------------------------------------- columns & sorting

    DEFAULT_WIDTHS = {
        COL_CHECK: 32,
        COL_NAME: 230,
        COL_VERSION: 145,
        COL_SOURCE: 110,
        COL_ORIGIN: 165,
        COL_STATUS: 92,
        COL_SIZE: 95,
    }

    def _apply_column_layout(self) -> None:
        stored = self.config.get("columns", {}) or {}
        widths = stored.get("widths", {})
        hidden = set(stored.get("hidden", []))
        order = stored.get("order", [])

        header = self.table.horizontalHeader()
        header.blockSignals(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeMode.Fixed)
        for index in range(len(COLUMNS)):
            default_w = self.DEFAULT_WIDTHS.get(index, 120)
            raw_w = widths.get(str(index), default_w)
            w = 32 if index == COL_CHECK else max(48, int(raw_w))
            self.table.setColumnWidth(index, w)
            is_hidden = (index != COL_CHECK) and (str(index) in hidden or index in hidden)
            self.table.setColumnHidden(index, is_hidden)

        if isinstance(order, list) and len(order) == len(COLUMNS):
            try:
                for target_visual, logical in enumerate(order):
                    logical = int(logical)
                    if logical == COL_CHECK and target_visual != 0:
                        continue
                    current_visual = header.visualIndex(logical)
                    if current_visual >= 0 and current_visual != target_visual:
                        header.moveSection(current_visual, target_visual)
            except Exception:
                pass
        header.blockSignals(False)

    def _on_section_resized(self, logical: int, _old: int, _new: int) -> None:
        if logical == COL_CHECK:
            return
        self._col_save_timer.start()

    def _on_section_moved(self, logical: int, _old_visual: int, new_visual: int) -> None:
        header = self.table.horizontalHeader()
        # Keep the checkbox column pinned at the far left.
        if logical == COL_CHECK and new_visual != 0:
            header.blockSignals(True)
            header.moveSection(new_visual, 0)
            header.blockSignals(False)
            return
        if logical != COL_CHECK and new_visual == 0:
            header.blockSignals(True)
            header.moveSection(0, 1)
            header.blockSignals(False)
        self._col_save_timer.start()

    def _on_header_clicked(self, logical: int) -> None:
        header = self.table.horizontalHeader()
        if logical == COL_CHECK:
            cur_col, cur_order = self.model.sort_state()
            header.setSortIndicator(
                cur_col if cur_col is not None else -1, cur_order
            )
            return

        cur_col, cur_order = self.model.sort_state()
        if cur_col == logical:
            new_order = (
                Qt.SortOrder.DescendingOrder
                if cur_order == Qt.SortOrder.AscendingOrder
                else Qt.SortOrder.AscendingOrder
            )
        else:
            # Clicking Size immediately puts the heaviest packages at the top.
            new_order = (
                Qt.SortOrder.DescendingOrder
                if logical == COL_SIZE
                else Qt.SortOrder.AscendingOrder
            )

        selected_pkg = self.details._pkg
        header.setSortIndicator(logical, new_order)
        self.model.sort(logical, new_order)
        if self.model.rowCount() > 0:
            self.table.scrollToTop()
            if selected_pkg is not None:
                key = self.model.unique_key(selected_pkg)
                for row, pkg in enumerate(self.model.visible_packages()):
                    if self.model.unique_key(pkg) == key:
                        self.table.selectRow(row)
                        return
            self.table.selectRow(0)

    def _reset_sort(self) -> None:
        header = self.table.horizontalHeader()
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.model.clear_sort()

    def _save_columns(self) -> None:
        header = self.table.horizontalHeader()
        widths = {
            str(i): self.table.columnWidth(i)
            for i in range(len(COLUMNS))
            if not self.table.isColumnHidden(i)
        }
        hidden = [
            str(i) for i in range(len(COLUMNS)) if self.table.isColumnHidden(i)
        ]
        order = [header.logicalIndex(v) for v in range(len(COLUMNS))]
        self.config.set("columns", {"widths": widths, "hidden": hidden, "order": order})

    def _column_menu(self, point) -> None:
        menu = QMenu(self)
        menu.addAction(QAction("Columns", menu)).setEnabled(False)
        menu.addSeparator()

        for index, name in enumerate(COLUMNS):
            if index == COL_CHECK:
                continue
            action = QAction(name, menu)
            action.setCheckable(True)
            action.setChecked(not self.table.isColumnHidden(index))
            action.toggled.connect(
                lambda visible, col=index: self._set_column_visible(col, visible)
            )
            menu.addAction(action)

        menu.addSeparator()
        sort_size = QAction("Sort by largest size first", menu)
        sort_size.triggered.connect(lambda: self._sort_column_direct(COL_SIZE, Qt.SortOrder.DescendingOrder))
        menu.addAction(sort_size)

        if self.model.sort_state()[0] is not None:
            clear_sort = QAction("Reset to default sort order", menu)
            clear_sort.triggered.connect(self._reset_sort)
            menu.addAction(clear_sort)

        menu.addSeparator()
        fit = QAction("Size columns to fit contents", menu)
        fit.triggered.connect(self._fit_columns)
        menu.addAction(fit)

        reset = QAction("Reset columns to defaults", menu)
        reset.triggered.connect(self._reset_columns)
        menu.addAction(reset)

        menu.exec(self.table.horizontalHeader().mapToGlobal(point))

    def _sort_column_direct(self, col: int, order: Qt.SortOrder) -> None:
        self.table.horizontalHeader().setSortIndicator(col, order)
        self.model.sort(col, order)

    def _set_column_visible(self, column: int, visible: bool) -> None:
        if not visible:
            remaining = [
                i
                for i in range(len(COLUMNS))
                if i != COL_CHECK and not self.table.isColumnHidden(i)
            ]
            if len(remaining) <= 1:
                return
        self.table.setColumnHidden(column, not visible)
        self._save_columns()

    def _fit_columns(self) -> None:
        header = self.table.horizontalHeader()
        header.blockSignals(True)
        for index in range(1, len(COLUMNS)):
            if not self.table.isColumnHidden(index):
                self.table.resizeColumnToContents(index)
                w = min(420, max(64, self.table.columnWidth(index) + 14))
                self.table.setColumnWidth(index, w)
        header.blockSignals(False)
        self._save_columns()

    def _reset_columns(self) -> None:
        self.config.set("columns", {})
        header = self.table.horizontalHeader()
        header.blockSignals(True)
        for index in range(len(COLUMNS)):
            self.table.setColumnHidden(index, False)
            cur = header.visualIndex(index)
            if cur >= 0 and cur != index:
                header.moveSection(cur, index)
        header.blockSignals(False)
        self._apply_column_layout()

    # ---------------------------------------------------------- behaviour

    def enabled_sources(self) -> set[str]:
        return {bid for bid, chip in self.chips.items() if chip.isChecked()}

    def _on_chip_toggled(self, _checked: bool) -> None:
        needs_load = False
        loaded = {p.source for p in self.model.all_packages()}
        for bid, chip in self.chips.items():
            was_on = self.config.backend_enabled(bid)
            now_on = chip.isChecked()
            self.config.set_backend_enabled(bid, now_on)
            backend = self.catalog.backends.get(bid)
            if (
                now_on
                and not was_on
                and bid not in loaded
                and backend is not None
                and backend.available
            ):
                if bid not in SEARCH_ONLY_SOURCES:
                    needs_load = True

        self.refilter()
        self.sources_changed.emit()
        if self.search.text().strip():
            self._start_remote_search()
        if needs_load:
            self.reload_requested.emit()

    def all_sources_on(self) -> bool:
        return all(c.isChecked() for c in self.chips.values() if c.isEnabled())

    def enable_all_sources(self) -> None:
        for chip in self.chips.values():
            if chip.isEnabled():
                chip.blockSignals(True)
                chip.setChecked(True)
                chip.blockSignals(False)
        self._on_chip_toggled(True)

    def _on_status_clicked(self, button) -> None:
        self.status = button.property("status_key")
        self.refilter()

    def set_status(self, key: str) -> None:
        for btn in self.status_group.buttons():
            if btn.property("status_key") == key:
                btn.setChecked(True)
                self.status = key
                break
        self.refilter()

    def set_packages(self, packages: list[Package]) -> None:
        self.model.set_packages(packages)
        self.update_external_banner(packages)
        self.refilter()

    def refilter(self) -> None:
        text = self.search.text()
        searching = bool(text.strip())
        sources = self.enabled_sources()
        opts = self.config.search_options()
        extra_pool: list[Package] = []
        if searching:
            if opts.get("deep", True):
                extra_pool.extend(p for p in self._deep if p.source in sources)
            if opts.get("remote", True):
                extra_pool.extend(p for p in self._remote if p.source in sources)

        counts = self.model.apply_filter(text, sources, self.status, extra_pool, opts)
        shown = counts.get("_total", 0)

        self._update_chips(counts, searching)
        self._update_status_counts(text, sources, opts)
        self._update_search_status(text, counts, sources, searching)

        total = len(self.model.all_packages())
        if searching:
            self.result_label.setText(f"{shown} shown")
        else:
            self.result_label.setText(f"{shown} of {total} packages")

        if shown and not self.table.currentIndex().isValid():
            self.table.selectRow(0)

    def _update_chips(self, counts: dict, searching: bool) -> None:
        updates = self.catalog.counts()
        for bid, chip in self.chips.items():
            busy = (
                bid in DEEP_SOURCES and self._busy_deep
            ) or (bid in REMOTE_SOURCES and self._busy_remote)
            chip.set_state(
                counts.get(bid, 0),
                updates.get(bid, {}).get("updates", 0),
                busy and chip.isChecked(),
                searching,
            )

    def _update_status_counts(self, text: str, sources: set, opts: dict) -> None:
        searching = bool(text.strip())
        tally = {"all": 0, "installed": 0, "available": 0, "updates": 0, "external": 0}
        seen: set[tuple[str, str]] = set()

        def count_one(pkg: Package, is_extra: bool) -> None:
            if pkg.source not in sources:
                return
            sig = (pkg.source, pkg.key)
            if sig in seen:
                return
            if not matches_query(pkg, text, opts, is_extra=is_extra):
                return
            seen.add(sig)
            tally["all"] += 1
            if pkg.upgradable:
                tally["updates"] += 1
            if pkg.installed:
                tally["installed"] += 1
            else:
                tally["available"] += 1
            if is_external(pkg):
                tally["external"] += 1

        for pkg in self.model.all_packages():
            count_one(pkg, False)
        if searching:
            if opts.get("deep", True):
                for pkg in self._deep:
                    count_one(pkg, True)
            if opts.get("remote", True):
                for pkg in self._remote:
                    count_one(pkg, True)

        labels = {k: lbl for k, lbl, _, _ in STATUSES}
        for button in self.status_group.buttons():
            key = button.property("status_key")
            button.setText(f"{labels[key]}  {tally.get(key, 0)}")

    def _update_search_status(
        self, text: str, counts: dict, sources: set, searching: bool
    ) -> None:
        if not searching:
            self.progress.setVisible(False)
            self.search_status.setVisible(False)
            return

        self.search_status.setVisible(True)
        busy = self._busy_deep or self._busy_remote
        self.progress.setVisible(busy)

        parts = []
        for bid, chip in self.chips.items():
            label = theme.SOURCE_LABELS.get(bid, bid)
            if not chip.isEnabled():
                continue
            if bid not in sources:
                parts.append(
                    f"<span style='opacity:0.45;'>{label} off</span>"
                )
                continue
            source_busy = (bid in DEEP_SOURCES and self._busy_deep) or (
                bid in REMOTE_SOURCES and self._busy_remote
            )
            colour = theme.source_color(bid).name()
            if source_busy:
                parts.append(
                    f"<span style='opacity:0.7;'>{label} searching</span>"
                )
            else:
                found = counts.get(bid, 0)
                if found:
                    parts.append(
                        f"<span style='color:{colour};font-weight:600;'>{label} {found}</span>"
                    )
                else:
                    parts.append(f"<span style='opacity:0.5;'>{label} 0</span>")

        head = "Searching" if busy else "Searched"
        joined = " &nbsp;&middot;&nbsp; ".join(parts)
        off = [
            theme.SOURCE_LABELS.get(b, b)
            for b, c in self.chips.items()
            if c.isEnabled() and not c.isChecked()
        ]
        tail = ""
        if off and not busy:
            tail = (
                "<br><span style='opacity:0.7;'>Not searched: "
                f"{', '.join(off)}. Click a chip above to include it.</span>"
            )
        self.search_status.setText(
            f"<span style='opacity:0.7;'>{head}</span> &nbsp; {joined}{tail}"
        )

    def _start_deep_search(self) -> None:
        query = self.search.text().strip()
        opts = self.config.search_options()
        if len(query) < 2 or not opts.get("deep", True):
            self._deep = []
            self._busy_deep = False
            self._pending_deep = False
            self.refilter()
            return
        if self._deep_thread and self._deep_thread.isRunning():
            # Queue a follow-up search once the current worker lands so rapid
            # typing never drops the final query.
            self._pending_deep = True
            return
        self._pending_deep = False
        self._busy_deep = True
        self.refilter()
        self._deep_thread = DeepSearch(self.catalog, query, self.enabled_sources())
        self._deep_thread.done.connect(self._on_deep_done)
        self._deep_thread.start()

    def _on_deep_done(self, query: str, found: list) -> None:
        self._busy_deep = False
        current = self.search.text().strip()
        if query != current or self._pending_deep:
            self._pending_deep = False
            if len(current) >= 2 and self.config.search_options().get("deep", True):
                self._start_deep_search()
            else:
                self._deep = []
                self.refilter()
            return
        known = {(p.source, p.key) for p in self.model.all_packages()}
        self._deep = [p for p in found if (p.source, p.key) not in known]
        self.refilter()

    def _start_remote_search(self) -> None:
        query = self.search.text().strip()
        opts = self.config.search_options()
        if len(query) < 2 or not opts.get("remote", True):
            self._remote = []
            self._busy_remote = False
            self._pending_remote = False
            self._searched_remote = False
            self.refilter()
            return
        if self._search_thread and self._search_thread.isRunning():
            self._pending_remote = True
            return
        self._pending_remote = False
        self._busy_remote = True
        self.refilter()
        self._search_thread = RemoteSearch(self.catalog, query, self.enabled_sources())
        self._search_thread.done.connect(self._on_remote_done)
        self._search_thread.start()

    def _on_remote_done(self, query: str, found: list) -> None:
        self._busy_remote = False
        self._searched_remote = True
        current = self.search.text().strip()
        if query != current or self._pending_remote:
            self._pending_remote = False
            if len(current) >= 2 and self.config.search_options().get("remote", True):
                self._start_remote_search()
            else:
                self._remote = []
                self.refilter()
            return
        known = {(p.source, p.key) for p in self.model.all_packages()}
        self._remote = [p for p in found if (p.source, p.key) not in known]
        self.refilter()

    def _on_row_selected(self) -> None:
        index = self.table.currentIndex()
        self.details.set_package(self.model.package_at(index.row()) if index.isValid() else None)

    def _row_context_menu(self, point) -> None:
        index = self.table.indexAt(point)
        if not index.isValid():
            return
        pkg = self.model.package_at(index.row())
        if pkg is None:
            return
        self.table.selectRow(index.row())

        menu = QMenu(self)
        if pkg.state is State.UPGRADABLE:
            act = QAction(theme.icon("system-software-update"), f"Update {pkg.name}", menu)
            act.triggered.connect(lambda: self.upgrade_requested.emit([pkg]))
            menu.addAction(act)
        elif not pkg.installed:
            label = f"Enable {pkg.name}" if pkg.source == "extrepo" else f"Install {pkg.name}"
            act = QAction(theme.icon("download"), label, menu)
            act.setEnabled(bool(pkg.extra.get("installable", True)))
            act.triggered.connect(lambda: self.install_requested.emit([pkg]))
            menu.addAction(act)
        if pkg.installed:
            label = f"Disable {pkg.name}" if pkg.source == "extrepo" else f"Remove {pkg.name}"
            act_rm = QAction(theme.icon("edit-delete"), label, menu)
            act_rm.triggered.connect(lambda: self.remove_requested.emit([pkg]))
            menu.addAction(act_rm)

        if pkg.installed and is_external(pkg) and not pkg.extra.get("local_installer"):
            menu.addSeparator()
            act_track = QAction(theme.icon("bookmarks"), "Track upstream releases…", menu)
            act_track.triggered.connect(lambda: self.track_upstream_requested.emit(pkg))
            menu.addAction(act_track)
            if pkg.extra.get("unmanaged_appimage"):
                act_int = QAction(theme.icon("download"), "Integrate into app menu", menu)
                act_int.triggered.connect(lambda: self.integrate_appimage_requested.emit(pkg))
                menu.addAction(act_int)

        if pkg.installed and pkg.source in ("dnf", "apt", "pacman", "appimage"):
            menu.addSeparator()
            act_files = QAction(theme.icon("document-open"), "Inspect installed files…", menu)
            act_files.triggered.connect(self.details._show_files)
            menu.addAction(act_files)

        menu.addSeparator()
        act_copy_name = QAction(theme.icon("edit-copy"), "Copy package name", menu)
        act_copy_name.triggered.connect(lambda: QApplication.clipboard().setText(pkg.name))
        menu.addAction(act_copy_name)

        cli = self._cli_preview(pkg)
        if cli:
            act_copy_cmd = QAction(theme.icon("edit-copy"), "Copy CLI command", menu)
            act_copy_cmd.triggered.connect(lambda: QApplication.clipboard().setText(cli))
            menu.addAction(act_copy_cmd)

        if pkg.url:
            act_url = QAction(theme.icon("internet-web-browser"), "Open project page", menu)
            act_url.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(pkg.url)))
            menu.addAction(act_url)

        pkgbuild = pkg.extra.get("pkgbuild_url")
        if pkgbuild:
            act_pb = QAction(theme.icon("internet-web-browser"), "Inspect PKGBUILD on AUR", menu)
            act_pb.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(pkgbuild)))
            menu.addAction(act_pb)

        menu.exec(self.table.viewport().mapToGlobal(point))

    def _cli_preview(self, pkg: Package) -> str:
        if pkg.extra.get("local_file"):
            fmt = pkg.extra.get("pkg_format", "")
            path = str(pkg.extra["local_file"])
            if fmt == "rpm":
                return f"pkexec dnf5 install -y {shlex.quote(path)}"
            if fmt == "deb":
                return f"pkexec apt-get install -y {shlex.quote(path)}"
            if fmt == "pacman":
                return f"pkexec pacman -U --noconfirm {shlex.quote(path)}"
            return ""
        backend = self.catalog.backends.get(pkg.source)
        if backend is None or pkg.source in ("appimage", "upstream"):
            return ""
        try:
            if pkg.state is State.UPGRADABLE:
                cmd = backend.upgrade_cmd([pkg])
            elif pkg.installed:
                cmd = backend.remove_cmd([pkg])
            else:
                cmd = backend.install_cmd([pkg])
        except NotImplementedError:
            return ""
        needs_root = backend.needs_root or (pkg.source == "aur" and pkg.installed and not pkg.upgradable)
        if needs_root and os.geteuid() != 0:
            cmd = ["pkexec", *cmd]
        return " ".join(shlex.quote(arg) for arg in cmd)

    def _checked_by(self, installed: bool) -> list[Package]:
        picked = self.model.checked_packages()
        if not picked:
            index = self.table.currentIndex()
            pkg = self.model.package_at(index.row()) if index.isValid() else None
            picked = [pkg] if pkg else []
        return [p for p in picked if p.installed == installed]

    def _emit_selection_count(self) -> None:
        picked = self.model.checked_packages()
        count = len(picked)
        to_install = sum(1 for p in picked if not p.installed)
        to_remove = sum(1 for p in picked if p.installed)

        if count:
            bits = []
            if to_install:
                bits.append(f"{to_install} to install")
            if to_remove:
                bits.append(f"{to_remove} installed")
            self.count_label.setText(f"{count} selected: " + ", ".join(bits))
        else:
            self.count_label.setText("Nothing selected")

        self.btn_clear.setEnabled(bool(count))
        self.btn_install.setEnabled(bool(to_install))
        self.btn_remove.setEnabled(bool(to_remove))
        self.selection_changed.emit(count)

    def shutdown(self) -> None:
        """Called before the window goes away."""
        self._col_save_timer.stop()
        stop_all(self._deep_thread, self._search_thread)
        self.details.shutdown()

    def clear_selection(self) -> None:
        self.model.clear_checks()
        self._emit_selection_count()
