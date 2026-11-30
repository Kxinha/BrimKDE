"""Inspect every file installed on disk by a package."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QVBoxLayout,
)

from ..backends.base import Backend, Package
from .threads import Worker, stop_thread


class FilesLoader(Worker):
    done = Signal(list)

    def __init__(self, backend: Backend, pkg: Package) -> None:
        super().__init__()
        self.backend = backend
        self.pkg = pkg

    def run(self) -> None:
        try:
            files = self.backend.installed_files(self.pkg)
        except Exception:
            files = []
        self.done.emit(files)


class FilesDialog(QDialog):
    def __init__(self, pkg: Package, backend: Backend, parent=None) -> None:
        super().__init__(parent)
        self.pkg = pkg
        self._files: list[str] = []
        self._loader: FilesLoader | None = None

        self.setWindowTitle(f"Installed files — {pkg.name}")
        self.setMinimumSize(680, 480)

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self.summary = QLabel(f"Reading files owned by <b>{pkg.name}</b>…")
        header.addWidget(self.summary, 1)
        layout.addLayout(header)

        self.filter_box = QLineEdit()
        self.filter_box.setPlaceholderText("Filter paths (for example: /bin/, .desktop, .conf)")
        self.filter_box.setClearButtonEnabled(True)
        self.filter_box.textChanged.connect(self._apply_filter)
        layout.addWidget(self.filter_box)

        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        layout.addWidget(self.bar)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(QFont("monospace", 9))
        layout.addWidget(self.view, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._loader = FilesLoader(backend, pkg)
        self._loader.done.connect(self._on_loaded)
        self._loader.start()

    def _on_loaded(self, files: list[str]) -> None:
        self.bar.hide()
        self._files = files
        bins = [f for f in files if "/bin/" in f or "/sbin/" in f]
        if not files:
            self.summary.setText(f"No file list reported for <b>{self.pkg.name}</b>.")
            return
        extra = f" · {len(bins)} executable path(s)" if bins else ""
        self.summary.setText(f"<b>{self.pkg.name}</b> owns {len(files)} file(s){extra}")
        self._apply_filter(self.filter_box.text())

    def _apply_filter(self, needle: str) -> None:
        q = needle.strip().lower()
        shown = [f for f in self._files if not q or q in f.lower()]
        # Put executables near the top when unfiltered so users spot commands immediately.
        if not q:
            shown.sort(key=lambda p: (0 if ("/bin/" in p or "/sbin/" in p) else 1, p))
        self.view.setPlainText("\n".join(shown))

    def done(self, result: int) -> None:
        stop_thread(self._loader)
        super().done(result)
