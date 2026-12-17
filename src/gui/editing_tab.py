"""Zakładka „Montaż” (P6 §10, §11, §12, §13): wielościeżkowa oś czasu, podgląd
zsynchronizowany z oryginalnym audio, inspektor ujęcia, napisy, tryb automatyczny
oraz eksport MP4/MKV (NVENC RTX 5070 Ti + CPU fallback).
"""
import copy
import subprocess
import threading
import time
from fractions import Fraction
from pathlib import Path

import numpy as np
from PySide6.QtCore import QRectF, QSignalBlocker, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSlider, QSpinBox,
    QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from src import paths
from src.editing import auto as AUTO
from src.editing import color as COL
from src.editing import normalize as NORM
from src.editing import planner as PLAN
from src.editing import preview as PREV
from src.editing import renderer as REND
from src.editing import selector as SEL
from src.editing import store as STORE
from src.editing import subtitles as SUB
from src.editing import sync_verify as SV
from src.editing import timeline as TL
from src.editing import transitions as TR
from src.editing import validation as VAL

SCENE_COLORS = ["#3b82f6", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899", "#06b6d4", "#84cc16", "#f97316"]
TRACKS = [
    ("scenes", "Sceny", 28),
    ("clips", "Klipy wideo", 44),
    ("transitions", "Przejścia", 24),
    ("subtitles", "Napisy", 26),
    ("waveform", "Waveform audio", 48),
    ("beats", "Beaty / downbeaty", 24),
    ("lyrics", "Wersy piosenki", 28),
]
HEADER_W = 128
RULER_H = 24


def _decode_waveform_envelope(audio_path: Path, bins: int = 1200) -> list[float]:
    """Decode lightweight audio peak envelope for the timeline waveform track via FFmpeg."""
    if not audio_path or not audio_path.exists():
        return []
    try:
        cmd = [
            "ffmpeg", "-v", "error", "-i", str(audio_path),
            "-ac", "1", "-ar", "4000", "-f", "s16le", "pipe:1",
        ]
        from src.process_utils import silent_check_output
        raw = silent_check_output(cmd, env=TL.ffmpeg_env(), timeout=20, log_module="ffmpeg")
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if arr.size == 0:
            return []
        step = max(1, arr.size // bins)
        n = arr.size // step
        peaks = np.abs(arr[: n * step].reshape(n, step)).max(axis=1)
        m = float(peaks.max()) or 1.0
        return (peaks / m).tolist()
    except Exception:
        return []


class ExportWorker(QThread):
    """Background FFmpeg export / auto-create worker (keeps GUI responsive, supports cancel)."""
    stage = Signal(dict)
    progress = Signal(dict)
    finished_result = Signal(dict)
    failed = Signal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self._cancel = threading.Event()

    def request_cancel(self):
        self._cancel.set()

    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    def run(self):
        try:
            res = self.fn(
                on_stage=self.stage.emit,
                on_progress=self.progress.emit,
                cancel_check=self.is_cancelled,
            )
            self.finished_result.emit(res)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class MultiTrackTimeline(QWidget):
    """Interactive 7-track timeline widget:
    Sceny | Klipy wideo | Przejścia | Napisy | Waveform audio | Beaty/Downbeaty | Wersy.

    Supports clicking to seek, selecting shots, dragging cut boundaries with
    optional beat snapping, zoom, and visual lock/QC indicators.
    """
    seek_requested = Signal(float)
    shot_selected = Signal(str)
    cut_moved = Signal(int, int)  # (shot_index_left, new_boundary_frame)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.plan: dict | None = None
        self.bundle = None
        self.subtitle_events: list[dict] = []
        self.waveform: list[float] = []
        self.beats: list[float] = []
        self.downbeats: list[float] = []
        self.lyrics_lines: list[dict] = []
        self.px_per_sec: float = 28.0
        self.playhead_s: float = 0.0
        self.selected_shot_id: str | None = None
        self.snap_to_beats: bool = True
        self._drag_cut_idx: int | None = None
        self._drag_frame: int | None = None
        self.setMouseTracking(True)
        total_h = RULER_H + sum(h for _, _, h in TRACKS) + 12
        self.setMinimumHeight(total_h)
        self.setMaximumHeight(total_h)

    def set_data(self, plan: dict | None, bundle=None, subtitle_events=None, waveform=None):
        self.plan = plan
        self.bundle = bundle
        self.subtitle_events = list(subtitle_events or [])
        if waveform is not None:
            self.waveform = waveform
        if bundle and bundle.analysis:
            an = bundle.analysis
            raw_b = an.get("beats")
            raw_db = an.get("downbeats")
            self.beats = [float(x) for x in (raw_b if isinstance(raw_b, list) else (raw_b or {}).get("items") or [])]
            self.downbeats = [float(x) for x in (raw_db if isinstance(raw_db, list) else (raw_db or {}).get("items") or [])]
        else:
            self.beats, self.downbeats = [], []
        if bundle and bundle.lyrics_alignment:
            la = bundle.lyrics_alignment
            off = float(la.get("global_offset_seconds") or 0.0)
            self.lyrics_lines = [
                {
                    "start": float(ln["start"]) + off,
                    "end": float(ln["end"]) + off,
                    "text": ln.get("text") or ln.get("original_text") or "",
                    "status": ln.get("status"),
                }
                for ln in (la.get("lines") or [])
                if ln.get("start") is not None and ln.get("end") is not None
            ]
        else:
            self.lyrics_lines = []
        self._update_width()
        self.update()

    def set_zoom(self, px_per_sec: float):
        self.px_per_sec = max(6.0, min(220.0, float(px_per_sec)))
        self._update_width()
        self.update()

    def set_playhead(self, seconds: float):
        self.playhead_s = max(0.0, float(seconds))
        self.update()

    def set_selected_shot(self, shot_id: str | None):
        self.selected_shot_id = shot_id
        self.update()

    def _duration_s(self) -> float:
        if not self.plan:
            return 30.0
        rs = (self.plan.get("editing") or {}).get("range_seconds") or [0.0, 30.0]
        return max(1.0, float(rs[1]) - float(rs[0]))

    def _fps(self) -> Fraction:
        if not self.plan:
            return Fraction(24, 1)
        return TL.parse_rational((self.plan.get("video") or {}).get("fps_rational") or 24)

    def _update_width(self):
        w = int(HEADER_W + self._duration_s() * self.px_per_sec + 40)
        self.setMinimumWidth(max(720, w))

    def _t_to_x(self, t: float) -> float:
        return HEADER_W + t * self.px_per_sec

    def _x_to_t(self, x: float) -> float:
        return max(0.0, min(self._duration_s(), (x - HEADER_W) / self.px_per_sec))

    def _track_y(self, name: str) -> tuple[int, int]:
        y = RULER_H
        for key, _, h in TRACKS:
            if key == name:
                return y, h
            y += h
        return RULER_H, 24

    def _find_cut_handle(self, x: float, y: float) -> int | None:
        if not self.plan:
            return None
        cy, ch = self._track_y("clips")
        if not (cy <= y <= cy + ch):
            return None
        shots = self.plan.get("shots") or []
        for idx in range(len(shots) - 1):
            bx = self._t_to_x(float(shots[idx]["end"]))
            if abs(x - bx) <= 6.0:
                return idx
        return None

    def _snap_time(self, t: float) -> float:
        if not self.snap_to_beats or not self.beats:
            return t
        tol = min(0.18, 12.0 / self.px_per_sec)
        best = min(self.beats, key=lambda b: abs(b - t))
        return best if abs(best - t) <= tol else t

    # ----------------------------------------------------------- mouse events
    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton or not self.plan:
            return
        x, y = ev.position().x(), ev.position().y()
        if x < HEADER_W:
            return
        cut_idx = self._find_cut_handle(x, y)
        if cut_idx is not None:
            shots = self.plan.get("shots") or []
            if not shots[cut_idx].get("locked") and not shots[cut_idx + 1].get("locked"):
                self._drag_cut_idx = cut_idx
                self._drag_frame = int(shots[cut_idx]["end_frame"])
                return
        t = self._x_to_t(x)
        cy, ch = self._track_y("clips")
        if cy <= y <= cy + ch:
            _, sh = PREV.shot_at_time(self.plan, t)
            if sh:
                self.selected_shot_id = sh["id"]
                self.shot_selected.emit(sh["id"])
        self.seek_requested.emit(t)
        self.update()

    def mouseMoveEvent(self, ev):
        x, y = ev.position().x(), ev.position().y()
        if self._drag_cut_idx is not None and self.plan:
            t = self._snap_time(self._x_to_t(x))
            self._drag_frame = TL.time_to_frame(t, self._fps())
            self.update()
            return
        if self._find_cut_handle(x, y) is not None:
            self.setCursor(Qt.CursorShape.SplitHCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, ev):
        if self._drag_cut_idx is not None and self._drag_frame is not None:
            idx, nf = self._drag_cut_idx, self._drag_frame
            self._drag_cut_idx = None
            self._drag_frame = None
            self.cut_moved.emit(idx, nf)
            self.update()

    # ----------------------------------------------------------- painting
    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#151820"))

        # Track backgrounds & headers
        y = RULER_H
        for i, (key, label, th) in enumerate(TRACKS):
            bg = QColor("#1a1e28") if i % 2 == 0 else QColor("#171b24")
            p.fillRect(HEADER_W, y, w - HEADER_W, th, bg)
            p.fillRect(0, y, HEADER_W, th, QColor("#20242f"))
            p.setPen(QColor("#2c3240"))
            p.drawLine(0, y, w, y)
            p.setPen(QColor("#c7d0e0"))
            p.setFont(QFont("Segoe UI", 8))
            p.drawText(QRectF(6, y, HEADER_W - 10, th), Qt.AlignmentFlag.AlignVCenter, label)
            y += th

        # Ruler
        p.fillRect(0, 0, w, RULER_H, QColor("#222733"))
        dur = self._duration_s()
        step_s = 1.0 if self.px_per_sec >= 45 else (2.0 if self.px_per_sec >= 22 else (5.0 if self.px_per_sec >= 10 else 10.0))
        p.setPen(QColor("#8f9bb3"))
        p.setFont(QFont("Segoe UI", 8))
        t = 0.0
        while t <= dur + 0.01:
            x = int(self._t_to_x(t))
            p.drawLine(x, RULER_H - 7, x, RULER_H)
            p.drawText(x + 3, RULER_H - 9, f"{int(t // 60)}:{t % 60:04.1f}")
            t += step_s

        if not self.plan:
            p.end()
            return

        fps = self._fps()

        # Track 1: Scenes
        sy, sh_h = self._track_y("scenes")
        for idx, sc in enumerate(self.plan.get("scenes") or []):
            s0 = float(TL.frame_to_time(int(sc["start_frame"]), fps))
            s1 = float(TL.frame_to_time(int(sc["end_frame"]), fps))
            x0, x1 = self._t_to_x(s0), self._t_to_x(s1)
            col = QColor(SCENE_COLORS[idx % len(SCENE_COLORS)])
            col.setAlpha(170)
            p.fillRect(QRectF(x0 + 1, sy + 2, max(2.0, x1 - x0 - 2), sh_h - 4), col)
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(x0 + 5, sy + 2, max(0.0, x1 - x0 - 8), sh_h - 4),
                       Qt.AlignmentFlag.AlignVCenter, f"{sc['id']} {sc.get('title_pl') or ''}")

        # Track 2: Video Clips / Shots
        cy, ch = self._track_y("clips")
        clips_meta = ((self.bundle.video_assets.get("clips") or {}) if self.bundle else {})
        for s in self.plan.get("shots") or []:
            x0, x1 = self._t_to_x(float(s["start"])), self._t_to_x(float(s["end"]))
            cid = s.get("clip_id") or "?"
            cm = clips_meta.get(cid) or {}
            st = cm.get("status", "pending")
            base = QColor("#1b5e20") if s.get("locked") else (
                QColor("#2e7d32") if cm.get("accepted") else (
                    QColor("#b45309") if st == "qc_warning" else (
                        QColor("#1e40af") if st == "generated" else QColor("#991b1b")
                    )
                )
            )
            rect = QRectF(x0 + 1, cy + 3, max(3.0, x1 - x0 - 2), ch - 6)
            p.fillRect(rect, base)
            sel = (s["id"] == self.selected_shot_id)
            p.setPen(QPen(QColor("#ffffff") if sel else QColor("#0d1016"), 2 if sel else 1))
            p.drawRect(rect)
            p.setPen(QColor("#f8fafc"))
            lock_icon = "🔒 " if s.get("locked") else ""
            spd_txt = f" {s.get('speed', 1.0):.2g}x" if abs(float(s.get("speed") or 1.0) - 1.0) > 1e-3 else ""
            p.drawText(rect.adjusted(4, 2, -4, -2), Qt.AlignmentFlag.AlignVCenter,
                       f"{lock_icon}{s['id']}\n{cid}{spd_txt}")

        # Track 3: Transitions
        ty, th = self._track_y("transitions")
        for s in self.plan.get("shots") or []:
            tin = s.get("transition_in") or {}
            ttype = tin.get("type", "cut")
            df = int(tin.get("duration_frames") or 0)
            if ttype != "cut" and df > 0:
                tdur = float(TL.frame_to_time(df, fps))
                cx = self._t_to_x(float(s["start"]))
                bw = max(10.0, tdur * self.px_per_sec)
                rx = cx - bw / 2.0 if TR.is_xfade(ttype) else cx
                p.fillRect(QRectF(rx, ty + 3, bw, th - 6), QColor("#a855f7"))
                p.setPen(QColor("#ffffff"))
                p.drawText(QRectF(rx + 2, ty + 2, bw - 4, th - 4), Qt.AlignmentFlag.AlignCenter, ttype[:6])

        # Track 4: Subtitles / text_overlay
        suby, subh = self._track_y("subtitles")
        for ev in self.subtitle_events:
            x0, x1 = self._t_to_x(float(ev["abs_start"])), self._t_to_x(float(ev["abs_end"]))
            col = QColor("#0284c7") if ev["kind"] == "text_overlay" else QColor("#0f766e")
            p.fillRect(QRectF(x0, suby + 3, max(4.0, x1 - x0), subh - 6), col)
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(x0 + 3, suby + 2, max(0.0, x1 - x0 - 6), subh - 4),
                       Qt.AlignmentFlag.AlignVCenter, ev["text"].replace("\n", " "))

        # Track 5: Audio Waveform
        wy, wh = self._track_y("waveform")
        if self.waveform:
            mid = wy + wh / 2.0
            n = len(self.waveform)
            p.setPen(QColor("#38bdf8"))
            for i, amp in enumerate(self.waveform):
                t_i = (i / max(1, n - 1)) * dur
                x = int(self._t_to_x(t_i))
                bar = amp * (wh * 0.44)
                p.drawLine(x, int(mid - bar), x, int(mid + bar))

        # Track 6: Beats & Downbeats
        by, bh = self._track_y("beats")
        p.setPen(QColor("#f59e0b"))
        for bt in self.beats:
            if 0.0 <= bt <= dur:
                x = int(self._t_to_x(bt))
                p.drawLine(x, by + 8, x, by + bh - 2)
        p.setPen(QPen(QColor("#ef4444"), 2))
        for dbt in self.downbeats:
            if 0.0 <= dbt <= dur:
                x = int(self._t_to_x(dbt))
                p.drawLine(x, by + 2, x, by + bh - 2)

        # Track 7: Lyrics Lines
        ly, lh = self._track_y("lyrics")
        for ln in self.lyrics_lines:
            if ln["end"] < 0 or ln["start"] > dur:
                continue
            x0, x1 = self._t_to_x(max(0.0, ln["start"])), self._t_to_x(min(dur, ln["end"]))
            col = QColor("#334155") if ln.get("status") != "aligned" else QColor("#1e3a5f")
            p.fillRect(QRectF(x0 + 1, ly + 3, max(3.0, x1 - x0 - 2), lh - 6), col)
            p.setPen(QColor("#e2e8f0"))
            p.drawText(QRectF(x0 + 4, ly + 2, max(0.0, x1 - x0 - 6), lh - 4),
                       Qt.AlignmentFlag.AlignVCenter, ln["text"])

        # Drag preview cut line
        if self._drag_cut_idx is not None and self._drag_frame is not None:
            dt = float(TL.frame_to_time(self._drag_frame, fps))
            dx = int(self._t_to_x(dt))
            p.setPen(QPen(QColor("#facc15"), 2, Qt.PenStyle.DashLine))
            p.drawLine(dx, RULER_H, dx, h)

        # Playhead line
        px = int(self._t_to_x(self.playhead_s))
        p.setPen(QPen(QColor("#ffffff"), 2))
        p.drawLine(px, 0, px, h)
        p.end()


class EditingTab(QWidget):
    """Zakładka „Montaż” (P6): pełny edytor osi czasu, podgląd i eksport teledysku."""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.bundle = None
        self.plan: dict | None = None
        self.store: STORE.EditingStore | None = None
        self.preview_cache: PREV.PreviewCache | None = None
        self.sub_events: list[dict] = []
        self.selected_shot_id: str | None = None
        self.export_worker: ExportWorker | None = None
        self._cur_video_shot: str | None = None
        self._cur_video_src: str | None = None
        self._waveform_audio_path: str | None = None
        self.preview_log: list[dict] = []
        self._last_validation: dict | None = None

        root = QVBoxLayout(self)

        # ---- Top bar: editing mode, intensity, replan, undo/redo, auto-create
        bar = QHBoxLayout()
        self.header = QLabel("Otwórz projekt z wynikami P1–P5.")
        self.header.setWordWrap(True)
        bar.addWidget(self.header, 1)

        bar.addWidget(QLabel("Tryb:"))
        self.mode_combo = QComboBox()
        for k, lbl in PLAN.EDIT_MODES.items():
            self.mode_combo.addItem(lbl, k)
        bar.addWidget(self.mode_combo)

        bar.addWidget(QLabel("Intensywność:"))
        self.intensity_slider = QSlider(Qt.Orientation.Horizontal)
        self.intensity_slider.setRange(0, 100)
        self.intensity_slider.setValue(50)
        self.intensity_slider.setFixedWidth(120)
        self.intensity_lbl = QLabel("50%")
        self.intensity_slider.valueChanged.connect(lambda v: self.intensity_lbl.setText(f"{v}%"))
        bar.addWidget(self.intensity_slider)
        bar.addWidget(self.intensity_lbl)

        self.btn_replan = QPushButton("Przelicz montaż")
        self.btn_replan.clicked.connect(self.replan_montage)
        bar.addWidget(self.btn_replan)

        self.chk_snap = QCheckBox("Przyciągaj do beatów")
        self.chk_snap.setChecked(True)
        self.chk_snap.toggled.connect(self._on_snap_toggled)
        bar.addWidget(self.chk_snap)

        self.btn_undo = QPushButton("Cofnij")
        self.btn_undo.clicked.connect(self.undo)
        self.btn_undo.setEnabled(False)
        bar.addWidget(self.btn_undo)

        self.btn_redo = QPushButton("Ponów")
        self.btn_redo.clicked.connect(self.redo)
        self.btn_redo.setEnabled(False)
        bar.addWidget(self.btn_redo)

        self.btn_save = QPushButton("Zapisz plan")
        self.btn_save.clicked.connect(self.save_plan)
        bar.addWidget(self.btn_save)

        self.btn_auto = QPushButton("Utwórz teledysk automatycznie")
        self.btn_auto.setStyleSheet("background:#1d6f42;font-weight:700;")
        self.btn_auto.clicked.connect(self.run_auto_mode)
        bar.addWidget(self.btn_auto)
        root.addLayout(bar)

        # ---- Upper splitter: Preview player (left) + Inspector tabs (right)
        top_split = QSplitter(Qt.Orientation.Horizontal)

        # Left: real-time video preview + transport + subtitle overlay
        prev_box = QWidget()
        pl = QVBoxLayout(prev_box)
        pl.setContentsMargins(0, 0, 0, 0)

        from src.gui.postprocess_panel import OverlayVideoView
        self.vwidget = OverlayVideoView()  # P7 §12: subtitles drawn on the picture (same events as the ASS burn-in)
        self.vwidget.setMinimumSize(520, 292)
        pl.addWidget(self.vwidget, 1)

        self.sub_preview_lbl = QLabel("")
        self.sub_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sub_preview_lbl.setWordWrap(True)
        self.sub_preview_lbl.setStyleSheet(
            "background:#0c0f15;color:#ffffff;font-size:12pt;font-weight:600;padding:6px;border-top:1px solid #2c313c;"
        )
        pl.addWidget(self.sub_preview_lbl)

        # Transport controls (master clock = main.player original audio)
        tr_row = QHBoxLayout()
        self.btn_play = QPushButton("▶ Odtwórz teledysk")
        self.btn_play.clicked.connect(self.toggle_play)
        tr_row.addWidget(self.btn_play)

        self.btn_prev_f = QPushButton("◀ -1 kl.")
        self.btn_prev_f.clicked.connect(lambda: self.step_frames(-1))
        tr_row.addWidget(self.btn_prev_f)

        self.btn_next_f = QPushButton("+1 kl. ▶")
        self.btn_next_f.clicked.connect(lambda: self.step_frames(1))
        tr_row.addWidget(self.btn_next_f)

        self.tc_lbl = QLabel("00:00:00:00 · kl. 0")
        tr_row.addWidget(self.tc_lbl)
        tr_row.addStretch(1)

        tr_row.addWidget(QLabel("Zoom:"))
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(8, 180)
        self.zoom_slider.setValue(28)
        self.zoom_slider.setFixedWidth(120)
        self.zoom_slider.valueChanged.connect(lambda v: self.timeline.set_zoom(float(v)))
        tr_row.addWidget(self.zoom_slider)
        pl.addLayout(tr_row)

        self.vplayer = QMediaPlayer(self)
        self.vaudio = QAudioOutput(self)
        self.vaudio.setVolume(0.0)
        self.vaudio.setMuted(True)  # Audio ALWAYS comes from original music track (main.player)
        self.vplayer.setAudioOutput(self.vaudio)
        self.vplayer.setVideoOutput(self.vwidget.video_sink_item())
        self.main.player.positionChanged.connect(self.on_audio_position)

        top_split.addWidget(prev_box)

        # Right: 3 sub-tabs (Ujęcie | Napisy | Eksport)
        self.right_tabs = QTabWidget()
        self._build_shot_inspector()
        self._build_subtitles_panel()
        self._build_export_panel()
        from src.gui.postprocess_panel import PostprocessPanel
        self.p7_panel = PostprocessPanel(self)
        self.right_tabs.addTab(self.p7_panel, "Produkcja P7")
        top_split.addWidget(self.right_tabs)
        top_split.setSizes([640, 640])

        # ---- Bottom: 7-track scrollable timeline
        tl_scroll = QScrollArea()
        tl_scroll.setWidgetResizable(False)
        tl_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.timeline = MultiTrackTimeline()
        self.timeline.seek_requested.connect(self.seek_to_seconds)
        self.timeline.shot_selected.connect(self.select_shot)
        self.timeline.cut_moved.connect(self.move_cut_boundary)
        tl_scroll.setWidget(self.timeline)
        tl_scroll.setMinimumHeight(self.timeline.minimumHeight() + 20)
        tl_scroll.setMaximumHeight(self.timeline.minimumHeight() + 24)

        vsplit = QSplitter(Qt.Orientation.Vertical)
        vsplit.addWidget(top_split)
        vsplit.addWidget(tl_scroll)
        vsplit.setSizes([520, 260])
        root.addWidget(vsplit, 1)

    # ----------------------------------------------------------- sub-panels
    def _build_shot_inspector(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        w = QWidget()
        lay = QVBoxLayout(w)

        self.shot_info = QLabel("Zaznacz ujęcie na osi czasu.")
        self.shot_info.setWordWrap(True)
        lay.addWidget(self.shot_info)

        form = QFormLayout()
        self.cb_clip_swap = QComboBox()
        self.cb_clip_swap.currentIndexChanged.connect(self._apply_shot_edits)
        form.addRow("Klip (CLIP_ID):", self.cb_clip_swap)

        rng_row = QHBoxLayout()
        self.sp_src_in = QSpinBox()
        self.sp_src_in.setRange(0, 10000)
        self.sp_src_in.valueChanged.connect(self._apply_shot_edits)
        self.sp_src_out = QSpinBox()
        self.sp_src_out.setRange(1, 10000)
        self.sp_src_out.valueChanged.connect(self._apply_shot_edits)
        rng_row.addWidget(QLabel("Od kl.:"))
        rng_row.addWidget(self.sp_src_in)
        rng_row.addWidget(QLabel("Do kl.:"))
        rng_row.addWidget(self.sp_src_out)
        form.addRow("Zakres źródła:", rng_row)

        self.sp_speed = QDoubleSpinBox()
        self.sp_speed.setRange(0.5, 2.0)
        self.sp_speed.setSingleStep(0.05)
        self.sp_speed.setValue(1.0)
        self.sp_speed.valueChanged.connect(self._apply_shot_edits)
        form.addRow("Prędkość odtwarzania:", self.sp_speed)

        tr_row = QHBoxLayout()
        self.cb_transition = QComboBox()
        for k, v in TR.TRANSITIONS.items():
            self.cb_transition.addItem(v["label_pl"], k)
        self.cb_transition.currentIndexChanged.connect(self._apply_shot_edits)
        self.sp_tr_frames = QSpinBox()
        self.sp_tr_frames.setRange(0, 48)
        self.sp_tr_frames.setValue(12)
        self.sp_tr_frames.valueChanged.connect(self._apply_shot_edits)
        tr_row.addWidget(self.cb_transition, 1)
        tr_row.addWidget(QLabel("Kl.:"))
        tr_row.addWidget(self.sp_tr_frames)
        form.addRow("Przejście wejściowe:", tr_row)

        self.chk_lock = QCheckBox("Zablokuj ujęcie (chronione przed przeliczeniem montażu)")
        self.chk_lock.toggled.connect(self._apply_shot_edits)
        form.addRow(self.chk_lock)
        lay.addLayout(form)

        # Color grading box
        cg = QGroupBox("Korekcja kolorów (opcjonalna, nieniszcząca)")
        cf = QFormLayout(cg)
        self.chk_color_en = QCheckBox("Włącz korekcję kolorystyczną")
        self.chk_color_en.toggled.connect(self._apply_color_edits)
        cf.addRow(self.chk_color_en)

        self.sp_bright = QDoubleSpinBox()
        self.sp_bright.setRange(-0.3, 0.3)
        self.sp_bright.setSingleStep(0.02)
        self.sp_bright.valueChanged.connect(self._apply_color_edits)
        cf.addRow("Jasność:", self.sp_bright)

        self.sp_contrast = QDoubleSpinBox()
        self.sp_contrast.setRange(0.5, 1.8)
        self.sp_contrast.setSingleStep(0.05)
        self.sp_contrast.setValue(1.0)
        self.sp_contrast.valueChanged.connect(self._apply_color_edits)
        cf.addRow("Kontrast:", self.sp_contrast)

        self.sp_sat = QDoubleSpinBox()
        self.sp_sat.setRange(0.0, 2.0)
        self.sp_sat.setSingleStep(0.05)
        self.sp_sat.setValue(1.0)
        self.sp_sat.valueChanged.connect(self._apply_color_edits)
        cf.addRow("Nasycenie:", self.sp_sat)

        self.btn_harmonize = QPushButton("Wyrównaj subtelnie ekspozycję w scenie (zachowaj paletę)")
        self.btn_harmonize.clicked.connect(self.harmonize_scene_colors)
        cf.addRow(self.btn_harmonize)
        lay.addWidget(cg)

        # Direct jump to P5 regeneration
        btn_row = QHBoxLayout()
        self.btn_regen_p5 = QPushButton("Regeneruj ten klip w zakładce Wideo (P5)")
        self.btn_regen_p5.clicked.connect(self.jump_to_p5_clip)
        btn_row.addWidget(self.btn_regen_p5)
        lay.addLayout(btn_row)
        lay.addStretch(1)

        scroll.setWidget(w)
        self.right_tabs.addTab(scroll, "Ujęcie i kolory")

    def _build_subtitles_panel(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        w = QWidget()
        lay = QVBoxLayout(w)

        self.chk_sub_all = QCheckBox("Włącz napisy (odznacz, aby wyłączyć wszystkie napisy)")
        self.chk_sub_all.setChecked(True)
        self.chk_sub_all.toggled.connect(self._apply_subtitle_edits)
        lay.addWidget(self.chk_sub_all)

        toggles = QHBoxLayout()
        self.chk_sub_overlay = QCheckBox("text_overlay ze scenariusza")
        self.chk_sub_overlay.setChecked(True)
        self.chk_sub_overlay.toggled.connect(self._apply_subtitle_edits)
        self.chk_sub_lyrics = QCheckBox("Tekst piosenki (P2)")
        self.chk_sub_lyrics.setChecked(False)
        self.chk_sub_lyrics.toggled.connect(self._apply_subtitle_edits)
        toggles.addWidget(self.chk_sub_overlay)
        toggles.addWidget(self.chk_sub_lyrics)
        lay.addLayout(toggles)

        form = QFormLayout()
        self.ed_title = QLineEdit()
        self.ed_title.setPlaceholderText("Opcjonalny tytuł utworu…")
        self.ed_title.textChanged.connect(self._apply_subtitle_edits)
        form.addRow("Tytuł:", self.ed_title)

        self.ed_opening = QLineEdit()
        self.ed_opening.setPlaceholderText("Napisy początkowe…")
        self.ed_opening.textChanged.connect(self._apply_subtitle_edits)
        form.addRow("Napisy początkowe:", self.ed_opening)

        self.ed_closing = QLineEdit()
        self.ed_closing.setPlaceholderText("Napisy końcowe…")
        self.ed_closing.textChanged.connect(self._apply_subtitle_edits)
        form.addRow("Napisy końcowe:", self.ed_closing)

        self.cb_font = QComboBox()
        self.cb_font.addItems(SUB.DEFAULT_FONTS)
        self.cb_font.currentIndexChanged.connect(self._apply_subtitle_edits)
        form.addRow("Font (PL UTF-8):", self.cb_font)

        st_row = QHBoxLayout()
        self.cb_sub_pos = QComboBox()
        for k, v in SUB.POSITIONS.items():
            self.cb_sub_pos.addItem(v["label_pl"], k)
        self.cb_sub_pos.currentIndexChanged.connect(self._apply_subtitle_edits)
        self.sp_sub_size = QSpinBox()
        self.sp_sub_size.setRange(16, 120)
        self.sp_sub_size.setValue(44)
        self.sp_sub_size.valueChanged.connect(self._apply_subtitle_edits)
        st_row.addWidget(self.cb_sub_pos, 1)
        st_row.addWidget(QLabel("Rozmiar:"))
        st_row.addWidget(self.sp_sub_size)
        form.addRow("Pozycja i rozmiar:", st_row)

        col_row = QHBoxLayout()
        self.ed_sub_color = QLineEdit("#FFFFFF")
        self.ed_sub_color.setFixedWidth(85)
        self.ed_sub_color.textChanged.connect(self._apply_subtitle_edits)
        btn_pick_c = QPushButton("Kolor…")
        btn_pick_c.clicked.connect(self._pick_sub_color)
        self.sp_sub_opacity = QDoubleSpinBox()
        self.sp_sub_opacity.setRange(0.1, 1.0)
        self.sp_sub_opacity.setSingleStep(0.1)
        self.sp_sub_opacity.setValue(1.0)
        self.sp_sub_opacity.valueChanged.connect(self._apply_subtitle_edits)
        self.sp_sub_outline = QDoubleSpinBox()
        self.sp_sub_outline.setRange(0.0, 8.0)
        self.sp_sub_outline.setSingleStep(0.5)
        self.sp_sub_outline.setValue(2.5)
        self.sp_sub_outline.valueChanged.connect(self._apply_subtitle_edits)
        col_row.addWidget(self.ed_sub_color)
        col_row.addWidget(btn_pick_c)
        col_row.addWidget(QLabel("Przezr.:"))
        col_row.addWidget(self.sp_sub_opacity)
        col_row.addWidget(QLabel("Obrys:"))
        col_row.addWidget(self.sp_sub_outline)
        form.addRow("Kolor i obrys:", col_row)

        self.cb_sub_anim = QComboBox()
        for k, lbl in SUB.ANIMATIONS.items():
            self.cb_sub_anim.addItem(lbl, k)
        self.cb_sub_anim.setCurrentIndex(1)  # fade
        self.cb_sub_anim.currentIndexChanged.connect(self._apply_subtitle_edits)
        form.addRow("Animacja:", self.cb_sub_anim)
        lay.addLayout(form)

        self.sub_table = QTableWidget(0, 4)
        self.sub_table.setHorizontalHeaderLabels(["Rodzaj", "Start [s]", "Koniec [s]", "Treść"])
        self.sub_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.sub_table.setMaximumHeight(160)
        lay.addWidget(self.sub_table)

        scroll.setWidget(w)
        self.right_tabs.addTab(scroll, "Napisy")

    def _build_export_panel(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        w = QWidget()
        lay = QVBoxLayout(w)

        form = QFormLayout()
        self.cb_format = QComboBox()
        for label, data in [
            ("MP4 — H.264 (AVC)", ("mp4", "h264")),
            ("MP4 — H.265 (HEVC)", ("mp4", "h265")),
            ("MP4 — AV1", ("mp4", "av1")),
            ("MKV — H.264 + oryginalne audio (bez rekompresji)", ("mkv", "h264")),
            ("MKV — H.265 + oryginalne audio (bez rekompresji)", ("mkv", "h265")),
        ]:
            self.cb_format.addItem(label, data)
        form.addRow("Format i kodek:", self.cb_format)

        self.cb_backend = QComboBox()
        self.cb_backend.addItem("NVENC (GPU RTX 5070 Ti)", True)
        self.cb_backend.addItem("CPU fallback (programowy)", False)
        form.addRow("Enkoder:", self.cb_backend)

        self.cb_quality = QComboBox()
        for k, v in REND.QUALITY_PRESETS.items():
            self.cb_quality.addItem(v["label_pl"], k)
        self.cb_quality.setCurrentIndex(1)
        form.addRow("Jakość:", self.cb_quality)

        geo_row = QHBoxLayout()
        self.cb_res = QComboBox()
        self._fill_res_combo("16:9")
        self.cb_fps = QComboBox()
        for f in (24, 30, 25):
            self.cb_fps.addItem(f"{f} FPS", f)
        geo_row.addWidget(self.cb_res, 1)
        geo_row.addWidget(self.cb_fps)
        form.addRow("Rozdzielczość i FPS:", geo_row)

        self.cb_fit = QComboBox()
        for k, lbl in NORM.FIT_MODES.items():
            self.cb_fit.addItem(lbl, k)
        form.addRow("Dopasowanie obrazu:", self.cb_fit)

        self.cb_audio_mode = QComboBox()
        self.cb_audio_mode.addItem("Automatyczny (kopia lub AAC 320k dla MP4)", "auto")
        self.cb_audio_mode.addItem("Kopia oryginalnego strumienia bez rekompresji", "copy")
        self.cb_audio_mode.addItem("AAC 320 kbps (uniwersalny MP4)", "aac")
        form.addRow("Audio:", self.cb_audio_mode)

        self.chk_norm_audio = QCheckBox("Normalizacja głośności audio (domyślnie wyłączona)")
        form.addRow(self.chk_norm_audio)

        rng_row = QHBoxLayout()
        self.chk_excerpt = QCheckBox("Tylko fragment:")
        self.sp_ex_start = QDoubleSpinBox()
        self.sp_ex_start.setRange(0.0, 3600.0)
        self.sp_ex_end = QDoubleSpinBox()
        self.sp_ex_end.setRange(0.5, 3600.0)
        self.sp_ex_end.setValue(30.0)
        rng_row.addWidget(self.chk_excerpt)
        rng_row.addWidget(self.sp_ex_start)
        rng_row.addWidget(QLabel("–"))
        rng_row.addWidget(self.sp_ex_end)
        rng_row.addWidget(QLabel("s"))
        form.addRow("Zakres:", rng_row)

        self.chk_allow_draft = QCheckBox("Zezwól na eksport roboczy z niezaakceptowanymi klipami")
        form.addRow(self.chk_allow_draft)
        lay.addLayout(form)

        btn_row = QHBoxLayout()
        self.btn_export = QPushButton("Eksportuj teledysk")
        self.btn_export.setStyleSheet("background:#2563eb;font-weight:700;")
        self.btn_export.clicked.connect(self.start_export)
        self.btn_cancel_export = QPushButton("Anuluj eksport")
        self.btn_cancel_export.setEnabled(False)
        self.btn_cancel_export.clicked.connect(self.cancel_export)
        btn_row.addWidget(self.btn_export)
        btn_row.addWidget(self.btn_cancel_export)
        lay.addLayout(btn_row)

        self.export_bar = QProgressBar()
        self.export_bar.setRange(0, 100)
        lay.addWidget(self.export_bar)

        self.export_stats = QLabel("Gotowy do eksportu.")
        self.export_stats.setWordWrap(True)
        lay.addWidget(self.export_stats)

        self.export_log = QPlainTextEdit()
        self.export_log.setReadOnly(True)
        self.export_log.setMaximumHeight(130)
        lay.addWidget(self.export_log)

        scroll.setWidget(w)
        self.right_tabs.addTab(scroll, "Eksport")

    # ----------------------------------------------------------- lifecycle
    def project_dir(self) -> Path | None:
        if not self.main.current:
            return None
        return paths.project_dir(self.main.current)

    def audio_changed(self):
        self.bundle = None
        self.plan = None
        self.store = None
        self.preview_cache = None
        self.selected_shot_id = None
        self._cur_video_shot = None
        self._cur_video_src = None
        self._waveform_audio_path = None
        self.vplayer.stop()
        self.timeline.set_data(None)
        self.header.setText("Otwórz projekt z wynikami P1–P5.")

    def _fill_res_combo(self, aspect):
        """1.0.1: resolutions in the project format (16:9 or 9:16); the renderer always exports in that format."""
        from src.production import formats as FMT
        if getattr(self, "_res_aspect", None) == aspect:
            return
        self._res_aspect = aspect
        cur = self.cb_res.currentIndex()
        self.cb_res.clear()
        items = [("720p (domyślna SDR)", (1280, 720)), ("1080p (Full HD)", (1920, 1080)),
                 ("natywna LTX", (1280, 704)), ("480p", (854, 480))]
        for lbl, wh in items:
            w, h = FMT.orient(*wh, aspect) if aspect in FMT.ASPECTS else wh
            self.cb_res.addItem(f"{w}×{h} ({lbl})", (w, h))
        self.cb_res.setCurrentIndex(max(0, cur))

    def refresh(self, force_reload: bool = False):
        pdir = self.project_dir()
        if not pdir or not pdir.exists():
            self.header.setText("Otwórz utwór z analizą P1–P5.")
            return
        from src.production import formats as FMT
        self._fill_res_combo(FMT.project_aspect(pdir) or "16:9")
        try:
            self.bundle = VAL.load_project_bundle(pdir, probe_clips=True)
        except Exception as exc:
            self.header.setText(f"Brak kompletu plików P1–P5: {exc}")
            return

        self.store = STORE.EditingStore(pdir)
        self.preview_cache = PREV.PreviewCache(pdir)

        if self.plan is None or force_reload:
            loaded = self.store.load()
            if loaded and loaded.get("shots"):
                self.plan = loaded
            else:
                self.plan = PLAN.build_editing_plan(self.bundle, mode="script", intensity=0.5, target_fps=24)
                shots, _ = SEL.select_segments_for_shots(self.plan["shots"], self.bundle, target_fps=24)
                self.plan["shots"] = shots
                self.store.save(self.plan)

        self._last_validation = VAL.validate_sources(
            self.bundle, shots=self.plan["shots"],
            fps=(self.plan.get("video") or {}).get("fps_rational") or 24,
            allow_draft=self.chk_allow_draft.isChecked(),
        )

        # Decode waveform once per audio file
        wf = None
        ap = str(self.bundle.audio_path) if self.bundle.audio_path else None
        if ap and ap != self._waveform_audio_path:
            wf = _decode_waveform_envelope(self.bundle.audio_path)
            self._waveform_audio_path = ap

        self._sync_ui_from_plan(waveform=wf)

        if self.plan.get("shots") and not self.selected_shot_id:
            self.select_shot(self.plan["shots"][0]["id"])

    def _sync_ui_from_plan(self, waveform=None):
        if not self.plan:
            return
        self.sub_events = SUB.build_subtitle_events(
            self.plan, lyrics_alignment=self.bundle.lyrics_alignment if self.bundle else None
        )
        self.timeline.set_data(self.plan, self.bundle, self.sub_events, waveform=waveform)

        val = self._last_validation or {}
        ed = self.plan.get("editing") or {}
        rng = ed.get("range_seconds") or [0.0, 0.0]
        self.header.setText(
            f"Projekt: {self.plan.get('project_id')} ({self.plan.get('director_version')}) · "
            f"{len(self.plan.get('shots') or [])} ujęć · {rng[1]:.2f} s @ {self.plan['video']['fps_rational']} FPS · "
            f"klipy zaakceptowane: {val.get('accepted_clips_count', 0)}/{val.get('used_clips_count', 0)}"
        )

        # Populate clip swap dropdown
        with QSignalBlocker(self.cb_clip_swap):
            self.cb_clip_swap.clear()
            for cid in sorted((self.bundle.video_assets.get("clips") or {}).keys()) if self.bundle else []:
                self.cb_clip_swap.addItem(cid, cid)

        # Sync subtitle controls
        scfg = self.plan.get("subtitles") or {}
        st = scfg.get("style") or {}
        for w, fn in [
            (self.chk_sub_all, lambda: self.chk_sub_all.setChecked(bool(scfg.get("enabled", True)))),
            (self.chk_sub_overlay, lambda: self.chk_sub_overlay.setChecked(bool(scfg.get("show_text_overlay", True)))),
            (self.chk_sub_lyrics, lambda: self.chk_sub_lyrics.setChecked(bool(scfg.get("show_lyrics", False)))),
            (self.ed_title, lambda: self.ed_title.setText(scfg.get("title") or "")),
            (self.ed_opening, lambda: self.ed_opening.setText(scfg.get("opening_credits") or "")),
            (self.ed_closing, lambda: self.ed_closing.setText(scfg.get("closing_credits") or "")),
            (self.sp_sub_size, lambda: self.sp_sub_size.setValue(int(st.get("font_size") or 44))),
            (self.ed_sub_color, lambda: self.ed_sub_color.setText(st.get("color") or "#FFFFFF")),
            (self.sp_sub_opacity, lambda: self.sp_sub_opacity.setValue(float(st.get("opacity", 1.0)))),
            (self.sp_sub_outline, lambda: self.sp_sub_outline.setValue(float(st.get("outline_width", 2.5)))),
        ]:
            with QSignalBlocker(w):
                fn()

        # Fill subtitle table
        self.sub_table.setRowCount(len(self.sub_events))
        for r, ev in enumerate(self.sub_events):
            for c, txt in enumerate((ev["kind"], f"{ev['abs_start']:.2f}", f"{ev['abs_end']:.2f}", ev["text"])):
                self.sub_table.setItem(r, c, QTableWidgetItem(str(txt)))

        self._update_undo_buttons()
        if self.selected_shot_id:
            self._populate_shot_inspector(self.selected_shot_id)

    def _update_undo_buttons(self):
        self.btn_undo.setEnabled(bool(self.store and self.store.can_undo()))
        self.btn_redo.setEnabled(bool(self.store and self.store.can_redo()))

    # ----------------------------------------------------------- editing actions
    def _push_undo(self):
        if self.store and self.plan:
            self.store.push_undo(self.plan)
            self._update_undo_buttons()

    def undo(self):
        if not self.store or not self.plan:
            return
        prev = self.store.undo(self.plan)
        if prev is not None:
            self.plan = prev
            self._sync_ui_from_plan()

    def redo(self):
        if not self.store or not self.plan:
            return
        nxt = self.store.redo(self.plan)
        if nxt is not None:
            self.plan = nxt
            self._sync_ui_from_plan()

    def save_plan(self):
        if self.store and self.plan:
            p = self.store.save(self.plan)
            self.export_log.appendPlainText(f"Zapisano plan montażu: {p}")

    def _on_snap_toggled(self, checked: bool):
        self.timeline.snap_to_beats = bool(checked)

    def replan_montage(self):
        if not self.bundle or not self.plan:
            return
        self._push_undo()
        mode = self.mode_combo.currentData()
        intensity = self.intensity_slider.value() / 100.0
        fps = TL.parse_rational((self.plan.get("video") or {}).get("fps_rational") or 24)
        new_plan = PLAN.build_editing_plan(
            self.bundle, mode=mode, intensity=intensity, target_fps=fps,
            existing_shots=self.plan["shots"],
        )
        new_plan["subtitles"] = copy.deepcopy(self.plan.get("subtitles") or new_plan["subtitles"])
        new_plan["color_grading"] = copy.deepcopy(self.plan.get("color_grading") or new_plan["color_grading"])
        new_plan["shots"], _ = SEL.select_segments_for_shots(new_plan["shots"], self.bundle, target_fps=fps, preserve_locked=True)
        self.plan = new_plan
        self._sync_ui_from_plan()
        if new_plan.get("conflicts"):
            msg = "\n\n".join(c["message_pl"] + "\n  • " + "\n  • ".join(c.get("suggestions_pl") or []) for c in new_plan["conflicts"][:4])
            self.export_log.appendPlainText("Konflikty montażu:\n" + msg)

    def select_shot(self, shot_id: str):
        self.selected_shot_id = shot_id
        self.timeline.set_selected_shot(shot_id)
        self._populate_shot_inspector(shot_id)

    def _shot_by_id(self, shot_id: str) -> dict | None:
        if not self.plan:
            return None
        return next((s for s in self.plan.get("shots") or [] if s["id"] == shot_id), None)

    def _populate_shot_inspector(self, shot_id: str):
        s = self._shot_by_id(shot_id)
        if not s:
            return
        cid = s.get("clip_id") or "—"
        cm = ((self.bundle.video_assets.get("clips") or {}).get(cid) if self.bundle else None) or {}
        vrec = ((self.bundle.video_assets.get("videos") or {}).get(cm.get("chosen")) if (self.bundle and cm.get("chosen")) else None) or {}
        qc = vrec.get("qc") or {}
        qc_w = qc.get("warnings_pl") or []
        probe = (self.bundle.clip_probes.get(cid) if self.bundle else None) or {}
        max_f = int((probe.get("video") or {}).get("num_frames") or 121)

        self.shot_info.setText(
            f"<b>{s['id']}</b> · <b>{cid}</b> · Scena {s.get('scene_id', '—')}<br>"
            f"Czas: {s['start']:.3f}–{s['end']:.3f} s ({s['timecode_in']}–{s['timecode_out']}, {s['duration_frames']} kl.)<br>"
            f"Zakres źródła: kl. {s.get('source_in_frame', 0)}–{s.get('source_out_frame', 0)} / {max_f} "
            f"({s.get('source_in', 0):.2f}–{s.get('source_out', 0):.2f} s)<br>"
            f"Status QC: {cm.get('status', 'brak')} ({len(qc_w)} uwag) · "
            f"Akceptacja: {'TAK' if cm.get('accepted') else 'NIE'} · "
            f"Gotowy do produkcji: {'TAK' if cm.get('production_ready') else 'NIE'}"
        )

        with QSignalBlocker(self.cb_clip_swap):
            idx = self.cb_clip_swap.findData(cid)
            if idx >= 0:
                self.cb_clip_swap.setCurrentIndex(idx)
        with QSignalBlocker(self.sp_src_in):
            self.sp_src_in.setMaximum(max(0, max_f - 1))
            self.sp_src_in.setValue(int(s.get("source_in_frame", 0)))
        with QSignalBlocker(self.sp_src_out):
            self.sp_src_out.setMaximum(max(1, max_f))
            self.sp_src_out.setValue(int(s.get("source_out_frame", max_f)))
        with QSignalBlocker(self.sp_speed):
            self.sp_speed.setValue(float(s.get("speed") or 1.0))
        tin = s.get("transition_in") or {"type": "cut", "duration_frames": 0}
        with QSignalBlocker(self.cb_transition):
            tidx = self.cb_transition.findData(tin.get("type", "cut"))
            if tidx >= 0:
                self.cb_transition.setCurrentIndex(tidx)
        with QSignalBlocker(self.sp_tr_frames):
            self.sp_tr_frames.setValue(int(tin.get("duration_frames") or 0))
        with QSignalBlocker(self.chk_lock):
            self.chk_lock.setChecked(bool(s.get("locked")))

        col = s.get("color") or {}
        with QSignalBlocker(self.chk_color_en):
            self.chk_color_en.setChecked(bool((self.plan.get("color_grading") or {}).get("enabled")))
        with QSignalBlocker(self.sp_bright):
            self.sp_bright.setValue(float(col.get("brightness", 0.0)))
        with QSignalBlocker(self.sp_contrast):
            self.sp_contrast.setValue(float(col.get("contrast", 1.0)))
        with QSignalBlocker(self.sp_sat):
            self.sp_sat.setValue(float(col.get("saturation", 1.0)))

    def _apply_shot_edits(self):
        if not self.plan or not self.selected_shot_id:
            return
        s = self._shot_by_id(self.selected_shot_id)
        if not s:
            return
        self._push_undo()
        new_cid = self.cb_clip_swap.currentData()
        if new_cid:
            s["clip_id"] = new_cid
        sin = self.sp_src_in.value()
        sout = max(sin + 1, self.sp_src_out.value())
        src_fps = TL.parse_rational(s.get("source_fps") or 24)
        s["source_in_frame"] = sin
        s["source_out_frame"] = sout
        s["source_in"] = TL.frame_to_float(sin, src_fps, 4)
        s["source_out"] = TL.frame_to_float(sout, src_fps, 4)
        s["manual_trim"] = True
        s["speed"] = round(float(self.sp_speed.value()), 3)
        anchors = self._a2v_anchors()
        if s.get("clip_id") in anchors:
            # 1.0.20: an LTX A2V shot is anchored to the song — trim / speed edits cannot shift it against the vocal
            fps_t = (self.plan.get("video") or {}).get("fps_rational") or 24
            locked = SV.lock_anchors([s], anchors, self.bundle.clip_probes, fps_t)[0]
            changed = (sin, round(float(self.sp_speed.value()), 3)) != (locked["source_in_frame"], 1.0)
            if changed and hasattr(self.main, "statusBar"):
                self.main.statusBar().showMessage(
                    f"{s['clip_id']}: ujęcie Lip-Sync (A2V) jest zakotwiczone w czasie utworu — zakres źródła i "
                    "prędkość 1,0 wynikają z pozycji ujęcia na osi.", 8000)
            s.clear()
            s.update(locked)
        ttype = self.cb_transition.currentData() or "cut"
        tframes = 0 if ttype == "cut" else max(2, self.sp_tr_frames.value())
        s["transition_in"] = {"type": ttype, "duration_frames": tframes}
        s["locked"] = self.chk_lock.isChecked()
        self.plan["shots"], _ = TR.validate_and_resolve_transitions(
            self.plan["shots"], self.bundle.clip_probes if self.bundle else {},
            target_fps=(self.plan.get("video") or {}).get("fps_rational") or 24,
        )
        self._sync_ui_from_plan()

    def _apply_color_edits(self):
        if not self.plan or not self.selected_shot_id:
            return
        s = self._shot_by_id(self.selected_shot_id)
        if not s:
            return
        self._push_undo()
        self.plan.setdefault("color_grading", {})["enabled"] = self.chk_color_en.isChecked()
        s["color"] = {
            "brightness": round(self.sp_bright.value(), 4),
            "contrast": round(self.sp_contrast.value(), 4),
            "saturation": round(self.sp_sat.value(), 4),
            "gamma": 1.0,
        }
        self._sync_ui_from_plan()

    def harmonize_scene_colors(self):
        if not self.plan or not self.bundle:
            return
        self._push_undo()
        _, sel_rep = SEL.select_segments_for_shots(
            self.plan["shots"], self.bundle,
            target_fps=(self.plan.get("video") or {}).get("fps_rational") or 24,
            preserve_locked=True,
        )
        adjs = COL.compute_scene_harmonization(self.plan["shots"], sel_rep["per_clip"])
        self.plan.setdefault("color_grading", {})["enabled"] = True
        self.plan["color_grading"]["auto_harmonize"] = True
        for sh in self.plan["shots"]:
            if sh["id"] in adjs:
                c = dict(sh.get("color") or {})
                c["brightness"] = adjs[sh["id"]]["brightness"]
                sh["color"] = c
        self._sync_ui_from_plan()
        self.export_log.appendPlainText(f"Zastosowano subtelną harmonizację ekspozycji wewnątrz scen ({len(adjs)} ujęć).")

    def _pick_sub_color(self):
        c = QColorDialog.getColor(QColor(self.ed_sub_color.text() or "#FFFFFF"), self, "Kolor napisów")
        if c.isValid():
            self.ed_sub_color.setText(c.name().upper())

    def _apply_subtitle_edits(self):
        if not self.plan:
            return
        self._push_undo()
        sc = self.plan.setdefault("subtitles", {})
        sc["enabled"] = self.chk_sub_all.isChecked()
        sc["show_text_overlay"] = self.chk_sub_overlay.isChecked()
        sc["show_lyrics"] = self.chk_sub_lyrics.isChecked()
        sc["title"] = self.ed_title.text()
        sc["opening_credits"] = self.ed_opening.text()
        sc["closing_credits"] = self.ed_closing.text()
        st = sc.setdefault("style", {})
        st["font_name"] = self.cb_font.currentText()
        st["position"] = self.cb_sub_pos.currentData() or "bottom"
        st["font_size"] = self.sp_sub_size.value()
        st["color"] = self.ed_sub_color.text() or "#FFFFFF"
        st["opacity"] = round(self.sp_sub_opacity.value(), 2)
        st["outline_width"] = round(self.sp_sub_outline.value(), 1)
        st["animation"] = self.cb_sub_anim.currentData() or "fade"
        self._sync_ui_from_plan()

    def move_cut_boundary(self, left_idx: int, new_frame: int):
        """Move cut point between shots[left_idx] and shots[left_idx+1] without gaps/overlaps."""
        if not self.plan:
            return
        shots = self.plan.get("shots") or []
        if left_idx < 0 or left_idx >= len(shots) - 1:
            return
        a, b = shots[left_idx], shots[left_idx + 1]
        if a.get("locked") or b.get("locked"):
            return
        fps = TL.parse_rational((self.plan.get("video") or {}).get("fps_rational") or 24)
        min_f = max(4, round(0.4 * float(fps)))
        lo = int(a["start_frame"]) + min_f
        hi = int(b["end_frame"]) - min_f
        anchors = self._a2v_anchors()
        probes = self.bundle.clip_probes if self.bundle else {}
        # 1.0.20: a cut may move into an LTX A2V shot only as far as its take reaches on the song axis
        for sh, side in ((a, 1), (b, 0)):
            an = anchors.get(sh.get("clip_id"))
            cov = SV.take_coverage(an, probes, sh.get("clip_id"), fps) if an else None
            if cov:
                if side == 1:
                    hi = min(hi, cov[1])
                else:
                    lo = max(lo, cov[0])
        if hi < lo:
            return
        nf = max(lo, min(hi, int(new_frame)))
        if nf == int(a["end_frame"]):
            return
        self._push_undo()
        a["end_frame"] = nf
        b["start_frame"] = nf
        for s in (a, b):
            sf, ef = int(s["start_frame"]), int(s["end_frame"])
            s["duration_frames"] = ef - sf
            s["start"] = TL.frame_to_float(sf, fps, 4)
            s["end"] = TL.frame_to_float(ef, fps, 4)
            s["duration"] = TL.frame_to_float(ef - sf, fps, 4)
            s["timecode_in"] = TL.format_timecode(sf, fps)
            s["timecode_out"] = TL.format_timecode(ef, fps)
            s["manual"] = True
            cid = s.get("clip_id")
            probe = self.bundle.clip_probes.get(cid) if (self.bundle and cid) else None
            src_fps = TL.parse_rational(((probe or {}).get("video") or {}).get("fps_rational") or fps)
            req = TL.map_source_frames_for_output(ef - sf, fps, src_fps, speed=float(s.get("speed") or 1.0))
            max_src = int(((probe or {}).get("video") or {}).get("num_frames") or req)
            sin = min(int(s.get("source_in_frame", 0)), max(0, max_src - req))
            s["source_in_frame"] = sin
            s["source_out_frame"] = min(max_src, sin + req)
            s["source_in"] = TL.frame_to_float(sin, src_fps, 4)
            s["source_out"] = TL.frame_to_float(s["source_out_frame"], src_fps, 4)
        if anchors:
            self.plan["shots"] = SV.lock_anchors(shots, anchors, probes, fps)
        self._sync_ui_from_plan()

    def _a2v_anchors(self) -> dict:
        return SV.anchors_from_assets(getattr(self.bundle, "video_assets", None)) if self.bundle else {}

    def jump_to_p5_clip(self):
        """Switch directly to P5 „Wideo” tab and highlight the current shot's CLIP_ID."""
        if not self.selected_shot_id:
            return
        s = self._shot_by_id(self.selected_shot_id)
        if not s or not s.get("clip_id"):
            return
        cid = s["clip_id"]
        if hasattr(self.main, "video_tab"):
            self.main.tabs.setCurrentWidget(self.main.video_tab)
            self.main.video_tab.refresh(keep=True)
            if hasattr(self.main.video_tab, "select_clip"):
                self.main.video_tab.select_clip(cid)

    # ----------------------------------------------------------- playback / preview (§11)
    def toggle_play(self):
        self.main.play_pause()
        playing = self.main.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        self.btn_play.setText("Ⅱ Pauza" if playing else "▶ Odtwórz teledysk")
        if not playing:
            self.vplayer.pause()

    def seek_to_seconds(self, seconds: float):
        self.main.player.setPosition(int(round(max(0.0, float(seconds)) * 1000)))
        self.on_audio_position(int(round(max(0.0, float(seconds)) * 1000)))

    def step_frames(self, delta: int):
        fps = TL.parse_rational((self.plan.get("video") or {}).get("fps_rational") or 24) if self.plan else Fraction(24, 1)
        cur_f = TL.time_to_frame(self.main.player.position() / 1000.0, fps)
        nxt_f = max(0, cur_f + int(delta))
        nxt_s = float(TL.frame_to_time(nxt_f, fps))
        self.main.player.pause()
        self.vplayer.pause()
        self.seek_to_seconds(nxt_s)

    def on_audio_position(self, ms: int):
        t = ms / 1000.0
        self.timeline.set_playhead(t)
        if not self.plan or not self.bundle:
            return
        fps = TL.parse_rational((self.plan.get("video") or {}).get("fps_rational") or 24)
        cur_f = TL.time_to_frame(t, fps)
        self.tc_lbl.setText(f"{TL.format_timecode(cur_f, fps)} · kl. {cur_f}")

        # Update synchronized subtitle overlay preview
        active_subs = PREV.active_subtitles_at_time(self.sub_events, t)
        self.sub_preview_lbl.setText(" | ".join(ev["text"].replace("\n", " ") for ev in active_subs))
        scfg = self.plan.get("subtitles") or {}
        self.vwidget.set_subtitles(active_subs if scfg.get("enabled", True) else [], scfg.get("style") or {},
                                   (self.plan.get("video") or {}).get("height") or 720)

        if not self.isVisible():
            return

        idx, shot = PREV.shot_at_time(self.plan, t)
        if shot is None:
            return

        playing = self.main.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if shot["id"] != self._cur_video_shot:
            self._cur_video_shot = shot["id"]
            cid = shot.get("clip_id")
            vp = self.bundle.clip_paths.get(cid) if cid else None
            use_proxy = False
            if self.preview_cache and self.preview_cache.shot_needs_proxy(
                shot, color_enabled=bool((self.plan.get("color_grading") or {}).get("enabled"))
            ):
                prev_sh = self.plan["shots"][idx - 1] if idx > 0 else None
                try:
                    px = self.preview_cache.render_shot_proxy(shot, prev_sh, self.bundle, self.plan)
                    if px and px.exists():
                        vp = px
                        use_proxy = True
                except Exception:
                    pass
            if vp and vp.exists():
                src_str = str(vp)
                if self._cur_video_src != src_str:
                    self.vplayer.setSource(QUrl.fromLocalFile(src_str))
                    self._cur_video_src = src_str
                src_t = (t - float(shot["start"])) if use_proxy else PREV.source_time_for_timeline_time(shot, t)
                self.vplayer.setPosition(int(round(max(0.0, src_t) * 1000)))
                if playing:
                    self.vplayer.play()
                else:
                    self.vplayer.pause()
            self.preview_log.append({
                "shot_id": shot["id"], "clip_id": cid, "player_s": round(t, 3),
                "shot_start": shot["start"], "used_proxy": use_proxy,
            })
        elif not playing:
            # Fine frame-by-frame scrub inside the same shot
            src_t = PREV.source_time_for_timeline_time(shot, t)
            self.vplayer.setPosition(int(round(max(0.0, src_t) * 1000)))

    # ----------------------------------------------------------- export & auto mode (§12, §13)
    def _export_params(self) -> dict:
        cont, codec = self.cb_format.currentData()
        w, h = self.cb_res.currentData()
        fps = self.cb_fps.currentData()
        rng = (self.sp_ex_start.value(), self.sp_ex_end.value()) if self.chk_excerpt.isChecked() else None
        return {
            "container": cont,
            "codec": codec,
            "prefer_hw": bool(self.cb_backend.currentData()),
            "quality": self.cb_quality.currentData(),
            "width": w, "height": h, "fps": fps,
            "fit_mode": self.cb_fit.currentData(),
            "audio_mode": self.cb_audio_mode.currentData(),
            "normalize_audio": self.chk_norm_audio.isChecked(),
            "range_seconds": rng,
            "allow_draft": self.chk_allow_draft.isChecked(),
        }

    def start_export(self, out_path: Path | None = None):
        if not self.plan or not self.bundle:
            return
        if self.export_worker and self.export_worker.isRunning():
            return
        p = self._export_params()
        val_shots = self.plan["shots"]
        if p["range_seconds"] is not None:
            t_fps = TL.parse_rational(p["fps"])
            rf0 = TL.time_to_frame(p["range_seconds"][0], t_fps)
            rf1 = TL.time_to_frame(p["range_seconds"][1], t_fps)
            val_shots = REND.slice_shots_for_range(self.plan["shots"], rf0, rf1, t_fps, self.bundle.clip_probes)
        val = VAL.validate_sources(
            self.bundle, shots=val_shots, fps=p["fps"],
            allow_draft=p["allow_draft"],
        )
        if not val["ready_to_export"]:
            issues = [x["message_pl"] for x in (val["blocking_errors"] + val["draft_only_issues"])[:10]]
            QMessageBox.warning(
                self, "Eksport zablokowany",
                "Nie można uruchomić eksportu finalnego:\n• " + "\n• ".join(issues)
                + "\n\nZaakceptuj klipy w zakładce Wideo lub zaznacz „Zezwól na eksport roboczy”.",
            )
            return

        if out_path is None:
            default_name = self.bundle.project_dir / f"{self.bundle.project_dir.name}_P6.{p['container']}"
            chosen, _ = QFileDialog.getSaveFileName(
                self, "Zapisz teledysk", str(default_name),
                f"Wideo (*.{p['container']})",
            )
            if not chosen:
                return
            out_path = Path(chosen)
        try:
            paths.ensure_inside(out_path, "eksport teledysku")
        except paths.ProjectWriteViolation as exc:
            QMessageBox.warning(self, "Zapis poza J:\\VClipMk", str(exc))
            return

        self.save_plan()
        plan_snap = copy.deepcopy(self.plan)
        bundle = self.bundle

        def _work(on_stage, on_progress, cancel_check):
            return REND.render_video(
                plan_snap, bundle, output_path=out_path,
                codec=p["codec"], prefer_hw=p["prefer_hw"], quality=p["quality"],
                width=p["width"], height=p["height"], fps=p["fps"],
                fit_mode=p["fit_mode"], audio_mode=p["audio_mode"],
                normalize_audio=p["normalize_audio"], range_seconds=p["range_seconds"],
                on_progress=on_progress, cancel_check=cancel_check,
            )

        self._launch_worker(_work, f"Eksport {out_path.name}")

    def run_auto_mode(self, out_path: Path | None = None):
        """One-click „Utwórz teledysk automatycznie” (§13)."""
        if not self.bundle:
            self.refresh()
        if not self.bundle:
            return
        if self.export_worker and self.export_worker.isRunning():
            return
        p = self._export_params()
        if out_path is None:
            out_path = self.bundle.project_dir / f"{self.bundle.project_dir.name}_AUTO.{p['container']}"
        mode = self.mode_combo.currentData()
        intensity = self.intensity_slider.value() / 100.0
        pdir = self.bundle.project_dir
        existing_plan = copy.deepcopy(self.plan) if self.plan else None

        def _work(on_stage, on_progress, cancel_check):
            return AUTO.auto_create_music_video(
                pdir, output_path=out_path, mode=mode, intensity=intensity,
                codec=p["codec"], prefer_hw=p["prefer_hw"], quality=p["quality"],
                width=p["width"], height=p["height"], fps=p["fps"],
                fit_mode=p["fit_mode"], audio_mode=p["audio_mode"],
                normalize_audio=p["normalize_audio"], range_seconds=p["range_seconds"],
                allow_draft=p["allow_draft"], existing_plan=existing_plan,
                on_stage=on_stage, on_progress=on_progress, cancel_check=cancel_check,
            )

        self._launch_worker(_work, f"Tryb automatyczny → {out_path.name}")

    def _launch_worker(self, fn, label: str):
        # 1.0.13 §8B: Release Qt players before rendering so Windows never locks the export destination (WinError 5)
        self.vplayer.stop()
        self.vplayer.setSource(QUrl())
        if self.bundle and self.bundle.project_dir:
            root = str(self.bundle.project_dir.resolve()).lower()
            for pl in self.window().findChildren(QMediaPlayer):
                src = pl.source().toLocalFile()
                if src and str(Path(src).resolve()).lower().startswith(root):
                    pl.stop()
                    pl.setSource(QUrl())
        self.export_bar.setValue(0)
        self.btn_export.setEnabled(False)
        self.btn_auto.setEnabled(False)
        self.btn_cancel_export.setEnabled(True)
        self.export_log.appendPlainText(f"Start: {label}")
        self.export_worker = ExportWorker(fn)
        self.export_worker.stage.connect(self._on_stage)
        self.export_worker.progress.connect(self._on_progress)
        self.export_worker.finished_result.connect(self._on_finished)
        self.export_worker.failed.connect(self._on_failed)
        self.export_worker.start()

    def cancel_export(self):
        if self.export_worker and self.export_worker.isRunning():
            self.export_worker.request_cancel()
            self.export_stats.setText("Anulowanie eksportu i usuwanie niepełnego pliku…")

    def _on_stage(self, ev: dict):
        self.export_log.appendPlainText(f"[{ev['step']}/{ev['total_steps']}] {ev['title_pl']}")
        self.export_stats.setText(ev["title_pl"])

    def _on_progress(self, ev: dict):
        self.export_bar.setValue(int(round(ev.get("percent", 0))))
        eta = f"{ev['eta_s']:.1f} s" if ev.get("eta_s") is not None else "—"
        sz = f"{ev['size_bytes'] / (1024 * 1024):.2f} MB" if ev.get("size_bytes") else "—"
        self.export_stats.setText(
            f"Klatka {ev.get('frame', 0)}/{ev.get('total_frames', 0)} ({ev.get('percent', 0):.1f}%) · "
            f"{ev.get('fps', 0):.1f} FPS · Czas: {ev.get('elapsed_s', 0):.1f} s · ETA: {eta} · "
            f"CPU: {ev.get('cpu_pct', '—')}% · GPU: {ev.get('gpu_util', '—')}% · Rozmiar: {sz}"
        )

    def _on_finished(self, res: dict):
        self.btn_export.setEnabled(True)
        self.btn_auto.setEnabled(True)
        self.btn_cancel_export.setEnabled(False)
        st = res.get("status")
        if st == "blocked":
            self.export_stats.setText(res.get("message_pl", "Eksport zablokowany."))
            self.export_log.appendPlainText("ZABLOKOWANO: " + res.get("message_pl", ""))
            return
        if st == "cancelled":
            self.export_bar.setValue(0)
            self.export_stats.setText("Eksport anulowany (niepełny plik usunięty).")
            self.export_log.appendPlainText("Eksport anulowany.")
            return
        rend = res.get("render") if "render" in res else res
        if "plan" in res and res["plan"]:
            self.plan = res["plan"]
            self._sync_ui_from_plan()
        self.export_bar.setValue(100)
        enc = (rend.get("encoder") or {}).get("actual_encoder", "?")
        sync_ok = (rend.get("sync_verification") or {}).get("pass")
        self.export_stats.setText(
            f"Gotowe: {Path(rend['output_path']).name} · {rend.get('output_size_mb')} MB · "
            f"{rend.get('render_seconds')} s ({rend.get('average_fps')} FPS, {enc}) · "
            f"Sync A/V: {'OK' if sync_ok else 'UWAGA'}"
        )
        ap = rend.get("audio_plan") or {}
        if ap.get("reason_pl"):
            self.export_log.appendPlainText("Audio: " + ap["reason_pl"])
        self.export_log.appendPlainText(f"Zapisano: {rend['output_path']}")

    def _on_failed(self, msg: str):
        self.btn_export.setEnabled(True)
        self.btn_auto.setEnabled(True)
        self.btn_cancel_export.setEnabled(False)
        self.export_stats.setText(f"Błąd eksportu: {msg[:200]}")
        self.export_log.appendPlainText(f"BŁĄD: {msg}")

    def shutdown(self, wait_ms: int = 8000):
        try:
            self.main.player.positionChanged.disconnect(self.on_audio_position)
        except (RuntimeError, TypeError):
            pass
        self.vplayer.stop()
        if self.export_worker and self.export_worker.isRunning():
            self.export_worker.request_cancel()
            self.export_worker.wait(wait_ms)
