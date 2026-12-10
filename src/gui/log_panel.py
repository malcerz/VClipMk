"""VClipMk 1.0.10: Live Log panel and dialog connected to ``src.logging_hub``.

Features:
- Millisecond timestamps, module name, level (DEBUG/INFO/WARNING/ERROR).
- Color-coded levels (WARNING amber, ERROR red, DEBUG muted).
- Live filtering by level, module, and search text.
- Toggleable auto-scroll.
- Copy full log, Save log to file (inside J:\\VClipMk), Open logs folder.
- Bounded GUI block count (4000 lines) and batched 80 ms UI flush so GUI stays responsive.
"""
from __future__ import annotations

import os
import threading
from collections import deque
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src import logging_hub as LH
from src import paths

MAX_GUI_BLOCKS = 4000

LEVEL_COLORS = {
    "DEBUG": "#8b949e",
    "INFO": "#e8eaf0",
    "WARNING": "#f2b84b",
    "ERROR": "#ff6b6b",
    "CRITICAL": "#ff4757",
}


class LogPanel(QWidget):
    """Reusable live log viewer widget (used in the Log tab and in the Simple-mode Log dialog)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending: deque[LH.LogEntry] = deque(maxlen=4000)
        self._pending_lock = threading.Lock()
        self._known_modules: set[str] = set()
        self._build_ui()
        self._load_initial()
        LH.subscribe(self._on_entry)
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._flush_pending)
        self._timer.start()

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Poziom:"))
        self.level_combo = QComboBox()
        for lvl in ("DEBUG", "INFO", "WARNING", "ERROR"):
            self.level_combo.addItem(lvl, lvl)
        self.level_combo.setCurrentText("DEBUG")
        self.level_combo.currentIndexChanged.connect(self._rebuild_view)
        bar.addWidget(self.level_combo)

        bar.addWidget(QLabel("Moduł:"))
        self.module_combo = QComboBox()
        self.module_combo.setMinimumWidth(140)
        self.module_combo.addItem("Wszystkie", "Wszystkie")
        self.module_combo.currentIndexChanged.connect(self._rebuild_view)
        bar.addWidget(self.module_combo)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filtruj tekst…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._rebuild_view)
        bar.addWidget(self.search_edit, 1)

        self.autoscroll_cb = QCheckBox("Auto-przewijanie")
        self.autoscroll_cb.setChecked(True)
        bar.addWidget(self.autoscroll_cb)

        lay.addLayout(bar)

        actions = QHBoxLayout()
        btn_copy = QPushButton("Kopiuj cały log")
        btn_copy.clicked.connect(self.copy_all)
        btn_save = QPushButton("Zapisz log…")
        btn_save.clicked.connect(self.save_log)
        btn_dir = QPushButton("Otwórz katalog logów")
        btn_dir.clicked.connect(self.open_logs_dir)
        btn_clear = QPushButton("Wyczyść widok")
        btn_clear.clicked.connect(self.clear_view)
        for b in (btn_copy, btn_save, btn_dir, btn_clear):
            actions.addWidget(b)
        actions.addStretch(1)
        self.count_label = QLabel("0 wpisów")
        self.count_label.setStyleSheet("color:#9fb3c8;")
        actions.addWidget(self.count_label)
        lay.addLayout(actions)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(MAX_GUI_BLOCKS)
        font = QFont("Consolas", 9)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.view.setFont(font)
        self.view.setStyleSheet("QPlainTextEdit { background:#101319; color:#e8eaf0; border:1px solid #2e3440; }")
        lay.addWidget(self.view, 1)

        self._formats: dict[str, QTextCharFormat] = {}
        for lvl, hex_col in LEVEL_COLORS.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(hex_col))
            if lvl in ("ERROR", "CRITICAL"):
                fmt.setFontWeight(QFont.Weight.Bold)
            self._formats[lvl] = fmt

    def _on_entry(self, entry: LH.LogEntry) -> None:
        with self._pending_lock:
            self._pending.append(entry)

    def _ensure_module(self, mod: str) -> None:
        if mod not in self._known_modules:
            self._known_modules.add(mod)
            self.module_combo.blockSignals(True)
            self.module_combo.addItem(mod, mod)
            self.module_combo.blockSignals(False)

    def _matches(self, entry: LH.LogEntry) -> bool:
        min_lvl = LH.LEVEL_ORDER.get(self.level_combo.currentData() or "DEBUG", 10)
        if LH.LEVEL_ORDER.get(entry.level, 20) < min_lvl:
            return False
        want_mod = self.module_combo.currentData() or "Wszystkie"
        if want_mod != "Wszystkie" and entry.module != want_mod:
            return False
        q = self.search_edit.text().strip().lower()
        if q and q not in entry.message.lower() and q not in entry.module.lower():
            return False
        return True

    def _append_entries(self, entries: list[LH.LogEntry]) -> None:
        if not entries:
            return
        sb = self.view.verticalScrollBar()
        old_val = sb.value()
        cur = self.view.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        first_empty = self.view.document().isEmpty()
        for e in entries:
            fmt = self._formats.get(e.level, self._formats["INFO"])
            if not first_empty:
                cur.insertText("\n", fmt)
            first_empty = False
            cur.insertText(e.format_line(), fmt)
        if self.autoscroll_cb.isChecked():
            sb.setValue(sb.maximum())
        else:
            sb.setValue(old_val)
        self.count_label.setText(f"{self.view.blockCount()} linii")

    def _load_initial(self) -> None:
        for mod in LH.get_modules():
            self._ensure_module(mod)
        entries = [e for e in LH.get_entries() if self._matches(e)]
        self._append_entries(entries[-MAX_GUI_BLOCKS:])

    def _flush_pending(self) -> None:
        with self._pending_lock:
            if not self._pending:
                return
            batch = list(self._pending)
            self._pending.clear()
        matched = []
        for e in batch:
            self._ensure_module(e.module)
            if self._matches(e):
                matched.append(e)
        if matched:
            self._append_entries(matched)

    def _rebuild_view(self) -> None:
        self.view.clear()
        entries = [e for e in LH.get_entries() if self._matches(e)]
        self._append_entries(entries[-MAX_GUI_BLOCKS:])

    def to_plain_text(self) -> str:
        return self.view.toPlainText()

    def copy_all(self) -> None:
        QApplication.clipboard().setText(self.to_plain_text())

    def save_log(self) -> None:
        default_path = str(LH.log_dir() / "vclipmk_export.log")
        p, _ = QFileDialog.getSaveFileName(self, "Zapisz log", default_path, "Log (*.log *.txt)")
        if not p:
            return
        try:
            paths.ensure_inside(p, "zapis logu")
        except paths.ProjectWriteViolation as e:
            QMessageBox.warning(self, "Zapis poza projektem", str(e))
            return
        Path(p).write_text(self.to_plain_text(), encoding="utf-8")

    def open_logs_dir(self) -> None:
        d = LH.log_dir()
        try:
            os.startfile(str(d))  # noqa: S606
        except Exception as e:
            QMessageBox.warning(self, "Katalog logów", f"Nie udało się otworzyć {d}: {e}")

    def clear_view(self) -> None:
        self.view.clear()
        self.count_label.setText("0 linii")

    def closeEvent(self, event) -> None:
        LH.unsubscribe(self._on_entry)
        self._timer.stop()
        super().closeEvent(event)

    def deleteLater(self) -> None:
        LH.unsubscribe(self._on_entry)
        super().deleteLater()


class LogDialog(QDialog):
    """Modeless live Log window accessible from the Simple-mode 'Więcej' menu."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("VClipMk — Log")
        self.resize(1040, 620)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        self.panel = LogPanel(self)
        lay.addWidget(self.panel, 1)

    def closeEvent(self, event) -> None:
        self.panel._timer.stop()
        LH.unsubscribe(self.panel._on_entry)
        super().closeEvent(event)
