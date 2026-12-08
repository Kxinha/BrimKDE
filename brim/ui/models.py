"""Table model over the merged package list.

Filtering and sorting rebuild the visible list in Python rather than going
through a Qt proxy, keeping a 76,000-row catalog responsive while typing and
enabling fast numeric sorting on Size and natural sorting on Version.
"""

from __future__ import annotations

import re

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QFont

from ..backends.base import Package, State
from ..core.sideload import UNMANAGED_REPOS
from . import theme

COLUMNS = ["", "Name", "Version", "Source", "Origin", "Status", "Size"]
COL_CHECK, COL_NAME, COL_VERSION, COL_SOURCE, COL_ORIGIN, COL_STATUS, COL_SIZE = range(7)

STATUS_TEXT = {
    State.INSTALLED: "Installed",
    State.AVAILABLE: "Available",
    State.UPGRADABLE: "Update",
}

STATUS_RANK = {
    State.UPGRADABLE: 0,
    State.INSTALLED: 1,
    State.AVAILABLE: 2,
}

DEV_SUFFIXES = (
    "-devel",
    "-dev",
    "-debuginfo",
    "-debugsource",
    "-debug",
    "-dbg",
    "-dbgsym",
    "-doc",
    "-docs",
    "-static",
    "-headers",
)
ARCH_32 = frozenset({"i686", "i386", "i586"})
_NORM_RE = re.compile(r"[-_.\s]+")
_VER_SPLIT_RE = re.compile(r"([0-9]+)")


def is_external(pkg: Package) -> bool:
    """True for packages installed outside distro repos or local installer files."""
    if pkg.extra.get("sideloaded") or pkg.extra.get("local_installer"):
        return True
    if pkg.installed and pkg.origin in UNMANAGED_REPOS:
        return True
    return False


def _norm(text: str) -> str:
    return _NORM_RE.sub("", (text or "").lower())


def _version_sort_key(text: str) -> list:
    out: list = []
    for chunk in _VER_SPLIT_RE.split((text or "").strip()):
        if not chunk:
            continue
        if chunk.isdigit():
            out.append((0, int(chunk)))
        else:
            out.append((1, chunk.lower()))
    return out


def is_dev_package(name: str) -> bool:
    low = (name or "").lower()
    return low.endswith(DEV_SUFFIXES)


def matches_query(
    pkg: Package,
    text: str,
    search_options: dict | None = None,
    is_extra: bool = False,
) -> bool:
    """Decide whether a package matches the active search string and search options."""
    opts = search_options or {}
    needle = text.strip().lower()

    if opts.get("hide_i686") and (pkg.arch or "").lower() in ARCH_32:
        return False

    if opts.get("hide_dev") and is_dev_package(pkg.name):
        # Allow if the user explicitly searched for dev/doc/debug.
        if not needle or not any(tok in needle for tok in ("dev", "doc", "debug", "static", "header")):
            return False

    if not needle:
        return True

    name_low = pkg.name.lower()
    norm_needle = _norm(needle)
    norm_name = _norm(name_low)

    if opts.get("exact_name"):
        return name_low == needle or (bool(norm_needle) and norm_name == norm_needle)

    # Extra results came from deep (binary/provides/description) or remote backends
    # that already matched the query, so never discard them with a naive name check.
    if is_extra:
        return True

    if needle in name_low or (norm_needle and norm_needle in norm_name):
        return True

    tokens = [t for t in needle.split() if t]
    summary_low = (pkg.summary or "").lower()
    origin_low = (pkg.origin or "").lower()
    hay = f"{name_low} {summary_low} {origin_low}"
    if opts.get("descriptions", True) and pkg.description:
        hay = f"{hay} {pkg.description.lower()}"

    if all(tok in hay for tok in tokens):
        return True
    return False


class PackageModel(QAbstractTableModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._all: list[Package] = []
        self._rows: list[Package] = []
        self._checked: set[str] = set()
        self._sort_column: int | None = None
        self._sort_order: Qt.SortOrder = Qt.SortOrder.AscendingOrder
        self._last_needle: str = ""

    # data plumbing

    def set_packages(self, packages: list[Package]) -> None:
        self.beginResetModel()
        self._all = packages
        self._rows = packages
        self.endResetModel()

    def all_packages(self) -> list[Package]:
        return self._all

    def visible_packages(self) -> list[Package]:
        return self._rows

    def package_at(self, row: int) -> Package | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        return None

    def flags(self, index):
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == COL_CHECK:
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        pkg = self._rows[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.CheckStateRole and col == COL_CHECK:
            return (
                Qt.CheckState.Checked
                if self.unique_key(pkg) in self._checked
                else Qt.CheckState.Unchecked
            )

        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_NAME:
                return pkg.name
            if col == COL_VERSION:
                return pkg.version_diff
            if col == COL_SOURCE:
                return theme.SOURCE_LABELS.get(pkg.source, pkg.source)
            if col == COL_ORIGIN:
                return pkg.origin
            if col == COL_STATUS:
                if pkg.extra.get("local_installer") and pkg.state is State.AVAILABLE:
                    return "Local file"
                return STATUS_TEXT.get(pkg.state, "")
            if col == COL_SIZE:
                return theme.human_size(pkg.size)
            return None

        if role == Qt.ItemDataRole.DecorationRole and col == COL_SOURCE:
            return theme.source_icon(pkg.source)

        if role == Qt.ItemDataRole.ForegroundRole:
            if col == COL_SOURCE:
                return theme.source_color(pkg.source)
            if col == COL_STATUS:
                if pkg.extra.get("local_installer") and pkg.state is State.AVAILABLE:
                    return theme.state_color("upgradable")
                return theme.state_color(pkg.state.value)
            if col == COL_VERSION and pkg.upgradable:
                return theme.state_color("upgradable")

        if role == Qt.ItemDataRole.FontRole and col == COL_NAME:
            if pkg.installed:
                font = QFont()
                font.setBold(True)
                return font

        if role == Qt.ItemDataRole.ToolTipRole:
            bits = [f"<b>{pkg.name}</b>", pkg.summary]
            if pkg.upgradable:
                bits.append(f"Update: {pkg.installed_version} to {pkg.version}")
            if pkg.extra.get("local_installer"):
                bits.append(f"Local installer: {pkg.extra.get('local_file', '')}")
            elif is_external(pkg):
                bits.append("Installed outside distribution repositories (external)")
            if pkg.extra.get("match_reason"):
                bits.append(f"Matched because it {pkg.extra['match_reason']}")
            bits.append(f"From {pkg.origin}")
            return "<br>".join(b for b in bits if b)

        if role == Qt.ItemDataRole.TextAlignmentRole and col == COL_SIZE:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == COL_CHECK:
            pkg = self._rows[index.row()]
            key = self.unique_key(pkg)
            if Qt.CheckState(value) == Qt.CheckState.Checked:
                self._checked.add(key)
            else:
                self._checked.discard(key)
            self.dataChanged.emit(index, index, [role])
            return True
        return False

    # selection

    @staticmethod
    def unique_key(pkg: Package) -> str:
        return f"{pkg.source}::{pkg.key}"

    def checked_packages(self) -> list[Package]:
        if not self._checked:
            return []
        found: dict[str, Package] = {}
        for pool in (self._rows, self._all):
            for pkg in pool:
                key = self.unique_key(pkg)
                if key in self._checked and key not in found:
                    found[key] = pkg
        return list(found.values())

    def clear_checks(self) -> None:
        if not self._checked:
            return
        self._checked.clear()
        if self._rows:
            top = self.index(0, COL_CHECK)
            bottom = self.index(len(self._rows) - 1, COL_CHECK)
            self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.CheckStateRole])

    def check_all_visible(self) -> None:
        for pkg in self._rows:
            self._checked.add(self.unique_key(pkg))
        if self._rows:
            top = self.index(0, COL_CHECK)
            bottom = self.index(len(self._rows) - 1, COL_CHECK)
            self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.CheckStateRole])

    # sorting

    def sort_state(self) -> tuple[int | None, Qt.SortOrder]:
        return self._sort_column, self._sort_order

    def clear_sort(self) -> None:
        self._sort_column = None
        if not self._rows:
            return
        self.beginResetModel()
        self._default_sort(self._rows, self._last_needle)
        self.endResetModel()

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        if column == COL_CHECK or column < 0 or column >= len(COLUMNS):
            return
        self._sort_column = column
        self._sort_order = order
        if not self._rows:
            return
        self.beginResetModel()
        self._apply_column_sort(self._rows, column, order)
        self.endResetModel()

    @staticmethod
    def _apply_column_sort(rows: list[Package], column: int, order: Qt.SortOrder) -> None:
        desc = order == Qt.SortOrder.DescendingOrder
        if column == COL_SIZE:
            # Always keep unknown/0 sizes at the bottom so ascending doesn't bury real packages.
            if desc:
                rows.sort(key=lambda p: (0 if p.size > 0 else 1, -p.size, p.name.lower()))
            else:
                rows.sort(key=lambda p: (0 if p.size > 0 else 1, p.size, p.name.lower()))
            return

        if column == COL_NAME:
            rows.sort(key=lambda p: p.name.lower(), reverse=desc)
        elif column == COL_VERSION:
            rows.sort(key=lambda p: (_version_sort_key(p.version), p.name.lower()), reverse=desc)
        elif column == COL_SOURCE:
            rows.sort(
                key=lambda p: (theme.SOURCE_LABELS.get(p.source, p.source).lower(), p.name.lower()),
                reverse=desc,
            )
        elif column == COL_ORIGIN:
            rows.sort(key=lambda p: ((p.origin or "").lower(), p.name.lower()), reverse=desc)
        elif column == COL_STATUS:
            rows.sort(
                key=lambda p: (STATUS_RANK.get(p.state, 9), p.name.lower()),
                reverse=desc,
            )

    @staticmethod
    def _default_sort(rows: list[Package], needle: str) -> None:
        if needle:
            norm_needle = _norm(needle)
            tokens = [t for t in needle.split() if t]

            def rank(p: Package) -> tuple:
                low = p.name.lower()
                norm_name = _norm(low)
                if low == needle:
                    match_tier = 0
                elif norm_needle and norm_name == norm_needle:
                    match_tier = 1
                elif low.startswith(needle) or (norm_needle and norm_name.startswith(norm_needle)):
                    match_tier = 2
                elif needle in low or (norm_needle and norm_needle in norm_name) or all(t in low for t in tokens):
                    match_tier = 3
                elif p.extra.get("match_reason") == "ships this command":
                    match_tier = 4
                else:
                    match_tier = 5

                noise = 1 if (is_dev_package(p.name) or (p.arch or "").lower() in ARCH_32) else 0
                return (
                    match_tier,
                    noise,
                    0 if p.upgradable else 1 if p.installed else 2,
                    low,
                )

            rows.sort(key=rank)
        else:
            rows.sort(
                key=lambda p: (
                    0 if p.upgradable else 1 if p.extra.get("local_installer") else 2,
                    p.name.lower(),
                )
            )

    # filtering

    def apply_filter(
        self,
        text: str,
        sources: set[str],
        status: str,
        extra: list[Package] | None = None,
        search_options: dict | None = None,
    ) -> dict[str, int]:
        """Rebuild the visible rows. `extra` carries deep and live network results."""
        needle = text.strip().lower()
        self._last_needle = needle

        rows: list[Package] = []
        seen_keys: set[tuple[str, str]] = set()

        def accept(pkg: Package, is_extra: bool) -> None:
            if pkg.source not in sources:
                return
            sig = (pkg.source, pkg.key)
            if sig in seen_keys:
                return
            if status == "installed" and not pkg.installed:
                return
            if status == "available" and pkg.installed:
                return
            if status == "updates" and not pkg.upgradable:
                return
            if status == "external" and not is_external(pkg):
                return
            if not matches_query(pkg, text, search_options, is_extra=is_extra):
                return
            seen_keys.add(sig)
            rows.append(pkg)

        for pkg in self._all:
            accept(pkg, False)
        if extra:
            for pkg in extra:
                accept(pkg, True)

        if self._sort_column is not None:
            self._apply_column_sort(rows, self._sort_column, self._sort_order)
        else:
            self._default_sort(rows, needle)

        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

        counts: dict[str, int] = {"_total": len(rows)}
        for pkg in rows:
            counts[pkg.source] = counts.get(pkg.source, 0) + 1
        return counts
