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

from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton,
                               QScrollArea, QSlider, QSplitter, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
                               QDoubleSpinBox, QSpinBox)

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
            self.bridge.failed.emit(self.name, str(e))


# ---------------------------------------------------------------------------- small widgets
class StageButton(QPushButton):
    def __init__(self, idx, key):
        super().__init__()
        self.key = key
        self.idx = idx
        self.setCheckable(True)
        self.setMinimumHeight(54)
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
        self.resize(1400, 860)


class StoryboardPlayer(QDialog):
    """Start frames in montage order, synchronised to the music (audio clock drives the image)."""

    def __init__(self, timeline, images, audio, parent=None, vertical=False):
        super().__init__(parent)
        self.setWindowTitle("Storyboard z muzyką")
        self.timeline, self.images = timeline, images
        lay = QVBoxLayout(self)
        self.view = QLabel()
        self.view.setAlignment(Qt.AlignCenter)
        self.view.setMinimumSize(*((405, 720) if vertical else (960, 540)))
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
        self.resize(*((560, 900) if vertical else (1100, 720)))
        self.player.play()

    def tick(self):
        t = self.player.position() / 1000.0
        self.seek.setValue(self.player.position())
        for a, b, cid, sid in self.timeline:
            if a <= t < b:
                if (cid, sid) != self._cur:
                    self._cur = (cid, sid)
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
        self.project_label = QLabel("Brak projektu — wybierz muzykę, aby zacząć.")
        self.project_label.setStyleSheet("font-size:12pt;font-weight:600;")
        top.addWidget(self.project_label, 1)
        for text, fn in (("Nowy", self.new_project), ("Otwórz…", self.open_dialog), ("Ostatnie", self.recent_menu),
                         ("Duplikuj", self.duplicate), ("Eksport projektu", self.export_project), ("Dysk", self.disk_info)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            top.addWidget(b)
        self.auto_btn = QPushButton("⚡ Wszystko automatycznie")
        self.auto_btn.setToolTip("Tryb A: wszystkie etapy bez zatrzymywania (akceptacja oznaczona jako automatyczna).")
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
        self.activity = QLabel("Gotowy.")
        self.activity.setWordWrap(True)
        st.addWidget(self.activity, 3)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        st.addWidget(self.progress, 2)
        self.eta = QLabel("")
        self.eta.setMinimumWidth(170)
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
        self.problem_text = QLabel()
        self.problem_text.setWordWrap(True)
        pl.addWidget(self.problem_text, 1)
        self.problem_retry = QPushButton("Ponów")
        self.problem_retry.clicked.connect(self.retry_failed_task)
        pl.addWidget(self.problem_retry)
        self.problem.hide()
        lay.addWidget(self.problem)

        self.resume_box = QFrame()
        self.resume_box.setStyleSheet("QFrame {background:#22324a;border-radius:6px;} QLabel {background:transparent;}")
        rl = QHBoxLayout(self.resume_box)
        self.resume_text = QLabel()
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
        f.addRow("JSON ACE-Step Music", jrow)
        self.ace_info = QLabel("")
        self.ace_info.setWordWrap(True)
        self.ace_info.setStyleSheet("color:#9fb3c8;")
        f.addRow("", self.ace_info)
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
        f.addRow("Rozdzielczość końcowa", self.exp_res_combo)
        self.res_info = QLabel("")
        self.res_info.setWordWrap(True)
        self.res_info.setStyleSheet("color:#9fb3c8;")
        f.addRow("", self.res_info)
        self.style_edit = QLineEdit()
        self.style_edit.setPlaceholderText("np. akwarela, noir, anime, dokumentalny… (puste = dobór automatyczny)")
        f.addRow("Styl", self.style_edit)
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
        f.addRow("Profil jakości", self.profile_combo)
        self.profile_desc = QLabel("")
        self.profile_desc.setWordWrap(True)
        self.profile_desc.setStyleSheet("color:#9fb3c8;")
        f.addRow("", self.profile_desc)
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
        self.max_clips = QSpinBox()
        self.max_clips.setRange(1, 10)
        self.max_clips.setValue(10)
        for wdg in (QLabel("od"), self.excerpt_from, QLabel("do"), self.excerpt_to, QLabel("maks. klipów"), self.max_clips):
            er.addWidget(wdg)
        er.addStretch(1)
        f.addRow("Fragment", self.excerpt_row)
        self.budget_combo.currentIndexChanged.connect(
            lambda *_: self.excerpt_row.setEnabled(self.budget_combo.currentData() == "test"))
        self.excerpt_row.setEnabled(False)
        self.btn_scenario = QPushButton("Generuj scenariusz")
        self.btn_scenario.setStyleSheet("font-weight:700;padding:11px;")
        self.btn_scenario.clicked.connect(lambda: self.run_scenario())
        f.addRow("", self.btn_scenario)
        split.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        self.concept_box = QGroupBox("Koncepcje")
        self.concept_layout = QHBoxLayout(self.concept_box)
        rv.addWidget(self.concept_box)
        self.scenario_view = QTextBrowser()
        self.scenario_view.setOpenExternalLinks(False)
        rv.addWidget(self.scenario_view, 1)
        brow = QHBoxLayout()
        self.btn_regen = QPushButton("Generuj ponownie")
        self.btn_regen.clicked.connect(lambda: self.run_scenario(regenerate=True))
        self.btn_edit_scn = QPushButton("Edytuj scenariusz")
        self.btn_edit_scn.clicked.connect(self.edit_scenario)
        self.btn_accept_scn = QPushButton("Akceptuj i generuj storyboard")
        self.btn_accept_scn.setStyleSheet("font-weight:700;background:#2e7d4f;")
        self.btn_accept_scn.clicked.connect(self.accept_scenario)
        brow.addWidget(self.btn_regen)
        brow.addWidget(self.btn_edit_scn)
        brow.addStretch(1)
        brow.addWidget(self.btn_accept_scn)
        rv.addLayout(brow)
        split.addWidget(right)
        split.setSizes([480, 900])
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.addWidget(split)
        self._profile_changed()
        return w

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
        return g

    def _page_storyboard(self):
        w = QWidget()
        v = QVBoxLayout(w)
        split = QSplitter(Qt.Horizontal)
        self.sb_gallery = self._gallery(QSize(320, 180))
        self.sb_gallery.currentItemChanged.connect(lambda *_: self._sb_selected())
        self.sb_gallery.itemDoubleClicked.connect(lambda *_: self._sb_zoom())
        split.addWidget(self.sb_gallery)
        side = QWidget()
        sv = QVBoxLayout(side)
        self.sb_preview = QLabel("Wybierz obraz")
        self.sb_preview.setAlignment(Qt.AlignCenter)
        self.sb_preview.setMinimumHeight(240)
        sv.addWidget(self.sb_preview)
        self.sb_info = QLabel()
        self.sb_info.setWordWrap(True)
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
        acts = [("Powiększ (100 %)", self._sb_zoom), ("Zapisz prompt i generuj", self._sb_prompt_regen),
                ("Generuj ponownie", self._sb_regen), ("Zastąp własnym…", self._sb_replace),
                ("Akceptuj", lambda: self._sb_accept(True)), ("Cofnij akceptację", lambda: self._sb_accept(False))]
        for i, (t, fn) in enumerate(acts):
            b = QPushButton(t)
            b.clicked.connect(fn)
            grid.addWidget(b, i // 2, i % 2)
        sv.addLayout(grid)
        sv.addStretch(1)
        split.addWidget(side)
        split.setSizes([950, 420])
        v.addWidget(split, 1)
        row = QHBoxLayout()
        self.sb_count = QLabel()
        row.addWidget(self.sb_count, 1)
        for t, fn in (("Generuj brakujące", lambda: self.run_storyboard()), ("Ponów odrzucone", lambda: self.run_storyboard(retry_failed=True)),
                      ("Akceptuj wszystkie poprawne", self._sb_accept_valid), ("Odtwórz storyboard", self._sb_play)):
            b = QPushButton(t)
            b.clicked.connect(fn)
            row.addWidget(b)
        self.btn_accept_sb = QPushButton("Akceptuj i generuj ujęcia")
        self.btn_accept_sb.setStyleSheet("font-weight:700;background:#2e7d4f;")
        self.btn_accept_sb.clicked.connect(self.accept_storyboard)
        row.addWidget(self.btn_accept_sb)
        v.addLayout(row)
        return w

    # ---------------------------------------------------------------- stage 3
    def _page_shots(self):
        w = QWidget()
        v = QVBoxLayout(w)
        split = QSplitter(Qt.Horizontal)
        self.sh_gallery = self._gallery(QSize(288, 162))
        self.sh_gallery.currentItemChanged.connect(lambda *_: self._sh_selected())
        split.addWidget(self.sh_gallery)
        side = QWidget()
        sv = QVBoxLayout(side)
        self.sh_video = QVideoWidget()
        self.sh_video.setMinimumHeight(240)
        self.sh_player = QMediaPlayer(self)
        self.sh_player.setVideoOutput(self.sh_video)
        self.sh_player.setLoops(QMediaPlayer.Infinite)
        sv.addWidget(self.sh_video)
        self.sh_info = QLabel()
        self.sh_info.setWordWrap(True)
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
        for i, (t, fn) in enumerate(acts):
            b = QPushButton(t)
            b.clicked.connect(fn)
            grid.addWidget(b, i // 2, i % 2)
        sv.addLayout(grid)
        sv.addStretch(1)
        split.addWidget(side)
        split.setSizes([900, 470])
        v.addWidget(split, 1)
        row = QHBoxLayout()
        self.sh_count = QLabel()
        row.addWidget(self.sh_count, 1)
        for t, fn in (("Generuj brakujące", lambda: self.run_shots()), ("Ponów odrzucone", lambda: self.run_shots(retry_failed=True)),
                      ("Odtwórz podgląd całego teledysku", self._sh_preview_all)):
            b = QPushButton(t)
            b.clicked.connect(fn)
            row.addWidget(b)
        self.btn_accept_sh = QPushButton("Akceptuj i przejdź do montażu")
        self.btn_accept_sh.setStyleSheet("font-weight:700;background:#2e7d4f;")
        self.btn_accept_sh.clicked.connect(self.accept_shots)
        row.addWidget(self.btn_accept_sh)
        v.addLayout(row)
        return w

    # ---------------------------------------------------------------- stage 4
    def _page_edit(self):
        from src.postprocess import profiles as PF
        w = QWidget()
        h = QHBoxLayout(w)
        left = QWidget()
        f = QFormLayout(left)
        self.ed_intensity = QSlider(Qt.Horizontal)
        self.ed_intensity.setRange(0, 100)
        self.ed_intensity.setValue(50)
        f.addRow("Intensywność (spokojny ↔ dynamiczny)", self.ed_intensity)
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
        self.ed_ai_interp = QCheckBox("Interpolacja AI (RTX Frame Generation, tylko wewnątrz ujęć)")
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
        self.ed_thumb = QLabel()
        self.ed_thumb.setFixedSize(256, 144)
        rl.addWidget(self.ed_thumb)
        rr = QVBoxLayout()
        self.ed_result_text = QLabel("Brak eksportu.")
        self.ed_result_text.setWordWrap(True)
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
        h.addWidget(left, 2)
        right = QWidget()
        rv = QVBoxLayout(right)
        self.ed_video = QVideoWidget()
        self.ed_player = QMediaPlayer(self)
        self.ed_audio = QAudioOutput(self)
        self.ed_player.setAudioOutput(self.ed_audio)
        self.ed_player.setVideoOutput(self.ed_video)
        rv.addWidget(self.ed_video, 1)
        self.ed_timeline = Timeline()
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
        h.addWidget(right, 3)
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
        from src.production.orchestrator import Orchestrator
        if self.busy():
            return
        pdir, audio = PRJ.open_project(project_dir, audio)
        self.pdir, self.audio = Path(pdir), Path(audio)
        self.orch = Orchestrator(self.pdir, self.audio, on_event=lambda ev: None)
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
        if bo.get("max_clips"):
            self.max_clips.setValue(int(bo["max_clips"]))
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
        fn = {"scenario": self.run_scenario, "storyboard": self.run_storyboard, "shots": self.run_shots,
              "edit": self.run_edit, "auto": lambda **_: self.run_all_auto()}.get(kind)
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

    def _new_from_audio(self, audio, keep_inputs=True):
        if self.busy():
            return
        saved = self._inputs() if keep_inputs else {}
        fmt = {k: saved.pop(k, None) for k in ("aspect", "gen_resolution", "export_resolution")}
        if not keep_inputs:  # a new music video keeps the chosen format and resolutions
            fmt = {"aspect": self.format_combo.currentData(), "gen_resolution": self.gen_res_combo.currentData(),
                   "export_resolution": self.exp_res_combo.currentData()}
        pdir, audio = PRJ.new_project(audio)
        self.open_project(pdir, audio, stage="scenario")
        if keep_inputs:
            for k, v in saved.items():
                if v and not self.orch.state.data["inputs"].get(k):
                    self.orch.state.data["inputs"][k] = v
            self.orch.state.save()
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
        if p:
            self._new_from_audio(p, keep_inputs=False)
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

    # ================================================================ inputs
    def _profile_changed(self):
        from src.postprocess import profiles as PF
        k = self.profile_combo.currentData()
        prof = PF.load().get(k, PF.DEFAULTS["standard"])
        self.profile_desc.setText(PF.describe_pl(prof))
        if hasattr(self, "gen_res_combo") and not self._fmt_loading:
            self._fmt_loading = True
            try:
                self.gen_res_combo.setCurrentIndex(max(0, self.gen_res_combo.findData(PF.gen_tier(prof))))
                self.exp_res_combo.setCurrentIndex(max(0, self.exp_res_combo.findData(prof.get("resolution", "1080p"))))
            finally:
                self._fmt_loading = False
            self._res_changed()
        if hasattr(self, "ed_res") and not getattr(self, "_loading_edit", False):
            self._apply_profile_to_edit(prof)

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

    def _res_changed(self):
        if self._fmt_loading:
            return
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
        if not hasattr(self, "ed_thumb"):  # still building the pages
            return
        v = (self.format_combo.currentData() or "16:9") == "9:16"
        self.sb_gallery.setIconSize(QSize(180, 320) if v else QSize(320, 180))
        self.sh_gallery.setIconSize(QSize(162, 288) if v else QSize(288, 162))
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
                "export_resolution": self.exp_res_combo.currentData()}

    def _budget_overrides(self):
        if self.budget_combo.currentData() != "test":
            return {}
        a, b = self.excerpt_from.value(), self.excerpt_to.value()
        if b <= a:
            b = a + 30.0
        return {"excerpt_start": a, "excerpt_seconds": round(b - a, 3), "max_clips": int(self.max_clips.value())}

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
        t = st.enqueue(stage, kind, params or {}, dedupe=False)
        st.task_start(t["id"], label_pl=label_pl, started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        self.task_id = t["id"]
        self.task_stage = stage
        self.task_kind, self.task_params = kind, params or {}
        self.task_t0 = time.time()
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
        self._set_running(False)
        self.task = None
        self.refresh_all()

    def _on_finished(self, name, result):
        status = "cancelled" if self.orch.cancelled() else "done"
        el = time.time() - (self.task_t0 or time.time())
        self.progress.setValue(100 if status == "done" else self.progress.value())
        self.eta.setText(f"Czas: {fmt_s(el)}")
        if status == "cancelled":
            self.activity.setText("Anulowano — ukończone elementy zostały zachowane.")
        self._finish_task(status)
        cb = getattr(self, "_after", None)
        self._after = None
        if cb and status == "done":
            cb(result)

    def _on_failed(self, name, msg):
        self._finish_task("failed", msg)
        hint = ((self.orch.state.data.get("errors") or {}).get(self.task_stage or "") or {}).get("hint_pl") or ""
        self.problem_text.setText(f"<b>Problem:</b> {msg}<br><b>Co zrobić:</b> {hint or 'Ponów zadanie.'}")
        self.problem.show()
        self._failed = (self.task_kind, self.task_params)
        self.activity.setText("Zadanie przerwane błędem.")

    def retry_failed_task(self):
        f = getattr(self, "_failed", None)
        self.problem.hide()
        if f:
            self._dispatch(*f)

    def _set_running(self, on):
        self.cancel_btn.setEnabled(on)
        self.pause_btn.setEnabled(on and self.task_stage in ("storyboard", "shots"))
        self.pause_btn.setText("Pauza")
        for b in (self.btn_scenario, self.btn_regen, self.btn_edit_scn, self.btn_accept_scn, self.btn_accept_sb,
                  self.btn_accept_sh, self.btn_export, self.auto_btn):
            b.setEnabled(not on)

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
        try:
            self.orch.accept_scenario("manual")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Akceptacja", str(e))
            return
        self.refresh_all()
        self.run_storyboard()

    def run_storyboard(self, slots=None, retry_failed=False, force=False):
        self.show_stage("storyboard")
        self._start("storyboard", "storyboard", lambda: self.orch.run_storyboard(slots=slots, retry_failed=retry_failed, force=force,
                                                                                  mode="manual"),
                    {"slots": slots, "retry_failed": retry_failed, "force": force}, "Generowanie storyboardu…")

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
        could not move / replace that clip or preview (WinError 32). Clear the sources before such a task."""
        for pl in (self.sh_player, self.ed_player):
            pl.stop()
            pl.setSource(QUrl())
        # the advanced tabs (P5 "Wideo", P6 "Montaż", P7 panel) have their own players on the same project files
        if self.pdir is not None:
            root = str(self.pdir.resolve()).lower()
            for pl in self.window().findChildren(QMediaPlayer):
                src = pl.source().toLocalFile()
                if src and str(Path(src).resolve()).lower().startswith(root):
                    pl.stop()
                    pl.setSource(QUrl())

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
        self.refresh_all()
        self.show_stage("edit")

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
        self.orch.state.data["x_edit_ui"] = {"intensity": self.ed_intensity.value(), "resolution": self.ed_res.currentData(),
                                             "fps": self.ed_fps.currentData(), "ai_up": self.ed_ai_up.isChecked(),
                                             "ai_interp": self.ed_ai_interp.isChecked(), "subs": self.ed_subs.isChecked(),
                                             "codec": self.ed_codec.currentData(), "container": self.ed_container.currentText(),
                                             "quality": self.ed_quality.currentData()}
        self.orch.state.save()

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
        self._after = lambda rec: self._show_export(rec) if isinstance(rec, dict) else None
        self._start("edit", "auto", lambda: self.orch.run_auto("auto", es), {}, "Tryb automatyczny: wszystkie etapy…")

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
        sv = self.orch.scenario_summary()
        while self.concept_layout.count():
            it = self.concept_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not sv:
            self.scenario_view.setHtml("<p style='color:#9fb3c8'>Wybierz muzykę, opcjonalnie wklej tekst i styl, "
                                       "a następnie kliknij <b>Generuj scenariusz</b>.</p>")
            self.concept_box.hide()
            return
        self.concept_box.show()
        self._concept_radios = []
        for i, c in enumerate(sv["concepts"]):
            box = QFrame()
            box.setStyleSheet("QFrame {background:#20232b;border-radius:6px;}")
            bl = QVBoxLayout(box)
            r = QRadioButton(f"{c.get('id')}: {c.get('title_pl')}")
            r.setChecked(i == sv.get("chosen_concept"))
            self._concept_radios.append(r)
            bl.addWidget(r)
            d = QLabel((c.get("description_pl") or "")[:260] + "…")
            d.setWordWrap(True)
            bl.addWidget(d)
            self.concept_layout.addWidget(box, 1)
        use = QPushButton("Użyj zaznaczonej")
        use.setToolTip("Ponownie zbuduje scenariusz od wybranej koncepcji.")
        use.clicked.connect(self._use_concept)
        self.concept_layout.addWidget(use)
        it = sv["interpretation"]
        stt, est = sv["statistics"], sv["estimate"]
        h = [f"<h3>{sv.get('logline_pl') or ''}</h3>"]
        if sv.get("synopsis_pl"):
            h.append(f"<p>{sv['synopsis_pl']}</p>")
        h.append(f"<h4>Interpretacja</h4><p>{it.get('main_theme_pl', '')}</p><p><i>{it.get('message_pl', '')}</i></p>")
        if sv["characters"]:
            h.append("<h4>Postacie</h4><ul>" + "".join(f"<li><b>{c.get('name_pl')}</b> ({c.get('age_range', '')})</li>"
                                                       for c in sv["characters"]) + "</ul>")
        if sv["locations"]:
            h.append("<h4>Miejsca</h4><ul>" + "".join(f"<li>{x.get('name_pl')}</li>" for x in sv["locations"]) + "</ul>")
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

    def _use_concept(self):
        for i, r in enumerate(getattr(self, "_concept_radios", [])):
            if r.isChecked():
                self.run_scenario(concept=i)
                return

    # ---------------------------------------------------------------- stage 2 view
    def _refresh_storyboard(self):
        st = self.orch.state
        items = st.storyboard_items()
        refs = st.reference_items()
        tl = {cid: (a, sid) for a, b, cid, sid in reversed(self.orch.storyboard_timeline())}
        cur = self.sb_gallery.currentItem().data(Qt.UserRole) if self.sb_gallery.currentItem() else None
        self.sb_gallery.clear()
        for r in refs:
            self._add_item(self.sb_gallery, r.get("path"), f"REF · {r.get('label_pl') or r['slot']}\n{ITEM_PL.get(r['status'], r['status'])}",
                           {"slot": r["slot"], "ref": True, **r}, r["status"])
        for n, it in enumerate(items, 1):
            a, sid = tl.get(it["clip_id"], (0.0, ""))
            self._add_item(self.sb_gallery, it.get("path"), f"#{n} · {it['clip_id']} · {int(a // 60)}:{a % 60:04.1f}\n"
                                                            f"{ITEM_PL.get(it['status'], it['status'])}", it, it["status"])
        cnt = {s: sum(1 for i in items if i["status"] == s) for s in ITEM_PL}
        self.sb_count.setText(f"Klatki: {len(items)} · zaakceptowane {cnt['accepted']} · do akceptacji {cnt['review']} · "
                              f"brak {cnt['missing']} · odrzucone {cnt['rejected']} · do aktualizacji {cnt['stale']}")
        self._reselect(self.sb_gallery, cur, "slot")

    def _add_item(self, gallery, path, text, data, status):
        it = QListWidgetItem(text)
        p = paths.ROOT / path if path and not Path(path).is_absolute() else Path(path) if path else None
        if p and not p.exists() and self.pdir and path:
            p = self.pdir / path
        if p and p.exists():
            it.setIcon(QIcon(self._thumb(p)))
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
            th.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", str(p), "-frames:v", "1", "-vf", "scale=320:-2", str(th)],
                           env=paths.child_env(), capture_output=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return QPixmap(str(th))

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

    def _sb_cur(self):
        it = self.sb_gallery.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _sb_selected(self):
        d = self._sb_cur()
        if not d:
            return
        p = self._abs(d.get("path"))
        pm = QPixmap(str(p)) if p and p.exists() else QPixmap()
        self.sb_preview.setPixmap(pm.scaled(400, 240, Qt.KeepAspectRatio, Qt.SmoothTransformation) if not pm.isNull() else QPixmap())
        if pm.isNull():
            self.sb_preview.setText("Brak obrazu")
        info = f"<b>{d.get('clip_id') or d.get('label_pl') or d['slot']}</b> · {ITEM_PL.get(d['status'], d['status'])}"
        if d.get("stale_reason_pl"):
            info += f"<br>{d['stale_reason_pl']}"
        if d.get("locked"):
            info += " · zablokowany"
        self.sb_info.setText(info)
        ia = self.orch.state.images() or {}
        slot = (ia.get("slots") or {}).get(d["slot"]) or {}
        self.sb_versions.clear()
        for iid in slot.get("versions") or []:
            self.sb_versions.addItem(iid + (" (wybrana)" if iid == slot.get("chosen") else ""), iid)
        self.sb_prompt.setPlainText(slot.get("prompt_override") or d.get("prompt") or "")

    def _sb_zoom(self):
        d = self._sb_cur()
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
            self.refresh_all()

    def _sb_accept(self, value):
        d = self._sb_cur()
        if d:
            try:
                self.orch.accept_images([d["slot"]], value)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Akceptacja", str(e))
            self.refresh_all()

    def _sb_choose_version(self):
        d = self._sb_cur()
        iid = self.sb_versions.currentData()
        if d and iid:
            try:
                self.orch.choose_image(d["slot"], iid)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Wersja", str(e))
            self.refresh_all()

    def _sb_accept_valid(self):
        acc = self.orch.accept_all_valid_images()
        self.activity.setText(f"Zaakceptowano {len(acc)} poprawnych obrazów (QC bez zastrzeżeń).")
        self.refresh_all()

    def _sb_play(self):
        imgs = {i["clip_id"]: self._abs(i.get("path")) for i in self.orch.state.storyboard_items() if i.get("path")}
        StoryboardPlayer(self.orch.storyboard_timeline(), imgs, self.audio, self, vertical=self._vertical()).exec()

    # ---------------------------------------------------------------- stage 3 view
    def _refresh_shots(self):
        items = self.orch.state.shot_items()
        cur = self.sh_gallery.currentItem().data(Qt.UserRole) if self.sh_gallery.currentItem() else None
        self.sh_gallery.clear()
        for n, it in enumerate(items, 1):
            extra = " · proceduralny" if it.get("procedural") else (f" · {it['seconds']:.0f} s" if it.get("seconds") else "")
            self._add_item(self.sh_gallery, it.get("path"), f"#{n} · {it['clip_id']}{extra}\n{ITEM_PL.get(it['status'], it['status'])}",
                           it, it["status"])
        cnt = {s: sum(1 for i in items if i["status"] == s) for s in ITEM_PL}
        ready = len(items) - cnt["missing"]
        self.sh_count.setText(f"Klipy: {ready}/{len(items)} gotowe · zaakceptowane {cnt['accepted']} · odrzucone {cnt['rejected']} · "
                              f"do aktualizacji {cnt['stale']}")
        sb_ok = self.orch.state.gate("storyboard").get("accepted")
        if not sb_ok:
            self.sh_count.setText(self.sh_count.text() + " — generowanie wideo zacznie się po akceptacji storyboardu.")
        self._reselect(self.sh_gallery, cur, "clip_id")

    def _sh_cur(self):
        it = self.sh_gallery.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _sh_selected(self):
        d = self._sh_cur()
        if not d:
            return
        p = self._abs(d.get("path"))
        if p and p.exists() and not (self.busy() and self.task_stage == "shots"):  # never lock a clip a worker writes
            self.sh_player.setSource(QUrl.fromLocalFile(str(p)))
            self.sh_player.play()
        info = f"<b>{d['clip_id']}</b> · {ITEM_PL.get(d['status'], d['status'])}"
        if d.get("model"):
            info += f" · {d['model']}"
        self.sh_info.setText(info)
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
        if d:
            self.orch.reject_clip(d["clip_id"])
            self.refresh_all()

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
        self.ed_result_text.setText(
            f"<b>{p.name}</b>{' — wersja robocza (nie wszystkie ujęcia zaakceptowane ręcznie)' if rec.get('draft') else ''}<br>"
            f"{rec.get('width')}×{rec.get('height')} · {fps} kl./s · {rec.get('codec')} · {fmt_bytes(rec.get('size_bytes') or 0)} · "
            f"{rec.get('duration_s', 0):.1f} s<br>Synchronizacja: {'OK' if rec.get('sync_pass') else 'do sprawdzenia'} · "
            f"eksport {fmt_s(rec.get('seconds'))} · łączny czas produkcji {fmt_s(total)}")
        th = self.pdir / "production" / "thumbs" / (p.stem + "_export.jpg")
        if p.exists() and not th.exists():
            th.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(min(10.0, (rec.get("duration_s") or 2) / 2)), "-i", str(p),
                            "-frames:v", "1", "-vf", "scale=256:-2", str(th)], env=paths.child_env(), capture_output=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
