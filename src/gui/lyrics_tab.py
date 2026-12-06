"""'Tekst piosenki' tab (P2): import, synchronisation, timeline editing,
karaoke playback. Uses the main window's QMediaPlayer so every playback
mode keeps the same position."""
import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget, QAbstractItemView, QHeaderView)

from src import paths
from src.lyrics import methods
from src.lyrics.export import export_all
from src.lyrics.pipeline import MODES, SOURCES, LyricsPipeline, environment_status, file_sha256, load_analysis
from src.lyrics.playback import MODES as PLAY_MODES, envelope, render_stem
from src.lyrics.text import LANG_NAMES, parse

STATUS_COLORS = {"aligned": "#2e8b57", "uncertain": "#c9a227", "unmatched": "#9b3b3b", "manual": "#3f7fd0"}
STATUS_PL = {"aligned": "zsynchronizowana", "uncertain": "niepewna", "unmatched": "niedopasowana", "manual": "ręczna"}
LANGS = [("auto", "Automatycznie"), ("pl", "polski"), ("en", "angielski"), ("de", "niemiecki"), ("es", "hiszpański"),
         ("fr", "francuski"), ("it", "włoski"), ("pt", "portugalski"), ("nl", "niderlandzki"), ("cs", "czeski"),
         ("uk", "ukraiński"), ("ru", "rosyjski")]
SEG_COLORS = {"intro": "#5aa9e6", "verse": "#70c1b3", "chorus": "#f28f3b", "pre-chorus": "#e9c46a", "bridge": "#c77dff",
              "inst": "#e5989b", "instrumental": "#e5989b", "solo": "#ff6b6b", "outro": "#8d99ae", "silence": "#4a4e69"}
COLS = ["Nr", "Start", "Koniec", "Tekst oryginalny", "Tekst rozpoznany", "Status", "Źródło", "Rozbieżność metod"]


def fmt(t):
    if t is None:
        return "—"
    m, s = divmod(max(0.0, t), 60)
    return f"{int(m)}:{s:06.3f}"


def parse_time(s):
    s = s.strip().replace(",", ".")
    if not s or s == "—":
        return None
    if ":" in s:
        m, sec = s.split(":", 1)
        return int(m) * 60 + float(sec)
    return float(s)


class _Sig(QObject):
    progress = Signal(str, float, object)
    done = Signal(object)
    error = Signal(str)


class Task(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.sig = _Sig()

    def run(self):
        try:
            self.sig.done.emit(self.fn(lambda label, pct, eta=None: self.sig.progress.emit(label, float(pct), eta)))
        except InterruptedError as e:
            self.sig.error.emit("ANULOWANO: " + str(e))
        except Exception as e:  # noqa: BLE001
            self.sig.error.emit(str(e))


class LyricsTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.doc = None
        self.res = None
        self.fmt = None
        self.undo_stack = []
        self.cancel_flag = False
        self.busy = False
        self.loop = None
        self.regions = {}
        self._pending = {}
        self.current_line = None
        self.play_mode = "original"
        self.env_cache = {}
        lay = QVBoxLayout(self)
        # ---- top panel: import / language / model / source / actions
        r1 = QHBoxLayout()
        b = QPushButton("Wklej ze schowka")
        b.clicked.connect(self.paste)
        r1.addWidget(b)
        b = QPushButton("Importuj TXT / LRC / SRT")
        b.clicked.connect(self.import_file)
        r1.addWidget(b)
        r1.addWidget(QLabel("Język"))
        self.lang = QComboBox()
        for code, name in LANGS:
            self.lang.addItem(name, code)
        self.lang.currentIndexChanged.connect(self.reparse)
        r1.addWidget(self.lang)
        self.lang_info = QLabel("")
        r1.addWidget(self.lang_info)
        r1.addWidget(QLabel("Model"))
        self.mode = QComboBox()
        for k, v in MODES.items():
            self.mode.addItem(v, k)
        r1.addWidget(self.mode)
        self.compute = QComboBox()
        self.compute.addItem("FP16", "float16")
        self.compute.addItem("INT8_FLOAT16", "int8_float16")
        self.compute.setToolTip("Precyzja Whisper Large V3 (faster-whisper)")
        r1.addWidget(self.compute)
        r1.addWidget(QLabel("Źródło"))
        self.source = QComboBox()
        for k, v in SOURCES.items():
            self.source.addItem(v, k)
        r1.addWidget(self.source)
        self.sync_btn = QPushButton("Synchronizuj")
        self.sync_btn.clicked.connect(self.start_sync)
        r1.addWidget(self.sync_btn)
        self.cancel_btn = QPushButton("Anuluj")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel)
        r1.addWidget(self.cancel_btn)
        self.realign_btn = QPushButton("Ponów zaznaczony fragment")
        self.realign_btn.setEnabled(False)
        self.realign_btn.clicked.connect(self.realign_selected)
        r1.addWidget(self.realign_btn)
        r1.addStretch(1)
        lay.addLayout(r1)
        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Odsłuch"))
        self.play_combo = QComboBox()
        for k, v in PLAY_MODES.items():
            self.play_combo.addItem(v, k)
        self.play_combo.currentIndexChanged.connect(self.change_play_mode)
        r2.addWidget(self.play_combo)
        self.karaoke_cb = QCheckBox("Karaoke")
        self.karaoke_cb.setChecked(True)
        r2.addWidget(self.karaoke_cb)
        self.word_cb = QCheckBox("podświetlaj słowo")
        self.word_cb.setChecked(True)
        r2.addWidget(self.word_cb)
        self.vocal_wave_cb = QCheckBox("Fala wokalu")
        self.vocal_wave_cb.setChecked(True)
        self.vocal_wave_cb.toggled.connect(lambda _: self.draw_timeline())
        r2.addWidget(self.vocal_wave_cb)
        r2.addWidget(QLabel("Przesunięcie globalne [s]"))
        self.offset = QDoubleSpinBox()
        self.offset.setRange(-10, 10)
        self.offset.setSingleStep(0.01)
        self.offset.setDecimals(3)
        self.offset.editingFinished.connect(self.set_offset)
        r2.addWidget(self.offset)
        for text, fn in [("▶ Linia", lambda: self.play_line(False)), ("⟲ Zapętl linię", lambda: self.play_line(True)),
                         ("Start = pozycja", lambda: self.set_here("start")), ("Koniec = pozycja", lambda: self.set_here("end")),
                         ("Oznacz jako ręczna", self.mark_manual), ("Cofnij", self.undo), ("Eksportuj…", self.export)]:
            b = QPushButton(text)
            b.clicked.connect(fn)
            r2.addWidget(b)
        r2.addStretch(1)
        lay.addLayout(r2)
        self.status = QLabel("Wczytaj tekst piosenki (schowek lub plik) i plik audio.")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        lay.addWidget(self.status)
        lay.addWidget(self.progress)
        # ---- main area
        split = QSplitter(Qt.Vertical)
        top = QSplitter(Qt.Horizontal)
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("Tekst piosenki (oryginał). Znaczniki: [Zwrotka], [Refren], Ref.:, [Solo], x2…")
        self.reparse_timer = QTimer(self)
        self.reparse_timer.setSingleShot(True)
        self.reparse_timer.timeout.connect(self.reparse)
        self.editor.textChanged.connect(lambda: self.reparse_timer.start(600))
        top.addWidget(self.editor)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.plot = pg.PlotWidget()
        self.plot.setMenuEnabled(False)
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.hideAxis("left")
        self.plot.setLabel("bottom", "czas [s] od początku oryginalnego audio")
        self.plot.scene().sigMouseClicked.connect(self.plot_clicked)
        rl.addWidget(self.plot, 1)
        self.karaoke = QLabel("")
        self.karaoke.setAlignment(Qt.AlignCenter)
        self.karaoke.setWordWrap(True)
        self.karaoke.setMinimumHeight(70)
        self.karaoke.setStyleSheet("font-size:20pt;padding:8px;")
        rl.addWidget(self.karaoke)
        top.addWidget(right)
        top.setSizes([380, 1100])
        split.addWidget(top)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.itemChanged.connect(self.cell_edited)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.cellDoubleClicked.connect(lambda r, c: c not in (1, 2) and self.play_line(False))
        split.addWidget(self.table)
        split.setSizes([430, 380])
        lay.addWidget(split, 1)
        self._pending_seek = None
        self.main.player.positionChanged.connect(self.on_position)
        self.main.player.mediaStatusChanged.connect(self._apply_pending_seek)
        if not environment_status()["available"]:
            self.status.setText("Środowisko lyrics nie jest zainstalowane (environments/lyrics) — uruchom scripts/setup_lyrics_env.ps1.")

    def reset_for_file(self):
        """New audio file: alignment results belong to the previous file; the
        typed / imported text is kept (it may belong to the new file)."""
        self.res = None
        self.undo_stack = []
        self.loop = None
        self.current_line = None
        self.play_mode = "original"
        with QSignalBlocker(self.play_combo):
            self.play_combo.setCurrentIndex(0)
        self.table.setRowCount(0)
        self.plot.clear()
        self.playhead = None
        self.karaoke.setText("")
        self.progress.setValue(0)
        self.realign_btn.setEnabled(False)

    def monitor_switched(self):
        """The P1 monitor combo took over the player source."""
        self.play_mode = "original"
        with QSignalBlocker(self.play_combo):
            self.play_combo.setCurrentIndex(0)

    # ------------------------------------------------------------- import
    def paste(self):
        self.fmt = None
        self.editor.setPlainText(QApplication.clipboard().text())
        self.reparse()

    def import_file(self, path=None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Importuj tekst", str(Path(self.main.current or ".").parent),
                                                  "Tekst (*.txt *.lrc *.srt)")
        if not path:
            return
        data = Path(path).read_bytes()
        for enc in ("utf-8-sig", "cp1250", "latin-1"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        self.fmt = Path(path).suffix.lower().lstrip(".")
        with QSignalBlocker(self.editor):
            self.editor.setPlainText(text)
        self.reparse()
        self.main.log(f"Tekst: zaimportowano {Path(path).name} ({self.fmt.upper()})")

    def reparse(self, *_):
        raw = self.editor.toPlainText()
        lang = self.lang.currentData()
        self.doc = parse(raw, fmt=self.fmt, language=None if lang == "auto" else lang)
        if not self.doc["has_text"]:
            self.lang_info.setText("")
            self.status.setText("Brak tekstu — utwór bez słów lub tekst nie został wczytany; synchronizacja nie jest wykonywana.")
            return
        det = self.doc["language"]
        src = "ręcznie" if self.doc["language_source"] == "manual" else "wykryto"
        self.lang_info.setText(f"{src}: {LANG_NAMES.get(det, det or '?')}")
        st = self.doc["stanzas"]
        rep = sum(1 for s in st if s.get("repeat_of"))
        msg = (f"Tekst: {len(st)} zwrotek/sekcji, {len(self.doc['lines'])} linii, {self.doc['word_count']} słów"
               + (f", powtórzone sekcje: {rep}" if rep else ""))
        if self.res and self.res["lyrics"]["text_sha256"] != self.doc["text_sha256"]:
            msg += " · tekst zmieniony — ponowna synchronizacja użyje cache separacji i transkrypcji"
        self.status.setText(msg)

    # ----------------------------------------------------------- analysis
    def p1_analysis(self):
        r = self.main.result
        if r and Path(r["audio"]["path"]).resolve() == Path(self.main.current).resolve():
            return {k: v for k, v in r.items() if not k.startswith("_")}
        for cand in (self.main.analysis_folder() / "analysis.json",
                     paths.legacy_analysis_dir(self.main.current) / "analysis.json"):  # read-only fallback (<= 0.2.0)
            if cand.exists():
                return load_analysis(cand)
        return None

    def out_folder(self):
        return self.main.analysis_folder() / "lyrics"

    def start_sync(self):
        if self.busy:
            return
        if not self.main.current:
            QMessageBox.information(self, "Tekst piosenki", "Najpierw wybierz plik audio.")
            return
        self.reparse()
        if not self.doc or not self.doc["has_text"]:
            QMessageBox.information(self, "Tekst piosenki", "Brak tekstu piosenki. Utwór bez słów nie wymaga synchronizacji.")
            return
        if not self.doc["language"]:
            QMessageBox.information(self, "Tekst piosenki", "Nie wykryto języka — wybierz go ręcznie.")
            return
        self.cancel_flag = False
        analysis = self.p1_analysis()
        pipe = LyricsPipeline(self.main.current, self.doc, mode=self.mode.currentData(), source=self.source.currentData(),
                              compute_type=self.compute.currentData(), analysis=analysis,
                              cancelled=lambda: self.cancel_flag)
        if analysis is None:
            self.main.log("Tekst: brak analizy P1 dla tego pliku — powiązania z segmentami i beatami pominięte.")

        def work(progress):
            pipe._progress = progress
            return pipe.run()
        self._run(work, self.sync_done)

    def _run(self, fn, on_done):
        self.busy = True
        self.sync_btn.setEnabled(False)
        self.realign_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        task = Task(fn)
        task.sig.progress.connect(self.on_progress)
        task.sig.done.connect(on_done)
        task.sig.error.connect(self.on_error)
        self.main.pool.start(task)

    def _idle(self):
        self.busy = False
        self.sync_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.realign_btn.setEnabled(self.res is not None)

    def on_progress(self, label, pct, eta):
        self.progress.setValue(int(pct))
        self.status.setText(label + (f" · ETA {eta:.0f} s" if eta else ""))

    def on_error(self, msg):
        self._idle()
        self.status.setText(("Anulowano: " if msg.startswith("ANULOWANO") else "Błąd synchronizacji: ") + msg.split("\n")[0])
        self.main.log("Tekst: " + msg[:2000])

    def cancel(self):
        self.cancel_flag = True
        self.status.setText("Anulowanie — przerywanie procesu modelu…")

    def sync_done(self, res):
        self.res = res
        self.undo_stack = []
        self._idle()
        with QSignalBlocker(self.offset):
            self.offset.setValue(res.get("global_offset_seconds") or 0.0)
        s = res["summary"]
        self.status.setText(f"Synchronizacja: {s['aligned']} zsynchronizowanych, {s['uncertain']} niepewnych, "
                            f"{s['unmatched']} niedopasowanych z {s['lines']} linii · źródło: {res['method']['source_selected']}"
                            f" · {res['benchmark'].get('total_seconds', 0):.1f} s")
        for w in res["warnings"]:
            self.main.log("Tekst — uwaga: " + w)
        self.save()
        self.load_envelopes()
        self.fill_table()
        self.draw_timeline()

    def save(self):
        if not self.res:
            return
        try:
            files = export_all(self.res, self.out_folder())
            self.main.log("Tekst: zapisano " + ", ".join(Path(f).name for f in files) + f" w {self.out_folder()}")
        except Exception as e:  # noqa: BLE001
            self.main.log(f"Tekst: błąd zapisu: {e}")

    def export(self):
        if not self.res:
            return
        d = QFileDialog.getExistingDirectory(self, "Eksport LRC / SRT / CSV / JSON", str(self.out_folder()))
        if d:
            try:
                paths.ensure_inside(d, "eksport tekstu")
            except paths.ProjectWriteViolation as e:
                QMessageBox.warning(self, "Zapis poza projektem", str(e))
                return
            files = export_all(self.res, d)
            self.main.log("Tekst: eksport " + ", ".join(files))

    def load_result(self, path):
        """Open a saved lyrics_alignment.json (GUI checks / reopening)."""
        self.res = json.loads(Path(path).read_text(encoding="utf-8"))
        self.fmt = None
        with QSignalBlocker(self.editor):
            self.editor.setPlainText(self.res["lyrics"]["original_text"])
        self.reparse()
        with QSignalBlocker(self.offset):
            self.offset.setValue(self.res.get("global_offset_seconds") or 0.0)
        self.load_envelopes()
        self.fill_table()
        self.draw_timeline()
        self._idle()

    # ------------------------------------------------------------ display
    def line(self, lid):
        return next(ln for ln in self.res["lines"] if ln["id"] == lid)

    def off(self):
        return (self.res or {}).get("global_offset_seconds") or 0.0

    def fill_table(self):
        with QSignalBlocker(self.table):
            lines = self.res["lines"]
            self.table.setRowCount(len(lines))
            for r, ln in enumerate(lines):
                c = ln.get("comparison") or {}
                diff = c.get("start_diff")
                cells = [ln["id"], fmt(None if ln["start"] is None else ln["start"] + self.off()),
                         fmt(None if ln["end"] is None else ln["end"] + self.off()), ln["text"], ln.get("recognized_text") or "",
                         STATUS_PL.get(ln["status"], ln["status"]), ln.get("timing_source") or ln.get("method") or "",
                         "" if diff is None else (f"{diff:+.2f} s" + (" ⚠" if c.get("disagree") else ""))]
                for k, v in enumerate(cells):
                    it = QTableWidgetItem(str(v))
                    if k not in (1, 2):
                        it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                    if k == 5:
                        it.setBackground(QColor(STATUS_COLORS.get(ln["status"], "#555")))
                    if k == 3 and ln.get("flags"):
                        it.setToolTip("Flagi: " + ", ".join(ln["flags"]))
                    self.table.setItem(r, k, it)

    def load_envelopes(self):
        if not self.res:
            return
        key = self.res["audio"]["sha256"]
        if key in self.env_cache:
            return
        env = {"mix": envelope(self.main.current)}
        sep = self.res.get("separation") or {}
        voc = (sep.get("files") or {}).get("vocals")
        if voc and Path(voc).exists():
            env["vocals"] = envelope(voc)
        self.env_cache[key] = env

    def draw_timeline(self):
        self.plot.clear()
        self.regions = {}
        if not self.res:
            return
        env = self.env_cache.get(self.res["audio"]["sha256"], {})
        if "mix" in env:
            t, e = env["mix"]
            e = e / (e.max() or 1)
            self.plot.plot(t, 1.0 + e * 0.9, pen=pg.mkPen("#7f8fa6"))
            self.plot.plot(t, 1.0 - e * 0.9, pen=pg.mkPen("#7f8fa6"))
        if "vocals" in env and self.vocal_wave_cb.isChecked():
            t, e = env["vocals"]
            e = e / (e.max() or 1)
            self.plot.plot(t, -1.0 + e * 0.8, pen=pg.mkPen("#e5989b"))
            self.plot.plot(t, -1.0 - e * 0.8, pen=pg.mkPen("#e5989b"))
        a = self.p1_analysis() or {}
        beats = (a.get("beats") or {}).get("items") or []
        if beats:
            xs, ys = [], []
            for b in beats:
                xs += [b, b]
                ys += [-2.05, -1.85]
            self.plot.plot(xs, ys, connect="pairs", pen=pg.mkPen("#ffb14d", width=1))
        for s in (a.get("segments_detailed") or {}).get("items") or []:
            col = QColor(SEG_COLORS.get(str(s.get("type")).lower(), "#888"))
            col.setAlpha(170)
            bar = pg.BarGraphItem(x0=[s["start"]], y0=[-2.6], width=[s["end"] - s["start"]], height=[0.4], brush=col, pen=None)
            self.plot.addItem(bar)
            txt = pg.TextItem(str(s.get("type")), color="#ddd", anchor=(0, 0.5))
            txt.setPos(s["start"] + 0.2, -2.4)
            self.plot.addItem(txt)
        for g in self.res.get("instrumental_regions") or []:
            reg = pg.LinearRegionItem((g["start"], g["end"]), movable=False, brush=QColor(120, 120, 140, 35), pen=pg.mkPen(None))
            self.plot.addItem(reg)
        for ln in self.res["lines"]:
            if ln["start"] is None:
                continue
            col = QColor(STATUS_COLORS.get(ln["status"], "#888"))
            col.setAlpha(70)
            reg = pg.LinearRegionItem((ln["start"] + self.off(), ln["end"] + self.off()), brush=col,
                                      pen=pg.mkPen(STATUS_COLORS.get(ln["status"], "#888"), width=1.5))
            reg.setZValue(10)
            reg.sigRegionChangeFinished.connect(lambda r_, lid=ln["id"]: self.region_moved(lid, r_))
            self.plot.addItem(reg)
            lab = pg.TextItem(ln["id"][1:].lstrip("0"), color="#fff", anchor=(0, 0))
            lab.setPos(ln["start"] + self.off(), 2.1)
            self.plot.addItem(lab)
            self.regions[ln["id"]] = reg
        self.playhead = pg.InfiniteLine(0, pen=pg.mkPen("#69b5ff", width=2))
        self.playhead.setZValue(20)
        self.plot.addItem(self.playhead)
        self.plot.setYRange(-2.7, 2.4)
        dur = self.res["audio"].get("duration_seconds") or 0
        if dur:
            self.plot.setXRange(0, dur, padding=0.01)

    def plot_clicked(self, ev):
        if ev.button() != Qt.LeftButton or ev.double():
            return
        p = self.plot.plotItem.vb.mapSceneToView(ev.scenePos())
        if p.x() >= 0:
            self.main.player.setPosition(int(p.x() * 1000))

    # ---------------------------------------------------------- playback
    def on_position(self, ms):
        if not self.res:
            return
        t = ms / 1000
        if getattr(self, "playhead", None) is not None:
            try:
                self.playhead.setValue(t)
            except RuntimeError:
                self.playhead = None
        if self.loop:
            a, b, rep = self.loop
            if t >= b:
                if rep:
                    self.main.player.setPosition(int(a * 1000))
                else:
                    self.loop = None
                    self.main.player.pause()
                    self.main.play.setText("▶")
        if not self.karaoke_cb.isChecked():
            self.karaoke.setText("")
            return
        off = self.off()
        cur = None
        for ln in self.res["lines"]:
            if ln["start"] is not None and ln["start"] + off <= t <= ln["end"] + off + 0.15:
                cur = ln
        if cur is None:
            if self.current_line is not None:
                self.karaoke.setText("")
                self.current_line = None
            return
        words = []
        for w in cur["words"]:
            on = self.word_cb.isChecked() and w.get("start") is not None and w["start"] + off <= t <= (w["end"] or w["start"]) + off + 0.05
            words.append(f"<span style='color:#ffd166;font-weight:700'>{w['text']}</span>" if on else w["text"])
        html = " ".join(words) if self.word_cb.isChecked() else cur["text"]
        self.karaoke.setText(f"<span style='color:#9fb3c8;font-size:10pt'>{cur['id']} · {STATUS_PL.get(cur['status'])}</span><br>{html}")
        if cur["id"] != self.current_line:
            self.current_line = cur["id"]
            row = next(i for i, ln in enumerate(self.res["lines"]) if ln["id"] == cur["id"])
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if it:
                    it.setBackground(QColor("#2d78c8") if r == row else QColor(0, 0, 0, 0))

    def selected_line(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows or not self.res:
            return None
        return self.res["lines"][rows[0].row()]

    def selection_changed(self):
        self.realign_btn.setEnabled(self.res is not None and not self.busy and self.selected_line() is not None)

    def play_line(self, loop):
        ln = self.selected_line()
        if not ln or ln["start"] is None:
            return
        a, b = ln["start"] + self.off(), ln["end"] + self.off()
        self.loop = (a, b, loop)
        self.main.player.setPosition(int(a * 1000))
        self.main.player.play()
        self.main.play.setText("Ⅱ")

    def change_play_mode(self, *_):
        mode = self.play_combo.currentData()
        if not self.main.current:
            return
        try:
            if mode == "original":
                info = {"path": self.main.current}
            elif mode in ("vocals", "instruments"):
                sep = (self.res or {}).get("separation") or {}
                f = (sep.get("files") or {}).get("vocals" if mode == "vocals" else "accompaniment")
                if not f or not Path(f).exists():
                    raise RuntimeError("Najpierw wykonaj synchronizację ze źródłem 'wokal' lub 'auto' (separacja Demucs).")
                info = render_stem(f, self.res["audio"]["sha256"], mode)
            else:
                from src.audio import metronome
                a = self.p1_analysis() or {}
                beats = (a.get("beats") or {}).get("items") or []
                if not beats:
                    raise RuntimeError("Metronom wymaga analizy P1 z Beat This! dla tego pliku.")
                sha = (a.get("audio") or {}).get("sha256") or file_sha256(self.main.current)
                info = metronome.render(self.main.current, sha, "beats", beats, (a.get("downbeats") or {}).get("items") or [], [])
        except Exception as e:  # noqa: BLE001
            QMessageBox.information(self, "Odsłuch", str(e))
            with QSignalBlocker(self.play_combo):
                self.play_combo.setCurrentIndex(list(PLAY_MODES).index(self.play_mode))
            return
        p = self.main.player
        pos = p.position()
        playing = p.playbackState() == QMediaPlayer.PlayingState
        self._pending_seek = (pos, playing)
        p.setSource(QUrl.fromLocalFile(info["path"]))
        self._apply_pending_seek(p.mediaStatus())
        self.play_mode = mode
        self.main.monitor_mode = "lyrics_" + mode
        with QSignalBlocker(self.main.monitor):
            self.main.monitor.setCurrentIndex(0)
        self.main.log(f"Tekst — odsłuch: {PLAY_MODES[mode]} (pozycja zachowana {pos / 1000:.2f} s)")

    def _apply_pending_seek(self, status):
        """QMediaPlayer loads a new source asynchronously; a seek issued before
        the media is loaded is lost, so the position is re-applied once it is."""
        if not self._pending_seek or status not in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia,
                                                    QMediaPlayer.BufferingMedia):
            return
        pos, playing = self._pending_seek
        self._pending_seek = None
        self.main.player.setPosition(pos)
        if playing:
            self.main.player.play()

    # ------------------------------------------------------- corrections
    def _record(self, lid, kind, old, new):
        self.res.setdefault("manual_corrections", []).append(
            {"line_id": lid, "type": kind, "old": old, "new": new, "at": datetime.now(timezone.utc).isoformat()})

    def _push(self, lid):
        if lid is None:
            self.undo_stack.append(("offset", None, self.res.get("global_offset_seconds") or 0.0,
                                    len(self.res.get("manual_corrections", []))))
        else:
            self.undo_stack.append(("line", lid, copy.deepcopy(self.line(lid)), len(self.res.get("manual_corrections", []))))

    def apply_manual(self, lid, start, end, how):
        ln = self.line(lid)
        if start is not None and end is not None and end <= start:
            QMessageBox.information(self, "Korekta", "Koniec linii musi być późniejszy niż początek.")
            self.fill_table()
            return
        same = (ln["start"] is not None and start is not None and abs(ln["start"] - start) < 1e-3
                and abs(ln["end"] - end) < 1e-3)
        if same and (ln["status"] == "manual" or how != "verified_manually"):
            return
        self._push(lid)
        old = {"start": ln["start"], "end": ln["end"], "status": ln["status"]}
        ln["start"], ln["end"] = (round(start, 3) if start is not None else None), (round(end, 3) if end is not None else None)
        for w in ln["words"]:
            if w.get("start") is not None and (ln["start"] is None or w["start"] < ln["start"] - 1e-3 or w["end"] > ln["end"] + 1e-3):
                w["start"] = w["end"] = None
                w["timing"] = "cleared_by_manual_edit"
        ln["status"] = "manual"
        if "manual_edit" not in ln["flags"]:
            ln["flags"].append("manual_edit")
        self._record(lid, how, old, {"start": ln["start"], "end": ln["end"], "status": "manual"})
        self.after_edit()

    def after_edit(self):
        lines = {ln["id"]: ln for ln in self.res["lines"]}
        self.res["summary"] = methods.summarize(lines, extra=(self.res.get("summary") or {}).get("recognition_match"))
        self.fill_table()
        self.draw_timeline()
        self.save()

    def region_moved(self, lid, reg):
        a, b = reg.getRegion()
        a, b = a - self.off(), b - self.off()
        first = lid not in self._pending
        self._pending[lid] = (a, b)  # one correction per drag, even if the item emits several signals
        if first:
            QTimer.singleShot(0, lambda: self._flush_region(lid))

    def _flush_region(self, lid):
        a, b = self._pending.pop(lid)
        ln = self.line(lid)
        if ln["start"] is not None and abs(a - ln["start"]) < 1e-3 and abs(b - ln["end"]) < 1e-3:
            return
        self.apply_manual(lid, a, b, "drag_on_timeline")

    def cell_edited(self, item):
        if not self.res or item.column() not in (1, 2):
            return
        ln = self.res["lines"][item.row()]
        try:
            v = parse_time(item.text())
        except ValueError:
            self.fill_table()
            return
        v = None if v is None else v - self.off()
        start, end = (v, ln["end"]) if item.column() == 1 else (ln["start"], v)
        if start is not None and end is None:
            end = start + 1.0
        if end is not None and start is None:
            start = max(0.0, end - 1.0)
        QTimer.singleShot(0, lambda: self.apply_manual(ln["id"], start, end, "table_edit"))

    def set_here(self, which):
        ln = self.selected_line()
        if not ln:
            return
        t = self.main.player.position() / 1000 - self.off()
        if which == "start":
            self.apply_manual(ln["id"], t, ln["end"] if ln["end"] is not None and ln["end"] > t else t + 1.0, "set_start_at_player")
        else:
            self.apply_manual(ln["id"], ln["start"] if ln["start"] is not None and ln["start"] < t else max(0.0, t - 1.0), t, "set_end_at_player")

    def mark_manual(self):
        ln = self.selected_line()
        if ln and ln["start"] is not None:
            self.apply_manual(ln["id"], ln["start"], ln["end"], "verified_manually")

    def set_offset(self):
        if not self.res:
            return
        v = round(self.offset.value(), 3)
        old = self.res.get("global_offset_seconds") or 0.0
        if abs(v - old) < 1e-4:
            return
        self._push(None)
        self.res["global_offset_seconds"] = v
        self._record(None, "global_offset", old, v)
        self.after_edit()

    def undo(self):
        if not self.undo_stack:
            return
        kind, lid, snap, n = self.undo_stack.pop()
        if kind == "offset":
            self.res["global_offset_seconds"] = snap
            with QSignalBlocker(self.offset):
                self.offset.setValue(snap)
        else:
            k = next(i for i, ln in enumerate(self.res["lines"]) if ln["id"] == lid)
            self.res["lines"][k] = snap
        del self.res["manual_corrections"][n:]
        self.after_edit()

    def realign_selected(self):
        ln = self.selected_line()
        if not ln or self.busy:
            return
        lines = self.res["lines"]
        k = lines.index(ln)
        if ln["start"] is not None:
            a, b = ln["start"] - 1.5, ln["end"] + 1.5
        else:
            prev = next((x for x in reversed(lines[:k]) if x["end"] is not None), None)
            nxt = next((x for x in lines[k + 1:] if x["start"] is not None), None)
            a = prev["end"] - 0.3 if prev else 0.0
            b = nxt["start"] + 0.3 if nxt else (self.res["audio"].get("duration_seconds") or a + 30)
            if b - a > 40:
                QMessageBox.information(self, "Ponów fragment", "Brak ograniczenia sąsiednimi liniami (okno > 40 s). "
                                        "Ustaw przybliżony start/koniec linii, a następnie ponów fragment.")
                return
        self.cancel_flag = False
        pipe = LyricsPipeline(self.main.current, self.doc, source=self.res["method"]["source_selected"],
                              cancelled=lambda: self.cancel_flag)
        if self.doc["text_sha256"] != self.res["lyrics"]["text_sha256"] or len(self.doc["lines"]) != len(lines):
            QMessageBox.information(self, "Ponów fragment", "Tekst zmienił się od synchronizacji — uruchom Synchronizuj.")
            return
        lid = ln["id"]

        def work(progress):
            pipe._progress = progress
            return pipe.realign_line(self.res, lid, a, b)

        def done(r):
            self._idle()
            self._push(lid)
            cur = self.line(lid)
            old = {"start": cur["start"], "end": cur["end"], "status": cur["status"]}
            cur.update(start=r["start"], end=r["end"], status=r["status"], words=r["words"],
                       flags=sorted(set(cur.get("flags", [])) - {"method_disagreement"} | set(r["flags"])),
                       comparison={**(cur.get("comparison") or {}), **r["comparison"]})
            self._record(lid, "realign_window", old, {"start": r["start"], "end": r["end"], "status": r["status"], "window": r["window"]})
            self.status.setText(f"{lid}: ponowne wyrównanie w oknie {a:.2f}–{b:.2f} s → {STATUS_PL.get(r['status'])}")
            self.after_edit()
        self._run(work, done)
