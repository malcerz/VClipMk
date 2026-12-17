"""P7 §8 "Utwórz teledysk" + P7.1 simple production interface (4 stages with gates).

One widget serves both modes: in simple mode it is the whole window; in advanced mode it is the first tab next to
all P1–P7 tabs. All data lives in the project (``production/production.json`` + the existing P1–P6 stores), so both
modes always see the same state. The widget only calls ``src.production.orchestrator`` — no engine logic here.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton,
                               QScrollArea, QSlider, QSplitter, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
                               QDoubleSpinBox, QSpinBox, QLayout, QMenu, QSizePolicy, QTabWidget, QToolButton)

from src import paths
from src.production import acestep as ACE
from src.production import formats as FMT
from src.production import projects as PRJ
from src.production.state import STAGES, STAGES_PL, STATUS_PL, ProductionState

STATUS_COLORS = {"not_started": "#59606e", "generating": "#2d78c8", "paused": "#a07a1e", "review": "#c98a12",
                 "accepted": "#2e9b5f", "needs_update": "#b8622a", "error": "#c0392b"}
ITEM_PL = {"accepted": "zaakceptowany", "review": "do akceptacji", "rejected": "odrzucony", "missing": "brak",
           "stale": "wymaga aktualizacji"}
AUDIO_FILTER = "Audio (*.mp3 *.wav *.flac *.m4a *.ogg)"
# 1.0.3: shot kinds (narrative story / band on stage / band in the studio or rehearsal room)
KIND_PL = {"narrative": "Fabuła", "performance_concert": "Koncert", "performance_studio": "Studio"}
from src.director.performance import ROLE_PL as PERF_ROLE_PL  # noqa: E402 — 1.0.5 musician roles in the scenario view
KIND_FILTER = [("all", "Wszystkie rodzaje"), ("narrative", "Fabuła"), ("performance", "Zespół (koncert + studio)"),
               ("performance_concert", "Koncert"), ("performance_studio", "Studio / sala prób")]
MAIN_BTN = ("QPushButton {font-weight:700;background:#2e7d4f;} "
            "QPushButton:disabled {background:#30343d;color:#6b7080;font-weight:400;}")


def _sb_legacy(g):
    """Gallery colour / legacy status key of a dependency-graph item (1.0.4)."""
    st = g.get("status")
    if st == "accepted":
        return "accepted"
    if st in ("rejected", "rejected_regen", "error"):
        return "rejected"
    if not g.get("has_image"):
        return "missing"
    return "review"


def fmt_s(s):
    if s is None:
        return "—"
    s = int(round(s))
    return f"{s // 3600} h {s % 3600 // 60:02d} min" if s >= 3600 else f"{s // 60} min {s % 60:02d} s" if s >= 60 else f"{s} s"


def fmt_bytes(b):
    return f"{b / 2 ** 30:.2f} GB" if b >= 2 ** 30 else f"{b / 2 ** 20:.0f} MB"


# ---------------------------------------------------------------------------- background task
class _Bridge(QObject):
    event = Signal(dict)
    finished = Signal(str, object)
    failed = Signal(str, str)


_UNFINISHED_THREADS = []  # task threads that did not stop at shutdown: kept referenced, never destroyed running


class TaskThread(QThread):
    def __init__(self, name, fn):
        super().__init__()
        self.name, self.fn = name, fn
        self.bridge = _Bridge()

    def run(self):
        from src.power import keep_awake
        try:
            # P7.1: idle sleep blocked for the whole task (P4 storyboard and P7 had no request of their own)
            with keep_awake():
                result = self.fn()
            self.bridge.finished.emit(self.name, result)
        except Exception as e:  # noqa: BLE001
            from src import logging_hub as LH
            LH.log_exception(f"task.{self.name}", f"Wyjątek w wątku zadania {self.name}: {e}", e)
            self.bridge.failed.emit(self.name, str(e))


# ---------------------------------------------------------------------------- 1.0.2 layout helpers
class FitScrollArea(QScrollArea):
    """QScrollArea that gives its widget the height its layout needs for the current width (height-for-width).
    A plain QScrollArea sizes the widget from its size hint at a narrow width, so word-wrapped labels in a form
    get far too tall rows (large empty gaps)."""

    def setWidget(self, w):
        super().setWidget(w)
        w.installEventFilter(self)

    def eventFilter(self, obj, ev):
        from PySide6.QtCore import QEvent
        if obj is self.widget() and ev.type() == QEvent.LayoutRequest:
            QTimer.singleShot(0, self._fit)  # a label got new text: recompute the height for this width
        return False

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def _fit(self):
        w = self.widget()
        lay = w.layout() if w is not None else None
        if lay is not None and lay.hasHeightForWidth() and self.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff:
            h = lay.totalHeightForWidth(self.viewport().width())
            if h > 0 and w.minimumHeight() != h:
                w.setMinimumHeight(h)


class _WheelGuard(QObject):
    """A list or number field changes with the mouse wheel only after it was clicked (has focus): scrolling a long
    form never changes a value by accident; the wheel scrolls the page instead."""

    def eventFilter(self, obj, ev):
        from PySide6.QtCore import QEvent
        if ev.type() == QEvent.Wheel and not obj.hasFocus():
            from PySide6.QtWidgets import QAbstractScrollArea
            p = obj.parentWidget()
            while p is not None and not isinstance(p, QAbstractScrollArea):
                p = p.parentWidget()
            if p is not None:  # the page scrolls instead
                QApplication.sendEvent(p.verticalScrollBar(), ev)
            return True
        return False


_WHEEL_GUARD = None


def guard_wheel(widget):
    global _WHEEL_GUARD
    from PySide6.QtWidgets import QAbstractSpinBox
    if _WHEEL_GUARD is None:
        _WHEEL_GUARD = _WheelGuard()
    for w in widget.findChildren(QComboBox) + widget.findChildren(QAbstractSpinBox):
        w.setFocusPolicy(Qt.StrongFocus)
        w.installEventFilter(_WHEEL_GUARD)


def set_grid(gallery, icon):
    """1.0.2: a fixed cell = thumbnail + three caption lines. Without it QListWidget took the cell size from a
    text-only item and the thumbnails were drawn over each other."""
    fm = QFontMetrics(gallery.font())
    gallery.setIconSize(icon)
    gallery.setGridSize(QSize(icon.width() + 16, icon.height() + fm.lineSpacing() * 3 + 14))


def placeholder(icon, text="brak obrazu"):
    pm = QPixmap(icon)
    pm.fill(QColor("#2a2f3a"))
    pa = QPainter(pm)
    pa.setPen(QColor("#8a909c"))
    pa.drawRect(0, 0, icon.width() - 1, icon.height() - 1)
    pa.drawText(pm.rect(), Qt.AlignCenter, text)
    pa.end()
    return pm


def with_note(field, note):
    """A form field with its explanation below, in one cell (a QFormLayout row holding only a word-wrapped label
    gets a wrong, far too tall height)."""
    box = QWidget()
    v = QVBoxLayout(box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(3)
    if isinstance(field, QWidget):
        v.addWidget(field)
    else:
        v.addLayout(field)
    v.addWidget(note)
    v.addStretch(1)  # any extra height goes below the note, never between the field and its note
    return box


def scroll(widget, horizontal=False):
    """Content in a scroll area: a long form or a long LLM text never forces the window to grow."""
    sa = FitScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded if horizontal else Qt.ScrollBarAlwaysOff)
    sa.setWidget(widget)
    return sa


def wrap_label(text="", muted=False):
    lab = QLabel(text)
    lab.setWordWrap(True)  # a word-wrapped label has a small minimum width and a correct height for its width
    if muted:
        lab.setStyleSheet("color:#9fb3c8;")
    return lab


def fit_to_screen(widget, w, h, frac=0.92):
    """Dialog size that never exceeds the available screen (DPI scaling included)."""
    scr = (widget.screen() if widget is not None else None) or QGuiApplication.primaryScreen()
    g = scr.availableGeometry()
    return min(w, int(g.width() * frac)), min(h, int(g.height() * frac))


class ElidedLabel(QLabel):
    """One-line label that elides instead of widening the window (full text in the tooltip)."""

    def __init__(self, text=""):
        super().__init__()
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(60)
        self.setText(text)

    def setText(self, text):
        self._full = text or ""
        self.setToolTip(self._full)
        self._elide()

    def text(self):
        return self._full

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def _elide(self):
        super().setText(QFontMetrics(self.font()).elidedText(self._full, Qt.ElideMiddle, max(self.width(), 60)))


class FlowLayout(QLayout):
    """Buttons that wrap to the next line when the window is narrow (no clipped or overlapping buttons)."""

    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self._items = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do(QRect(0, 0, w, 0), True)

    def setGeometry(self, r):
        super().setGeometry(r)
        self._do(r, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do(self, rect, test):
        x, y, line_h = rect.x(), rect.y(), 0
        sp = self.spacing()
        # right-aligned lines: the main action button stays at the right edge like before
        lines, cur, cur_w = [], [], 0
        for it in self._items:
            if it.widget() is not None and not it.widget().isVisibleTo(self.parentWidget() or it.widget()):
                continue
            w = it.sizeHint().width()
            if cur and cur_w + sp + w > rect.width():
                lines.append(cur)
                cur, cur_w = [], 0
            cur_w += (sp if cur else 0) + w
            cur.append(it)
        if cur:
            lines.append(cur)
        for ln in lines:
            line_h = max(it.sizeHint().height() for it in ln)
            total = sum(it.sizeHint().width() for it in ln) + sp * (len(ln) - 1)
            x = rect.x() + max(0, rect.width() - total)
            for it in ln:
                if not test:
                    it.setGeometry(QRect(QPoint(x, y), it.sizeHint()))
                x += it.sizeHint().width() + sp
            y += line_h + sp
        return y - rect.y() - (sp if lines else 0)


def action_bar(info_label, buttons):
    """Bottom bar of a stage: status text on its own line, buttons wrapping right-aligned below it.
    It sits outside the page's scroll area, so it is always visible."""
    bar = QFrame()
    bar.setStyleSheet("QFrame#actionbar {border-top:1px solid #3a3f4b;}")
    bar.setObjectName("actionbar")
    v = QVBoxLayout(bar)
    v.setContentsMargins(0, 4, 0, 0)
    if info_label is not None:
        v.addWidget(info_label)
    holder = QWidget()
    fl = FlowLayout(holder)
    for b in buttons:
        fl.addWidget(b)
    v.addWidget(holder)
    return bar


# ---------------------------------------------------------------------------- small widgets
class StageButton(QPushButton):
    def __init__(self, idx, key):
        super().__init__()
        self.key = key
        self.idx = idx
        self.setCheckable(True)
        self.setMinimumHeight(54)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(120)
        self.set_status("not_started")

    def set_status(self, status):
        self.status = status
        self.setText(f"{self.idx}. {STAGES_PL[self.key]}\n{STATUS_PL.get(status, status)}")
        c = STATUS_COLORS.get(status, "#59606e")
        self.setStyleSheet(f"QPushButton {{border-left:6px solid {c}; text-align:left; padding-left:12px; font-weight:600;}}"
                           f"QPushButton:checked {{background:#2b3446; border-bottom:2px solid {c};}}")


class Timeline(QWidget):
    """Simple shot timeline: one block per shot, coloured by clip, playhead from the player."""

    def __init__(self):
        super().__init__()
        self.shots, self.duration, self.pos = [], 1.0, 0.0
        self.setMinimumHeight(46)

    def set_shots(self, shots, duration):
        self.shots, self.duration = shots, max(duration, 0.01)
        self.update()

    def set_pos(self, s):
        self.pos = s
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#20232b"))
        for i, (a, b, cid, _sid) in enumerate(self.shots):
            x0, x1 = int(w * a / self.duration), int(w * b / self.duration)
            hue = (sum(map(ord, cid or "")) * 37) % 360
            p.fillRect(x0, 6, max(1, x1 - x0 - 1), h - 12, QColor.fromHsv(hue, 120, 170))
        x = int(w * self.pos / self.duration)
        p.fillRect(x - 1, 0, 2, h, QColor("#ffffff"))
        p.end()


class ImageDialog(QDialog):
    def __init__(self, path, title, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        sc = QScrollArea()
        lab = QLabel()
        lab.setPixmap(QPixmap(str(path)))  # 100 % zoom
        sc.setWidget(lab)
        lay.addWidget(sc)
        self.resize(*fit_to_screen(parent, 1400, 860))


class StoryboardPlayer(QDialog):
    """Start frames in montage order, synchronised to the music (audio clock drives the image)."""

    def __init__(self, timeline, images, audio, parent=None, vertical=False):
        super().__init__(parent)
        self.setWindowTitle("Storyboard z muzyką")
        self.timeline, self.images = timeline, images
        lay = QVBoxLayout(self)
        self.view = QLabel()
        self.view.setAlignment(Qt.AlignCenter)
        self.view.setMinimumSize(*((180, 320) if vertical else (320, 180)))
        self.view.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        lay.addWidget(self.view, 1)
        self.cap = QLabel()
        lay.addWidget(self.cap)
        self.player = QMediaPlayer(self)
        self.out = QAudioOutput(self)
        self.player.setAudioOutput(self.out)
        self.player.setSource(QUrl.fromLocalFile(str(audio)))
        row = QHBoxLayout()
        b = QPushButton("▶ / ❚❚")
        b.clicked.connect(lambda: self.player.pause() if self.player.isPlaying() else self.player.play())
        row.addWidget(b)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.player.durationChanged.connect(lambda d: self.seek.setRange(0, d))
        row.addWidget(self.seek, 1)
        lay.addLayout(row)
        self._cur = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(40)
        self.resize(*fit_to_screen(parent, *((560, 900) if vertical else (1100, 720))))
        self.player.play()

    def tick(self):
        t = self.player.position() / 1000.0
        self.seek.setValue(self.player.position())
        for a, b, cid, sid in self.timeline:
            if a <= t < b:
                if (cid, sid) != self._cur or self.view.size() != getattr(self, "_vsize", None):
                    self._cur = (cid, sid)
                    self._vsize = self.view.size()
                    p = self.images.get(cid)
                    pm = QPixmap(str(p)) if p else QPixmap()
                    self.view.setPixmap(pm.scaled(self.view.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation) if not pm.isNull() else QPixmap())
                    if pm.isNull():
                        self.view.setText(f"{cid}: brak obrazu")
                    self.cap.setText(f"{sid} · {cid} · {a:.1f}–{b:.1f} s")
                break

    def closeEvent(self, e):
        self.player.stop()
        super().closeEvent(e)


# ---------------------------------------------------------------------------- main widget
class ProductionView(QWidget):
    project_changed = Signal(str, str)  # project dir, audio
    advanced_requested = Signal(str)  # tab name

    def __init__(self, main=None):
        super().__init__()
        self.main = main
        self.orch = None
        self.pdir = None
        self.audio = None
        self.task = None
        self.task_t0 = None
        self.task_stage = None
        self.task_id = None
        self.last_refresh = 0.0
        self._fmt_loading = False
        self.setAcceptDrops(True)  # 1.0.1: drop the music file and its ACE-Step JSON together
        self._build()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)

    # ================================================================ layout
    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        top = QHBoxLayout()
        self.project_label = ElidedLabel("Brak projektu — wybierz muzykę, aby zacząć.")
        self.project_label.setStyleSheet("font-size:12pt;font-weight:600;")
        top.addWidget(self.project_label, 1)
        for text, fn in (("Nowy", self.new_project), ("Otwórz…", self.open_dialog), ("Ostatnie", self.recent_menu)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            top.addWidget(b)
        # 1.0.2: rarely used project actions in one menu (the header fits a 1280 px window at 150 % scaling)
        more = QToolButton()
        more.setText("Więcej ▾")
        more.setPopupMode(QToolButton.InstantPopup)
        mm = QMenu(more)
        for text, fn in (("Przelicz ujęcia Lip-Sync", self.recalc_lipsync_project),
                         ("Duplikuj projekt", self.duplicate), ("Eksport projektu…", self.export_project),
                         ("Miejsce na dysku", self.disk_info), ("Otwórz Log…", self.open_log_dialog)):
            a = mm.addAction(text, fn)
            if fn == self.recalc_lipsync_project:
                self.act_recalc_lipsync = a
                a.setEnabled(False)
        more.setMenu(mm)
        top.addWidget(more)
        self.auto_btn = QPushButton("⚡ Automatycznie")
        self.auto_btn.setToolTip("Wszystko automatycznie: wszystkie etapy bez zatrzymywania (akceptacja oznaczona jako automatyczna).")
        self.auto_btn.clicked.connect(self.run_all_auto)
        top.addWidget(self.auto_btn)
        lay.addLayout(top)

        bar = QHBoxLayout()
        self.stage_buttons = {}
        for i, k in enumerate(STAGES, 1):
            b = StageButton(i, k)
            b.clicked.connect(lambda _, kk=k: self.show_stage(kk))
            self.stage_buttons[k] = b
            bar.addWidget(b, 1)
            if i < len(STAGES):
                arrow = QLabel("→")
                arrow.setStyleSheet("font-size:16pt;color:#7b8190;")
                bar.addWidget(arrow)
        lay.addLayout(bar)

        st = QHBoxLayout()
        self.activity = wrap_label("Gotowy.")
        st.addWidget(self.activity, 3)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        st.addWidget(self.progress, 2)
        self.eta = QLabel("")
        self.eta.setMinimumWidth(110)
        st.addWidget(self.eta)
        self.pause_btn = QPushButton("Pauza")
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.cancel_btn = QPushButton("Anuluj")
        self.cancel_btn.clicked.connect(self.cancel)
        st.addWidget(self.pause_btn)
        st.addWidget(self.cancel_btn)
        lay.addLayout(st)

        self.problem = QFrame()
        self.problem.setStyleSheet("QFrame {background:#3a1f22;border-radius:6px;} QLabel {background:transparent;}")
        pl = QHBoxLayout(self.problem)
        self.problem_text = wrap_label()
        pl.addWidget(self.problem_text, 1)
        self.problem_no_ai = QPushButton("Eksportuj bez skalowania AI")
        self.problem_no_ai.clicked.connect(self._retry_export_without_ai)
        self.problem_no_ai.hide()
        pl.addWidget(self.problem_no_ai)
        self.problem_log = QPushButton("Otwórz Log")
        self.problem_log.clicked.connect(self.open_log_dialog)
        pl.addWidget(self.problem_log)
        self.problem_retry = QPushButton("Ponów")
        self.problem_retry.clicked.connect(self.retry_failed_task)
        pl.addWidget(self.problem_retry)
        self.problem.hide()
        lay.addWidget(self.problem)

        self.resume_box = QFrame()
        self.resume_box.setStyleSheet("QFrame {background:#22324a;border-radius:6px;} QLabel {background:transparent;}")
        rl = QHBoxLayout(self.resume_box)
        self.resume_text = wrap_label()
        rl.addWidget(self.resume_text, 1)
        self.resume_btn = QPushButton("Dokończ")
        self.resume_btn.clicked.connect(self.resume_interrupted)
        rl.addWidget(self.resume_btn)
        self.resume_box.hide()
        lay.addWidget(self.resume_box)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._page_scenario())
        self.pages.addWidget(self._page_storyboard())
        self.pages.addWidget(self._page_shots())
        self.pages.addWidget(self._page_edit())
        lay.addWidget(self.pages, 1)
        guard_wheel(self)
        for sig in (self.profile_combo.currentIndexChanged, self.budget_combo.currentIndexChanged,
                    self.max_clips.valueChanged, self.excerpt_from.valueChanged, self.excerpt_to.valueChanged,
                    self.style_edit.editingFinished, self.auto_regen.toggled):
            sig.connect(self._autosave)
        self._lyrics_timer = QTimer(self)
        self._lyrics_timer.setSingleShot(True)
        self._lyrics_timer.setInterval(800)
        self._lyrics_timer.timeout.connect(self._autosave)
        self.lyrics.textChanged.connect(self._lyrics_timer.start)
        self.hints.textChanged.connect(self._lyrics_timer.start)
        # 1.0.14: band / ClipBank / Lip-Sync controls were saved only when a stage was started from this view — the
        # GUI could show "bank 100 %" while production.json and the Director budget still had use_clip_bank=False.
        self._band_timer = QTimer(self)
        self._band_timer.setSingleShot(True)
        self._band_timer.setInterval(500)
        self._band_timer.timeout.connect(self._autosave)
        for wdg in (self.band_share, self.band_venue, self.band_ratio, self.band_a2v, self.band_a2v_vocals,
                    self.lipsync_enabled, self.lipsync_engine, self.lipsync_gender, self.lipsync_vocal_share,
                    self.lipsync_isolated, getattr(self, "understanding_mode", None), getattr(self, "cb_use_bank", None),
                    getattr(self, "cb_bank_band", None), getattr(self, "sp_bank_share", None),
                    getattr(self, "cb_bank_gen_missing", None), getattr(self, "cb_bank_propose", None)):
            if wdg is None:
                continue
            for sig_name in ("toggled", "valueChanged", "currentIndexChanged"):
                sig = getattr(wdg, sig_name, None)
                if sig is not None:
                    sig.connect(lambda *_: self._band_timer.start())
                    break
        for sig in (self.band_share.valueChanged, self.band_venue.currentIndexChanged, self.band_ratio.valueChanged,
                    self.band_a2v.toggled, self.band_a2v_vocals.toggled,
                    self.lipsync_enabled.toggled, self.lipsync_engine.currentIndexChanged,
                    self.lipsync_gender.currentIndexChanged, self.lipsync_vocal_share.valueChanged,
                    self.lipsync_isolated.toggled):
            sig.connect(self._lyrics_timer.start)  # a dragged slider saves once, after it stops
        for cb in self.findChildren(QComboBox):  # 1.0.2: a combo is never as wide as its longest item
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(10)
            cb.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._set_running(False)

    # ---------------------------------------------------------------- stage 1
    def _page_scenario(self):
        w = QWidget()
        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        f = QFormLayout(left)
        arow = QHBoxLayout()
        self.audio_edit = QLineEdit()
        self.audio_edit.setReadOnly(True)
        self.audio_edit.setPlaceholderText("Plik muzyczny")
        pick = QPushButton("Wybierz muzykę…")
        pick.clicked.connect(self.pick_audio)
        arow.addWidget(self.audio_edit, 1)
        arow.addWidget(pick)
        f.addRow("Plik muzyczny", arow)
        jrow = QHBoxLayout()
        self.ace_edit = QLineEdit()
        self.ace_edit.setReadOnly(True)
        self.ace_edit.setPlaceholderText("brak — wyszukiwany automatycznie obok pliku muzycznego (ta sama nazwa)")
        jpick = QPushButton("Wybierz…")
        jpick.clicked.connect(self.load_ace)
        jclear = QPushButton("Usuń")
        jclear.setToolTip("Odłącz JSON ACE-Step (tekst piosenki zostaje w polu).")
        jclear.clicked.connect(self.clear_ace)
        jrow.addWidget(self.ace_edit, 1)
        jrow.addWidget(jpick)
        jrow.addWidget(jclear)
        self.ace_info = wrap_label("", muted=True)
        f.addRow("JSON ACE-Step Music", with_note(jrow, self.ace_info))
        self.lyrics = QPlainTextEdit()
        self.lyrics.setPlaceholderText("Tekst piosenki (opcjonalnie). Pusty = utwór instrumentalny. "
                                       "Możesz przeciągnąć tu plik muzyczny razem z JSON ACE-Step.")
        self.lyrics.setMinimumHeight(130)
        f.addRow("Tekst piosenki", self.lyrics)
        lrow = QHBoxLayout()
        for text, fn in (("Wklej", self.paste_lyrics), ("Wczytaj TXT…", self.load_txt)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            lrow.addWidget(b)
        lrow.addStretch(1)
        f.addRow("", lrow)
        self.format_combo = QComboBox()
        for k, t in FMT.ASPECTS.items():
            self.format_combo.addItem(t, k)
        self.format_combo.setToolTip("Klasyczny 16:9 albo społecznościowy 9:16 (Shorts, Reels, TikTok) — obowiązuje w całym "
                                     "procesie: scenariusz, storyboard, ujęcia, montaż i napisy. Nie skraca utworu.")
        self.format_combo.currentIndexChanged.connect(self._format_changed)
        f.addRow("Format", self.format_combo)
        self.gen_res_combo = QComboBox()
        for k in FMT.GEN_RESOLUTIONS:
            self.gen_res_combo.addItem(FMT.GEN_LABELS[k], k)
        self.gen_res_combo.setToolTip("Rozdzielczość, w której modele AI generują klipy (dokładne wymiary dopasowane do "
                                      "wymagań modelu). Wyższa rozdzielczość końcowa powstaje przez skalowanie w montażu.")
        self.gen_res_combo.currentIndexChanged.connect(self._res_changed)
        f.addRow("Rozdzielczość generowania", self.gen_res_combo)
        self.exp_res_combo = QComboBox()
        for k in FMT.EXPORT_RESOLUTIONS:
            self.exp_res_combo.addItem(FMT.EXPORT_LABELS[k], k)
        self.exp_res_combo.setToolTip("Rozdzielczość gotowego teledysku. Zmiana nie wymaga ponownego generowania obrazów ani klipów.")
        self.exp_res_combo.currentIndexChanged.connect(self._res_changed)
        self.res_info = wrap_label("", muted=True)
        f.addRow("Rozdzielczość końcowa", with_note(self.exp_res_combo, self.res_info))
        self.style_edit = QLineEdit()
        self.style_edit.setPlaceholderText("np. akwarela, noir, anime, dokumentalny… (puste = dobór automatyczny)")
        f.addRow("Styl", self.style_edit)
        self._build_band_controls(f)
        self.hints = QPlainTextEdit()
        self.hints.setPlaceholderText("Wskazówki dla reżysera (opcjonalnie)")
        self.hints.setMaximumHeight(90)
        f.addRow("Wskazówki", self.hints)
        from src.postprocess import profiles as PF
        self.profile_combo = QComboBox()
        for k in PF.ORDER:
            self.profile_combo.addItem(PF.DEFAULTS[k]["label_pl"], k)
        self.profile_combo.setCurrentIndex(1)
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        self.profile_desc = wrap_label("", muted=True)
        f.addRow("Profil jakości", with_note(self.profile_combo, self.profile_desc))
        from src.director import budget as B
        self.budget_combo = QComboBox()
        for k, v in B.PROFILES.items():
            self.budget_combo.addItem(f"{v['label_pl']} ({B.RANGES_PL.get(k, '')})", k)
        self.budget_combo.setCurrentIndex(list(B.PROFILES).index("economy"))
        f.addRow("Budżet", self.budget_combo)
        # test budget: which fragment of the song and how many unique clips (cheap end-to-end checks)
        self.excerpt_row = QWidget()
        er = QHBoxLayout(self.excerpt_row)
        er.setContentsMargins(0, 0, 0, 0)
        self.excerpt_from, self.excerpt_to = QDoubleSpinBox(), QDoubleSpinBox()
        for sb, v in ((self.excerpt_from, 0.0), (self.excerpt_to, 30.0)):
            sb.setRange(0.0, 3600.0)
            sb.setDecimals(1)
            sb.setSuffix(" s")
            sb.setValue(v)
        for wdg in (QLabel("od"), self.excerpt_from, QLabel("do"), self.excerpt_to):
            er.addWidget(wdg)
        er.addStretch(1)
        f.addRow("Fragment (budżet testowy)", self.excerpt_row)
        self.budget_combo.currentIndexChanged.connect(
            lambda *_: self.excerpt_row.setEnabled(self.budget_combo.currentData() == "test"))
        self.excerpt_row.setEnabled(False)
        # 1.0.2: the limit of unique AI clips works for every budget (0 = the budget's own limit)
        self.max_clips = QSpinBox()
        self.max_clips.setRange(0, 80)
        self.max_clips.setValue(0)
        self.max_clips.setSpecialValueText("wg budżetu")
        self.max_clips.setToolTip("Największa liczba unikalnych klipów AI. „wg budżetu” = limit wybranego budżetu. "
                                  "Klipy mogą być użyte wielokrotnie w montażu — utwór nie jest skracany.")
        f.addRow("Maks. klipów AI", self.max_clips)
        self.auto_regen = QCheckBox("Automatycznie regeneruj odrzucone")
        self.auto_regen.setChecked(True)
        self.auto_regen.setToolTip("„Odrzuć” w Storyboardzie lub Ujęciach od razu dodaje do kolejki nowy obraz / klip "
                                   "(nowy seed, ten sam prompt i referencje). Odrzucona wersja zostaje w historii. "
                                   "Jedno odrzucenie = jedna regeneracja.")
        f.addRow("Odrzucone", self.auto_regen)
        self.btn_scenario = QPushButton("Generuj scenariusz")
        self.btn_scenario.setStyleSheet("font-weight:700;padding:11px;")
        self.btn_scenario.clicked.connect(lambda: self.run_scenario())
        f.addRow("", self.btn_scenario)
        f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        f.setRowWrapPolicy(QFormLayout.WrapLongRows)
        left.setMinimumWidth(300)
        split.addWidget(scroll(left))

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(4, 0, 0, 0)
        # 1.0.2: concept cards wrap their text and scroll; a long LLM description never widens the window
        self.concept_box = QGroupBox("Koncepcje")
        cb = QVBoxLayout(self.concept_box)
        cb.setContentsMargins(4, 4, 4, 4)
        inner = QWidget()
        self.concept_layout = QHBoxLayout(inner)
        self.concept_layout.setContentsMargins(0, 0, 0, 0)
        self.concept_scroll = scroll(inner)
        self.concept_scroll.setMinimumHeight(80)
        cb.addWidget(self.concept_scroll)
        self.scenario_view = QTextBrowser()
        self.scenario_view.setOpenExternalLinks(False)
        self.scenario_view.setLineWrapMode(QTextBrowser.WidgetWidth)
        self.scenario_view.setMinimumWidth(200)
        vsplit = QSplitter(Qt.Vertical)
        vsplit.addWidget(self.concept_box)
        vsplit.addWidget(self.scenario_view)
        vsplit.setStretchFactor(0, 2)
        vsplit.setStretchFactor(1, 3)
        vsplit.setSizes([260, 390])
        vsplit.setChildrenCollapsible(False)
        from src.gui.clipbank_tab import VocalTimelinePanel
        self.vocal_panel = VocalTimelinePanel()
        rv.addWidget(self.vocal_panel)
        rv.addWidget(vsplit, 1)
        split.addWidget(right)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        self.btn_regen = QPushButton("Generuj ponownie")
        self.btn_regen.setToolTip("Nowy scenariusz od interpretacji tekstu (analiza muzyki nie jest powtarzana).")
        self.btn_regen.clicked.connect(lambda: self.run_scenario(regenerate=True))
        self.btn_edit_scn = QPushButton("Edytuj scenariusz")
        self.btn_edit_scn.clicked.connect(self.edit_scenario)
        # 1.0.5: only the band definitions (musicians, stage, studio, instruments) + the band prompts — story kept
        self.btn_band = QPushButton("Popraw zespół")
        self.btn_band.setToolTip("Ponownie generuje tylko definicje zespołu: muzyków, scenę koncertową, studio, instrumenty "
                                 "i prompty ujęć zespołu. Fabuła, analiza muzyki, zaakceptowane materiały fabularne i "
                                 "poprzednie wersje scenariusza zostają.")
        self.btn_band.clicked.connect(self.repair_band)
        self.btn_accept_scn = QPushButton("Akceptuj i generuj storyboard")
        self.btn_accept_scn.setStyleSheet(MAIN_BTN)
        self.btn_accept_scn.clicked.connect(self.accept_scenario)
        # 1.0.2: what the scenario contains and why it can(not) be accepted
        self.scn_check = wrap_label("")
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.addWidget(split, 1)
        l.addWidget(action_bar(self.scn_check, [self.btn_regen, self.btn_edit_scn, self.btn_band, self.btn_accept_scn]))
        self._profile_changed()
        return w

    # ---------------------------------------------------------------- 1.0.3 band performance controls
    def _build_band_controls(self, f):
        """„Udział ujęć zespołu” (screen time in the finished video, not a number of clips) + venue + mixed ratio."""
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        self.band_slider = QSlider(Qt.Horizontal)
        self.band_slider.setRange(0, 100)
        self.band_slider.setSingleStep(5)
        self.band_slider.setPageStep(5)
        self.band_slider.setTickInterval(5)
        self.band_slider.setTickPosition(QSlider.TicksBelow)
        self.band_share = QDoubleSpinBox()
        self.band_share.setRange(0.0, 100.0)
        self.band_share.setDecimals(1)
        self.band_share.setSingleStep(5.0)
        self.band_share.setSuffix(" %")
        self.band_share.setToolTip("Dokładna wartość (np. 33 %). Suwak zmienia co 5 %.")
        self.band_slider.valueChanged.connect(self._band_slider_moved)
        self.band_share.valueChanged.connect(self._band_share_typed)
        h.addWidget(self.band_slider, 1)
        h.addWidget(self.band_share)
        self.band_slider.setToolTip("Udział ujęć zespołu = część czasu ekranowego gotowego teledysku (nie liczba klipów). "
                                    "0 % = sama fabuła (jak w starszych projektach). Ujęcia zespołu mieszczą się w tym "
                                    "samym budżecie klipów.")
        f.addRow("Udział ujęć zespołu", row)
        self.band_venue = QComboBox()
        for k, t in (("concert", "Koncert"), ("studio", "Studio / sala prób"), ("mixed", "Mieszane")):
            self.band_venue.addItem(t, k)
        self.band_venue.currentIndexChanged.connect(self._band_enable)
        f.addRow("Miejsce występu", self.band_venue)
        self.band_ratio_row = QWidget()
        rh = QHBoxLayout(self.band_ratio_row)
        rh.setContentsMargins(0, 0, 0, 0)
        self.band_ratio = QSlider(Qt.Horizontal)
        self.band_ratio.setRange(0, 100)
        self.band_ratio.setSingleStep(5)
        self.band_ratio.setPageStep(5)
        self.band_ratio.setValue(50)
        self.band_ratio_label = QLabel()
        self.band_ratio_label.setMinimumWidth(150)
        self.band_ratio.valueChanged.connect(self._band_ratio_moved)
        rh.addWidget(self.band_ratio, 1)
        rh.addWidget(self.band_ratio_label)
        self._band_ratio_lab = QLabel("Koncert / studio")
        f.addRow(self._band_ratio_lab, self.band_ratio_row)
        self.band_a2v = QCheckBox("Eksperymentalnie: Audio-to-Video (dźwięk utworu w miejscu ujęcia)")
        self.band_a2v.setToolTip("LTX-2.5 dostaje fragment utworu z pozycji ujęcia, aby ruch zespołu podążał za muzyką. "
                                 "To NIE jest gwarantowana synchronizacja ust. Dźwiękiem teledysku zawsze jest oryginalny utwór.")
        self.band_a2v_vocals = QCheckBox("dla wokalisty: wokal wyodrębniony w P2 (jeśli dostępny)")
        self.band_a2v_vocals.setChecked(True)

        # 1.0.11: Lip-Sync controls inside "Występ zespołu"
        self.lipsync_enabled = QCheckBox("Synchronizacja ust")
        self.lipsync_enabled.setChecked(True)
        self.lipsync_enabled.setToolTip(
            "Śpiewające ujęcia wokalisty (tylko fragmenty z aktywnym wokalem) powstają od razu w LTX-2.5 "
            "Audio-to-Video z obrazu startowego i izolowanego wokalu. Fabuła i instrumentaliści: zwykły LTX lub bank."
        )
        self.lipsync_engine = QComboBox()
        self.lipsync_engine.addItem("LTX-2.5 A2V", "ltx_a2v")
        self.lipsync_engine.addItem("MuseTalk 1.5 (eksperymentalny)", "musetalk_exp")
        self.lipsync_gender = QComboBox()
        self.lipsync_gender.addItem("Automatyczny", "auto")
        self.lipsync_gender.addItem("Męski", "male")
        self.lipsync_gender.addItem("Żeński", "female")
        self.lipsync_vocal_share = QSpinBox()
        self.lipsync_vocal_share.setRange(0, 100)
        self.lipsync_vocal_share.setSingleStep(5)
        self.lipsync_vocal_share.setValue(40)
        self.lipsync_vocal_share.setSuffix(" %")
        self.lipsync_vocal_share.setToolTip(
            "Docelowy udział widocznego śpiewającego wokalisty wyłącznie w tych fragmentach występu zespołu, "
            "w których rzeczywiście występuje wokal (nie w całym teledysku)."
        )
        self.lipsync_isolated = QCheckBox("Używaj izolowanego wokalu (Demucs z P2)")
        self.lipsync_isolated.setChecked(True)

        ls_row1 = QHBoxLayout()
        ls_row1.setContentsMargins(0, 0, 0, 0)
        ls_row1.addWidget(QLabel("Silnik:"))
        ls_row1.addWidget(self.lipsync_engine)
        ls_row1.addWidget(QLabel("Wokal:"))
        ls_row1.addWidget(self.lipsync_gender)
        ls_row1.addWidget(QLabel("Udział wokalnych:"))
        ls_row1.addWidget(self.lipsync_vocal_share)

        av = QWidget()
        al = QVBoxLayout(av)
        al.setContentsMargins(0, 0, 0, 0)
        al.addWidget(self.lipsync_enabled)
        al.addLayout(ls_row1)
        al.addWidget(self.lipsync_isolated)
        al.addWidget(self.band_a2v)
        al.addWidget(self.band_a2v_vocals)
        self.band_a2v.toggled.connect(self._band_enable)
        self.lipsync_enabled.toggled.connect(self._band_enable)
        self.lipsync_engine.currentIndexChanged.connect(self._band_enable)
        self.lipsync_gender.currentIndexChanged.connect(self._band_info)
        self.lipsync_vocal_share.valueChanged.connect(self._band_info)
        self.band_info = wrap_label("", muted=True)
        al.addWidget(self.band_info)
        self.btn_recalc_lipsync = QPushButton("Przelicz ujęcia Lip-Sync (zachowaj P1/P2 i fabułę)")
        self.btn_recalc_lipsync.setToolTip(
            "Aktualizuje wyłącznie śpiewające ujęcia zespołu w istniejącym projekcie: zachowuje analizę P1/P2, "
            "fabułę, zaakceptowane materiały fabularne i poprawne instrumentalne klipy z banku, generuje brakujące "
            "obrazy startowe, zastępuje klipy MuseTalk klipami LTX-2.5 A2V i odświeża plan montażu. "
            "Poprzednie wersje filmów zostają zachowane."
        )
        self.btn_recalc_lipsync.clicked.connect(self.recalc_lipsync_project)
        self._recalc_tip = self.btn_recalc_lipsync.toolTip()
        self.btn_recalc_lipsync.setEnabled(False)
        al.addWidget(self.btn_recalc_lipsync)
        f.addRow("Występ zespołu", av)

        # 1.0.6 + 1.0.7: Analyzer selector (ACE-Step default for fast profile; Music Flamingo & Auto selectable)
        self._understanding_user = False
        self.understanding_mode = QComboBox()
        self.understanding_mode.addItem("ACE-Step — szybka analiza", "acestep")
        self.understanding_mode.addItem("Automatyczny", "auto")
        self.understanding_mode.addItem("Music Flamingo — szczegółowa analiza", "music_flamingo")
        self.understanding_mode.setCurrentIndex(1)  # auto by default; fast profile selects acestep
        self.understanding_mode.activated.connect(lambda _: setattr(self, "_understanding_user", True))
        f.addRow("Analizator muzyki", self.understanding_mode)

        # 1.0.6: Global Clip Bank controls
        cb_box = QWidget()
        cbl = QVBoxLayout(cb_box)
        cbl.setContentsMargins(0, 0, 0, 0)
        self.cb_use_bank = QCheckBox("Korzystaj z banku klipów (J:\\VClipMk\\ClipBank)")
        self.cb_use_bank.toggled.connect(self._band_enable)
        cbl.addWidget(self.cb_use_bank)

        band_row = QHBoxLayout()
        self.cb_bank_band = QComboBox()
        band_row.addWidget(self.cb_bank_band, 1)
        self.btn_bank_new = QPushButton("Utwórz nowy zespół")
        self.btn_bank_new.clicked.connect(self._bank_create_band)
        band_row.addWidget(self.btn_bank_new)
        cbl.addLayout(band_row)
        self.bank_available = QLabel()
        self.bank_available.setWordWrap(True)
        cbl.addWidget(self.bank_available)
        for combo in (self.cb_bank_band, self.band_venue, self.format_combo):
            combo.currentIndexChanged.connect(self._bank_available)

        share_row = QHBoxLayout()
        share_row.addWidget(QLabel("Maks. udział banku w czasie występu:"))
        self.sp_bank_share = QDoubleSpinBox()
        self.sp_bank_share.setRange(0.0, 100.0)
        self.sp_bank_share.setDecimals(0)
        self.sp_bank_share.setSingleStep(10.0)
        self.sp_bank_share.setSuffix(" %")
        self.sp_bank_share.setValue(50.0)
        share_row.addWidget(self.sp_bank_share)
        share_row.addStretch(1)
        cbl.addLayout(share_row)

        self.cb_bank_gen_missing = QCheckBox("Generuj brakujące ujęcia")
        self.cb_bank_gen_missing.setChecked(True)
        cbl.addWidget(self.cb_bank_gen_missing)
        self.cb_bank_propose = QCheckBox("Proponuj zapis nowych klipów do banku")
        self.cb_bank_propose.setChecked(True)
        cbl.addWidget(self.cb_bank_propose)
        self.btn_bank_save_new = QPushButton("Zapisz zaakceptowane klipy zespołu do banku")
        self.btn_bank_save_new.clicked.connect(lambda: self._bank_save_proposed())
        cbl.addWidget(self.btn_bank_save_new)
        self.btn_open_bank = QPushButton("Otwórz Bank klipów (import Google Flow / zarządzanie)")
        self.btn_open_bank.clicked.connect(self.open_clip_bank)
        cbl.addWidget(self.btn_open_bank)
        self.btn_reselect_bank = QPushButton("Dobierz ponownie klipy z banku")
        self.btn_reselect_bank.clicked.connect(lambda: self.reselect_bank())
        cbl.addWidget(self.btn_reselect_bank)
        self.btn_rematch_missing = QPushButton("Uzupełnij brakujące ujęcia (bez powtarzania scenariusza)")
        self.btn_rematch_missing.setToolTip("Dobiera ponownie tylko nierozwiązane ujęcia zespołu. Zachowuje gotowe klatki, "
                                            "analizę muzyki, synchronizację tekstu i scenariusz, potem wznawia kolejkę.")
        self.btn_rematch_missing.clicked.connect(lambda: self.rematch_missing_bank())
        cbl.addWidget(self.btn_rematch_missing)
        self.btn_bank_coverage = QPushButton("Sprawdź pokrycie ujęć zespołu")
        self.btn_bank_coverage.clicked.connect(lambda: self.show_bank_coverage())
        cbl.addWidget(self.btn_bank_coverage)
        f.addRow("Bank klipów", cb_box)
        self._refresh_bank_bands()

        self._band_ratio_moved(50)
        self._band_enable()

    def _refresh_bank_bands(self):
        if not hasattr(self, "cb_bank_band"):
            return
        cur = self.cb_bank_band.currentData()
        self.cb_bank_band.blockSignals(True)
        self.cb_bank_band.clear()
        self.cb_bank_band.addItem("Automatyczny dobór zespołu", "auto")
        try:
            from src.clipbank import default_bank
            for b in default_bank().list_bands():
                cnt = b.get("clip_counts") or {}
                self.cb_bank_band.addItem(
                    f"{b['name']} (16:9: {cnt.get('16:9', 0)}, 9:16: {cnt.get('9:16', 0)})",
                    b["band_id"],
                )
        except Exception:
            pass
        idx = self.cb_bank_band.findData(cur or "auto")
        if idx >= 0:
            self.cb_bank_band.setCurrentIndex(idx)
        self.cb_bank_band.blockSignals(False)
        self._bank_available()

    def _bank_available(self):
        from src.clipbank import default_bank, a2v_images
        from src.clipbank.store import DETAILS
        bid = self.cb_bank_band.currentData()
        if not bid or bid == "auto":
            self.bank_available.setText("Wybierz zespół, aby sprawdzić dostępność materiałów.")
            return
        bank = default_bank()
        aspect = self.format_combo.currentData() or "16:9"
        venue = self.band_venue.currentData()
        clips = bank.list_clips(band_id=bid)
        images = a2v_images.entries(bank, bid)
        lines = []
        for v, label in a2v_images.VENUES.items():
            if venue not in (v, "mixed"):
                continue
            rows = [r for r in clips if r["aspect"] == aspect and r["venue"] == v and r["accepted"]
                    and r["status"] == "accepted" and r["vocal_mode"] == "no_vocals"
                    and r["framing"] not in DETAILS and Path(r["file_path"]).is_file()]
            n = sum(r["accepted"] and r["aspect"] == aspect and r["venue"] == v for r in images)
            line = f"{label} {aspect} · klipy {len(rows)} · obrazy A2V {n}"
            if v == "concert":
                kinds = [r["meta"].get("venue_subtype") for r in rows]
                line += f" · klub {kinds.count('club')} · stadion {kinds.count('stadium')}"
            lines.append(line)
        self.bank_available.setText("\n".join(lines))

    def _bank_create_band(self):
        name, ok = QInputDialog.getText(self, "Nowy zespół w Banku klipów", "Nazwa wirtualnego zespołu:")
        if not ok or not name.strip():
            return
        from src.clipbank import default_bank
        bank = default_bank()
        bible = None
        if getattr(self, "pdir", None):
            vp = Path(self.pdir) / "director" / "work" / "bible.json"
            if vp.exists():
                try:
                    bible = json.loads(vp.read_text(encoding="utf-8")).get("data")
                except Exception:
                    bible = None
        if bible:
            b = bank.create_band_from_bible(name.strip(), bible, project_dir=self.pdir)
        else:
            b = bank.create_band(name=name.strip())
        self._refresh_bank_bands()
        idx = self.cb_bank_band.findData(b["band_id"])
        if idx >= 0:
            self.cb_bank_band.setCurrentIndex(idx)

    def _bank_save_proposed(self, band_id=None, props=None):
        if not getattr(self, "pdir", None):
            return
        from src.clipbank import default_bank
        bank = default_bank()
        props = props if props is not None else bank.propose_from_project(self.pdir)
        if not props:
            QMessageBox.information(self, "Bank klipów", "Brak nowych zaakceptowanych klipów bez wokalu do zapisania.")
            return
        bid = band_id or self._project_bank_band() or self.cb_bank_band.currentData()
        if not bid or bid == "auto":
            bands = bank.list_bands()
            if not bands:
                self._bank_create_band()
                bid = self.cb_bank_band.currentData()
            else:
                bid = bands[0]["band_id"]
        if not bid or bid == "auto":
            return
        saved = 0
        for p in props:
            try:
                bank.add_clip(
                    band_id=bid,
                    video_path=p["video_path"],
                    venue=p["venue"],
                    vocal_mode="no_vocals",
                    accepted=True,
                    model=p["model"],
                    prompt=p["prompt"],
                    seed=p["seed"],
                    source_project=Path(self.pdir).name,
                    extra_meta={"project_clip_id": p["project_clip_id"]},
                )
                saved += 1
            except Exception:
                pass
        self._refresh_bank_bands()
        QMessageBox.information(self, "Bank klipów", f"Zapisano {saved} klipów do globalnego banku ({bid}).")

    def open_clip_bank(self):
        """1.0.7: Open the ClipBank management & Google Flow import view directly from Simple UI."""
        from src.gui.clipbank_tab import ClipBankTab
        dlg = getattr(self, "_clipbank_dialog", None)
        if dlg is None:
            dlg = QDialog(self)
            dlg.setWindowTitle("VClipMk — Bank klipów zespołu")
            dlg.resize(1120, 680)
            dl = QVBoxLayout(dlg)
            tab = ClipBankTab(parent=dlg, auto_scan_incoming=True)
            tab.bank_changed.connect(self._refresh_bank_bands)
            dl.addWidget(tab)
            dlg._tab = tab
            self._clipbank_dialog = dlg
        else:
            dlg._tab.refresh()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _band_slider_moved(self, v):
        snapped = int(round(v / 5.0) * 5)
        if snapped != v:
            self.band_slider.setValue(snapped)
            return
        if int(round(self.band_share.value() / 5.0) * 5) != snapped:  # an exact typed value stays while it maps here
            self.band_share.setValue(float(snapped))
        self._band_enable()

    def _band_share_typed(self, v):
        self.band_slider.blockSignals(True)
        self.band_slider.setValue(int(round(v / 5.0) * 5))
        self.band_slider.blockSignals(False)
        self._band_enable()

    def _band_ratio_moved(self, v):
        snapped = int(round(v / 5.0) * 5)
        if snapped != v:
            self.band_ratio.setValue(snapped)
            return
        self.band_ratio_label.setText(f"{snapped} % koncert / {100 - snapped} % studio")

    def _band_enable(self, *_):
        on = self.band_share.value() > 0
        mixed = self.band_venue.currentData() == "mixed"
        for wdg in (self.band_venue, self.band_a2v, self.lipsync_enabled):
            wdg.setEnabled(on)
        ls_on = on and self.lipsync_enabled.isChecked()
        for wdg in (self.lipsync_engine, self.lipsync_gender, self.lipsync_vocal_share, self.lipsync_isolated):
            wdg.setEnabled(ls_on)
        self.band_a2v_vocals.setEnabled(on and self.band_a2v.isChecked())
        self.band_ratio_row.setVisible(mixed)
        self._band_ratio_lab.setVisible(mixed)
        self.band_ratio_row.setEnabled(on and mixed)
        if hasattr(self, "cb_use_bank"):
            self.cb_use_bank.setEnabled(on)
            bank_on = on and self.cb_use_bank.isChecked()
            for wdg in (self.cb_bank_band, self.btn_bank_new, self.sp_bank_share,
                        self.cb_bank_gen_missing, self.cb_bank_propose):
                wdg.setEnabled(bank_on)
        self._band_info()

    def _band_info(self):
        if not hasattr(self, "band_info"):
            return
        if self.band_share.value() <= 0:
            self.band_info.setText("Bez ujęć zespołu — sama fabuła.")
            return
        txt = (f"Cel: {self.band_share.value():.0f} % czasu teledysku. Skład zespołu dobierany do muzyki "
               "(gatunek, instrumentacja, wokal). Bez gwarancji synchronizacji ust — zbliżenia śpiewu ograniczone.")
        plan = self.orch.band_plan() if getattr(self, "orch", None) else {}
        stt = plan.get("stats") or {}
        br = self.orch.band_report() if getattr(self, "orch", None) else {}
        if br:  # 1.0.4: what the accepted plan really contains
            s, ps = br["seconds"], br["planned_share"]
            txt += (f"<br>Zaplanowano: <b>zespół {100 * br['planned_band_share']:.1f} %</b> — fabuła {s['narrative']:.0f} s "
                    f"({100 * ps['narrative']:.0f} %), koncert {s['performance_concert']:.0f} s ({100 * ps['performance_concert']:.0f} %), "
                    f"studio {s['performance_studio']:.0f} s ({100 * ps['performance_studio']:.0f} %) · unikalne klipy AI "
                    f"{br['unique_clips_total']}/{br['max_clips']} · ujęcia montażowe {br['montage_shots_total']}")
            if br.get("conflict_pl"):
                txt += f"<br><span style='color:#ffcf6b'>{br['conflict_pl']}</span>"
        elif stt:
            pl = stt.get("planned") or {}
            txt += (f"<br>Zaplanowano w scenariuszu: <b>{100 * (stt.get('performance_planned') or 0):.1f} %</b> "
                    f"(fabuła {100 * pl.get('narrative', 0):.0f} %, koncert {100 * pl.get('performance_concert', 0):.0f} %, "
                    f"studio {100 * pl.get('performance_studio', 0):.0f} %)")
        if self.lipsync_enabled.isChecked():
            eng_lbl = self.lipsync_engine.currentText()
            gen_lbl = self.lipsync_gender.currentText()
            ls_extra = f"Lip-Sync: <b>{eng_lbl}</b> · wokal: {gen_lbl} · cel wokalnych w występie: {self.lipsync_vocal_share.value()} %"
            # 1.0.14: numbers of the accepted plan (same as the planner log), not an independent estimate
            ls_sum = None
            if getattr(self, "orch", None):
                try:
                    ls_sum = self.orch.lipsync_plan_summary()
                except Exception:
                    ls_sum = None
            if ls_sum:
                ls_extra += (f" · zaplanowany śpiew: <b>{ls_sum['planned_singing_seconds']:.2f} s</b> "
                             f"({ls_sum['lipsync_clips_count']} klipów / {ls_sum['lipsync_ops']} operacji Lip-Sync"
                             + (f", aktywny wokal zespołu {float(ls_sum['active_vocal_band_seconds']):.1f} s"
                                if ls_sum.get("active_vocal_band_seconds") else "")
                             + f") · gotowe {ls_sum['done']}/{ls_sum['lipsync_ops']}"
                             + (f", do oceny {ls_sum['review']}" if ls_sum.get("review") else ""))
            else:
                ls_extra += " · plan Lip-Sync powstanie po zaakceptowaniu scenariusza"
            txt += f"<br>{ls_extra}"
        self.band_info.setText(txt)

    def _band_inputs(self):
        d = {"band_share": round(self.band_share.value() / 100.0, 4), "band_venue": self.band_venue.currentData(),
             "band_concert_ratio": round(self.band_ratio.value() / 100.0, 4), "band_a2v": self.band_a2v.isChecked(),
             "band_a2v_vocals": self.band_a2v_vocals.isChecked(),
             "lipsync_enabled": self.lipsync_enabled.isChecked(),
             "lipsync_engine": self.lipsync_engine.currentData() or "ltx_a2v",
             "lipsync_vocal_gender": self.lipsync_gender.currentData() or "auto",
             "lipsync_vocal_share": round(self.lipsync_vocal_share.value() / 100.0, 4),
             "lipsync_use_isolated_vocals": self.lipsync_isolated.isChecked()}
        if hasattr(self, "understanding_mode"):
            d["understanding_mode"] = self.understanding_mode.currentData()
        if hasattr(self, "cb_use_bank"):
            d.update({
                "use_clip_bank": self.cb_use_bank.isChecked(),
                "clip_bank_band_id": self.cb_bank_band.currentData() or "auto",
                "clip_bank_max_share": round(self.sp_bank_share.value() / 100.0, 4),
                "clip_bank_generate_missing": self.cb_bank_gen_missing.isChecked(),
                "clip_bank_propose_save": self.cb_bank_propose.isChecked(),
            })
        return d

    def _load_band(self, inp):
        widgets = (self.band_share, self.band_slider, self.band_venue, self.band_ratio, self.band_a2v, self.band_a2v_vocals,
                   self.lipsync_enabled, self.lipsync_engine, self.lipsync_gender, self.lipsync_vocal_share, self.lipsync_isolated)
        for wdg in widgets:
            wdg.blockSignals(True)
        try:
            v = 100.0 * float(inp.get("band_share") or 0.0)
            self.band_share.setValue(v)
            self.band_slider.setValue(int(round(v / 5.0) * 5))
            self.band_venue.setCurrentIndex(max(0, self.band_venue.findData(inp.get("band_venue") or "concert")))
            r = int(round(100 * float(inp.get("band_concert_ratio") if inp.get("band_concert_ratio") is not None else 0.5)))
            self.band_ratio.setValue(r)
            self.band_ratio_label.setText(f"{r} % koncert / {100 - r} % studio")
            self.band_a2v.setChecked(bool(inp.get("band_a2v")))
            self.band_a2v_vocals.setChecked(bool(inp.get("band_a2v_vocals", True)))
            self.lipsync_enabled.setChecked(bool(inp.get("lipsync_enabled", False)))
            self.lipsync_engine.setCurrentIndex(max(0, self.lipsync_engine.findData(inp.get("lipsync_engine") or "ltx_a2v")))
            self.lipsync_gender.setCurrentIndex(max(0, self.lipsync_gender.findData(inp.get("lipsync_vocal_gender") or "auto")))
            self.lipsync_vocal_share.setValue(int(round(100.0 * float(
                inp.get("lipsync_vocal_share") if inp.get("lipsync_vocal_share") is not None else 0.40
            ))))
            self.lipsync_isolated.setChecked(bool(inp.get("lipsync_use_isolated_vocals", True)))
            if hasattr(self, "understanding_mode"):
                idx = self.understanding_mode.findData(inp.get("understanding_mode") or "auto")
                if idx >= 0:
                    self.understanding_mode.setCurrentIndex(idx)
            if hasattr(self, "cb_use_bank"):
                self._refresh_bank_bands()
                self.cb_use_bank.setChecked(bool(inp.get("use_clip_bank", False)))
                idx = self.cb_bank_band.findData(inp.get("clip_bank_band_id") or "auto")
                if idx >= 0:
                    self.cb_bank_band.setCurrentIndex(idx)
                self.sp_bank_share.setValue(round(100.0 * float(inp.get("clip_bank_max_share", 0.5)), 1))
                self.cb_bank_gen_missing.setChecked(bool(inp.get("clip_bank_generate_missing", True)))
                self.cb_bank_propose.setChecked(bool(inp.get("clip_bank_propose_save", True)))
        finally:
            for wdg in widgets:
                wdg.blockSignals(False)
        self._band_enable()
        self._bank_available()

    def _kind_filter(self, on_change):
        box = QComboBox()
        for k, t in KIND_FILTER:
            box.addItem(t, k)
        box.setToolTip("Pokaż tylko ujęcia fabularne albo ujęcia zespołu (koncert / studio).")
        box.currentIndexChanged.connect(lambda *_: on_change())
        box.hide()
        return box

    @staticmethod
    def _kind_ok(flt, kind):
        kind = kind or "narrative"
        return flt in (None, "all") or flt == kind or (flt == "performance" and kind.startswith("performance"))

    # ---------------------------------------------------------------- stage 2
    def _gallery(self, size):
        g = QListWidget()
        g.setViewMode(QListWidget.IconMode)
        g.setIconSize(size)
        g.setResizeMode(QListWidget.Adjust)
        g.setMovement(QListWidget.Static)
        g.setSpacing(8)
        g.setWordWrap(True)
        g.setUniformItemSizes(True)
        set_grid(g, size)
        return g

    def _page_storyboard(self):
        w = QWidget()
        v = QVBoxLayout(w)
        split = QSplitter(Qt.Horizontal)
        self.sb_filter = self._kind_filter(lambda: self._refresh_storyboard())
        v.addWidget(self.sb_filter)
        # 1.0.4: references (characters, musicians, places, instruments) and the video frames are separate sections,
        # each with its own acceptance counter; the storyboard shows only the frames, in montage order
        self.sb_ref_gallery = self._gallery(QSize(200, 200))
        self.sb_gallery = self._gallery(QSize(320, 180))
        self.sb_tabs = QTabWidget()
        self.sb_tabs.addTab(self.sb_ref_gallery, "Referencje")
        self.sb_tabs.addTab(self.sb_gallery, "Storyboard")
        for g in (self.sb_ref_gallery, self.sb_gallery):
            g.currentItemChanged.connect(lambda *_: self._sb_selected())
            g.itemDoubleClicked.connect(lambda *_: self._sb_zoom())
        self.sb_tabs.currentChanged.connect(lambda *_: self._sb_selected())
        split.addWidget(self.sb_tabs)
        side = QWidget()
        sv = QVBoxLayout(side)
        self.sb_preview = QLabel("Wybierz obraz")
        self.sb_preview.setAlignment(Qt.AlignCenter)
        self.sb_preview.setMinimumSize(200, 160)
        # 1.0.19: vertically "Minimum", not "Ignored" — the scroll area sizes this panel from the layout's height, and an
        # ignored minimum (240 / 360 px) let the picture overlap the status, the version list and the prompt
        self.sb_preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Minimum)
        sv.addWidget(self.sb_preview, 3)
        self.sb_info = wrap_label()
        sv.addWidget(self.sb_info)
        self.sb_versions = QComboBox()
        self.sb_versions.activated.connect(self._sb_choose_version)
        sv.addWidget(QLabel("Wersja:"))
        sv.addWidget(self.sb_versions)
        self.sb_prompt = QPlainTextEdit()
        self.sb_prompt.setMaximumHeight(120)
        sv.addWidget(QLabel("Prompt obrazu (EN):"))
        sv.addWidget(self.sb_prompt)
        grid = QGridLayout()
        self.sb_image_actions = []
        acts = [("Powiększ (100 %)", self._sb_zoom), ("Zapisz prompt i generuj", self._sb_prompt_regen),
                ("Generuj ponownie", self._sb_regen), ("Zastąp własnym…", self._sb_replace),
                ("Akceptuj", lambda: self._sb_accept(True)), ("Odrzuć", self._sb_reject),
                ("Cofnij akceptację", lambda: self._sb_accept(False))]
        for i, (t, fn) in enumerate(acts):
            b = QPushButton(t)
            b.clicked.connect(fn)
            grid.addWidget(b, i // 2, i % 2)
            self.sb_image_actions.append(b)
        sv.addLayout(grid)
        # 1.0.20: A2V start picture from the band's ClipBank pictures (manual alternative) + even spread
        a2v_row = QHBoxLayout()
        self.btn_sb_a2v_pick = QPushButton("Obraz z banku…")
        self.btn_sb_a2v_pick.setToolTip("Wybierz inny zaakceptowany obraz startowy A2V tego zespołu i wokalisty "
                                        "(to samo miejsce; obraz w innej orientacji jest kadrowany wokół twarzy).")
        self.btn_sb_a2v_pick.clicked.connect(self._sb_a2v_pick)
        self.btn_sb_a2v_spread = QPushButton("Rozłóż obrazy A2V równomiernie")
        self.btn_sb_a2v_spread.setToolTip("Używa wszystkich pasujących obrazów startowych z banku, bez powtórzeń w "
                                          "sąsiednich ujęciach. Obrazy wybrane ręcznie i własne zostają.")
        self.btn_sb_a2v_spread.clicked.connect(self._sb_a2v_spread)
        for b in (self.btn_sb_a2v_pick, self.btn_sb_a2v_spread):
            b.hide()
            a2v_row.addWidget(b)
        sv.addLayout(a2v_row)

        # 1.0.11: Stage P5.5 Lip-Sync sub-panel inside "3. Ujęcia" (never a 5th main stage)
        ls_box = QGroupBox("Synchronizacja ust (Lip-Sync)")
        ls_v = QVBoxLayout(ls_box)
        ls_off_row = QHBoxLayout()
        ls_off_row.addWidget(QLabel("Przesunięcie:"))
        self.sh_ls_offset = QSpinBox()
        self.sh_ls_offset.setRange(-500, 500)
        self.sh_ls_offset.setSingleStep(20)
        self.sh_ls_offset.setSuffix(" ms")
        self.sh_ls_offset.setToolTip("Korekta przesunięcia wokalu w milisekundach — stosowana przy „Ponów Lip-Sync”.")
        ls_off_row.addWidget(self.sh_ls_offset)
        ls_v.addLayout(ls_off_row)
        ls_btns = QHBoxLayout()
        self.btn_sh_ls_run = QPushButton("Ponów Lip-Sync")
        self.btn_sh_ls_run.setToolTip("Generuje od nowa tylko wybrany klip (LTX-2.5 A2V) z jego obrazu startowego.")
        self.btn_sh_ls_run.clicked.connect(self._sh_run_lipsync_single)
        self.btn_sh_ls_cmp = QPushButton("Porównaj przed / po")
        self.btn_sh_ls_cmp.clicked.connect(self._sh_compare_lipsync)
        self.btn_sh_ls_reject = QPushButton("Odrzuć Lip-Sync")
        self.btn_sh_ls_reject.setToolTip("Przywraca bazowy klip wideo bez wymuszania regeneracji LTX.")
        self.btn_sh_ls_reject.clicked.connect(self._sh_reject_lipsync)
        self.btn_sh_ls_cutaway = QPushButton("Zastąp przebitką")
        self.btn_sh_ls_cutaway.setToolTip("Świadomie zastępuje śpiewające ujęcie przebitką instrumentalną za zgodą użytkownika.")
        self.btn_sh_ls_cutaway.clicked.connect(self._sh_replace_cutaway)
        for b in (self.btn_sh_ls_run, self.btn_sh_ls_cmp, self.btn_sh_ls_reject, self.btn_sh_ls_cutaway):
            ls_btns.addWidget(b)
        ls_v.addLayout(ls_btns)
        sv.addWidget(ls_box)
        self.sh_ls_box = ls_box
        self.btn_sb_bank_play = QPushButton("Odtwórz klip z banku")
        self.btn_sb_bank_swap = QPushButton("Zamień na klip z banku")
        self.btn_sb_bank_play.clicked.connect(self._sb_bank_play)
        self.btn_sb_bank_swap.clicked.connect(self._sb_bank_swap)
        for b in (self.btn_sb_bank_play, self.btn_sb_bank_swap):
            b.hide()
            sv.addWidget(b)
        side.setMinimumWidth(280)
        split.addWidget(scroll(side))
        split.setChildrenCollapsible(False)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        v.addWidget(split, 1)
        self.sb_count = wrap_label()
        btns = []
        for t, fn in (("Generuj brakujące", lambda: self.run_storyboard()), ("Ponów odrzucone", lambda: self.run_storyboard(retry_failed=True)),
                      ("Akceptuj wszystkie poprawne", self._sb_accept_valid), ("Odtwórz storyboard", self._sb_play)):
            b = QPushButton(t)
            b.clicked.connect(fn)
            btns.append(b)
        btns[0].setToolTip("Funkcja awaryjna: kolejka storyboardu rusza sama po każdej akceptacji, odrzuceniu i zakończonym "
                           "przebiegu. Ten przycisk wymusza ponowne sprawdzenie i uruchomienie brakujących obrazów.")
        btns[2].setToolTip("Akceptuje obrazy bez zastrzeżeń kontroli jakości; odblokowane klatki generują się automatycznie.")
        self.btn_accept_sb = QPushButton("Akceptuj i generuj ujęcia")
        self.btn_accept_sb.setStyleSheet(MAIN_BTN)
        self.btn_accept_sb.clicked.connect(self.accept_storyboard)
        v.addWidget(action_bar(self.sb_count, btns + [self.btn_accept_sb]))
        return w

    # ---------------------------------------------------------------- stage 3
    def _page_shots(self):
        w = QWidget()
        v = QVBoxLayout(w)
        split = QSplitter(Qt.Horizontal)
        self.sh_filter = self._kind_filter(lambda: self._refresh_shots())
        v.addWidget(self.sh_filter)
        self.sh_gallery = self._gallery(QSize(288, 162))
        self.sh_gallery.currentItemChanged.connect(lambda *_: self._sh_selected())
        split.addWidget(self.sh_gallery)
        side = QWidget()
        sv = QVBoxLayout(side)
        self.sh_video = QVideoWidget()
        self.sh_video.setMinimumSize(200, 150)
        self.sh_player = QMediaPlayer(self)
        self.sh_audio = QAudioOutput(self)
        self.sh_player.setAudioOutput(self.sh_audio)
        self.sh_player.setVideoOutput(self.sh_video)
        self.sh_player.setLoops(QMediaPlayer.Infinite)
        sv.addWidget(self.sh_video, 3)
        self.sh_info = wrap_label()
        sv.addWidget(self.sh_info)
        self.sh_versions = QComboBox()
        self.sh_versions.activated.connect(self._sh_choose_version)
        sv.addWidget(QLabel("Wersja:"))
        sv.addWidget(self.sh_versions)
        self.sh_prompt = QPlainTextEdit()
        self.sh_prompt.setMaximumHeight(110)
        sv.addWidget(QLabel("Prompt ruchu (EN):"))
        sv.addWidget(self.sh_prompt)
        grid = QGridLayout()
        acts = [("Akceptuj", lambda: self._sh_accept(True)), ("Odrzuć", self._sh_reject),
                ("Generuj ponownie", self._sh_regen), ("Zmień prompt i generuj", self._sh_prompt_regen),
                ("Wersja alternatywna", self._sh_alternative), ("Cofnij akceptację", lambda: self._sh_accept(False))]
        self.sh_video_actions = []
        for i, (t, fn) in enumerate(acts):
            b = QPushButton(t)
            b.clicked.connect(fn)
            grid.addWidget(b, i // 2, i % 2)
            self.sh_video_actions.append(b)
        sv.addLayout(grid)

        # 1.0.11: Stage P5.5 Lip-Sync sub-panel inside "3. Ujęcia" (never a 5th main stage)
        ls_box = QGroupBox("Synchronizacja ust (Lip-Sync)")
        ls_v = QVBoxLayout(ls_box)
        ls_off_row = QHBoxLayout()
        ls_off_row.addWidget(QLabel("Przesunięcie:"))
        self.sh_ls_offset = QSpinBox()
        self.sh_ls_offset.setRange(-500, 500)
        self.sh_ls_offset.setSingleStep(20)
        self.sh_ls_offset.setSuffix(" ms")
        self.sh_ls_offset.setToolTip("Korekta przesunięcia wokalu w milisekundach — stosowana przy „Ponów Lip-Sync”.")
        ls_off_row.addWidget(self.sh_ls_offset)
        ls_v.addLayout(ls_off_row)
        ls_btns = QHBoxLayout()
        self.btn_sh_ls_run = QPushButton("Ponów Lip-Sync")
        self.btn_sh_ls_run.setToolTip("Generuje od nowa tylko wybrany klip (LTX-2.5 A2V) z jego obrazu startowego.")
        self.btn_sh_ls_run.clicked.connect(self._sh_run_lipsync_single)
        self.btn_sh_ls_cmp = QPushButton("Porównaj przed / po")
        self.btn_sh_ls_cmp.clicked.connect(self._sh_compare_lipsync)
        self.btn_sh_ls_reject = QPushButton("Odrzuć Lip-Sync")
        self.btn_sh_ls_reject.setToolTip("Przywraca bazowy klip wideo bez wymuszania regeneracji LTX.")
        self.btn_sh_ls_reject.clicked.connect(self._sh_reject_lipsync)
        self.btn_sh_ls_cutaway = QPushButton("Zastąp przebitką")
        self.btn_sh_ls_cutaway.setToolTip("Świadomie zastępuje śpiewające ujęcie przebitką instrumentalną za zgodą użytkownika.")
        self.btn_sh_ls_cutaway.clicked.connect(self._sh_replace_cutaway)
        for b in (self.btn_sh_ls_run, self.btn_sh_ls_cmp, self.btn_sh_ls_reject, self.btn_sh_ls_cutaway):
            ls_btns.addWidget(b)
        ls_v.addLayout(ls_btns)
        sv.addWidget(ls_box)
        self.sh_ls_box = ls_box
        side.setMinimumWidth(280)
        split.addWidget(scroll(side))
        split.setChildrenCollapsible(False)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        v.addWidget(split, 1)
        self.sh_count = wrap_label()
        btns = []
        for t, fn in (("Generuj brakujące", lambda: self.run_shots()), ("Ponów odrzucone", lambda: self.run_shots(retry_failed=True)),
                      ("Przelicz Lip-Sync", self.recalc_lipsync_project),
                      ("Odtwórz podgląd całego teledysku", self._sh_preview_all)):
            b = QPushButton(t)
            b.clicked.connect(fn)
            btns.append(b)
        self.btn_accept_sh = QPushButton("Akceptuj i przejdź do montażu")
        self.btn_accept_sh.setStyleSheet(MAIN_BTN)
        self.btn_accept_sh.clicked.connect(self.accept_shots)
        v.addWidget(action_bar(self.sh_count, btns + [self.btn_accept_sh]))
        return w

    # ---------------------------------------------------------------- stage 4
    def _page_edit(self):
        from src.postprocess import profiles as PF
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        left = QWidget()
        f = QFormLayout(left)
        f.setRowWrapPolicy(QFormLayout.WrapLongRows)
        f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.ed_intensity = QSlider(Qt.Horizontal)
        self.ed_intensity.setRange(0, 100)
        self.ed_intensity.setValue(50)
        f.addRow("Intensywność\n(spokojny ↔ dynamiczny)", self.ed_intensity)
        self.ed_res = QComboBox()
        for k in PF.RESOLUTIONS:
            self.ed_res.addItem({"2160p": "4K (2160p)"}.get(k, k), k)
        self.ed_res.currentIndexChanged.connect(self._ed_res_changed)
        f.addRow("Rozdzielczość", self.ed_res)
        self.ed_fps = QComboBox()
        for k in PF.FPS_CHOICES:
            self.ed_fps.addItem(k.split("/")[0] + " kl./s", k)
        f.addRow("Klatki na sekundę", self.ed_fps)
        self.ed_ai_up = QCheckBox("Skalowanie AI (NVIDIA RTX Video)")
        self.ed_ai_up.setChecked(True)
        f.addRow("", self.ed_ai_up)
        self.ed_ai_interp = QCheckBox("Interpolacja AI (RTX Frame Generation)")
        self.ed_ai_interp.setToolTip("Tylko wewnątrz ujęć, nigdy na cięciach.")
        f.addRow("", self.ed_ai_interp)
        self.ed_subs = QCheckBox("Napisy / teksty ekranowe")
        self.ed_subs.setChecked(True)
        f.addRow("", self.ed_subs)
        self.ed_codec = QComboBox()
        for k, t in (("h264", "H.264 (najszersza zgodność)"), ("h265", "H.265 / HEVC (mniejszy plik)"), ("av1", "AV1 (najmniejszy plik)")):
            self.ed_codec.addItem(t, k)
        self.ed_codec.setCurrentIndex(1)
        f.addRow("Kodek", self.ed_codec)
        self.ed_container = QComboBox()
        self.ed_container.addItems(["mp4", "mkv"])
        f.addRow("Kontener", self.ed_container)
        self.ed_quality = QComboBox()
        for k, t in (("draft", "Robocza (mały plik)"), ("standard", "Standardowa"), ("high", "Wysoka (archiwalna)")):
            self.ed_quality.addItem(t, k)
        self.ed_quality.setCurrentIndex(1)
        f.addRow("Jakość kompresji", self.ed_quality)
        brow = QVBoxLayout()
        b1 = QPushButton("Przelicz montaż")
        b1.setToolTip("Nowy plan montażu i szybki podgląd 720p (bez generowania obrazów i wideo).")
        b1.clicked.connect(lambda: self.run_edit(preview=True))
        b2 = QPushButton("Odtwórz")
        b2.clicked.connect(self._ed_play)
        self.btn_export = QPushButton("Eksportuj teledysk")
        self.btn_export.setStyleSheet("font-weight:700;background:#2e7d4f;padding:11px;")
        self.btn_export.clicked.connect(lambda: self.run_edit(preview=False))
        for b in (b1, b2, self.btn_export):
            brow.addWidget(b)
        f.addRow("", brow)
        self.ed_result = QGroupBox("Wynik")
        rl = QHBoxLayout(self.ed_result)
        rl.setDirection(QHBoxLayout.TopToBottom)
        self.ed_thumb = QLabel()
        self.ed_thumb.setFixedSize(256, 144)
        rl.addWidget(self.ed_thumb, 0, Qt.AlignHCenter)
        rr = QVBoxLayout()
        self.ed_result_text = wrap_label("Brak eksportu.")
        self.ed_result_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        rr.addWidget(self.ed_result_text)
        rb = QHBoxLayout()
        b3 = QPushButton("Odtwórz")
        b3.clicked.connect(lambda: self._ed_play(export=True))
        b4 = QPushButton("Otwórz folder")
        b4.clicked.connect(self._ed_open_folder)
        rb.addWidget(b3)
        rb.addWidget(b4)
        rr.addLayout(rb)
        rl.addLayout(rr, 1)
        f.addRow(self.ed_result)
        left.setMinimumWidth(300)
        lsc = scroll(left)
        right = QWidget()
        rv = QVBoxLayout(right)
        self.ed_video = QVideoWidget()
        self.ed_video.setMinimumSize(240, 135)
        self.ed_player = QMediaPlayer(self)
        self.ed_audio = QAudioOutput(self)
        self.ed_player.setAudioOutput(self.ed_audio)
        self.ed_player.setVideoOutput(self.ed_video)
        rv.addWidget(self.ed_video, 1)
        self.ed_timeline = Timeline()
        self.ed_kinds = wrap_label("", muted=True)  # 1.0.3: real screen-time share of story / concert / studio
        rv.addWidget(self.ed_kinds)
        self.ed_player.positionChanged.connect(lambda ms: self.ed_timeline.set_pos(ms / 1000))
        rv.addWidget(self.ed_timeline)
        prow = QHBoxLayout()
        pb = QPushButton("▶ / ❚❚")
        pb.clicked.connect(lambda: self.ed_player.pause() if self.ed_player.isPlaying() else self.ed_player.play())
        prow.addWidget(pb)
        self.ed_seek = QSlider(Qt.Horizontal)
        self.ed_seek.sliderMoved.connect(self.ed_player.setPosition)
        self.ed_player.durationChanged.connect(lambda d: self.ed_seek.setRange(0, d))
        self.ed_player.positionChanged.connect(self.ed_seek.setValue)
        prow.addWidget(self.ed_seek, 1)
        self.ed_now = QLabel("")
        prow.addWidget(self.ed_now)
        rv.addLayout(prow)
        esplit = QSplitter(Qt.Horizontal)
        esplit.addWidget(lsc)
        esplit.addWidget(right)
        esplit.setChildrenCollapsible(False)
        esplit.setStretchFactor(0, 2)
        esplit.setStretchFactor(1, 3)
        h.addWidget(esplit)
        return w

    # ================================================================ project
    def open_last(self):
        s = PRJ.ui_state()
        if s.get("last_project") and Path(s["last_project"]).exists():
            try:
                self.open_project(s["last_project"], stage=s.get("stage"))
                return True
            except Exception as e:  # noqa: BLE001
                self.activity.setText(f"Nie udało się otworzyć ostatniego projektu: {e}")
        return False

    def open_project(self, project_dir, audio=None, stage=None):
        if self.busy():
            return
        self._proj_loading = True  # widgets are filled from the project: nothing is saved back meanwhile
        try:
            self._open_project(project_dir, audio, stage)
        finally:
            self._proj_loading = False

    def _autosave(self, *_):
        """1.0.2: every setting of stage 1 is saved in the project as soon as it changes (not only on "Generuj")."""
        if not self.orch or getattr(self, "_proj_loading", False) or self._fmt_loading or self.busy():
            return
        inp = self._inputs()
        for k in ("aspect", "gen_resolution", "export_resolution"):  # saved by their own handlers
            inp.pop(k, None)
        self.orch.set_inputs(**inp)

    def _open_project(self, project_dir, audio=None, stage=None):
        from src.production.orchestrator import Orchestrator
        pdir, audio = PRJ.open_project(project_dir, audio)
        self.pdir, self.audio = Path(pdir), Path(audio)
        self.orch = Orchestrator(self.pdir, self.audio, on_event=lambda ev: None)
        self._sb_need_shown, self._sb_switched, self._sb_last_auto = None, False, None  # 1.0.19: per-project view state
        inp = self.orch.state.data.get("inputs") or {}
        self.audio_edit.setText(str(self.audio))
        self.lyrics.setPlainText(inp.get("lyrics_text") or "")
        self.ace_edit.clear()
        self.ace_info.clear()
        if inp.get("acestep_json"):
            try:
                meta = ACE.load(inp["acestep_json"])
                if not (inp.get("lyrics_text") or "").strip():
                    self.lyrics.setPlainText(meta["lyrics_plain"])
                self._show_ace(inp["acestep_json"], meta, inp.get("acestep_reconcile") or {})
            except Exception:  # noqa: BLE001
                self.ace_edit.setText(str(inp["acestep_json"]))
                self.ace_info.setText("Nie można odczytać pliku JSON ACE-Step (przeniesiony lub usunięty?).")
        self.style_edit.setText(inp.get("style") or "")
        self.hints.setPlainText(inp.get("hints") or "")
        i = self.profile_combo.findData(inp.get("quality_profile") or "standard")
        self._fmt_loading = True
        try:
            self.profile_combo.setCurrentIndex(max(i, 0))
        finally:
            self._fmt_loading = False
        j = self.budget_combo.findData(inp.get("budget_profile") or "economy")
        self.budget_combo.setCurrentIndex(max(j, 0))
        bo = inp.get("budget_overrides") or {}
        if bo.get("excerpt_seconds"):
            self.excerpt_from.setValue(float(bo.get("excerpt_start") or 0.0))
            self.excerpt_to.setValue(float(bo.get("excerpt_start") or 0.0) + float(bo["excerpt_seconds"]))
        self.max_clips.setValue(int(bo.get("max_clips") or 0))
        self.auto_regen.setChecked(bool(inp.get("auto_regen_rejected", True)))
        self._load_band(self.orch.band_settings())
        self._load_edit_settings()
        self._load_format()
        self.project_label.setText(f"Projekt: {self.pdir.name}  ·  {self.audio.name}")
        self.project_changed.emit(str(self.pdir), str(self.audio))
        stage = stage if stage in STAGES else self.orch.state.data.get("current_stage") or "scenario"
        self.refresh_all()
        self.show_stage(stage)
        self._check_interrupted()

    def _check_interrupted(self):
        tasks = [t for t in self.orch.state.data.get("queue", []) if t["status"] in ("interrupted", "paused")]
        if tasks:
            t = tasks[-1]
            self.resume_text.setText(f"Przerwane zadanie: {t.get('label_pl') or t['kind']} (etap {STAGES_PL.get(t['stage'])}). "
                                     "Gotowe wyniki są zachowane — dokończę tylko brakujące elementy."
                                     + (f" (Powód: {t['interrupted_reason']}.)" if t.get("interrupted_reason") else ""))
            self.resume_box.show()
            self._interrupted = t
        else:
            self.resume_box.hide()
            self._interrupted = None

    def resume_interrupted(self):
        t = getattr(self, "_interrupted", None)
        if not t:
            return
        self.orch.state.task_update(t["id"], status="superseded")
        self.resume_box.hide()
        self._dispatch(t["kind"], t.get("params") or {})

    def _dispatch(self, kind, params):
        fn = {"scenario": self.run_scenario, "band_repair": lambda **kw: self.repair_band(confirm=False, **kw),
              "bank_reselect": self.reselect_bank,
              "bank_rematch": lambda **kw: self.rematch_missing_bank(ask=False, **kw),
              "storyboard": self.run_storyboard, "shots": self.run_shots,
              "edit": self.run_edit, "auto": lambda **_: self.run_all_auto(),
              "lipsync": lambda **_: self._sh_run_lipsync_single(),
              "lipsync_recalc": lambda **_: self.recalc_lipsync_project(),
              "regen_images": lambda **_: self._drain_regen(), "regen_clips": lambda **_: self._drain_regen()}.get(kind)
        if fn:
            fn(**params)

    def pick_audio(self):
        p, _ = QFileDialog.getOpenFileName(self, "Wybierz muzykę", str(paths.ROOT), AUDIO_FILTER)
        if p:
            self._new_from_audio(p)
            self._auto_pair_json()

    def _auto_pair_json(self, json_path=None):
        """1.0.1: the ACE-Step JSON with the audio's name in the same folder is attached automatically."""
        if not self.orch:
            return None
        js = Path(json_path) if json_path else ACE.find_json_for_audio(self.audio)
        if js is None:
            if not self.orch.state.data["inputs"].get("acestep_json"):
                self.ace_info.setText("Nie znaleziono JSON ACE-Step obok pliku muzycznego — możesz wybrać go ręcznie.")
            return None
        return self._attach_ace(js)

    def _attach_ace(self, js):
        try:
            r = self.orch.attach_acestep(js)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "ACE-Step", f"Nie można odczytać JSON: {e}")
            return None
        self.lyrics.setPlainText(r["meta"]["lyrics_plain"])
        self._show_ace(js, r["meta"], r["reconcile"])
        return r

    def _show_ace(self, js, meta, rec):
        self.ace_edit.setText(str(js))
        bits = [f"{meta['bpm']:.0f} BPM" if meta.get("bpm") else None, meta.get("keyscale"),
                f"{meta['timesignature']}/4" if meta.get("timesignature") else None,
                "instrumentalny" if meta.get("instrumental") else (meta.get("vocal_language") or None),
                f"{meta['duration_declared']:.0f} s" if meta.get("duration_declared") else None,
                f"sekcje: {len(meta.get('sections') or [])}" if meta.get("sections") else None]
        info = "Zaimportowano: " + " · ".join(b for b in bits if b)
        if meta.get("caption"):
            info += f"<br>Opis (dla analizy i Reżysera): <i>{meta['caption'][:160]}{'…' if len(meta['caption']) > 160 else ''}</i>"
        info += "<br>Pominięto techniczne parametry generowania muzyki (audio_codes, seed, sampler…)."
        if rec.get("mismatch"):
            info += f"<br><b>{rec['message_pl']}</b>"
        self.ace_info.setText(info)

    def clear_ace(self):
        if self.orch:
            self.orch.detach_acestep()
        self.ace_edit.clear()
        self.ace_info.setText("JSON ACE-Step odłączony — tekst piosenki pozostaje w polu.")

    # ---------------------------------------------------------------- drag & drop (1.0.1)
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(Path(u.toLocalFile()).suffix.lower() in ACE.AUDIO_EXT + (".json",)
                                          for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.drop_files([u.toLocalFile() for u in e.mimeData().urls()])

    def drop_files(self, files):
        """Music file and/or ACE-Step JSON dropped onto the window (both at once is the usual case)."""
        if self.busy():
            self.activity.setText("Trwa zadanie — upuść pliki po jego zakończeniu.")
            return
        audio, js = ACE.pair_dropped(files)
        if audio is not None and (not self.audio or Path(audio) != self.audio):
            self._new_from_audio(str(audio))
        if not self.orch:
            QMessageBox.information(self, "Pliki", "Upuść plik muzyczny (opcjonalnie razem z JSON ACE-Step).")
            return
        if js is not None:
            self._attach_ace(js)
        elif audio is not None:
            self._auto_pair_json()
        self.show_stage("scenario")

    def _new_from_audio(self, audio, keep_inputs=True, suffix=None):
        if self.busy():
            return
        saved = self._inputs() if keep_inputs else {}
        fmt = {k: saved.pop(k, None) for k in ("aspect", "gen_resolution", "export_resolution")}
        if not keep_inputs:  # a new music video keeps the chosen format and resolutions
            fmt = {"aspect": self.format_combo.currentData(), "gen_resolution": self.gen_res_combo.currentData(),
                   "export_resolution": self.exp_res_combo.currentData()}
        pdir, audio = PRJ.new_project(audio, name_suffix=suffix)
        self.open_project(pdir, audio, stage="scenario")
        if keep_inputs:
            self.orch.state.update(lambda d: d["inputs"].update(
                {k: v for k, v in saved.items() if v and not d["inputs"].get(k)}))
        if self.orch.state.director_dir() is None and fmt.get("aspect"):  # brand-new project: the chosen format
            self.orch.set_inputs(**fmt)
        self.open_project(pdir, audio, stage="scenario")

    def new_project(self):
        self.lyrics.clear()
        self.style_edit.clear()
        self.hints.clear()
        self.ace_info.clear()
        self.ace_edit.clear()
        p, _ = QFileDialog.getOpenFileName(self, "Nowy teledysk — wybierz muzykę", str(paths.ROOT), AUDIO_FILTER)
        if not p:
            return
        suffix = None
        old = paths.project_dir(Path(p), active=False)
        if old.exists() and any(old.iterdir()):
            # 1.0.2: "Nowy" never silently reopens an earlier project of the same song
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle("Nowy teledysk")
            box.setText(f"Ten utwór ma już projekt „{old.name}”.")
            box.setInformativeText("Utworzyć nowy, osobny projekt (poprzedni zostaje bez zmian) czy otworzyć istniejący?")
            b_new = box.addButton("Utwórz nowy projekt", QMessageBox.AcceptRole)
            b_open = box.addButton("Otwórz istniejący", QMessageBox.ActionRole)
            box.addButton("Anuluj", QMessageBox.RejectRole)
            box.setDefaultButton(b_new)
            box.exec()
            if box.clickedButton() is b_open:
                self.open_project(old, p, stage="scenario")
                return
            if box.clickedButton() is not b_new:
                return
            suffix = time.strftime("%Y%m%d_%H%M")
        self._new_from_audio(p, keep_inputs=False, suffix=suffix)
        self._auto_pair_json()

    def open_dialog(self):
        items = PRJ.list_projects()
        if not items:
            QMessageBox.information(self, "Projekty", "Brak projektów.")
            return
        labels = [f"{x['name']}  ·  " + " / ".join(STATUS_PL.get(v, v) for v in (x.get("status") or {}).values()) for x in items]
        lab, ok = QInputDialog.getItem(self, "Otwórz projekt", "Projekt:", labels, 0, False)
        if ok:
            self.open_project(items[labels.index(lab)]["project"])

    def recent_menu(self):
        rec = PRJ.recent()
        if not rec:
            QMessageBox.information(self, "Ostatnie", "Brak ostatnio otwieranych projektów.")
            return
        labels = [f"{Path(r['project']).name}  ·  {r.get('opened_at', '')}" for r in rec]
        lab, ok = QInputDialog.getItem(self, "Ostatnie projekty", "Projekt:", labels, 0, False)
        if ok:
            self.open_project(rec[labels.index(lab)]["project"])

    def duplicate(self):
        if not self.pdir:
            return
        suffix, ok = QInputDialog.getText(self, "Duplikuj projekt", "Nazwa wariantu (np. wersja_B):")
        if ok and suffix.strip():
            try:
                r = PRJ.duplicate(self.pdir, suffix.strip())
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Duplikat", str(e))
                return
            self.activity.setText(f"Duplikat: {Path(r['project']).name} — {r['hardlinked_files']} plików współdzielonych "
                                  f"(bez kopiowania), {r['copied_files']} skopiowanych.")
            self.open_project(r["project"], self.audio)

    def export_project(self):
        if not self.pdir:
            return
        dest, _ = QFileDialog.getSaveFileName(self, "Eksport projektu", str(paths.ROOT / "exports" / f"{self.pdir.name}.zip"), "ZIP (*.zip)")
        if not dest:
            return
        with_mat = QMessageBox.question(self, "Eksport projektu", "Dołączyć materiały (obrazy i klipy)? Cache nie jest eksportowany.") \
            == QMessageBox.Yes
        try:
            r = PRJ.export_project(self.pdir, dest, with_materials=with_mat)
            self.activity.setText(f"Wyeksportowano projekt: {Path(dest).name} ({fmt_bytes(r.get('bytes', 0))}).")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Eksport projektu", str(e))

    def disk_info(self):
        if not self.pdir:
            return
        import shutil
        u = PRJ.disk_usage(self.pdir)
        names = {"analysis": "analiza i tekst", "director": "scenariusz", "images": "obrazy", "videos": "klipy wideo",
                 "editing": "montaż", "postprocess_cache": "cache P7 (skalowanie/interpolacja)", "exports": "eksporty",
                 "production": "stan produkcji", "other": "inne"}
        lines = [f"{names.get(k, k)}: {fmt_bytes(v)}" for k, v in u.items() if k != "total" and v]
        QMessageBox.information(self, "Miejsce na dysku", f"Projekt {self.pdir.name}: {fmt_bytes(u.get('total', 0))}\n\n" +
                                "\n".join(lines) + f"\n\nWolne na J: {fmt_bytes(shutil.disk_usage(paths.ROOT).free)}")

    def open_log_dialog(self):
        from src.gui.log_panel import LogDialog
        dlg = getattr(self, "_log_dialog", None)
        if dlg is None or not dlg.isVisible():
            dlg = LogDialog(self)
            self._log_dialog = dlg
            dlg.show()
        else:
            dlg.raise_()
            dlg.activateWindow()

    # ================================================================ inputs
    def _profile_changed(self):
        from src.postprocess import profiles as PF
        k = self.profile_combo.currentData()
        prof = PF.load().get(k, PF.DEFAULTS["standard"])
        self.profile_desc.setText(PF.describe_pl(prof))
        if hasattr(self, "gen_res_combo") and not self._fmt_loading:
            # 1.0.2: a profile sets the resolutions only where the user has not chosen one himself
            # (choosing "Szybki" after "480p" no longer silently switches the final resolution back to 720p)
            mine = self._res_user()
            self._fmt_loading = True
            try:
                if "gen" not in mine:
                    self.gen_res_combo.setCurrentIndex(max(0, self.gen_res_combo.findData(PF.gen_tier(prof))))
                if "export" not in mine:
                    self.exp_res_combo.setCurrentIndex(max(0, self.exp_res_combo.findData(prof.get("resolution", "1080p"))))
            finally:
                self._fmt_loading = False
            self._res_changed(user=False)
        if hasattr(self, "ed_res") and not getattr(self, "_loading_edit", False):
            self._apply_profile_to_edit(prof)
        # 1.0.7: fast profile defaults to ACE-Step fast analysis (unless user explicitly chose another analyzer)
        if hasattr(self, "understanding_mode") and not getattr(self, "_understanding_user", False):
            want = "acestep" if str(k or "").lower() in ("fast", "preview", "quick", "szybki") else "auto"
            idx = self.understanding_mode.findData(want)
            if idx >= 0:
                self.understanding_mode.blockSignals(True)
                self.understanding_mode.setCurrentIndex(idx)
                self.understanding_mode.blockSignals(False)

    # ---------------------------------------------------------------- 1.0.1 format / resolutions
    def _load_format(self):
        """Format and resolutions of the open project (the Director's format wins: advanced tab and simple view agree)."""
        self._fmt_loading = True
        try:
            inp = self.orch.state.data.get("inputs") or {}
            a = self.orch.aspect()
            self.format_combo.setCurrentIndex(max(0, self.format_combo.findData(a if a in FMT.ASPECTS else "16:9")))
            self.gen_res_combo.setCurrentIndex(max(0, self.gen_res_combo.findData(self.orch.gen_resolution())))
            self.exp_res_combo.setCurrentIndex(max(0, self.exp_res_combo.findData(self.orch.export_resolution())))
            if inp.get("export_resolution"):
                self.ed_res.setCurrentIndex(max(0, self.ed_res.findData(inp["export_resolution"])))
        finally:
            self._fmt_loading = False
        self._apply_aspect_ui()
        self._update_res_info()

    def _format_changed(self):
        if self._fmt_loading:
            return
        a = self.format_combo.currentData()
        if not self.orch:
            self._apply_aspect_ui()
            return
        if self.busy():
            self._fmt_loading = True
            self.format_combo.setCurrentIndex(max(0, self.format_combo.findData(self.orch.aspect())))
            self._fmt_loading = False
            self.activity.setText("Format można zmienić po zakończeniu bieżącego zadania.")
            return
        r = self.orch.set_format(a)
        self._apply_aspect_ui()
        self._update_res_info()
        if r["changed"] and self.orch.state.director_dir() is not None:
            self.activity.setText(f"Format: {FMT.ASPECTS[a]}. Scenariusz, storyboard i ujęcia oznaczono jako wymagające "
                                  "aktualizacji — poprzednie wersje są zachowane, analiza muzyki nie będzie powtarzana. "
                                  "Kliknij „Generuj scenariusz”.")
        self.refresh_all()

    def _res_user(self):
        """Resolutions the user chose himself in this project ("gen" / "export")."""
        return set(((self.orch.state.data.get("inputs") or {}).get("resolution_user_set") or []) if self.orch else
                   getattr(self, "_res_user_noproj", set()))

    def _mark_res_user(self, which):
        if self.orch:
            self.orch.state.update(lambda d: d["inputs"].update(
                resolution_user_set=sorted(set(d["inputs"].get("resolution_user_set") or []) | {which})))
        else:
            self._res_user_noproj = getattr(self, "_res_user_noproj", set()) | {which}

    def _res_changed(self, *_, user=True):
        if self._fmt_loading:
            return
        if user:
            snd = self.sender()
            if snd is self.gen_res_combo:
                self._mark_res_user("gen")
            elif snd is self.exp_res_combo:
                self._mark_res_user("export")
        if self.orch:
            self.orch.set_inputs(gen_resolution=self.gen_res_combo.currentData(),
                                 export_resolution=self.exp_res_combo.currentData())
        if hasattr(self, "ed_res") and not getattr(self, "_loading_edit", False):
            self.ed_res.setCurrentIndex(max(0, self.ed_res.findData(self.exp_res_combo.currentData())))
        self._update_res_info()

    def _ed_res_changed(self):
        """Resolution in the Montaż stage = the final resolution of the Scenariusz stage (one setting)."""
        k = self.ed_res.currentData()
        if k == "480p" and not getattr(self, "_loading_edit", False):
            self.ed_ai_up.setChecked(False)  # 480p export without AI upscaling
        if hasattr(self, "exp_res_combo") and not self._fmt_loading and self.exp_res_combo.currentData() != k:
            self._fmt_loading = True
            self.exp_res_combo.setCurrentIndex(max(0, self.exp_res_combo.findData(k)))
            self._fmt_loading = False
            if self.orch:
                self.orch.set_inputs(export_resolution=k)
                self._mark_res_user("export")
            self._update_res_info()

    def _update_res_info(self):
        if not hasattr(self, "profile_combo"):  # still building the page
            return
        a = self.format_combo.currentData() or "16:9"
        g, e = self.gen_res_combo.currentData(), self.exp_res_combo.currentData()
        if not (g and e):
            return
        ew, eh = FMT.export_size(e, a)
        from src.postprocess import profiles as PF
        from src.videogen import profiles as VPF
        prof = PF.load().get(self.profile_combo.currentData() or "standard", PF.DEFAULTS["standard"])
        try:
            vp = VPF.resolve_params(prof.get("video_profile", "standard"), prof.get("video_generator"),
                                    *FMT.DIRECTOR_FRAME[a], overrides={"resolution_tier": g})["actual"]
            gtxt = f"{vp['width']}×{vp['height']} ({prof.get('video_generator')})"
        except Exception:  # noqa: BLE001
            gtxt = g
        up = "bez skalowania AI" if FMT.short_side(e) <= FMT.short_side(g) else "skalowanie w montażu (wg profilu)"
        self.res_info.setText(f"Generowanie AI: {gtxt} · eksport: {ew}×{eh} ({up})."
                              + (" Napisy w bezpiecznym obszarze Shorts / Reels / TikTok." if a == "9:16" else ""))

    def _apply_aspect_ui(self):
        """Previews follow the project proportions."""
        if hasattr(self, "bank_available"):
            self._bank_available()
        if not hasattr(self, "ed_thumb"):  # still building the pages
            return
        v = (self.format_combo.currentData() or "16:9") == "9:16"
        set_grid(self.sb_gallery, QSize(180, 320) if v else QSize(320, 180))
        set_grid(self.sh_gallery, QSize(162, 288) if v else QSize(288, 162))
        self.ed_thumb.setFixedSize(*((144, 256) if v else (256, 144)))
        self.sb_preview.setMinimumHeight(360 if v else 240)
        self.sh_video.setMinimumHeight(360 if v else 240)

    def _vertical(self):
        return (self.format_combo.currentData() or "16:9") == "9:16"

    def _apply_profile_to_edit(self, prof):
        self.ed_res.setCurrentIndex(max(0, self.ed_res.findData(
            (self.exp_res_combo.currentData() if hasattr(self, "exp_res_combo") else None) or prof.get("resolution", "1080p"))))
        self.ed_fps.setCurrentIndex(max(0, self.ed_fps.findData(prof.get("fps", "24/1"))))
        self.ed_ai_up.setChecked((prof.get("upscaler") or {}).get("kind") != "lanczos")
        self.ed_ai_interp.setChecked((prof.get("interpolator") or {}).get("kind") not in (None, "none"))
        self.ed_codec.setCurrentIndex(max(0, self.ed_codec.findData(prof.get("codec", "h265"))))
        self.ed_container.setCurrentText(prof.get("container", "mp4"))
        self.ed_quality.setCurrentIndex(max(0, self.ed_quality.findData(prof.get("quality", "standard"))))
        if self.ed_res.currentData() == "480p":
            self.ed_ai_up.setChecked(False)  # 1.0.1: 480p is exported without AI upscaling by default

    def _inputs(self):
        return {"lyrics_text": self.lyrics.toPlainText(), "style": self.style_edit.text().strip(),
                "hints": self.hints.toPlainText().strip(), "quality_profile": self.profile_combo.currentData(),
                "budget_profile": self.budget_combo.currentData(), "budget_overrides": self._budget_overrides(),
                "aspect": self.format_combo.currentData(), "gen_resolution": self.gen_res_combo.currentData(),
                "export_resolution": self.exp_res_combo.currentData(), "auto_regen_rejected": self.auto_regen.isChecked(),
                **self._band_inputs()}

    def _budget_overrides(self):
        out = {"max_clips": int(self.max_clips.value())} if self.max_clips.value() > 0 else {}
        if self.budget_combo.currentData() != "test":
            return out
        a, b = self.excerpt_from.value(), self.excerpt_to.value()
        if b <= a:
            b = a + 30.0
        return {"excerpt_start": a, "excerpt_seconds": round(b - a, 3), **out}

    def paste_lyrics(self):
        self.lyrics.setPlainText(QApplication.clipboard().text())

    def load_txt(self):
        p, _ = QFileDialog.getOpenFileName(self, "Tekst piosenki", str(paths.ROOT), "Tekst (*.txt *.lrc)")
        if p:
            self.lyrics.setPlainText(Path(p).read_text(encoding="utf-8", errors="replace"))
            if self.orch:
                self.orch.set_inputs(lyrics_text=self.lyrics.toPlainText())

    def load_ace(self):
        start = str(self.audio.parent) if self.audio else str(paths.ROOT)
        p, _ = QFileDialog.getOpenFileName(self, "JSON ACE-Step Music", start, "ACE-Step JSON (*.json)")
        if not p:
            return
        try:
            ACE.load(p)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "ACE-Step", f"Nie można odczytać JSON: {e}")
            return
        if not self.audio:  # no music yet: the audio that belongs to the JSON
            cands = [str(c) for c in ACE.candidate_audio(p)]
            other = "Wybierz inny plik audio…"
            choice, ok = QInputDialog.getItem(self, "Audio do JSON ACE-Step", "Który plik audio należy do tego JSON?",
                                              cands + [other], 0, False)
            if not ok:
                return
            if choice == other:
                choice, _ = QFileDialog.getOpenFileName(self, "Audio do JSON ACE-Step", str(Path(p).parent), AUDIO_FILTER)
                if not choice:
                    return
            self._new_from_audio(choice)
        elif Path(p).stem != self.audio.stem and QMessageBox.question(
                self, "ACE-Step", f"Nazwa JSON ({Path(p).name}) różni się od pliku muzycznego ({self.audio.name}). "
                                  "Użyć go mimo to?") != QMessageBox.Yes:
            return
        self._attach_ace(p)

    # ================================================================ running tasks
    def busy(self):
        return self.task is not None and self.task.isRunning()

    def _start(self, stage, kind, fn, params=None, label_pl=""):
        if self.busy():
            self.activity.setText("Trwa inne zadanie — poczekaj albo anuluj je.")
            return False
        if not self.orch:
            QMessageBox.information(self, "Brak projektu", "Najpierw wybierz muzykę.")
            return False
        self.problem.hide()
        self.orch._cancel = False
        self.orch.on_event = lambda ev: self._bridge_event(ev)
        st = self.orch.state
        # 1.0.4: the previous error of this stage is cleared here, in the GUI thread. The task thread's own
        # clear_error() raced with refresh_status() (state.reload() swaps the dict before the thread saves), so a
        # successful run kept showing the old error ("Storyboard — błąd" + red banner).
        st.clear_error(stage)
        t = st.enqueue(stage, kind, params or {}, dedupe=False)
        st.task_start(t["id"], label_pl=label_pl, started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        self.task_id = t["id"]
        self.task_stage = stage
        self.task_kind, self.task_params = kind, params or {}
        self.task_t0 = time.time()
        from src import logging_hub as LH
        LH.log("production", "INFO", f"Start zadania [{stage}/{kind}]: {label_pl or 'Pracuję…'}")
        self.task = TaskThread(kind, fn)
        self.task.bridge.event.connect(self._on_event)
        self.task.bridge.finished.connect(self._on_finished)
        self.task.bridge.failed.connect(self._on_failed)
        self._evbridge = self.task.bridge
        self.progress.setValue(0)
        self.eta.setText("")
        self.activity.setText(label_pl or "Pracuję…")
        self._set_running(True)
        self.task.start()
        self.refresh_status()
        return True

    def _bridge_event(self, ev):
        b = getattr(self, "_evbridge", None)
        if b is not None:
            b.event.emit(ev)

    def _on_event(self, ev):
        if ev.get("label_pl"):
            self.activity.setText(ev["label_pl"])
        pct = ev.get("percent")
        if pct is not None:
            self.progress.setValue(int(max(0, min(100, pct))))
            el = time.time() - (self.task_t0 or time.time())
            eta = ev.get("eta_s") or (el * (100 - pct) / pct if pct and pct > 2 else None)
            self.eta.setText(f"Pozostało ~{fmt_s(eta)}" if eta else f"Czas: {fmt_s(el)}")
        k = (ev.get("event") or {}).get("event")
        if k in ("image", "clip_done", "video", "done_clip") and time.time() - self.last_refresh > 2:
            self.last_refresh = time.time()
            self.refresh_page()
            self.refresh_status()

    def _finish_task(self, status, error=None):
        st = self.orch.state
        st.task_update(self.task_id, status=status, error=error, seconds=round(time.time() - (self.task_t0 or time.time()), 1))
        self._concept_inflight = None  # 1.0.17
        self._set_running(False)
        self.task = None
        self.refresh_all()

    def _on_finished(self, name, result):
        from src import logging_hub as LH
        status = "cancelled" if self.orch.cancelled() else "done"
        el = time.time() - (self.task_t0 or time.time())
        LH.log("production", "INFO" if status == "done" else "WARNING",
               f"Zakończono zadanie [{self.task_stage}/{name}]: status={status}, czas={el:.1f}s")
        sb_task = self.task_stage == "storyboard"
        if not sb_task:  # 1.0.4: the storyboard progress comes from the images that exist, never "task ended = 100 %"
            self.progress.setValue(100 if status == "done" else self.progress.value())
        self.eta.setText(f"Czas: {fmt_s(el)}")
        if status == "cancelled":
            self.activity.setText("Anulowano — ukończone elementy zostały zachowane.")
            self._sb_stop_auto = True  # a cancel is never undone by the automatic continuation
        self._finish_task(status)
        cb = getattr(self, "_after", None)
        self._after = None
        if cb and status == "done":
            cb(result)
        if status == "done" and not self.busy():
            # 1.0.3: rejections made during the task, then 1.0.4: images the dependency graph has unblocked
            QTimer.singleShot(0, lambda: self._drain_regen() or self._sb_continue(after_run=sb_task))

    def _on_failed(self, name, msg):
        from src import logging_hub as LH
        from src.error_classifier import classify_error
        info = classify_error(msg)
        LH.log("production", "ERROR", f"Zadanie [{self.task_stage}/{name}] przerwane błędem ({info['category']}): {msg}")
        self._finish_task("failed", info["summary_pl"])
        self.problem_text.setText(f"<b>Problem:</b> {info['summary_pl']}<br><b>Co zrobić:</b> {info['hint_pl']}")
        self.problem_no_ai.setVisible(bool(info.get("offer_no_ai_export")) and self.task_stage == "edit")
        self.problem.show()
        self._failed = (self.task_kind, self.task_params)
        self.activity.setText("Zadanie przerwane błędem.")

    def _retry_export_without_ai(self):
        self.problem.hide()
        self.problem_no_ai.hide()
        if hasattr(self, "ed_ai_up"):
            self.ed_ai_up.setChecked(False)
        self.run_edit(preview=False)

    def retry_failed_task(self):
        f = getattr(self, "_failed", None)
        self.problem.hide()
        if f:
            self._dispatch(*f)

    def _progress_mode(self, mode):
        """1.0.19: running | waiting | idle. A storyboard waiting for the user's decision must not look like a
        generation still in progress (the bar used to stand at 56 % with no hint that nothing was running)."""
        if getattr(self, "_pmode", None) == mode:
            return
        self._pmode = mode
        if mode == "waiting":
            self.progress.setFormat("Czeka na Ciebie · %p%")
            self.progress.setStyleSheet("QProgressBar::chunk {background:#c98a12;}")
            self.progress.setToolTip("Nic się nie generuje: kolejka czeka na Twoją decyzję (akceptację lub odrzucenie).")
        else:
            self.progress.setFormat("%p%")
            self.progress.setStyleSheet("")
            self.progress.setToolTip("")

    def _set_running(self, on):
        if on:
            self._progress_mode("running")
        self.cancel_btn.setEnabled(on)
        try:
            if getattr(self, "_concept_use_btn", None) is not None:
                self._concept_use_btn.setEnabled(not on)
        except RuntimeError:  # the button was rebuilt by a refresh
            self._concept_use_btn = None
        self.pause_btn.setEnabled(on and self.task_stage in ("storyboard", "shots"))
        self.pause_btn.setText("Pauza")
        for b in (self.btn_scenario, self.btn_regen, self.btn_edit_scn, self.btn_band, self.btn_accept_scn, self.btn_reselect_bank,
                  self.btn_recalc_lipsync, self.btn_accept_sb, self.btn_accept_sh, self.btn_export, self.auto_btn):
            b.setEnabled(not on)
        if hasattr(self, "scn_check"):
            self.btn_accept_scn.setEnabled(False)  # enabled only by the scenario check (after the task object is gone)
            self.btn_accept_sb.setEnabled(False)
            self.btn_accept_sh.setEnabled(False)
            if on and self.task_stage == "scenario":
                self.scn_check.setText("Trwa generowanie scenariusza…")
            if not on and STAGES[self.pages.currentIndex()] == "scenario":
                # 1.0.19: the scenario check (Director state + ClipBank dry-run match) only where it is shown — after
                # a storyboard task it repeated the whole bank match for a page nobody was looking at; the scenario
                # page runs the check itself when it is opened (_refresh_scenario)
                QTimer.singleShot(0, self._update_scenario_check)

    def cancel(self):
        if self.orch and self.busy():
            self.orch.cancel()
            self.activity.setText("Anulowanie… (bieżący element zostanie dokończony lub przerwany bezpiecznie)")

    def toggle_pause(self):
        if not (self.orch and self.busy()):
            return
        if self.pause_btn.text() == "Pauza":
            self.orch.pause()
            self.pause_btn.setText("Wznów")
            self.activity.setText("Wstrzymano — kolejka zatrzyma się po bieżącym elemencie.")
        else:
            self.orch.resume()
            self.pause_btn.setText("Pauza")

    def _tick(self):
        if self.busy() and self.task_t0 and not self.eta.text().startswith("Pozostało"):
            self.eta.setText(f"Czas: {fmt_s(time.time() - self.task_t0)}")

    # ================================================================ stage actions
    def _save_inputs(self):
        self.orch.set_inputs(**self._inputs())

    def run_scenario(self, regenerate=False, concept=None, extra_hints=None):
        if not self.orch:
            QMessageBox.information(self, "Brak muzyki", "Najpierw wybierz plik muzyczny.")
            return
        self._save_inputs()
        self.show_stage("scenario")
        self._start("scenario", "scenario", lambda: self.orch.run_scenario(regenerate=regenerate, concept=concept, extra_hints=extra_hints),
                    {"regenerate": regenerate, "concept": concept, "extra_hints": extra_hints}, "Generowanie scenariusza (analiza, tekst, reżyser)…")

    def repair_band(self, confirm=True, only_invalid=False):
        """1.0.5: regenerate only the band definitions and their dependent prompts (no new production)."""
        if not self.orch:
            return
        if self.cb_use_bank.isChecked() and self.cb_bank_band.currentData() != "auto":
            self.reselect_bank()
            return
        if self.orch.band_settings()["band_share"] <= 0:
            QMessageBox.information(self, "Zespół", "Udział ujęć zespołu wynosi 0 % — nie ma zespołu do poprawy.")
            return
        if confirm:
            info = self.orch.band_definitions() or {}
            probs = info.get("problems") or {}
            txt = ("Zostaną ponownie wygenerowane tylko definicje zespołu: muzycy, scena koncertowa, studio, instrumenty "
                   "oraz prompty ujęć zespołu.\n\nZostają bez zmian: fabuła i sceny, analiza muzyki, zaakceptowane "
                   "materiały fabularne i wcześniejsze wersje scenariusza. Scenariusz będzie wymagał ponownej akceptacji; "
                   "referencje zespołu (muzycy, scena, studio), które nie pasują do nowych definicji, wrócą do kolejki "
                   "storyboardu — także zaakceptowane; poprzednie wersje zostają w historii, nic nie jest usuwane.")
            if probs:
                txt += "\n\nWykryte błędy zespołu:\n• " + "\n• ".join(
                    f"{k}: {e}" for k, es in list(probs.items())[:6] for e in es[:2])
            if QMessageBox.question(self, "Popraw zespół", txt) != QMessageBox.Yes:
                return
        self._save_inputs()
        self.show_stage("scenario")
        self._start("scenario", "band_repair", lambda: self.orch.repair_band(only_invalid=only_invalid),
                    {"only_invalid": only_invalid}, "Poprawa definicji zespołu (bez fabuły i analizy muzyki)…")

    def reselect_bank(self, replacement=None):
        if not self.orch or self.busy():
            return
        self._save_inputs()
        self._start("scenario", "bank_reselect", lambda: self.orch.reselect_bank(replacement),
                    {"replacement": replacement}, "Dobieranie klipów z banku…")

    def show_bank_coverage(self, quiet_ok=False):
        """1.0.9: how many band shots the bank covers, how many need generation, which references are missing."""
        if not self.orch:
            return None
        try:
            rep = self.orch.bank_coverage()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Pokrycie ujęć zespołu", str(e))
            return None
        if not rep.get("enabled"):
            if not quiet_ok:
                QMessageBox.information(self, "Pokrycie ujęć zespołu", "Bank klipów nie jest używany w tym projekcie.")
            return rep
        if rep["ok"] and quiet_ok:
            return rep
        QMessageBox.information(self, "Pokrycie ujęć zespołu", self.orch.coverage_text(rep))
        return rep

    def rematch_missing_bank(self, ask=True, prefer_reuse=True, resume=True):
        if not self.orch or self.busy():
            return
        if ask:
            try:
                rep = self.orch.bank_coverage(prefer_reuse=False)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Uzupełnij brakujące ujęcia", str(e))
                return
            blocked = (rep.get("planned") or {}).get("blocked_clip_ids") or []
            if not blocked:
                QMessageBox.information(self, "Uzupełnij brakujące ujęcia", "Wszystkie ujęcia zespołu mają materiał.")
                return
            if rep.get("blocked") and not rep.get("repairable"):
                QMessageBox.warning(self, "Uzupełnij brakujące ujęcia", self.orch.coverage_text(rep)
                                    + "\n\nOtwórz Bank klipów → „Edytuj zespół”, aby dodać referencje.")
                return
            if rep.get("to_generate"):
                box = QMessageBox(self)
                box.setWindowTitle("Uzupełnij brakujące ujęcia")
                box.setText(f"Brakujące ujęcia zespołu: {len(blocked)}.\n\nZespół ma referencje do nowych ujęć. "
                            "Użyć ponownie klipów z banku (bez generowania, ponad limit udziału) czy wygenerować nowe "
                            "ujęcia z referencji zespołu?")
                reuse = box.addButton("Użyj klipów z banku", QMessageBox.AcceptRole)
                gen = box.addButton("Generuj z referencji", QMessageBox.ActionRole)
                box.addButton(QMessageBox.Cancel)
                box.exec()
                if box.clickedButton() not in (reuse, gen):
                    return
                prefer_reuse = box.clickedButton() is reuse
        self._save_inputs()
        self._start("scenario", "bank_rematch",
                    lambda: self.orch.rematch_missing_bank(prefer_reuse=prefer_reuse, resume=resume),
                    {"prefer_reuse": prefer_reuse, "resume": resume}, "Uzupełnianie brakujących ujęć zespołu…")

    def edit_scenario(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Edytuj scenariusz")
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel("Opisz, co zmienić w scenariuszu (reżyser wygeneruje poprawioną wersję):"))
        te = QPlainTextEdit()
        v.addWidget(te)
        adv = QPushButton("Edycja szczegółowa scen i ujęć (tryb zaawansowany → Reżyser)")
        adv.clicked.connect(lambda: (dlg.reject(), self.advanced_requested.emit("Reżyser")))
        v.addWidget(adv)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)
        dlg.resize(640, 360)
        if dlg.exec() == QDialog.Accepted and te.toPlainText().strip():
            self.run_scenario(regenerate=True, extra_hints=te.toPlainText().strip())

    def accept_scenario(self):
        # 1.0.9: the bank coverage of the band shots is shown BEFORE the scenario is accepted
        rep = None
        try:
            rep = self.orch.bank_coverage()
        except Exception:  # noqa: BLE001 — the acceptance check below reports real errors
            rep = None
        if rep and rep.get("enabled") and not rep.get("ok"):
            box = QMessageBox(self)
            box.setWindowTitle("Ujęcia zespołu bez materiału")
            box.setText(self.orch.coverage_text(rep))
            fix = box.addButton("Uzupełnij brakujące ujęcia", QMessageBox.AcceptRole) if rep.get("repairable") else None
            refs = box.addButton("Edytuj zespół (Bank klipów)", QMessageBox.ActionRole)
            box.addButton(QMessageBox.Cancel)
            box.exec()
            if fix is not None and box.clickedButton() is fix:
                self.rematch_missing_bank(ask=False)
            elif box.clickedButton() is refs:
                self.open_clip_bank()
            return
        if rep and rep.get("enabled") and (rep.get("over_cap") or rep.get("missing_reference_warnings")):
            if QMessageBox.question(self, "Pokrycie ujęć zespołu", self.orch.coverage_text(rep)
                                    + "\n\nZaakceptować scenariusz?") != QMessageBox.Yes:
                return
        try:
            self.orch.accept_scenario("manual")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Akceptacja", str(e))
            return
        self.refresh_all()
        self.run_storyboard()

    def run_storyboard(self, slots=None, retry_failed=False, force=False):
        if self.orch and not self._confirm_bank_zero():
            return
        self._sb_stop_auto = False
        if self.orch and slots is None and not retry_failed and not force:
            # 1.0.4: the session flag is saved here, in the GUI thread — set from the task thread it raced with
            # refresh_status() (state.reload() swaps the dict before the thread's save) and was lost
            self.orch.set_storyboard_auto(True)
        self.show_stage("storyboard")
        self._start("storyboard", "storyboard", lambda: self.orch.run_storyboard(slots=slots, retry_failed=retry_failed, force=force,
                                                                                  mode="manual"),
                    {"slots": slots, "retry_failed": retry_failed, "force": force}, "Generowanie storyboardu…")

    def _confirm_bank_zero(self) -> bool:
        """1.0.14: the bank is on but matched no clip — ask before the storyboard generates every band shot."""
        try:
            w = self.orch.bank_zero_match()
        except Exception:  # noqa: BLE001
            return True
        if not w or w["acknowledged"]:
            return True
        r = QMessageBox.warning(self, "Bank klipów — brak dopasowań",
                                w["message_pl"] + "\n\nCzy mimo to rozpocząć storyboard bez materiału z banku?",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r != QMessageBox.Yes:
            return False
        self.orch.acknowledge_bank_zero()
        return True

    def accept_storyboard(self):
        try:
            self.orch.accept_storyboard("manual")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Akceptacja storyboardu", str(e))
            return
        self.refresh_all()
        self.run_shots()

    def _release_players(self):
        """Windows keeps a file open while a QMediaPlayer has it as source (stop() is not enough): a running worker
        could not move / replace that clip or preview (WinError 5 / 32). Clear the sources across all windows/dialogs."""
        for pl in (self.sh_player, self.ed_player):
            pl.stop()
            pl.setSource(QUrl())
        # the advanced tabs (P5 "Wideo", P6 "Montaż", P7 panel) and modal CompareDialogs have their own players
        root = str(self.pdir.resolve()).lower() if self.pdir is not None else None
        widgets = list(QApplication.topLevelWidgets())
        if self.window() not in widgets:
            widgets.append(self.window())
        for w in widgets:
            for pl in w.findChildren(QMediaPlayer):
                src = pl.source().toLocalFile()
                if not root or (src and str(Path(src).resolve()).lower().startswith(root)):
                    pl.stop()
                    pl.setSource(QUrl())
        QApplication.processEvents()

    def run_shots(self, clips=None, retry_failed=False, force=False):
        self.show_stage("shots")
        self._release_players()  # after the page switch: show_stage() reselects the clip and reloads its preview
        self._start("shots", "shots", lambda: self.orch.run_shots(clips=clips, retry_failed=retry_failed, force=force),
                    {"clips": clips, "retry_failed": retry_failed, "force": force}, "Generowanie ujęć wideo…")

    def accept_shots(self):
        try:
            self.orch.accept_shots("manual")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Akceptacja ujęć", str(e))
            return
        self._offer_bank_save()
        self.refresh_all()
        self.show_stage("edit")

    def _project_bank_band(self):
        """The bank band of this project's plan (new footage is never saved to another band)."""
        try:
            bible = json.loads((Path(self.pdir) / "director" / "work" / "bible.json").read_text(encoding="utf-8"))
            bid = ((bible.get("data") or {}).get("band") or {}).get("bank_band_id")
        except Exception:  # noqa: BLE001
            bid = None
        cur = self.cb_bank_band.currentData() if hasattr(self, "cb_bank_band") else None
        return bid or (cur if cur and cur != "auto" else None)

    def _offer_bank_save(self):
        """1.0.9: after accepted new instrumental band clips, propose adding them to the band's ClipBank."""
        try:
            inp = self.orch.state.data.get("inputs") or {}
            if not (inp.get("use_clip_bank") and inp.get("clip_bank_propose_save", True)):
                return
            from src.clipbank import default_bank
            bank = default_bank()
            props = bank.propose_from_project(self.pdir)
            bid = self._project_bank_band()
            if not props or not bid or not bank.get_band(bid):
                return
        except Exception:  # noqa: BLE001 — an offer never blocks the acceptance
            return
        name = (bank.get_band(bid) or {}).get("name") or bid
        if QMessageBox.question(self, "Bank klipów", f"Zaakceptowano {len(props)} nowych instrumentalnych klipów zespołu.\n"
                                f"Zapisać je w Banku klipów zespołu „{name}”, aby użyć ich w kolejnych produkcjach?") \
                == QMessageBox.Yes:
            self._bank_save_proposed(band_id=bid, props=props)

    def edit_settings(self, preview=False):
        from src.postprocess import profiles as PF
        prof = PF.load().get(self.profile_combo.currentData() or "standard")
        ov = {"resolution": self.ed_res.currentData(), "fps": self.ed_fps.currentData(),
              "codec": self.ed_codec.currentData(), "container": self.ed_container.currentText(),
              "quality": self.ed_quality.currentData()}
        ov["upscaler"] = (prof.get("upscaler") if (prof.get("upscaler") or {}).get("kind") not in (None, "lanczos")
                          else {"kind": "vsr", "quality": "HIGH"}) if self.ed_ai_up.isChecked() else {"kind": "lanczos"}
        ov["interpolator"] = ((prof.get("interpolator") if (prof.get("interpolator") or {}).get("kind") not in (None, "none")
                               else prof.get("interpolator_optional") or {"kind": "vfg", "mode": "MEDIUM"})
                              if self.ed_ai_interp.isChecked() else {"kind": "none"})
        if self.orch:  # 1.0.1: project format (16:9 / 9:16); preview at 720p (480p when exporting 480p)
            prod = self.orch.production_settings(ov, preview=preview)
        else:
            prod = PF.to_settings(prof, ov)
        return {"mode": "script", "intensity": self.ed_intensity.value() / 100.0, "subtitles": self.ed_subs.isChecked(),
                "show_lyrics": False, "transitions": False, "production": prod}

    def _save_edit_settings(self):
        ui = {"intensity": self.ed_intensity.value(), "resolution": self.ed_res.currentData(),
              "fps": self.ed_fps.currentData(), "ai_up": self.ed_ai_up.isChecked(),
              "ai_interp": self.ed_ai_interp.isChecked(), "subs": self.ed_subs.isChecked(),
              "codec": self.ed_codec.currentData(), "container": self.ed_container.currentText(),
              "quality": self.ed_quality.currentData()}
        self.orch.state.update(lambda d: d.update(x_edit_ui=ui))

    def _load_edit_settings(self):
        u = self.orch.state.data.get("x_edit_ui") if self.orch else None
        if not u:
            return
        self._loading_edit = True
        try:
            self.ed_intensity.setValue(int(u.get("intensity", 50)))
            self.ed_res.setCurrentIndex(max(0, self.ed_res.findData(u.get("resolution"))))
            self.ed_fps.setCurrentIndex(max(0, self.ed_fps.findData(u.get("fps"))))
            self.ed_ai_up.setChecked(bool(u.get("ai_up", True)))
            self.ed_ai_interp.setChecked(bool(u.get("ai_interp")))
            self.ed_subs.setChecked(bool(u.get("subs", True)))
            self.ed_codec.setCurrentIndex(max(0, self.ed_codec.findData(u.get("codec"))))
            self.ed_container.setCurrentText(u.get("container", "mp4"))
            self.ed_quality.setCurrentIndex(max(0, self.ed_quality.findData(u.get("quality"))))
        finally:
            self._loading_edit = False

    def run_edit(self, preview=False, **_):
        if not self.orch:
            return
        self._save_edit_settings()
        es = self.edit_settings(preview)
        self.show_stage("edit")
        self._release_players()
        self._after = (lambda rec: self._play_file(rec["path"])) if preview else (lambda rec: self._show_export(rec))
        self._start("edit", "edit", lambda: self.orch.run_edit(es, preview=preview), {"preview": preview},
                    "Przeliczanie montażu i podgląd…" if preview else "Eksport teledysku…")

    def run_all_auto(self):
        if not self.orch:
            QMessageBox.information(self, "Brak muzyki", "Najpierw wybierz plik muzyczny.")
            return
        self._save_inputs()
        self._save_edit_settings()
        es = self.edit_settings(False)
        self._release_players()
        self._after = lambda rec: self._show_export(rec) if isinstance(rec, dict) else None
        self._start("edit", "auto", lambda: self.orch.run_auto("auto", es), {}, "Tryb automatyczny: wszystkie etapy…")

    def _update_recalc_lipsync_enabled(self):
        """1.0.14: the button is active only once P1, P2 (lyrics) and the scenario of THIS project exist."""
        rd = {"ready": False, "missing_pl": ["otwarty projekt"]}
        if getattr(self, "orch", None):
            try:
                rd = self.orch.lipsync_recalc_readiness()
            except Exception as e:  # noqa: BLE001
                rd = {"ready": False, "missing_pl": [str(e)]}
        btn = getattr(self, "btn_recalc_lipsync", None)
        if btn is not None:
            btn.setEnabled(bool(rd["ready"]) and not self.busy())
            btn.setToolTip(self._recalc_tip if rd["ready"] else "Najpierw ukończ: " + ", ".join(rd["missing_pl"]))
        act = getattr(self, "act_recalc_lipsync", None)
        if act is not None:
            act.setEnabled(bool(rd["ready"]))
        return rd

    def recalc_lipsync_project(self):
        """1.0.13 §7: Update Lip-Sync vocal shots in an existing project without restarting from scratch."""
        if not self.orch or self.busy():
            return
        rd = self._update_recalc_lipsync_enabled()
        if not rd["ready"]:
            QMessageBox.information(self, "Przelicz ujęcia Lip-Sync",
                                    "Przeliczenie ujęć Lip-Sync wymaga ukończenia: " + ", ".join(rd["missing_pl"]) + ".")
            return
        if QMessageBox.question(
            self, "Przelicz ujęcia Lip-Sync",
            "Śpiewające ujęcia tego projektu zostaną wygenerowane w LTX-2.5 A2V; wcześniejsze wyniki MuseTalk bez "
            "weryfikacji zostaną oznaczone do ponownej oceny.\n\nAnaliza, tekst, scenariusz, klipy fabularne i "
            "instrumentalne oraz poprzednie wersje filmów zostaną zachowane. Kontynuować?",
        ) != QMessageBox.Yes:
            return
        if not self.lipsync_enabled.isChecked():
            self.lipsync_enabled.setChecked(True)
        if self.band_share.value() <= 0:
            self.band_share.setValue(50.0)
        self._save_inputs()
        self._release_players()
        self._after = lambda _res: self.refresh_all()
        self._start(
            "shots",
            "lipsync_recalc",
            lambda: self.orch.recalculate_lipsync(run_generation=True),
            {},
            "Przeliczanie ujęć Lip-Sync (zachowanie P1/P2, fabuły i banku)…",
        )

    # ================================================================ views / refresh
    def show_stage(self, key):
        for k, b in self.stage_buttons.items():
            b.setChecked(k == key)
        self.pages.setCurrentIndex(STAGES.index(key))
        if self.pdir:
            PRJ.save_ui_state(stage=key, last_project=str(self.pdir), last_audio=str(self.audio))
        self.refresh_page()

    def refresh_all(self):
        if self.orch and not self._fmt_loading:
            self._load_format()  # the advanced Director tab may have changed the format: both views show the same
        self.refresh_status()
        self.refresh_page()

    def refresh_status(self):
        if not self.orch:
            return
        self.orch.state.reload()
        self._update_recalc_lipsync_enabled()
        summ = self.orch.state.summary()
        for k, b in self.stage_buttons.items():
            b.set_status(summ[k])
        err = self.orch.state.data.get("errors") or {}
        cur = STAGES[self.pages.currentIndex()]
        if err.get(cur) and not self.busy():
            e = err[cur]
            self.problem_text.setText(f"<b>Problem:</b> {e.get('message_pl')}<br><b>Co zrobić:</b> {e.get('hint_pl') or 'Ponów.'}")
            self.problem.show()
            self._failed = (cur, {})

    def refresh_page(self):
        if not self.orch:
            return
        k = STAGES[self.pages.currentIndex()]
        try:
            {"scenario": self._refresh_scenario, "storyboard": self._refresh_storyboard,
             "shots": self._refresh_shots, "edit": self._refresh_edit}[k]()
        except Exception as e:  # noqa: BLE001
            self.activity.setText(f"Odświeżanie widoku: {e}")

    # ---------------------------------------------------------------- stage 1 view
    def _refresh_scenario(self):
        if hasattr(self, "vocal_panel"):
            self.vocal_panel.load_project(getattr(self, "pdir", None))
        sv = self.orch.scenario_summary()
        self.btn_reselect_bank.setEnabled(bool(sv) and not self.busy())
        while self.concept_layout.count():
            it = self.concept_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self._update_scenario_check()
        if not sv:
            self.scenario_view.setHtml("<p style='color:#9fb3c8'>Wybierz muzykę, opcjonalnie wklej tekst i styl, "
                                       "a następnie kliknij <b>Generuj scenariusz</b>.</p>")
            self.concept_box.hide()
            return
        self.concept_box.show()
        # 1.0.17: which radio is checked — in this order: the concept being generated right now, the user's pending
        # (not yet applied) click, the Director's saved choice (state.json), the last export. A refresh (e.g. every
        # event of a running storyboard task) never resets the user's click to the previous / automatic concept.
        sel = sv.get("selection") or {}
        saved = sel.get("index") if sel.get("index") is not None else sv.get("chosen_concept")
        key = (str(getattr(self, "pdir", "")), tuple(c.get("id") for c in sv["concepts"]))
        if getattr(self, "_concept_key", None) != key:
            self._concept_key, self._concept_pending = key, None
        inflight = getattr(self, "_concept_inflight", None) if self.busy() else None
        pending = getattr(self, "_concept_pending", None)
        if pending is not None and pending == saved and pending == sv.get("chosen_concept") and not self.busy():
            pending = self._concept_pending = None  # applied and exported
        checked = next((x for x in (inflight, pending, saved) if x is not None), None)
        self._concept_radios = []
        from PySide6.QtWidgets import QButtonGroup
        self._concept_group = QButtonGroup(self.concept_box)  # radios sit in separate cards: exclusive only in a group
        self._concept_cards = []
        from src.director import literalism as LIT
        has_lyrics = bool(sv.get("has_lyrics", True))
        for i, c in enumerate(sv["concepts"]):
            box = QFrame()
            box.setObjectName("conceptcard")
            box.setMinimumWidth(160)
            box.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            bl = QVBoxLayout(box)
            # 1.0.2 + 1.0.14: numbered literalism labels when song has lyrics ("1. Dosłowny — 100%", ...)
            if has_lyrics:
                spec = LIT.concept_spec(c, {"lyrics": {"has_text": True}}, index=i)
                card_title = spec["numbered_label_pl"]
            else:
                card_title = f"Koncepcja {i + 1}"
            tag = (" (generowanie…)" if i == inflight else " (wybrana)" if i == saved and saved == sv.get("chosen_concept")
                   else " (wybrana — scenariusz nieprzebudowany)" if i == saved else "")
            r = QRadioButton(card_title + tag)
            r.setObjectName(f"concept_radio_{i}")
            r.setChecked(i == checked)
            r.setStyleSheet("QRadioButton {font-weight:600;} QRadioButton::indicator {width:14px;height:14px;"
                            "border:2px solid #9fb3c8;border-radius:9px;background:#20232b;}"
                            "QRadioButton::indicator:checked {background:#4ea1ff;border-color:#4ea1ff;}")
            self._concept_group.addButton(r, i)
            r.toggled.connect(self._paint_concepts)
            r.clicked.connect(lambda _=False, i=i: self._concept_clicked(i))
            self._concept_cards.append(box)
            self._concept_radios.append(r)
            bl.addWidget(r)
            t = wrap_label(f"<b>{c.get('title_pl') or c.get('id')}</b>")
            bl.addWidget(t)
            d = wrap_label(c.get("description_pl") or "", muted=True)
            d.setToolTip(c.get("description_pl") or "")
            bl.addWidget(d)
            bl.addStretch(1)
            self.concept_layout.addWidget(box, 1)
        self._paint_concepts()
        use = QPushButton("Użyj\nzaznaczonej")
        use.setToolTip("Ponownie zbuduje scenariusz od wybranej koncepcji (bez ponownej analizy muzyki i interpretacji).")
        use.setObjectName("concept_use_button")
        use.setToolTip("Ponownie zbuduje scenariusz od wybranej koncepcji (bez ponownej analizy muzyki, tekstu i generowania "
                       "koncepcji): Visual Bible, historia, plan ujęć i prompty.")
        use.setEnabled(not self.busy())
        use.clicked.connect(self._use_concept)
        self._concept_use_btn = use
        self.concept_layout.addWidget(use, 0, Qt.AlignVCenter)
        it = sv["interpretation"]
        stt, est = sv["statistics"], sv["estimate"]
        h = [f"<h3>{sv.get('logline_pl') or ''}</h3>"]
        if sv.get("synopsis_pl"):
            h.append(f"<p>{sv['synopsis_pl']}</p>")
        h.append(f"<h4>Interpretacja</h4><p>{it.get('main_theme_pl', '')}</p><p><i>{it.get('message_pl', '')}</i></p>")
        lit = sv.get("literalism") or {}
        if lit and (lit.get("narrative_shots_total") or 0) > 0:
            ex_html = "".join(
                f"<li><code>{ex.get('shot_id')}</code> ({ex.get('start', 0):.1f}–{ex.get('end', 0):.1f} s) "
                f"[<b>{ex.get('interpretation_type')}</b>]: "
                + (f"<i>„{ex['lyric_excerpt'][:90]}”</i> → " if ex.get("lyric_excerpt") else "")
                + f"{(ex.get('visual_description') or '')[:140]} "
                f"<span style='color:#9fb3c8'>({(ex.get('interpretation_reason') or '')[:110]})</span></li>"
                for ex in (lit.get("examples") or [])[:5]
            )
            h.append(
                "<h4>Dosłowność scenariusza względem tekstu</h4>"
                f"<p>Poziom: <b>{lit.get('label_pl') or '—'}</b>"
                + (f" (cel {lit.get('target_literal_pct')} %)" if lit.get("target_literal_pct") is not None else "")
                + f"<br>Ujęcia dosłowne: <b>{lit.get('literal_shots', 0)}</b> · "
                  f"Ujęcia interpretacyjne: <b>{lit.get('interpretive_shots', 0)}</b> · "
                  f"Rzeczywisty procent dosłowności: <b>{lit.get('achieved_literal_pct', 0):.1f} %</b> "
                  f"(czasowo: <b>{lit.get('achieved_time_share_pct', 0):.1f} %</b> z {lit.get('narrative_seconds_total', 0):.1f} s ujęć fabularnych)"
                + (f"<br><span style='color:#ffcf6b'>Skorygowano {lit['adjusted_from_literal']} ujęć z brakującym pokryciem tekstu na interpretacyjne.</span>"
                   if lit.get("adjusted_from_literal") else "")
                + "</p>"
                + (f"<ul>{ex_html}</ul>" if ex_html else "")
            )
        story_chars = [c for c in sv["characters"] if not c.get("performer")]
        band = [c for c in sv["characters"] if c.get("performer")]
        if story_chars:
            h.append("<h4>Postacie fabularne</h4><ul>" + "".join(
                f"<li><b>{c.get('name_pl')}</b> ({c.get('age_range', '')})</li>" for c in story_chars) + "</ul>")
        bp = self.orch.band_plan()
        bank = bp.get("clip_bank") or {}
        if bank.get("enabled"):
            br = self.orch.band_report()
            h.append(f"<h4>Bank klipów</h4><p>Klipy z banku: <b>{len(bank.get('matched_bank_clip_ids') or [])}</b>"
                     f" · miejsca w planie: {bank.get('matched', 0)} · nowe klipy AI: <b>{est['new_ai']}</b>"
                     f" · ujęcia fabularne: <b>{br.get('montage_shots', {}).get('narrative', 0)}</b><br>"
                     f"Udział w osi czasu: <b>{100 * bank.get('timeline_share', 0):.1f}%</b>"
                     f" · udział w występie: {100 * bank.get('bank_share_planned', 0):.1f}%"
                     f" · szacowana oszczędność: <b>{fmt_s(est['bank_seconds_saved'])}</b></p>")
            if bank.get("unavailable"):
                h.append(f"<p>Ujęcia zespołu bez źródła: {bank['unavailable']}.")
                if bank.get("generate_missing"):
                    h.append(" Definicja zespołu w banku wymaga uzupełnienia.")
                h.append("</p>")
            if bank.get("reason_pl"):
                h.append(f"<p>{bank['reason_pl']}</p>")
        if band or bp:
            stt = bp.get("stats") or {}
            pl, tg = stt.get("planned") or {}, stt.get("target") or {}
            h.append(self._band_sections_html(sv))
            br = self.orch.band_report()
            if br:  # 1.0.4: set vs planned, seconds, unique AI clips vs montage shots, spread, clip limit
                h.append("<table cellspacing=0 cellpadding=3 border=1><tr><th></th><th>Zadane</th><th>Zaplanowane</th>"
                         "<th>Czas [s]</th><th>Unikalne klipy AI</th><th>Ujęcia montażowe</th></tr>"
                         + "".join(f"<tr><td>{KIND_PL[k]}</td><td>{100 * tg.get(k, 0):.0f} %</td>"
                                   f"<td><b>{100 * br['planned_share'][k]:.1f} %</b></td><td>{br['seconds'][k]:.1f}</td>"
                                   f"<td>{br['unique_clips'][k]}</td><td>{br['montage_shots'][k]}</td></tr>" for k in KIND_PL)
                         + f"<tr><td><b>Zespół razem</b></td><td>{100 * br['target']['band_share']:.0f} %</td>"
                           f"<td><b>{100 * br['planned_band_share']:.1f} %</b></td><td></td>"
                           f"<td>{br['unique_clips_total']} / limit {br['max_clips']}</td><td>{br['montage_shots_total']}</td></tr>"
                           "</table>")
                h.append("<p>Rozmieszczenie zespołu w utworze (początek / środek / koniec): "
                         + " / ".join(f"{100 * x:.0f} %" for x in br["band_by_third"])
                         + (" · ✓ w tolerancji ±5 pkt" if br["within_tolerance"] else "")
                         + ("" if br["clip_limit_ok"] else " · <b style='color:#ff8a80'>przekroczony limit klipów AI</b>") + "</p>")
                if br.get("conflict_pl"):
                    h.append(f"<p style='color:#ffcf6b'><b>Konflikt z budżetem:</b> {br['conflict_pl']}</p>")
                h.append("<p style='color:#9fb3c8'>Unikalne klipy AI to materiał do wygenerowania; ujęcia montażowe to ich "
                         "fragmenty na osi czasu (jeden klip może być użyty w wielu ujęciach).</p>")
            elif stt:
                h.append("<p>Udział czasu ekranowego — cel / plan: " + " · ".join(
                    f"{KIND_PL[k]} {100 * tg.get(k, 0):.0f} % / <b>{100 * pl.get(k, 0):.1f} %</b>" for k in KIND_PL)
                    + (" ✓" if stt.get("within_tolerance") else " (poza tolerancją)") + "</p>")
            bud = bp.get("budget") or {}
            if bud:
                h.append(f"<p style='color:#9fb3c8'>Budżet klipów: {bud.get('max_clips')} wspólny — fabuła {bud.get('narrative')}, "
                         f"zespół {bud.get('performance')} (ujęcia zespołu wykorzystują różne fragmenty tych samych klipów).</p>")
            if bp.get("lipsync_note_pl"):
                h.append(f"<p style='color:#9fb3c8'>{bp['lipsync_note_pl']}</p>")
            # 1.0.13 §6: Explicit pre-acceptance Lip-Sync planning summary & 0-operations warning
            ls_alloc = ((bp.get("allocation") or {}).get("lipsync")) or {}
            ls_st = bp.get("settings") or self.orch.band_settings()
            ls_on = bool(ls_alloc.get("enabled", ls_st.get("lipsync_enabled")))
            ls_eng = ls_alloc.get("engine") or ls_st.get("lipsync_engine") or "ltx_a2v"
            ls_eng_pl = "MuseTalk 1.5 (eksperymentalny)" if ls_eng == "musetalk_exp" else "LTX-2.5 A2V"
            ls_share_tgt = float(ls_alloc.get("vocal_share_target", ls_st.get("lipsync_vocal_share", 0.0)) or 0.0)
            ls_active_voc = float(ls_alloc.get("band_vocal_seconds") or ls_alloc.get("active_vocal_band_seconds") or 0.0)
            ls_song_voc = float(ls_alloc.get("song_active_vocal_seconds") or ls_active_voc)
            ls_planned_s = float(ls_alloc.get("planned_singing_seconds") or 0.0)
            ls_cnt = int(ls_alloc.get("lipsync_clips_count") or 0)
            ls_bank_base = int(bank.get("lipsync_from_bank_base") or 0)
            ls_new_ltx = int(bank.get("lipsync_to_generate_ltx") if "lipsync_to_generate_ltx" in bank else max(0, ls_cnt - ls_bank_base))
            h.append(
                "<h4>Synchronizacja śpiewu (Lip-Sync, P5.5)</h4>"
                f"<p>Status: <b>{'Aktywny' if ls_on else 'Wyłączony'}</b> · "
                f"Silnik: <b>{ls_eng_pl}</b><br>"
                f"Czas aktywnego wokalu (utwór / ujęcia zespołu): <b>{ls_song_voc:.1f} s / {ls_active_voc:.1f} s</b> · "
                f"Zadany udział ujęć śpiewających: <b>{100 * ls_share_tgt:.0f} %</b> · "
                f"Faktycznie zaplanowany czas śpiewu: <b>{ls_planned_s:.1f} s</b><br>"
                f"Klipów wymagających Lip-Sync: <b>{ls_cnt}</b> · "
                f"Bazowe klipy wokalisty z banku (lipsync_base): <b>{ls_bank_base}</b> · "
                f"Nowe bazowe klipy LTX: <b>{ls_new_ltx}</b></p>"
            )
            if ls_on and ls_share_tgt > 0 and (ls_song_voc > 0.2 or ls_active_voc > 0.2) and ls_cnt == 0:
                reason = (
                    ls_alloc.get("zero_reason_pl")
                    or "Brak kwalifikujących się ujęć zespołu pokrywających aktywny wokal lub brak referencji wokalisty."
                )
                h.append(
                    f"<p style='color:#ffcf6b;background:#3a2a14;padding:6px;border-radius:4px;'>"
                    f"<b>Ostrzeżenie Lip-Sync:</b> Lip-Sync jest aktywny (udział {100 * ls_share_tgt:.0f} %), "
                    f"w utworze występuje aktywny wokal ({ls_song_voc:.1f} s), ale zaplanowano <b>0 operacji Lip-Sync</b>.<br>"
                    f"Przyczyna: {reason}</p>"
                )
        rep_ = self.orch.clip_repetition()
        if rep_:
            h.append(self._repetition_html(rep_))
        story_locs = [x for x in sv["locations"] if not x.get("performance_venue")]
        if story_locs:
            h.append("<h4>Lokalizacje fabularne</h4><ul>" + "".join(f"<li>{x.get('name_pl')}</li>" for x in story_locs) + "</ul>")
        h.append("<h4>Sceny</h4><ol>")
        for s in sv["scenes"]:
            h.append(f"<li><b>{s.get('title_pl')}</b> <span style='color:#9fb3c8'>({float(s.get('start') or 0):.1f}–"
                     f"{float(s.get('end') or 0):.1f} s, {s.get('emotion_pl', '')})</span><br>{s.get('action_pl', '')}</li>")
        h.append("</ol>")
        h.append(f"<h4>Produkcja</h4><p>Ujęcia w montażu: <b>{stt.get('shots', est.get('shots'))}</b> · klipy do wygenerowania: "
                 f"<b>{est.get('clips')}</b> (w tym proceduralne: {est.get('procedural_clips')}) · obrazy: ~{est.get('images')}<br>"
                 f"Szacowany czas produkcji (storyboard + ujęcia + montaż + eksport): <b>{fmt_s(est.get('total_seconds'))}</b> "
                 f"<span style='color:#9fb3c8'>({est.get('basis_pl')})</span></p>")
        self.scenario_view.setHtml("".join(h))

    def _band_sections_html(self, sv):
        """1.0.5: musicians, concert stage, studio and instruments — independent of the story — and the band check of
        the current scenario (what „Popraw zespół” would fix)."""
        info = self.orch.band_definitions() or {}
        sec = info.get("sections") or {}
        mus = sec.get("musicians") or [c for c in sv["characters"] if c.get("performer")]
        ins = {i.get("member_id"): i for i in sec.get("instruments") or []}
        h = ["<h4>Muzycy</h4><ul>"]
        for c in mus:
            i = ins.get(c.get("id"))
            role = PERF_ROLE_PL.get(c.get("band_role"), c.get("band_role") or "")
            h.append(f"<li><b>{c.get('name_pl')}</b>" + (f" — {role}" if role and role != c.get("name_pl") else "")
                     + (f" · instrument: {i.get('name_pl')}" if i else "") + "</li>")
        h.append("</ul>")
        for key, title in (("concert_stage", "Scena koncertowa"), ("studio", "Studio nagraniowe")):
            v = sec.get(key)
            if v:
                h.append(f"<p><b>{title}:</b> {v.get('name_pl') or v.get('id')} "
                         f"<span style='color:#9fb3c8'>({(v.get('architecture_en') or '')[:90]})</span></p>")
        if not ins and mus:
            h.append("<p><b>Instrumenty:</b> <span style='color:#ffcf6b'>brak definicji</span></p>")
        probs = info.get("problems") or {}
        if probs:
            h.append("<p style='color:#ff8a80'><b>Kontrola zespołu — błędy:</b><br>" + "<br>".join(
                f"• {k}: {e}".replace("<", "&lt;") for k, es in probs.items() for e in es[:3])
                + "<br>Kliknij <b>Popraw zespół</b> — fabuła, analiza muzyki i zaakceptowane materiały fabularne zostaną "
                  "zachowane.</p>")
        elif mus:
            h.append("<p style='color:#5fd38d'>Kontrola zespołu: muzycy, instrumenty, scena i studio poprawne "
                     "(niezależne od fabuły).</p>")
        return "".join(h)

    def _repetition_html(self, rep):
        """1.0.5: predicted repetition of the material — never raises the budget by itself."""
        rows = rep.get("by_kind") or {}
        names = (("narrative", "Fabuła"), ("performance_concert", "Koncert"), ("performance_studio", "Studio"), ("all", "Razem"))
        h = ["<h4>Powtarzalność materiału</h4><table cellspacing=0 cellpadding=3 border=1><tr><th></th><th>Unikalne klipy</th>"
             "<th>Ujęcia montażowe</th><th>Śr. wykorzystań klipu</th><th>Maks. powtórzeń klipu</th><th>Rekomendowany budżet</th></tr>"]
        for k, n in names:
            r = rows.get(k) or {}
            if k != "all" and not r.get("unique_clips"):
                continue
            warn = r.get("max_uses", 0) >= rep.get("repeat_warn", 5)
            mx = f"{r.get('max_uses', 0)}" + (f" ({r['max_clip']})" if r.get("max_clip") else "")
            if warn:
                mx = f"<b style='color:#ffcf6b'>{mx}</b>"
            h.append(f"<tr><td>{'<b>' + n + '</b>' if k == 'all' else n}</td><td>{r.get('unique_clips', 0)}</td>"
                     f"<td>{r.get('montage_shots', 0)}</td><td>{r.get('avg_uses', 0):.1f}</td><td>{mx}</td>"
                     f"<td>{r.get('recommended_clips', 0)}</td></tr>")
        h.append("</table>")
        for w in rep.get("warnings_pl") or []:
            h.append(f"<p style='color:#ffcf6b'>⚠ {w}</p>")
        if rep.get("recommendation_pl"):
            h.append(f"<p style='color:#ffcf6b'>{rep['recommendation_pl']}</p>")
        elif not rep.get("low_variety"):
            h.append("<p style='color:#9fb3c8'>Materiał wystarczająco zróżnicowany — żaden klip nie powtarza się często.</p>")
        return "".join(h)

    def _paint_concepts(self, *_):
        for box, r in zip(getattr(self, "_concept_cards", []), getattr(self, "_concept_radios", [])):
            box.setStyleSheet("QFrame#conceptcard {background:%s;border-radius:6px;border:2px solid %s;}"
                              % (("#243247", "#4ea1ff") if r.isChecked() else ("#20232b", "#20232b")))

    def _update_scenario_check(self):
        """1.0.2: "Akceptuj i generuj storyboard" is active only for a complete, valid scenario."""
        if not self.orch:
            self.btn_accept_scn.setEnabled(False)
            self.scn_check.setText("")
            return
        if self.busy():
            self.btn_accept_scn.setEnabled(False)
            return
        try:
            chk = self.orch.scenario_check()
        except Exception as e:  # noqa: BLE001
            chk = {"ok": False, "errors": [str(e)], "scenes": 0, "shots": 0, "clips": 0}
        accepted = bool(self.orch.state.gate("scenario").get("accepted"))
        counts = f"Sceny: <b>{chk['scenes']}</b> · ujęcia: <b>{chk['shots']}</b> · klipy: <b>{chk['clips']}</b>"
        if chk.get("segments_source") == "fallback":
            counts += (" · <span style='color:#e0b050'>segmenty muzyki: podział zastępczy (analiza nie wykryła "
                       "sekcji utworu)</span>")
        no_scn = not (chk.get("stages") or {}) or all(v in ("pending", None) for v in (chk.get("stages") or {}).values())
        if accepted:
            self.scn_check.setText(counts + " · <span style='color:#5fd38d'>scenariusz zaakceptowany</span>")
        elif chk["ok"]:
            self.scn_check.setText(counts + " · <span style='color:#5fd38d'>scenariusz kompletny — można zaakceptować</span>")
        elif no_scn:
            self.scn_check.setText("")
        else:
            errs = chk.get("errors") or []
            self.scn_check.setText(counts + "<br><span style='color:#ff8a80'>Nie można zaakceptować: "
                                   + "; ".join(e.replace("<", "&lt;") for e in errs[:3])
                                   + (f" (+{len(errs) - 3})" if len(errs) > 3 else "")
                                   + "</span> — kliknij <b>Generuj scenariusz</b>, aby dokończyć tylko wadliwy etap.")
        self.btn_accept_scn.setEnabled(bool(chk["ok"]) and not accepted)
        self.btn_accept_scn.setToolTip("" if chk["ok"] else "Scenariusz musi zawierać poprawne sceny, ujęcia i klipy.")

    def _concept_clicked(self, i):
        self._concept_pending = int(i)

    def _use_concept(self):
        """1.0.17: the checked radio (index 0 = C1 „Dosłowny — 100%” is a valid choice) is applied as a MANUAL choice."""
        grp = getattr(self, "_concept_group", None)
        i = grp.checkedId() if grp is not None else -1
        if i < 0:
            i = getattr(self, "_concept_pending", None)
        if i is None or i < 0:
            QMessageBox.information(self, "Koncepcja", "Zaznacz koncepcję, której chcesz użyć.")
            return
        if self.busy():
            self.activity.setText("Trwa inne zadanie — zaznaczenie zostaje zachowane; kliknij „Użyj zaznaczonej” po jego zakończeniu.")
            return
        from src import logging_hub as LH
        items = (self.orch.scenario_summary() or {}).get("concepts") or [] if self.orch else []
        c = items[i] if 0 <= i < len(items) else {}
        LH.log("production", "INFO", f"GUI: „Użyj zaznaczonej” → koncepcja {c.get('id') or f'C{i + 1}'} (indeks {i}) "
                                     f"„{c.get('title_pl')}”, dosłowność={c.get('target_literal_pct')}%")
        self._concept_pending = i
        self._concept_inflight = i
        self.run_scenario(concept=i)

    # ---------------------------------------------------------------- stage 2 view
    def _refresh_storyboard(self):
        """1.0.4: statuses from the dependency graph (with the concrete reason of every block), references and frames
        in separate sections with their own counters, progress that is never 100 % while required images are missing."""
        st = self.orch.state
        items = {i["slot"]: i for i in st.storyboard_items()}
        ov = self.orch.storyboard_overview()
        self._sb_ov = ov
        tl = {cid: (a, sid) for a, b, cid, sid in reversed(self.orch.storyboard_timeline())}
        refs_old = {r["slot"]: r for r in st.reference_items()}
        # ---- references
        cur = self._sb_cur_in(self.sb_ref_gallery)
        keep = self._keep_scroll(self.sb_ref_gallery)
        self.sb_ref_gallery.clear()
        for k in ov["reference_order"]:
            g = ov["items"][k]
            txt = f"{g['label_pl']}\n{g['status_pl']}" + (" (wstępnie użyta)" if g.get("provisional") else "")
            if g["reason_pl"] and g["status"] not in ("waiting_acceptance",):
                txt += f"\n{g['reason_pl']}"
            self._add_item(self.sb_ref_gallery, g.get("path"), txt,
                           {**refs_old.get(k, {}), **g, "slot": k, "ref": True, "status": _sb_legacy(g)}, _sb_legacy(g))
        self._reselect(self.sb_ref_gallery, cur, "slot")
        keep()
        # ---- storyboard frames in montage order
        kinds = self.orch.clip_kinds()
        flt = self.sb_filter.currentData()
        self.sb_filter.setVisible(any(k != "narrative" for k in kinds.values()))
        cur = self._sb_cur_in(self.sb_gallery)
        keep = self._keep_scroll(self.sb_gallery)
        self.sb_gallery.clear()
        frames = list(items.values())
        for n, it in enumerate(frames, 1):
            a, sid = tl.get(it["clip_id"], (0.0, ""))
            kind = kinds.get(it["clip_id"], "narrative")
            if not self._kind_ok(flt, kind):
                continue
            g = ov["items"].get(it["slot"]) or {}
            status_txt = g.get("status_pl") or ITEM_PL.get(it["status"], it["status"])
            if it.get("bank_clip_id"):
                status_txt = ("BANK — Google Flow" if it.get("bank_origin") == "Veo" else "BANK") + f" · {status_txt}"
            if g.get("reason_pl") and g.get("status") not in ("ready",):
                status_txt += f"\n{g['reason_pl']}"
            self._add_item(self.sb_gallery, it.get("path"), f"#{n} · {it['clip_id']} · {KIND_PL[kind]} · {int(a // 60)}:{a % 60:04.1f}\n"
                                                            f"{status_txt}", {**it, "shot_kind": kind, "graph": g}, it["status"])
        self._reselect(self.sb_gallery, cur, "slot")
        keep()
        # ---- counters, progress, required action
        rc, fc = ov["references"], ov["frames"]
        self.sb_tabs.setTabText(0, f"Referencje — zaakceptowane {rc['accepted']}/{rc['total']}")
        self.sb_tabs.setTabText(1, f"Storyboard — gotowe {fc['generated']}/{fc['total']}, zaakceptowane {fc['accepted']}/{fc['total']}")
        cnt = {s: sum(1 for i in frames if i["status"] == s) for s in ITEM_PL}
        line = (f"<b>Referencje:</b> wygenerowane {rc['generated']}/{rc['total']}, zaakceptowane {rc['accepted']}/{rc['total']} · "
                f"<b>Klatki:</b> wygenerowane {fc['generated']}/{fc['total']}, zaakceptowane {fc['accepted']}/{fc['total']} · "
                f"<b>postęp obrazów {ov['percent']:.0f} %</b>")
        need = ov["references_to_accept"]
        waiting = not self.busy() and not ov["runnable"] and bool(ov["user_action_pl"])
        if self.busy():
            pass
        elif ov["runnable"]:
            line += (f"<br>W kolejce: {len(ov['runnable'])} — " + ("generowanie ruszy automatycznie." if self.orch.storyboard_auto_active()
                                                                  else "kliknij „Generuj brakujące”."))
        elif ov["user_action_pl"]:
            # 1.0.19: an explicit waiting state — nothing is being generated, the queue waits for the user
            line += (f"<br><span style='color:#ffcf6b'><b>Generowanie wstrzymane — czeka na Twoją decyzję.</b> "
                     f"{ov['user_action_pl']}</span>")
            if need:
                line += ("<br>Zakładka <b>„Referencje”</b>: wybierz wariant w polu „Wersja” i kliknij „Akceptuj” albo "
                         "„Akceptuj wszystkie poprawne” — gotowe obrazy są akceptowane bez ponownego generowania.")
        self.sb_count.setText(line)
        # 1.0.2: "Akceptuj i generuj ujęcia" only when every frame exists (it used to fail with "Brakujące klatki")
        sb_ok = bool(frames) and not (cnt["missing"] or cnt["rejected"] or any(i.get("format_mismatch") for i in frames))
        self.btn_accept_sb.setEnabled(sb_ok and not self.busy())
        self.btn_accept_sb.setToolTip("" if sb_ok else "Najpierw muszą powstać wszystkie klatki storyboardu.")
        if not self.busy():
            self.progress.setValue(int(ov["percent"]))
            self._progress_mode("waiting" if waiting else "idle")
        if need and not self.busy():
            # 1.0.19: references waiting for the user are shown, not hidden behind the "Storyboard" tab (the view used
            # to stay on a frame without a picture — „Brak obrazu” — while 5 finished references waited elsewhere)
            self._sb_switched = False
            if getattr(self, "_sb_need_shown", None) != tuple(need):
                self._sb_need_shown = tuple(need)
                self.sb_tabs.setCurrentIndex(0)
                cur = self._sb_cur_in(self.sb_ref_gallery)
                if not cur or cur.get("slot") not in need:
                    for i in range(self.sb_ref_gallery.count()):
                        if (self.sb_ref_gallery.item(i).data(Qt.UserRole) or {}).get("slot") == need[0]:
                            self.sb_ref_gallery.setCurrentRow(i)
                            break
                if self.sb_ref_gallery.currentItem() is not None:
                    self.sb_ref_gallery.scrollToItem(self.sb_ref_gallery.currentItem())
        elif not need:
            self._sb_need_shown = None
            # after the last reference decision: show the video frames (once per session, the user can switch back)
            if rc["total"] and self.sb_tabs.currentIndex() == 0 and not getattr(self, "_sb_switched", False) and fc["total"]:
                self._sb_switched = True
                self.sb_tabs.setCurrentIndex(1)
        self._sb_selected()  # 1.0.19: the preview / versions always follow the refreshed data (worker -> GUI sync)

    def _add_item(self, gallery, path, text, data, status):
        it = QListWidgetItem(text)
        p = paths.ROOT / path if path and not Path(path).is_absolute() else Path(path) if path else None
        if p and not p.exists() and self.pdir and path:
            p = self.pdir / path
        if p and p.exists():
            it.setIcon(QIcon(self._thumb(p)))
        else:
            it.setIcon(QIcon(placeholder(gallery.iconSize(), "brak" if status == "missing" else ITEM_PL.get(status, ""))))
        it.setToolTip(text)
        it.setData(Qt.UserRole, data)
        it.setForeground(QColor({"accepted": "#7ddc9f", "rejected": "#ff8a80", "missing": "#9aa0aa", "stale": "#ffb36b"}.get(status, "#e8eaf0")))
        gallery.addItem(it)

    def _thumb(self, p):
        p = Path(p)
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            return QPixmap(str(p)).scaled(*((180, 320) if self._vertical() else (320, 180)), Qt.KeepAspectRatio,
                                          Qt.SmoothTransformation)
        th = self.pdir / "production" / "thumbs" / (p.stem + f"_{int(p.stat().st_mtime)}.jpg")
        if not th.exists():
            from src.process_utils import silent_run
            th.parent.mkdir(parents=True, exist_ok=True)
            silent_run(["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", str(p), "-frames:v", "1", "-vf", "scale=320:-2", str(th)],
                       env=paths.child_env(), capture_output=True, timeout=30, log_module="thumbnails")
        return QPixmap(str(th))

    @staticmethod
    def _keep_scroll(gallery):
        """1.0.2: a gallery refresh (accept, QC, progress) must not jump the view back to the top/selection."""
        bar = gallery.verticalScrollBar()
        pos = bar.value()
        def restore():
            gallery.doItemsLayout()  # the icon grid lays out lazily; the max would still be 0
            bar.setValue(min(pos, bar.maximum()))
        return lambda: (restore(), QTimer.singleShot(0, restore))

    def _reselect(self, gallery, cur, key):
        if cur is None:
            return
        for i in range(gallery.count()):
            d = gallery.item(i).data(Qt.UserRole)
            if d.get(key) == cur.get(key):
                gallery.setCurrentRow(i)
                return

    def _abs(self, rel):
        if not rel:
            return None
        p = Path(rel)
        return p if p.is_absolute() else self.pdir / rel

    @staticmethod
    def _sb_cur_in(gallery):
        it = gallery.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _sb_cur(self):
        return self._sb_cur_in(self.sb_ref_gallery if self.sb_tabs.currentIndex() == 0 else self.sb_gallery)

    def _sb_selected(self):
        d = self._sb_cur()
        is_bank = bool(d and d.get("bank_material"))
        self.btn_sb_bank_play.setVisible(bool(d and d.get("bank_video")))
        self.btn_sb_bank_swap.setVisible(bool(d and d.get("bank_clip_id")))
        self.btn_sb_bank_swap.setEnabled(not self.busy())
        a2v_slot = bool(d and d.get("clip_id") and str(d.get("slot") or "").endswith(":start")
                        and d["clip_id"] in self._a2v_clip_ids())
        for b in (self.btn_sb_a2v_pick, self.btn_sb_a2v_spread):
            b.setVisible(a2v_slot and not is_bank)
            b.setEnabled(not self.busy())
        self.sb_versions.setEnabled(not is_bank)
        self.sb_prompt.setEnabled(not is_bank)
        for b in self.sb_image_actions:
            b.setVisible(not is_bank)
        if not d:
            self.sb_preview.setPixmap(QPixmap())
            self.sb_preview.setText("Wybierz obraz")
            self.sb_info.setText("")
            self.sb_versions.clear()
            for b in self.sb_image_actions:
                b.setEnabled(False)
            return
        g = d.get("graph") or (d if d.get("status_pl") else {})
        # 1.0.19: the picture comes from the CURRENT image index (image_assets.json), not from the gallery item made at
        # the last refresh — a worker may have chosen / moved a version (alternatives/) in the meantime
        ia = (self.orch.state.images() or {}) if self.orch else {}
        slot = (ia.get("slots") or {}).get(d["slot"]) or {}
        im = (ia.get("images") or {}).get(slot.get("chosen")) or {} if not is_bank else {}
        p = self._abs(im.get("path") or d.get("path"))
        pm = QPixmap(str(p)) if p and p.exists() else QPixmap()
        box = (max(400, min(self.sb_preview.width(), 640)), max(240, self.sb_preview.minimumHeight()))
        self.sb_preview.setPixmap(pm.scaled(*box, Qt.KeepAspectRatio, Qt.SmoothTransformation) if not pm.isNull() else QPixmap())
        if pm.isNull():
            why = g.get("reason_pl") or ("plik obrazu nie istnieje: " + str(p) if p else "ten obraz jeszcze nie powstał")
            hint = ("\nZaakceptuj referencje w zakładce „Referencje”." if "referencji" in why and self.sb_tabs.currentIndex() == 1
                    else "")
            self.sb_preview.setText(f"Brak obrazu — {why}{hint}")
        has_img = not pm.isNull()
        accepted = bool(slot.get("accepted") or slot.get("locked")) if not is_bank else d.get("status") == "accepted"
        if not is_bank:  # Powiększ, Zapisz prompt…, Generuj ponownie, Zastąp…, Akceptuj, Odrzuć, Cofnij akceptację
            for b, on in zip(self.sb_image_actions, (has_img, True, True, True, has_img and not accepted,
                                                     has_img and not slot.get("locked"), accepted and not slot.get("locked"))):
                b.setEnabled(on)
            self.sb_image_actions[4].setToolTip("" if has_img else "Ten element nie ma jeszcze obrazu — nie można go zaakceptować.")
        info = (f"<b>{d.get('clip_id') or d.get('label_pl') or d['slot']}</b> · "
                f"{g.get('status_pl') or ITEM_PL.get(d['status'], d['status'])}")
        if g.get("reason_pl"):
            info += f"<br>{g['reason_pl']}"
        if g.get("provisional"):
            info += ("<br><i>Wstępnie użyta jako referencja klatek (z zaakceptowanego portretu). Odrzucenie wygeneruje nową "
                     "wersję, a klatki z nią zrobione zostaną oznaczone do aktualizacji.</i>")
        if d.get("stale_reason_pl") and d.get("stale_reason_pl") != g.get("reason_pl"):
            info += f"<br>{d['stale_reason_pl']}"
        if d.get("locked"):
            info += " · zablokowany"
        self.sb_info.setText(info)
        imgs = ia.get("images") or {}
        self.sb_versions.blockSignals(True)
        self.sb_versions.clear()
        for iid in slot.get("versions") or []:
            q = (imgs.get(iid) or {}).get("qc") or {}
            qc = (f" · QC {'OK' if q.get('pass', True) else 'ODRZ.'} {q['score']:.2f}"
                  if isinstance(q.get("score"), (int, float)) else "")
            self.sb_versions.addItem(iid + qc + (" (wybrana)" if iid == slot.get("chosen") else ""), iid)
            if iid == slot.get("chosen"):
                self.sb_versions.setCurrentIndex(self.sb_versions.count() - 1)
        self.sb_versions.blockSignals(False)
        if not self.sb_prompt.hasFocus():  # a refresh never overwrites a prompt being edited
            self.sb_prompt.setPlainText(slot.get("prompt_override") or d.get("prompt") or im.get("prompt") or "")

    def _sb_bank_play(self):
        d = self._sb_cur() or {}
        p = self._abs(d.get("bank_video"))
        if not p or not p.is_file():
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("BANK — Google Flow" if d.get("bank_origin") == "Veo" else "Klip z banku")
        size = (420, 720) if self._vertical() else (800, 480)
        dlg.resize(*size)
        layout = QVBoxLayout(dlg)
        video = QVideoWidget(dlg)
        layout.addWidget(video, 1)
        player = QMediaPlayer(dlg)
        player.setVideoOutput(video)
        player.setSource(QUrl.fromLocalFile(str(p)))
        toggle = QPushButton("Odtwórz / wstrzymaj", dlg)
        toggle.clicked.connect(lambda: player.pause() if player.isPlaying() else player.play())
        layout.addWidget(toggle)
        player.play()
        dlg.exec()
        player.stop()

    def _sb_bank_swap(self):
        d = self._sb_cur() or {}
        if not d.get("bank_clip_id") or self.busy():
            return
        try:
            choices = self.orch.bank_alternatives(d["clip_id"])
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Bank klipów", str(e))
            return
        if not choices:
            QMessageBox.information(self, "Bank klipów", "Brak innych zaakceptowanych klipów pasujących do tego ujęcia.")
            return
        labels = [f"{c['clip_id']} · {c['framing']} · {', '.join(c['instruments']) or c['origin']}" for c in choices]
        chosen, ok = QInputDialog.getItem(self, "Zamień klip z banku", "Wybierz klip", labels, 0, False)
        if ok:
            self.reselect_bank((d["clip_id"], choices[labels.index(chosen)]["clip_id"]))

    def _a2v_clip_ids(self) -> set:
        try:
            return {c["id"] for c in self.orch._a2v_plan()[0]} if self.orch else set()
        except Exception:  # noqa: BLE001
            return set()

    def _sb_a2v_pick(self):
        """1.0.20: manual choice of an alternative ClipBank start picture for one singing shot."""
        d = self._sb_cur() or {}
        if not d.get("clip_id") or self.busy():
            return
        try:
            res = self.orch.a2v_bank_candidates(d["clip_id"])
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Obraz startowy A2V", str(e))
            return
        rows = res.get("rows") or []
        if not rows:
            QMessageBox.information(self, "Obraz startowy A2V", "Bank klipów nie ma pasujących obrazów tego wokalisty.")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Obraz startowy A2V z banku — {d['clip_id']}")
        lay = QVBoxLayout(dlg)
        lst = QListWidget(dlg)
        lst.setViewMode(QListWidget.IconMode)
        lst.setIconSize(QSize(150, 150))
        lst.setResizeMode(QListWidget.Adjust)
        lst.setSpacing(8)
        for r in rows:
            note = []
            if r["current"]:
                note.append("obecny")
            if r.get("crop"):
                note.append(f"kadr {r['crop'][2]}×{r['crop'][3]}")
            if r["used_by"]:
                note.append("użyty: " + ", ".join(x.replace("CLIP_", "") for x in r["used_by"]))
            if r["neighbour_conflict"]:
                note.append("⚠ jak sąsiednie ujęcie")
            pm = QPixmap(r["path"])
            if r.get("crop") and not pm.isNull():
                pm = pm.copy(*[int(v) for v in r["crop"]])
            it = QListWidgetItem(QIcon(pm.scaled(150, 150, Qt.KeepAspectRatio, Qt.SmoothTransformation)),
                                 f"{r['sha256'][:10]} · {r['aspect']}\n" + " · ".join(note))
            it.setData(Qt.UserRole, r["sha256"])
            lst.addItem(it)
            if r["current"]:
                lst.setCurrentItem(it)
        lay.addWidget(lst, 1)
        lay.addWidget(wrap_label("Zmiana obrazu tworzy nową zaakceptowaną wersję klatki (historia zostaje). "
                                 "Ujęcie A2V zrobione ze starego obrazu zostanie oznaczone do ponownego wygenerowania "
                                 "i nie trafi do eksportu."))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=dlg)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        dlg.resize(760, 520)
        if dlg.exec() != QDialog.Accepted or not lst.currentItem():
            return
        sha = lst.currentItem().data(Qt.UserRole)
        if sha == res.get("current"):
            return
        try:
            self.orch.choose_a2v_bank_image(d["clip_id"], sha)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Obraz startowy A2V", str(e))
        self._sb_after_decision()

    def _sb_a2v_spread(self):
        if self.busy():
            return
        try:
            ch = self.orch.redistribute_a2v_start_images()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Obrazy startowe A2V", str(e))
            return
        QMessageBox.information(self, "Obrazy startowe A2V", (
            f"Zmieniono {len(ch)} obraz(ów) startowych: " + ", ".join(x["clip_id"] for x in ch) +
            ".\nTe ujęcia A2V zostaną wygenerowane ponownie z nowym obrazem.") if ch else
            "Obrazy startowe są już rozłożone równomiernie.")
        self._sb_after_decision()

    def _sb_zoom(self):
        d = self._sb_cur()
        if d and d.get("bank_video"):
            self._sb_bank_play()
            return
        p = self._abs(d.get("path")) if d else None
        if p and p.exists():
            ImageDialog(p, d.get("clip_id") or d["slot"], self).exec()

    def _sb_prompt_regen(self):
        d = self._sb_cur()
        if d:
            self.orch.set_image_prompt(d["slot"], self.sb_prompt.toPlainText())
            self.run_storyboard(slots=[d["slot"]], force=True)

    def _sb_regen(self):
        d = self._sb_cur()
        if d:
            self.run_storyboard(slots=[d["slot"]], force=True)

    def _sb_replace(self):
        d = self._sb_cur()
        if not d:
            return
        p, _ = QFileDialog.getOpenFileName(self, "Własny obraz", str(paths.ROOT), "Obrazy (*.png *.jpg *.jpeg *.webp)")
        if p:
            try:
                self.orch.replace_image(d["slot"], p)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Własny obraz", str(e))
            self._sb_after_decision()

    def _sb_accept(self, value):
        d = self._sb_cur()
        if d:
            try:
                self.orch.accept_images([d["slot"]], value)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Akceptacja", str(e))
            self._sb_after_decision()

    def _sb_reject(self):
        """1.0.3: Odrzuć = rejected (kept in history) + one automatic regeneration in the queue."""
        d = self._sb_cur()
        if not d:
            return
        try:
            t = self.orch.reject_and_regenerate("image", d["slot"])
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Odrzucenie", str(e))
            return
        self.refresh_all()
        self._after_reject("image", d.get("clip_id") or d["slot"], t)

    def _after_reject(self, what, name, t):
        if t is None:
            self.activity.setText(f"{name}: odrzucono (automatyczna regeneracja wyłączona).")
        elif t.get("duplicate"):
            self.activity.setText(f"{name}: regeneracja już jest w kolejce.")
        elif t.get("handed_to_worker") or (self.busy() and self.orch.worker_running("storyboard" if what == "image" else "shots")):
            self.activity.setText(f"{name}: odrzucono — nowa wersja powstanie w trwającej kolejce.")
        elif self.busy():
            self.activity.setText(f"{name}: odrzucono — regeneracja rozpocznie się po bieżącym zadaniu.")
        else:
            self._drain_regen()

    def _drain_regen(self):
        """Run the open regeneration tasks (images first) — one worker at a time, never a second generator."""
        if not self.orch or self.busy():
            return False
        try:
            open_ = self.orch.settle_regen()
        except Exception:  # noqa: BLE001
            return False
        if open_["image"]:
            n = len(open_["image"])
            self.show_stage("storyboard")
            return self._start("storyboard", "regen_images", lambda: self.orch.run_regen("image"), {},
                               f"Regeneracja odrzuconych obrazów ({n})…")
        if open_["clip"] and self.orch.state.gate("storyboard").get("accepted"):
            n = len(open_["clip"])
            self.show_stage("shots")
            self._release_players()
            return self._start("shots", "regen_clips", lambda: self.orch.run_regen("clip"), {},
                               f"Regeneracja odrzuconych klipów ({n})…")
        return False

    def _sb_continue(self, after_run=False):
        """1.0.4: automatic storyboard queue. After every acceptance, rejection or finished run the dependency graph is
        checked and the unblocked images start in ONE worker — no second „Generuj brakujące” click. A run that made
        nothing while the same images were runnable stops the loop and shows the reason instead."""
        if not self.orch or self.busy() or getattr(self, "_sb_stop_auto", False):
            return False
        try:
            nxt = self.orch.storyboard_next()
        except Exception as e:  # noqa: BLE001
            self.activity.setText(f"Kolejka storyboardu: {e}")
            return False
        if not nxt:
            if after_run:  # 1.0.19: also without the automatic session — the waiting state is always named
                ov = (getattr(self.orch, "last_storyboard", None) or {}).get("overview") or self.orch.storyboard_overview()
                if not ov["complete"] and ov["user_action_pl"] and not ov["runnable"]:
                    self.activity.setText("Generowanie wstrzymane — kolejka czeka na Ciebie: " + ov["user_action_pl"])
            self._sb_last_auto = None
            return False
        made = (getattr(self.orch, "last_storyboard", {}) or {}).get("made", 0)
        if after_run and getattr(self, "_sb_last_auto", None) == sorted(nxt) and not made:
            self._sb_last_auto = None
            self.problem_text.setText("<b>Problem:</b> kolejka storyboardu nie wygenerowała obrazów: "
                                      + ", ".join(nxt[:6]) + "<br><b>Co zrobić:</b> sprawdź dziennik i użyj „Ponów odrzucone” "
                                      "albo „Generuj brakujące”.")
            self.problem.show()
            return False
        self._sb_last_auto = sorted(nxt)
        self.show_stage("storyboard")
        return self._start("storyboard", "storyboard_auto",
                           lambda: self.orch.run_storyboard(mode=self.orch.storyboard_mode()), {"auto": True, "slots": nxt},
                           f"Automatyczna kontynuacja storyboardu: {len(nxt)} obrazów odblokowanych…")

    def _sb_after_decision(self):
        """An acceptance / version choice may unblock frames: continue the queue (or let the running worker pick
        them up at the next run)."""
        self._sb_stop_auto = False
        self.refresh_all()
        if not self.busy():
            QTimer.singleShot(0, lambda: self._drain_regen() or self._sb_continue())

    def _sb_choose_version(self):
        d = self._sb_cur()
        iid = self.sb_versions.currentData()
        if d and iid:
            try:
                self.orch.choose_image(d["slot"], iid)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Wersja", str(e))
            self._sb_after_decision()

    def _sb_accept_valid(self):
        if not self.orch:
            return
        try:
            acc = self.orch.accept_all_valid_images()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Akceptacja", str(e))
            return
        self.activity.setText(f"Zaakceptowano {len(acc)} poprawnych obrazów (QC bez zastrzeżeń) — bez ponownego generowania."
                              if acc else "Brak gotowych obrazów oczekujących na akceptację.")
        self._sb_after_decision()  # 1.0.4: the queue continues by itself — no second „Generuj brakujące” click

    def _sb_play(self):
        imgs = {i["clip_id"]: self._abs(i.get("path")) for i in self.orch.state.storyboard_items() if i.get("path")}
        StoryboardPlayer(self.orch.storyboard_timeline(), imgs, self.audio, self, vertical=self._vertical()).exec()

    # ---------------------------------------------------------------- stage 3 view
    def _refresh_shots(self):
        items = self.orch.state.shot_items()
        cur = self.sh_gallery.currentItem().data(Qt.UserRole) if self.sh_gallery.currentItem() else None
        keep = self._keep_scroll(self.sh_gallery)
        self.sh_gallery.clear()
        kinds = self.orch.clip_kinds()
        flt = self.sh_filter.currentData()
        self.sh_filter.setVisible(any(k != "narrative" for k in kinds.values()))
        for n, it in enumerate(items, 1):
            kind = kinds.get(it["clip_id"], "narrative")
            if not self._kind_ok(flt, kind):
                continue
            extra = " · proceduralny" if it.get("procedural") else (f" · {it['seconds']:.0f} s" if it.get("seconds") else "")
            if it.get("bank_clip_id"):
                extra = " · BANK — Google Flow" if it.get("bank_origin") == "Veo" else " · BANK"
            elif not it.get("procedural"):
                extra = (f" · AI — LTX A2V Lip-Sync{extra}" if it.get("lipsync_engine") == "ltx_a2v"
                         else f" · AI — LTX{extra}")
            ls_state = it.get("lipsync_status")
            if ls_state == "done" and it.get("lipsync_engine") != "ltx_a2v":
                extra += " · LIP-SYNC — MuseTalk"
            elif ls_state == "pending":
                extra += " · LIP-SYNC — oczekuje"
            elif ls_state == "error":
                extra += " · LIP-SYNC — błąd"
            self._add_item(self.sh_gallery, it.get("path"), f"#{n} · {it['clip_id']} · {KIND_PL[kind]}{extra}\n"
                                                            f"{ITEM_PL.get(it['status'], it['status'])}", {**it, "shot_kind": kind},
                           it["status"])
        cnt = {s: sum(1 for i in items if i["status"] == s) for s in ITEM_PL}
        ready = len(items) - cnt["missing"]
        ls_items = [i for i in items if i.get("lipsync_required")]
        ls_done = sum(1 for i in ls_items if i.get("lipsync_status") == "done")
        ls_err = sum(1 for i in ls_items if i.get("lipsync_status") == "error")
        ls_txt = (
            f" · Lip-Sync (P5.5): {ls_done}/{len(ls_items)} zsynchronizowane"
            + (f" ({ls_err} błąd)" if ls_err else "")
            if ls_items else ""
        )
        self.sh_count.setText(f"Klipy: {ready}/{len(items)} gotowe · zaakceptowane {cnt['accepted']} · odrzucone {cnt['rejected']} · "
                              f"do aktualizacji {cnt['stale']}{ls_txt}")
        sb_ok = self.orch.state.gate("storyboard").get("accepted")
        if not sb_ok:
            self.sh_count.setText(self.sh_count.text() + " — generowanie wideo zacznie się po akceptacji storyboardu.")
        ls_incomplete = any(i.get("lipsync_status") in ("pending", "error") for i in ls_items)
        sh_ok = bool(items) and not (cnt["missing"] or cnt["rejected"] or ls_incomplete or any(i.get("format_mismatch") for i in items))
        self.btn_accept_sh.setEnabled(sh_ok and not self.busy())
        if ls_incomplete:
            self.btn_accept_sh.setToolTip("Wymagane ujęcia Lip-Sync nie zostały jeszcze zsynchronizowane. Użyj „Generuj brakujące”, „Ponów Lip-Sync” lub „Zastąp przebitką”.")
        else:
            self.btn_accept_sh.setToolTip("" if sh_ok else "Najpierw wygeneruj brakujące lub odrzucone klipy.")
        self._reselect(self.sh_gallery, cur, "clip_id")
        keep()

    def _sh_cur(self):
        it = self.sh_gallery.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _sh_run_lipsync_single(self):
        d = self._sh_cur()
        if not d or not self.orch:
            return
        engine = self.orch.band_settings().get("lipsync_engine")
        if engine == "musetalk_exp":
            from src.lipsync import is_available
            if not is_available():
                QMessageBox.warning(self, "MuseTalk 1.5", "Środowisko lub modele MuseTalk 1.5 nie są jeszcze gotowe.")
                return
        label = "MuseTalk 1.5" if engine == "musetalk_exp" else "LTX-2.5 A2V"
        cid = d["clip_id"]
        offset_ms = float(self.sh_ls_offset.value())
        self._release_players()
        self._after = lambda _res: self.refresh_all()
        self._start(
            "shots",
            "lipsync",
            lambda: self.orch.run_lipsync(clips=[cid], offset_ms=offset_ms, force=True),
            {"clip_id": cid, "offset_ms": offset_ms},
            f"Lip-Sync ({label}) dla {cid} (offset {offset_ms:+.0f} ms)…",
        )

    def _sh_compare_lipsync(self):
        d = self._sh_cur()
        if not d:
            return
        orig = self._abs(d.get("lipsync_original_path"))
        synced = self._abs(d.get("lipsync_path"))
        if not (orig and synced and Path(orig).exists() and Path(synced).exists()):
            QMessageBox.information(self, "Porównanie Lip-Sync", "Dla wybranego klipu brak jeszcze wersji przed i po Lip-Sync.")
            return
        from src.gui.postprocess_panel import CompareDialog
        dlg = CompareDialog(str(orig), str(synced), "Przed Lip-Sync (bazowy)", "Po Lip-Sync", self)
        dlg.exec()

    def _sh_reject_lipsync(self):
        d = self._sh_cur()
        if not d or not self.orch:
            return
        cid = d["clip_id"]
        self._release_players()
        reverted = self.orch.video_store().revert_lipsync(cid)
        self.refresh_all()
        if reverted:
            QMessageBox.information(
                self,
                "Lip-Sync",
                f"Odrzucono synchronizację Lip-Sync dla {cid} i przywrócono wersję bazową w rejestrze klipów. "
                "Bazowy klip LTX pozostaje zachowany bez regeneracji.",
            )
        else:
            QMessageBox.information(self, "Lip-Sync", f"Klip {cid} nie ma wersji bazowej — aby odrzucić ujęcie LTX A2V, "
                                                      "użyj „Odrzuć” albo „Ponów Lip-Sync”.")

    def _sh_replace_cutaway(self):
        d = self._sh_cur()
        if not d or not self.orch:
            return
        cid = d["clip_id"]
        if QMessageBox.question(
            self,
            "Zastąpienie przebitką instrumentalną",
            f"Czy świadomie zastąpić śpiewające ujęcie {cid} przebitką instrumentalną (bez śpiewu)?\n\n"
            "Wymóg Lip-Sync dla tego klipu zostanie wyłączony, a plan montażu otrzyma kompatybilny klip instrumentalny.",
        ) != QMessageBox.Yes:
            return
        self._release_players()
        try:
            self.orch.replace_lipsync_with_cutaway(cid)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Zastąpienie przebitką", str(e))
            return
        self.refresh_all()

    def _sh_selected(self):
        d = self._sh_cur()
        editable = not (d and d.get("bank_material"))
        for b in self.sh_video_actions:
            b.setVisible(editable)
        self.sh_versions.setEnabled(editable)
        self.sh_prompt.setEnabled(editable)
        if not d:
            return
        p = self._abs(d.get("path"))
        if p and p.exists() and not (self.busy() and self.task_stage == "shots"):  # never lock a clip a worker writes
            self.sh_player.setSource(QUrl.fromLocalFile(str(p)))
            self.sh_player.play()
        info = f"<b>{d['clip_id']}</b> · {ITEM_PL.get(d['status'], d['status'])}"
        if d.get("model"):
            info += f" · {d['model']}"
        if d.get("lipsync_required") or d.get("lipsync_status") == "done":
            a0 = float(d.get("audio_start_s") or 0.0)
            a1 = float(d.get("audio_end_s") or (a0 + float(d.get("seconds") or 0.0)))
            info += f"<br>Wokal: {a0:.2f}–{a1:.2f} s · Lip-Sync: <b>{d.get('lipsync_status') or 'oczekuje'}</b>"
            if d.get("lipsync_error"):
                info += f" <span style='color:#ff8a80'>({d['lipsync_error'][:120]})</span>"
        self.sh_info.setText(info)
        if hasattr(self, "sh_ls_offset"):
            self.sh_ls_offset.setValue(int(round(float(d.get("lipsync_offset_ms") or 0.0))))
        if hasattr(self, "btn_sh_ls_cutaway"):
            self.btn_sh_ls_cutaway.setEnabled(bool(d.get("lipsync_required")))
        self.sh_versions.clear()
        for vid in d.get("versions") or []:
            self.sh_versions.addItem(vid + (" (wybrana)" if vid == d.get("chosen") else ""), vid)
        try:
            self.sh_prompt.setPlainText(self.orch.clip_prompt(d["clip_id"]))
        except Exception:  # noqa: BLE001
            self.sh_prompt.setPlainText(d.get("prompt") or "")

    def _sh_accept(self, value):
        d = self._sh_cur()
        if d:
            try:
                self.orch.accept_clip(d["clip_id"], value)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Akceptacja klipu", str(e))
            self.refresh_all()

    def _sh_reject(self):
        d = self._sh_cur()
        if not d:
            return
        try:
            t = self.orch.reject_and_regenerate("clip", d["clip_id"])
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Odrzucenie", str(e))
            return
        self.refresh_all()
        self._after_reject("clip", d["clip_id"], t)

    def _sh_regen(self):
        d = self._sh_cur()
        if d:
            self.run_shots(clips=[d["clip_id"]], force=True)

    def _sh_prompt_regen(self):
        d = self._sh_cur()
        if d:
            self.orch.set_clip_prompt(d["clip_id"], self.sh_prompt.toPlainText())
            self._sh_regen()

    def _sh_alternative(self):
        d = self._sh_cur()
        if not d:
            return
        vers = [v for v in d.get("versions") or [] if v != d.get("chosen")]
        if vers:
            self.orch.choose_clip(d["clip_id"], vers[-1])
            self.refresh_all()
        else:
            self._sh_regen()  # no alternative yet: generate one (the current one stays as a version)

    def _sh_choose_version(self):
        d = self._sh_cur()
        vid = self.sh_versions.currentData()
        if d and vid:
            self.orch.choose_clip(d["clip_id"], vid)
            self.refresh_all()

    def _sh_preview_all(self):
        self.sh_player.stop()
        self.run_edit(preview=True)

    # ---------------------------------------------------------------- stage 4 view
    def _refresh_edit(self):
        tl = self.orch.storyboard_timeline()
        dur = max([b for _a, b, _c, _s in tl] or [1.0])
        try:
            from src.editing import store as STORE
            plan = STORE.EditingStore(self.pdir).load()
            if plan:
                fps = float(plan.get("fps") or 24)
                tl = [(s["start_frame"] / fps, s["end_frame"] / fps, s.get("clip_id"), s.get("id")) for s in plan.get("shots") or []]
                dur = max([b for _a, b, _c, _s in tl] or [dur])
        except Exception:  # noqa: BLE001
            pass
        self.ed_timeline.set_shots(tl, dur)
        try:
            sh = self.orch.edit_kind_shares()
        except Exception:  # noqa: BLE001
            sh = {}
        tgt = (self.orch.band_plan().get("stats") or {}).get("target") or {}
        if sh and (any(v for k, v in sh.items() if k != "narrative") or tgt.get("narrative", 1.0) < 1.0):
            self.ed_kinds.setText("Udział w montażu: " + " · ".join(
                f"{KIND_PL[k]} <b>{100 * sh.get(k, 0):.1f} %</b>" + (f" (cel {100 * tgt[k]:.0f} %)" if k in tgt else "")
                for k in KIND_PL))
            self.ed_kinds.show()
        else:
            self.ed_kinds.hide()
        ex = (self.orch.state.data.get("exports") or [])
        if ex:
            self._show_export(ex[-1], play=False)

    def _show_export(self, rec, play=False):
        if not rec:
            return
        self._last_export = rec
        p = Path(rec["path"])
        t = self.orch.state.data.get("timings") or {}
        total = sum(v for k, v in t.items() if k in ("P1", "P2", "P3", "P4", "P5", "P6", "P7"))
        fps = str(rec.get("fps", "")).split("/")[0]
        note_locked = (
            "<br><span style='color:#ffcf6b'>Poprzedni plik eksportu był otwarty w innym procesie (zachowany bez zmian) — zapisano pod nową nazwą.</span>"
            if rec.get("saved_as_new_file") else ""
        )
        self.ed_result_text.setText(
            f"<b>{p.name}</b>{' — wersja robocza (nie wszystkie ujęcia zaakceptowane ręcznie)' if rec.get('draft') else ''}<br>"
            f"{rec.get('width')}×{rec.get('height')} · {fps} kl./s · {rec.get('codec')} · {fmt_bytes(rec.get('size_bytes') or 0)} · "
            f"{rec.get('duration_s', 0):.1f} s<br>Synchronizacja: {'OK' if rec.get('sync_pass') else 'do sprawdzenia'} · "
            f"eksport {fmt_s(rec.get('seconds'))} · łączny czas produkcji {fmt_s(total)}{note_locked}")
        th = self.pdir / "production" / "thumbs" / (p.stem + "_export.jpg")
        if p.exists() and not th.exists():
            from src.process_utils import silent_run
            th.parent.mkdir(parents=True, exist_ok=True)
            silent_run(["ffmpeg", "-v", "error", "-y", "-ss", str(min(10.0, (rec.get("duration_s") or 2) / 2)), "-i", str(p),
                        "-frames:v", "1", "-vf", "scale=256:-2", str(th)], env=paths.child_env(), capture_output=True, timeout=30,
                       log_module="thumbnails")
        if th.exists():
            self.ed_thumb.setPixmap(QPixmap(str(th)).scaled(self.ed_thumb.width(), self.ed_thumb.height(), Qt.KeepAspectRatio,
                                                            Qt.SmoothTransformation))
        if play:
            self._play_file(p)

    def _play_file(self, p):
        if isinstance(p, dict):
            p = p.get("path")
        self.ed_player.setSource(QUrl.fromLocalFile(str(p)))
        self.ed_now.setText(Path(p).name)
        self.ed_player.play()

    def _ed_play(self, export=False):
        rec = getattr(self, "_last_export", None)
        if export and rec:
            self._play_file(rec["path"])
            return
        prev = sorted((self.pdir / "exports").glob("*_PODGLAD.*"), key=lambda x: x.stat().st_mtime) if self.pdir else []
        if prev:
            self._play_file(prev[-1])
        elif rec:
            self._play_file(rec["path"])
        else:
            self.activity.setText("Brak podglądu — kliknij „Przelicz montaż”.")

    def _ed_open_folder(self):
        rec = getattr(self, "_last_export", None)
        folder = Path(rec["path"]).parent if rec else (self.pdir / "exports" if self.pdir else None)
        if folder and folder.exists():
            os.startfile(str(folder))  # noqa: S606 — opens Explorer on the project's own folder

    def shutdown(self):
        if self.busy():
            self.orch.cancel()
            # workers get up to 15 s to stop after a cancel; a QThread destroyed while running aborts the
            # whole process (Qt fatal error + Windows crash dump), so wait long enough for a clean stop
            if not self.task.wait(120000):
                # still not stopped: stop the worker process tree (P4/P5) and give the thread a last chance;
                # the task stays 'running' in production.json and the next start marks it 'interrupted'
                proc = getattr(self.orch, "proc", None)
                if proc is not None and proc.poll() is None:
                    from src.workers.process_runner import kill_tree
                    kill_tree(proc.pid)
                if not self.task.wait(30000):
                    _UNFINISHED_THREADS.append(self.task)  # never destroyed while running (Qt fatal + crash dump)
        for pl in (self.sh_player, self.ed_player):
            pl.stop()
