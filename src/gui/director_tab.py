"""GUI tab "Reżyser" (P3): interpretation, concepts, visual bible, screenplay,
storyboard timeline, prompts and production budget. All LLM work runs in a
worker thread; the tab only reads/writes through ``src.director.engine``.
No image or video is generated here."""
import json
import math
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, QRectF, QPointF
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QBrush, QGuiApplication, QPainterPath
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget,
                               QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from src import paths
from src.director import budget as B
from src.director import pacing as PACE
from src.director import schemas as S
from src.director.engine import STAGES, STAGES_PL, Director

TIER_COL = {"anchor": "#46c37b", "approximate": "#e0b84a", "meaning_only": "#8a8f98"}
SCENE_COLS = ["#3d5a80", "#6a4c93", "#2a9d8f", "#9c6644", "#577590", "#8d5a97", "#43aa8b", "#b5838d"]


class _Sig(QObject):
    progress = Signal(str, float, str)
    call = Signal(object)
    done = Signal(object)
    error = Signal(str)


class Task(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.sig = _Sig()

    def run(self):
        try:
            self.sig.done.emit(self.fn())
        except InterruptedError as e:
            self.sig.error.emit("ANULOWANO: " + str(e))
        except Exception as e:  # noqa: BLE001
            self.sig.error.emit(f"{type(e).__name__}: {e}")


def _awake(fn, *a):
    """Single regenerations also block idle sleep (as P1/P2 and Director.run)."""
    from src.power import keep_awake
    with keep_awake():
        return fn(*a)


def _h(text):
    return (str(text or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ====================================================================== timeline
class Timeline(QWidget):
    """Waveform · beats · segments · lines · scenes · shots (with clip IDs)."""
    shotClicked = Signal(str, float)
    cutMoved = Signal(str, int)
    ROWS = [("wave", 46), ("beats", 14), ("segments", 20), ("lines", 16), ("scenes", 20), ("shots", 34)]

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(sum(h for _, h in self.ROWS) + 26)
        self.setMouseTracking(True)
        self.data = None
        self.v0, self.v1 = 0.0, 1.0
        self.sel = None
        self.playhead = None
        self._drag = None
        self._hover = None

    def set_data(self, data):
        self.data = data
        if data:
            self.v0, self.v1 = data["range"]
        self.update()

    def x(self, t):
        return 60 + (t - self.v0) / max(1e-9, self.v1 - self.v0) * (self.width() - 70)

    def t(self, x):
        return self.v0 + (x - 60) / max(1, self.width() - 70) * (self.v1 - self.v0)

    def row_y(self, name):
        y = 4
        for n, h in self.ROWS:
            if n == name:
                return y, h
            y += h + 2
        return y, 0

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#16181d"))
        p.setRenderHint(QPainter.Antialiasing, False)
        f = QFont()
        f.setPointSize(7)
        p.setFont(f)
        if not self.data:
            p.setPen(QColor("#aaa"))
            p.drawText(self.rect(), Qt.AlignCenter, "Brak montażu — uruchom generowanie lub przelicz montaż w zakładce Produkcja.")
            return
        d = self.data
        for name, h in self.ROWS:
            y, _ = self.row_y(name)
            p.setPen(QColor("#777"))
            p.drawText(2, y + h - 4, {"wave": "audio", "beats": "beaty", "segments": "segmenty", "lines": "wersy",
                                      "scenes": "sceny", "shots": "ujęcia"}[name])
        # waveform
        y, h = self.row_y("wave")
        w = d.get("wave")
        if w:
            p.setPen(QColor("#4f7fb0"))
            mid = y + h / 2
            step = max(1, int(len(w["t"]) / max(1, self.width())))
            for i in range(0, len(w["t"]), step):
                t = w["t"][i]
                if t < self.v0 or t > self.v1:
                    continue
                xx = self.x(t)
                p.drawLine(QPointF(xx, mid - w["a"][i] * h / 2), QPointF(xx, mid + w["a"][i] * h / 2))
        # beats
        y, h = self.row_y("beats")
        for t in d["downbeats"]:
            if self.v0 <= t <= self.v1:
                p.setPen(QColor("#e9c46a"))
                p.drawLine(QPointF(self.x(t), y), QPointF(self.x(t), y + h))
        p.setPen(QColor("#666"))
        if (self.v1 - self.v0) < 90:
            for t in d["beats"]:
                if self.v0 <= t <= self.v1:
                    p.drawLine(QPointF(self.x(t), y + h / 2), QPointF(self.x(t), y + h))
        for r in d["unreliable"]:
            p.fillRect(QRectF(self.x(r["start"]), y, self.x(r["end"]) - self.x(r["start"]), h), QColor(200, 60, 60, 70))
        # segments
        y, h = self.row_y("segments")
        for s in d["segments"]:
            self._box(p, s["start"], s["end"], y, h, QColor("#30343c"), f"{s['id']} {s['type'] or ''}")
        # lines
        y, h = self.row_y("lines")
        for ln in d["lines"]:
            if ln["start"] is None:
                continue
            self._box(p, ln["start"], ln["end"] or ln["start"] + 0.5, y, h, QColor(TIER_COL[ln["tier"]]).darker(160), ln["id"])
        # scenes
        y, h = self.row_y("scenes")
        for i, s in enumerate(d["scenes"]):
            self._box(p, s["start"], s["end"], y, h, QColor(SCENE_COLS[i % len(SCENE_COLS)]), s["id"])
        # shots
        y, h = self.row_y("shots")
        for s in d["shots"]:
            col = QColor("#2b5f75") if not s.get("reuses_material") else QColor("#5c4b75")
            if s["id"] == self.sel:
                col = QColor("#d08c2a")
            self._box(p, s["start"], s["end"], y, h, col, f"{s['id'][5:]}\n{s['clip_id'][5:]}", two=True)
            if s.get("locked"):
                p.setPen(QColor("#ffcc00"))
                p.drawText(QPointF(self.x(s["start"]) + 2, y + h - 2), "🔒")
        if self.playhead is not None and self.v0 <= self.playhead <= self.v1:
            p.setPen(QPen(QColor("#ff5555"), 1))
            p.drawLine(QPointF(self.x(self.playhead), 0), QPointF(self.x(self.playhead), self.height()))
        # time axis
        p.setPen(QColor("#888"))
        span = self.v1 - self.v0
        step = next(s for s in (0.5, 1, 2, 5, 10, 15, 30, 60, 120) if span / s <= 14)
        t = math.ceil(self.v0 / step) * step
        while t <= self.v1:
            p.drawText(QPointF(self.x(t) - 8, self.height() - 4), f"{int(t // 60)}:{t % 60:04.1f}" if step < 1 else f"{int(t // 60)}:{int(t % 60):02d}")
            t += step

    def _box(self, p, t0, t1, y, h, col, label, two=False):
        if t1 < self.v0 or t0 > self.v1:
            return
        x0, x1 = self.x(max(t0, self.v0)), self.x(min(t1, self.v1))
        p.fillRect(QRectF(x0, y, max(1, x1 - x0 - 1), h), col)
        if x1 - x0 > 18:
            p.setPen(QColor("#eee"))
            p.drawText(QRectF(x0 + 2, y, x1 - x0 - 3, h), Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap if two else Qt.AlignLeft | Qt.AlignVCenter, label)

    def _shot_at(self, x, y):
        sy, sh = self.row_y("shots")
        if not self.data or not (sy <= y <= sy + sh):
            return None, None
        t = self.t(x)
        for i, s in enumerate(self.data["shots"]):
            if i > 0 and abs(self.x(s["start"]) - x) <= 4:
                return s, "cut"
            if s["start"] <= t < s["end"]:
                return s, "body"
        return None, None

    def mousePressEvent(self, e):
        s, what = self._shot_at(e.position().x(), e.position().y())
        if s is None:
            if self.data and e.position().x() > 60:
                self.shotClicked.emit("", self.t(e.position().x()))
            return
        if what == "cut" and not s.get("locked"):
            self._drag = s
        else:
            self.sel = s["id"]
            self.shotClicked.emit(s["id"], s["start"])
            self.update()

    def mouseMoveEvent(self, e):
        s, what = self._shot_at(e.position().x(), e.position().y())
        self.setCursor(Qt.SizeHorCursor if what == "cut" or self._drag else Qt.ArrowCursor)
        if self._drag:
            self._hover = self.t(e.position().x())
            self.update()

    def mouseReleaseEvent(self, e):
        if self._drag:
            fps = self.data["fps"]
            frame = round(self.t(e.position().x()) * fps)
            sid = self._drag["id"]
            self._drag = None
            self.cutMoved.emit(sid, frame)

    def wheelEvent(self, e):
        if not self.data:
            return
        r0, r1 = self.data["range"]
        span = self.v1 - self.v0
        if e.modifiers() & Qt.ShiftModifier:
            shift = -e.angleDelta().y() / 120 * span * 0.15
            self.v0, self.v1 = self.v0 + shift, self.v1 + shift
        else:
            c = self.t(e.position().x())
            k = 0.8 if e.angleDelta().y() > 0 else 1.25
            span = min(r1 - r0, max(2.0, span * k))
            self.v0 = c - (c - self.v0) * span / (self.v1 - self.v0)
            self.v1 = self.v0 + span
        if self.v0 < r0:
            self.v0, self.v1 = r0, r0 + (self.v1 - self.v0)
        if self.v1 > r1:
            self.v0, self.v1 = max(r0, r1 - (self.v1 - self.v0)), r1
        self.update()


# ====================================================================== tab
class DirectorTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.pool = QThreadPool.globalInstance()
        self.director = None
        self.busy = False
        self._cancel = False
        self._audio = None
        self.wave = None
        self.cur_item = None
        self._settings_for = None
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.btn_run = QPushButton("Generuj / wznów wszystko")
        self.btn_run.setToolTip("Uruchamia etapy od pierwszego niegotowego lub wymagającego aktualizacji (zakończone etapy są zachowane).")
        self.btn_run.clicked.connect(lambda: self.run())
        self.until = QComboBox()
        self.until.addItems([STAGES_PL[s] for s in STAGES])
        self.until.setCurrentIndex(len(STAGES) - 1)
        self.btn_until = QPushButton("Do etapu")
        self.btn_until.clicked.connect(lambda: self.run(until=STAGES[self.until.currentIndex()]))
        self.btn_cancel = QPushButton("Anuluj")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel)
        self.btn_export = QPushButton("Zapisz wersję (eksport)")
        self.btn_export.clicked.connect(self.export)
        self.btn_unload = QPushButton("Zwolnij model (VRAM)")
        self.btn_unload.clicked.connect(self.unload)
        self.btn_accept = QPushButton("Akceptuj scenariusz")
        self.btn_accept.setToolTip("Zaakceptowany scenariusz nie zostanie nadpisany: generowanie, regeneracje i edycje są "
                                   "zablokowane do czasu cofnięcia akceptacji.")
        self.btn_accept.clicked.connect(self.toggle_accept)
        for w in (self.btn_run, self.until, self.btn_until, self.btn_cancel, self.btn_export, self.btn_unload, self.btn_accept):
            top.addWidget(w)
        top.addStretch(1)
        lay.addLayout(top)
        lay.addLayout(self._build_llm_row())
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.status = QLabel("Wczytaj plik audio z analizą P1.")
        self.status.setWordWrap(True)
        self.stats = QLabel("")
        self.stats.setStyleSheet("color:#9aa;")
        self.stages_lbl = QLabel("")
        self.stages_lbl.setWordWrap(True)
        lay.addWidget(self.progress)
        lay.addWidget(self.status)
        lay.addWidget(self.stages_lbl)
        lay.addWidget(self.stats)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self._build_interp()
        self._build_concepts()
        self._build_world()
        self._build_screenplay()
        self._build_storyboard()
        self._build_prompts()
        self._build_production()

    # ------------------------------------------------------------------ helpers
    def _d(self):
        cur = getattr(self.main, "current", None)
        if not cur:
            return None
        if self.director is None or self._audio != str(cur) or Path(self.director.pdir) != Path(paths.project_dir(cur)):
            try:
                lt = getattr(self.main, "lyrics_tab", None)
                text = lt.editor.toPlainText() if lt is not None and lt.editor.toPlainText().strip() else None
                self.director = Director(cur, cancelled=lambda: self._cancel, lyrics_text=text,
                                         project_dir=paths.project_dir(cur))
                self._audio = str(cur)
                self.wave = None
            except Exception as e:  # noqa: BLE001
                self.status.setText(f"Reżyser niedostępny: {e}")
                return None
        elif not self.busy:
            self.director.reload_if_changed()  # 1.0.17: the simple view may have changed the concept choice
        return self.director

    def audio_changed(self):
        self.director = None
        self._audio = None
        self._settings_for = None
        self.wave = None
        self.tl.set_data(None)
        self.tl.sel = None
        if self.isVisible():
            self.refresh()

    def _task(self, fn, done, label):
        if self.busy:
            return
        self.busy = True
        self._cancel = False
        self._set_busy(True)
        self.status.setText(label)
        t = Task(fn)
        t.sig.done.connect(lambda r: (self._end(), done(r)))
        t.sig.error.connect(self._error)
        t.sig.progress.connect(self._progress)
        t.sig.call.connect(self._call)
        self._sig = t.sig
        self.pool.start(t)

    def _end(self):
        self.busy = False
        self._set_busy(False)

    def _set_busy(self, b):
        for w in (self.btn_run, self.btn_until, self.btn_export, self.btn_unload, self.btn_replan,
                  self.llm_model, self.btn_llm_refresh, self.btn_llm_host):
            w.setEnabled(not b)
        self.btn_cancel.setEnabled(b)

    def _error(self, msg):
        self._end()
        self.status.setText(("⛔ " if not msg.startswith("ANULOWANO") else "⏹ ") + msg)
        self.refresh()

    def _progress(self, stage, frac, msg):
        i = STAGES.index(stage) if stage in STAGES else 0
        self.progress.setValue(int(1000 * (i + frac) / len(STAGES)))
        self.status.setText(msg)

    def _call(self, c):
        s = self.director.llm.summary() if self.director and self.director._llm else None
        if not s:
            return
        vram = s.get("global_vram_peak_sampled_bytes")
        self.stats.setText(f"Ostatnie wywołanie: etap {c.get('stage')} {c.get('label') or ''} · "
                           f"{'cache' if c.get('cache_hit') else str(c.get('output_tokens')) + ' tok, ' + str(c.get('tokens_per_second')) + ' tok/s, ' + str(c.get('seconds')) + ' s'}"
                           f" | razem: {s['calls']} wywołań ({s['cache_hits']} z cache), {s['output_tokens']} tok, {s['llm_seconds']} s"
                           + (f", VRAM (globalnie, próbkowany) maks. {vram / 2**30:.1f} GB" if vram else ""))

    # ------------------------------------------------------------------ actions
    def run(self, until=None):
        d = self._d()
        if d is None:
            return
        if d.accepted:
            QMessageBox.information(self, "Scenariusz", f"Scenariusz {d.accepted.get('version')} jest zaakceptowany i nie zostanie "
                                    "nadpisany. Cofnij akceptację, aby generować dalej.")
            return
        self._save_settings()

        def fn():
            d.on_progress = lambda st, fr, msg: self._sig.progress.emit(st, fr, msg)
            d.on_call = lambda c: self._sig.call.emit(c)
            if d._llm is not None:
                d._llm.on_call = d.on_call
            return d.run(until=until)
        self._task(fn, lambda r: (self.status.setText("Gotowe: " + ", ".join(f"{STAGES_PL[k]}: {v['status']}" for k, v in r.items())),
                                  self.refresh()), "Generowanie…")

    def cancel(self):
        self._cancel = True
        self.status.setText("Anulowanie po bieżącym wywołaniu modelu…")

    def unload(self):
        d = self._d()
        if d is None:
            return
        self._task(d.stop_llm, lambda r: self.status.setText(f"Model zwolniony: {r}"), "Zwalnianie modelu…")

    def export(self):
        d = self._d()
        if d is None:
            return
        try:
            folder, rec = d.export()
            self.status.setText(f"Zapisano wersję {rec['version']} ({rec['status']}, błędów {rec['errors']}): {folder}")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Eksport", str(e))

    def toggle_accept(self):
        d = self._d()
        if d is None:
            return
        if d.accepted:
            if QMessageBox.question(self, "Scenariusz", f"Cofnąć akceptację scenariusza ({d.accepted.get('version')})? "
                                    "Kolejne generowanie może go zmienić.") != QMessageBox.Yes:
                return
            d.accept_scenario(value=False)
        else:
            if not (d.state.get("exports") or []):
                QMessageBox.information(self, "Scenariusz", "Najpierw zapisz wersję (eksport) — akceptowana jest ostatnia wersja.")
                return
            d.accept_scenario()
        self.refresh()

    def _guarded(self, fn, *a, after=None, label="Generowanie…"):
        d = self._d()
        if d is None:
            return
        self._task(lambda: _awake(fn, *a), lambda r: (after(r) if after else None, self.refresh()), label)

    # ------------------------------------------------------------------ refresh
    def refresh(self):
        d = self._d()
        if d is None:
            return
        if self._settings_for == self._audio:
            if self._settings_changed_elsewhere(d):
                # 1.0.1: the simple interface (another Director instance) changed the settings, e.g. the format
                # 16:9 / 9:16 — show them instead of writing this tab's older form over them
                d.state = d._load_state()
                self._load_settings()
            else:
                self._save_settings()  # keep unsaved form edits
        try:
            st = d.status()
        except FileNotFoundError as e:
            self.status.setText(str(e))
            self.stages_lbl.setText("")
            return
        except Exception as e:  # noqa: BLE001
            self.status.setText(f"⛔ {e}")
            return
        icon = {"done": "✅", "needs_update": "♻", "pending": "·", "error": "⛔", "cancelled": "⏹", "waiting_for_user": "✋"}
        self.stages_lbl.setText("  ".join(f"{icon.get(v['status'], '?')} {STAGES_PL[k]}" for k, v in st.items())
                                + ("" if not d.ctx["warnings"] else "<br>⚠ " + "<br>⚠ ".join(_h(w) for w in d.ctx["warnings"])))
        if d.accepted:
            self.stages_lbl.setText(self.stages_lbl.text() + f"<br>🔒 Scenariusz zaakceptowany: {_h(d.accepted.get('version'))} "
                                    f"({_h(d.accepted.get('at'))}) — nie zostanie nadpisany.")
        self.btn_accept.setText("Cofnij akceptację" if d.accepted else "Akceptuj scenariusz")
        self.stages_lbl.setTextFormat(Qt.RichText)
        self._load_settings()
        self._fill_interp()
        self._fill_concepts()
        self._fill_world()
        self._fill_screenplay()
        self._fill_storyboard()
        self._fill_prompts()
        self._fill_production()

    # ================================================================ 1 interpretation
    def _build_interp(self):
        w = QWidget()
        l = QVBoxLayout(w)
        self.interp = QTextBrowser()
        b = QPushButton("Regeneruj interpretację (i etapy zależne)")
        b.clicked.connect(lambda: self._regen_stage("interpretation"))
        l.addWidget(self.interp, 1)
        l.addWidget(b)
        self.tabs.addTab(w, "Interpretacja")

    def _regen_stage(self, stage):
        d = self._d()
        if d is None or self.busy:
            return
        rec = d.state["stages"].get(stage)
        if rec:
            rec["status"] = "pending"
            d.save()
        self.run_from(stage)

    def run_from(self, stage):
        d = self._d()

        def fn():
            d.on_progress = lambda st, fr, msg: self._sig.progress.emit(st, fr, msg)
            d.on_call = lambda c: self._sig.call.emit(c)
            if d._llm is not None:
                d._llm.on_call = d.on_call
            return d.run(from_stage=stage, until=stage)
        self._task(fn, lambda r: self.refresh(), f"{STAGES_PL[stage]}…")

    def _fill_interp(self):
        r = self.director.out("interpretation")
        if not r:
            self.interp.setHtml("<i>Brak interpretacji.</i>")
            return
        d = r["data"]
        lines = {l["id"]: l for l in self.director.ctx["lines"]}
        ev = lambda ids: " <span style='color:#888'>[" + ", ".join(ids or []) + "]</span>" if ids else ""
        h = [f"<h3>Temat</h3><p>{_h(d.get('main_theme_pl'))}</p><h3>Przesłanie</h3><p>{_h(d.get('message_pl'))}</p>",
             f"<h3>Co tekst mówi wprost <small>(fakty z tekstu)</small></h3><ul>"
             + "".join(f"<li>{_h(x.get('statement_pl'))}{ev(x.get('line_ids'))}</li>" for x in d.get("text_facts") or []) + "</ul>",
             "<h3>Interpretacja modelu <small>(nie wynika wprost z tekstu)</small></h3><ul>"
             + "".join(f"<li>{_h(x.get('statement_pl'))} — pewność {x.get('confidence')}{ev(x.get('basis_line_ids'))}</li>"
                       for x in d.get("model_interpretations") or []) + "</ul>",
             f"<p><b>Dosłownie:</b> {_h(d.get('literal_meaning_pl'))}<br><b>Metaforycznie:</b> {_h(d.get('metaphorical_meaning_pl'))}<br>"
             f"<b>Narrator:</b> {_h(d.get('narrator_pl'))}<br><b>Konflikt:</b> {_h(d.get('conflict_pl'))}<br>"
             f"<b>Rozwój:</b> {_h(d.get('narrative_development_pl'))}</p>",
             "<h3>Postacie</h3><ul>" + "".join(f"<li><b>{_h(c.get('name_pl'))}</b>: {_h(c.get('description_pl'))}{ev(c.get('evidence_line_ids'))}</li>"
                                               for c in d.get("characters") or []) + "</ul>",
             "<h3>Emocje</h3><ul>" + "".join(f"<li>{_h(e.get('emotion_pl'))}{ev(e.get('evidence_line_ids'))}</li>" for e in d.get("emotions") or []) + "</ul>",
             "<h3>Symbole i motywy</h3><ul>" + "".join(f"<li>{_h(s.get('symbol_pl'))} — {_h(s.get('meaning_pl'))}{ev(s.get('evidence_line_ids'))}</li>"
                                                       for s in d.get("symbols") or [])
             + "".join(f"<li>motyw: {_h(m.get('motif_pl'))}{ev(m.get('line_ids'))}</li>" for m in d.get("recurring_motifs") or []) + "</ul>",
             "<h3>Fragmenty</h3><ul>" + "".join(f"<li><b>{_h(f.get('stanza_id'))}</b>: {_h(f.get('interpretation_pl'))}</li>" for f in d.get("fragments") or []) + "</ul>",
             "<h3>Możliwe zakończenia</h3><ul>" + "".join(f"<li>{_h(x)}</li>" for x in d.get("ending_interpretations_pl") or []) + "</ul>",
             f"<p><i>{_h(d.get('genre_note_pl'))}</i></p>"]
        v = r.get("validation") or {}
        if v.get("errors"):
            h.append("<p style='color:#e66'>Walidacja: " + "<br>".join(_h(e) for e in v["errors"]) + "</p>")
        self.interp.setHtml("".join(h))

    # ================================================================ 2 concepts
    def _build_concepts(self):
        w = QWidget()
        l = QHBoxLayout(w)
        left = QVBoxLayout()
        form = QFormLayout()
        self.vt = QComboBox()
        for k in ["auto"] + S.VIDEO_TYPES:
            self.vt.addItem(S.VIDEO_TYPES_PL[k], k)
        self.ae = QComboBox()
        for k in ["auto"] + S.AESTHETICS:
            self.ae.addItem(S.AESTHETICS_PL[k], k)
        self.ae_custom = QLineEdit()
        self.ae_custom.setPlaceholderText("opis własnej estetyki (gdy wybrano „Własny opis”)")
        self.dirs = QPlainTextEdit()
        self.dirs.setPlaceholderText("Wskazówki reżysera — np. bez tłumów, akcja nad morzem, jedna bohaterka…")
        self.dirs.setMaximumHeight(90)
        self.cmode = QComboBox()
        self.cmode.addItem("W pełni automatycznie (wybór koncepcji przez program)", "auto")
        self.cmode.addItem("Wybieram koncepcję ręcznie", "manual")
        form.addRow("Typ teledysku", self.vt)
        form.addRow("Estetyka", self.ae)
        form.addRow("", self.ae_custom)
        form.addRow("Wskazówki reżysera", self.dirs)
        form.addRow("Tryb", self.cmode)
        left.addLayout(form)
        self.clist = QListWidget()
        self.clist.currentRowChanged.connect(self._show_concept)
        left.addWidget(self.clist, 1)
        row = QHBoxLayout()
        for txt, fn in (("Wybierz tę koncepcję", self._choose_concept), ("Regeneruj tę", self._regen_concept),
                        ("Regeneruj wszystkie 3", lambda: self._regen_stage("concepts")), ("Zablokuj/odblokuj", self._lock_concept)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            row.addWidget(b)
        left.addLayout(row)
        l.addLayout(left, 1)
        right = QVBoxLayout()
        self.cedit = QPlainTextEdit()
        self.cedit.setPlaceholderText("Koncepcja (JSON) — edytowalna")
        right.addWidget(QLabel("Edycja koncepcji (JSON):"))
        right.addWidget(self.cedit, 1)
        b = QPushButton("Zapisz zmiany koncepcji")
        b.clicked.connect(self._save_concept)
        right.addWidget(b)
        self.cval = QLabel("")
        self.cval.setWordWrap(True)
        right.addWidget(self.cval)
        l.addLayout(right, 1)
        self.tabs.addTab(w, "Koncepcja")

    def _fill_concepts(self):
        r = self.director.out("concepts")
        row = self.clist.currentRow()
        self.clist.blockSignals(True)
        self.clist.clear()
        if r:
            from src.director import literalism as LIT
            ch = self.director.settings.get("chosen_concept")
            has_text = bool(((self.director.ctx or {}).get("lyrics") or {}).get("has_text", True))
            for i, c in enumerate(r["concepts"]):
                mark = ("★ " if i == ch else "") + ("🔒 " if i in self.director.state["locks"]["concepts"] else "")
                lbl = LIT.concept_spec(c, {"lyrics": {"has_text": has_text}}, index=i)["numbered_label_pl"] if has_text else c["id"]
                self.clist.addItem(f"{mark}[{lbl}] {c.get('title_pl')} — {S.VIDEO_TYPES_PL.get(c.get('video_type'))}, "
                                   f"{S.AESTHETICS_PL.get(c.get('aesthetic'))}, trudność {c.get('generation_difficulty')}")
            v = r.get("validation") or {}
            self.cval.setText("Podobieństwo par (Jaccard): " + ", ".join(f"{p['pair']}: {p['jaccard']}" for p in v.get("similarity") or [])
                              + ("\n⛔ " + "\n⛔ ".join(v["errors"]) if v.get("errors") else "")
                              + ("\n⚠ " + "\n⚠ ".join(v["warnings"]) if v.get("warnings") else ""))
        self.clist.blockSignals(False)
        if r:
            self.clist.setCurrentRow(max(0, min(row, len(r["concepts"]) - 1)))
            self._show_concept(self.clist.currentRow())

    def _show_concept(self, i):
        r = self.director.out("concepts") if self.director else None
        if r and 0 <= i < len(r["concepts"]):
            self.cedit.setPlainText(json.dumps(r["concepts"][i], ensure_ascii=False, indent=2))

    def _choose_concept(self):
        i = self.clist.currentRow()
        if i < 0:
            return
        self.director.choose_concept(i)
        self.refresh()

    def _lock_concept(self):
        i = self.clist.currentRow()
        if i < 0:
            return
        self.director.set_lock("concepts", i, i not in self.director.state["locks"]["concepts"])
        self.refresh()

    def _regen_concept(self):
        i = self.clist.currentRow()
        if i >= 0:
            self._guarded(self.director.regenerate_concept, i, label=f"Regeneracja koncepcji {i + 1}…")

    def _save_concept(self):
        i = self.clist.currentRow()
        try:
            c = json.loads(self.cedit.toPlainText())
        except json.JSONDecodeError as e:
            QMessageBox.warning(self, "Koncepcja", f"Niepoprawny JSON: {e}")
            return
        self.director.edit_concept(i, c)
        self.refresh()

    # ================================================================ 3 world
    def _build_world(self):
        w = QWidget()
        l = QHBoxLayout(w)
        left = QVBoxLayout()
        self.wlist = QListWidget()
        self.wlist.currentItemChanged.connect(self._show_world)
        left.addWidget(self.wlist, 1)
        self.palette = QLabel("")
        self.palette.setTextFormat(Qt.RichText)
        self.palette.setWordWrap(True)
        left.addWidget(self.palette)
        l.addLayout(left, 1)
        right = QVBoxLayout()
        self.wedit = QPlainTextEdit()
        right.addWidget(QLabel("Element (JSON) — zmiana jednego elementu nie zmienia pozostałych:"))
        right.addWidget(self.wedit, 1)
        self.winstr = QLineEdit()
        self.winstr.setPlaceholderText("Polecenie dla regeneracji, np. „starsza, w okularach”")
        right.addWidget(self.winstr)
        row = QHBoxLayout()
        for txt, fn in (("Zapisz", self._save_world), ("Regeneruj ten element", self._regen_world),
                        ("Zablokuj/odblokuj", self._lock_world), ("Zatwierdź", self._approve_world),
                        ("Regeneruj całą Visual Bible", lambda: self._regen_stage("bible"))):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            row.addWidget(b)
        right.addLayout(row)
        self.wdeps = QLabel("")
        self.wdeps.setWordWrap(True)
        right.addWidget(self.wdeps)
        l.addLayout(right, 2)
        self.tabs.addTab(w, "Postacie i świat")

    def _fill_world(self):
        r = self.director.out("bible")
        cur = self.wlist.currentItem().data(Qt.UserRole) if self.wlist.currentItem() else None
        self.wlist.blockSignals(True)
        self.wlist.clear()
        if r:
            d = r["data"]
            for g, label in (("characters", "Postać"), ("locations", "Lokalizacja"), ("props", "Rekwizyt")):
                for x in d.get(g) or []:
                    lk = "🔒 " if x["id"] in self.director.state["locks"][g] else ""
                    ap = "✔ " if x["id"] in self.director.state["approved"][g] else ""
                    it = QListWidgetItem(f"{lk}{ap}{label} {x['id']} — {x.get('name_pl')}")
                    it.setData(Qt.UserRole, (g, x["id"]))
                    self.wlist.addItem(it)
            for k, key in (("cinematography_en", "Zdjęcia"), ("lens_and_texture_en", "Obiektyw/faktura")):
                pass
            self.palette.setText("Paleta: " + " ".join(f"<span style='background:{p.get('hex')};color:{p.get('hex')}'>████</span> "
                                                        f"{_h(p.get('name_pl'))}" for p in d.get("color_palette") or [])
                                 + f"<br>Zdjęcia: {_h(d.get('cinematography_en'))}<br>Obiektyw/faktura: {_h(d.get('lens_and_texture_en'))}"
                                 + "<br>Ciągłość: " + "; ".join(_h(x) for x in d.get("continuity_rules_en") or []))
        self.wlist.blockSignals(False)
        for i in range(self.wlist.count()):
            if self.wlist.item(i).data(Qt.UserRole) == cur:
                self.wlist.setCurrentRow(i)

    def _world_sel(self):
        it = self.wlist.currentItem()
        return it.data(Qt.UserRole) if it else (None, None)

    def _show_world(self, *_):
        g, iid = self._world_sel()
        if not g:
            return
        x = next(x for x in self.director.out("bible")["data"][g] if x["id"] == iid)
        self.wedit.setPlainText(json.dumps(x, ensure_ascii=False, indent=2))
        dep = self.director.dependents_of(g, iid)
        self.wdeps.setText(f"Używają: sceny {', '.join(dep['scenes']) or '—'}; klipy {', '.join(dep['clips']) or '—'}")

    def _save_world(self):
        g, iid = self._world_sel()
        if not g:
            return
        if self.director.is_locked(g, iid):
            QMessageBox.information(self, "Visual Bible", f"{iid} jest zablokowany — odblokuj, aby edytować.")
            return
        try:
            x = json.loads(self.wedit.toPlainText())
        except json.JSONDecodeError as e:
            QMessageBox.warning(self, "Visual Bible", f"Niepoprawny JSON: {e}")
            return
        x["id"] = iid
        dep = self.director.edit_bible_item(g, x)
        self.status.setText(f"Zapisano {iid}. Do aktualizacji: sceny {dep['scenes']}, klipy {dep['clips']}.")
        self.refresh()

    def _regen_world(self):
        g, iid = self._world_sel()
        if g in ("characters", "locations"):
            self._guarded(self.director.regenerate_bible_item, g, iid, self.winstr.text().strip() or None, label=f"Regeneracja {iid}…")

    def _lock_world(self):
        g, iid = self._world_sel()
        if g:
            self.director.set_lock(g, iid, not self.director.is_locked(g, iid))
            self.refresh()

    def _approve_world(self):
        g, iid = self._world_sel()
        if g:
            self.director.set_approved(g, iid, iid not in self.director.state["approved"][g])
            self.refresh()

    # ================================================================ 4 screenplay
    def _build_screenplay(self):
        w = QWidget()
        l = QVBoxLayout(w)
        self.slog = QLabel("")
        self.slog.setWordWrap(True)
        l.addWidget(self.slog)
        self.stable = QTableWidget(0, 10)
        self.stable.setHorizontalHeaderLabels(["ID", "Start", "Koniec", "Wersy", "Segmenty", "Akcja", "Cel", "Emocje", "Postacie", "Lokalizacja"])
        self.stable.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.stable.horizontalHeader().setStretchLastSection(True)
        self.stable.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.stable.setEditTriggers(QAbstractItemView.DoubleClicked)
        self.stable.itemChanged.connect(self._scene_cell)
        l.addWidget(self.stable, 1)
        row = QHBoxLayout()
        self.sinstr = QLineEdit()
        self.sinstr.setPlaceholderText("Polecenie dla regeneracji sceny (opcjonalnie)")
        row.addWidget(self.sinstr, 1)
        for txt, fn in (("Regeneruj scenę", self._regen_scene), ("Zablokuj/odblokuj scenę", self._lock_scene),
                        ("Regeneruj cały scenariusz", lambda: self._regen_stage("story"))):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            row.addWidget(b)
        l.addLayout(row)
        self.tabs.addTab(w, "Scenariusz")

    def _fill_screenplay(self):
        r = self.director.out("story")
        m = self.director.out("montage")
        self.stable.blockSignals(True)
        self.stable.setRowCount(0)
        if r:
            d = r["data"]
            self.slog.setText(f"<b>Logline:</b> {_h(d.get('logline_pl'))}<br>{_h(d.get('synopsis_pl'))}")
            self.slog.setTextFormat(Qt.RichText)
            times = {s["id"]: s for s in (m or {}).get("scenes") or []}
            for s in d["scenes"]:
                i = self.stable.rowCount()
                self.stable.insertRow(i)
                t = times.get(s["id"], {})
                flag = self.director.state["item_flags"].get(s["id"])
                vals = [("🔒 " if s["id"] in self.director.state["locks"]["scenes"] else "") + ("♻ " if flag else "") + s["id"],
                        f"{t['start']:.2f}" if t else "—", f"{t['end']:.2f}" if t else "—", ",".join(s.get("line_ids") or []),
                        ",".join(s.get("segment_ids") or []), s.get("action_pl"), s.get("narrative_goal_pl"), s.get("emotion_pl"),
                        ",".join(s.get("character_ids") or []), s.get("location_id")]
                for j, v in enumerate(vals):
                    it = QTableWidgetItem(str(v or ""))
                    if j not in (5, 6, 7):
                        it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                    it.setData(Qt.UserRole, s["id"])
                    self.stable.setItem(i, j, it)
            self.stable.resizeColumnsToContents()
            for j in (5, 6):
                self.stable.setColumnWidth(j, 320)
        self.stable.blockSignals(False)

    def _scene_cell(self, it):
        sid = it.data(Qt.UserRole)
        key = {5: "action_pl", 6: "narrative_goal_pl", 7: "emotion_pl"}.get(it.column())
        if not key:
            return
        if self.director.is_locked("scenes", sid):
            QMessageBox.information(self, "Scenariusz", f"{sid} jest zablokowana.")
            self.refresh()
            return
        sc = next(s for s in self.director.out("story")["data"]["scenes"] if s["id"] == sid)
        sc = dict(sc, **{key: it.text()})
        dep = self.director.edit_scene(sc)
        self.status.setText(f"Zapisano {sid}; klipy do aktualizacji: {', '.join(dep['clips']) or '—'}")

    def _sel_scene(self):
        it = self.stable.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _regen_scene(self):
        sid = self._sel_scene()
        if sid:
            self._guarded(self.director.regenerate_scene, sid, self.sinstr.text().strip() or None, label=f"Regeneracja {sid}…")

    def _lock_scene(self):
        sid = self._sel_scene()
        if sid:
            self.director.set_lock("scenes", sid, not self.director.is_locked("scenes", sid))
            self.refresh()

    # ================================================================ 5 storyboard
    def _build_storyboard(self):
        w = QWidget()
        l = QVBoxLayout(w)
        l.addWidget(QLabel("Kliknij ujęcie: zaznaczenie i przewinięcie audio. Przeciągnij granicę ujęć: zmiana cięcia (ujęcie zostaje zablokowane). "
                           "Kółko: powiększenie, Shift+kółko: przewijanie."))
        self.tl = Timeline()
        self.tl.shotClicked.connect(self._shot_clicked)
        self.tl.cutMoved.connect(self._cut_moved)
        l.addWidget(self.tl)
        sp = QSplitter()
        self.shot_info = QTextBrowser()
        sp.addWidget(self.shot_info)
        side = QWidget()
        sl = QVBoxLayout(side)
        f = QFormLayout()
        self.shot_clip = QComboBox()
        f.addRow("Klip ujęcia", self.shot_clip)
        sl.addLayout(f)
        row = QHBoxLayout()
        for txt, fn in (("Przypisz klip", self._reassign), ("Zablokuj/odblokuj ujęcie", self._lock_shot),
                        ("Regeneruj prompt klipu", self._regen_shot_clip)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            row.addWidget(b)
        sl.addLayout(row)
        sl.addWidget(QLabel("Obrazy referencyjne (miejsca na przyszłe obrazy — P3 ich nie generuje):"))
        self.refs = QGridLayout()
        sl.addLayout(self.refs)
        sl.addStretch(1)
        sp.addWidget(side)
        l.addWidget(sp, 1)
        self.tabs.addTab(w, "Storyboard")
        self.main.player.positionChanged.connect(self._playhead)

    def _playhead(self, ms):
        if self.tabs.currentIndex() == 4 and self.tl.data:
            self.tl.playhead = ms / 1000.0
            self.tl.update()

    def _wave(self):
        if self.wave is not None:
            return self.wave
        r = getattr(self.main, "result", None)
        w = (r or {}).get("_waveform") if r and Path(r["audio"]["path"]).resolve() == Path(self.main.current).resolve() else None
        if w:
            self.wave = {"t": w["seconds"], "a": [max(abs(a), abs(b)) for a, b in zip(w["low"], w["high"])]}
        else:
            try:
                import numpy as np
                import soundfile as sf
                y, sr = sf.read(str(self.main.current), always_2d=True, dtype="float32")
                y = y.mean(axis=1)
                step = max(1, len(y) // 4000)
                env = np.abs(y[: len(y) // step * step]).reshape(-1, step).max(axis=1)
                self.wave = {"t": (np.arange(len(env)) * step / sr).tolist(), "a": (env / max(1e-6, env.max())).tolist()}
            except Exception:  # noqa: BLE001  (waveform is optional)
                self.wave = {"t": [], "a": []}
        peak = max(self.wave["a"] or [1]) or 1
        self.wave["a"] = [a / peak for a in self.wave["a"]]
        return self.wave

    def _fill_storyboard(self):
        d = self.director
        m = d.out("montage")
        if not m:
            self.tl.set_data(None)
            return
        ctx = d.ctx
        locked = set(d.state["locks"]["shots"])
        shots = [dict(s, locked=s["id"] in locked) for s in m["shots"]]
        r0, r1 = m["range_seconds"]
        keep = (self.tl.v0, self.tl.v1) if self.tl.data and self.tl.data["range"] == [r0, r1] else None
        self.tl.set_data({"range": [r0, r1], "fps": m["fps"], "wave": self._wave(),
                          "beats": [c["time"] for c in ctx["cut_candidates"] if c["kind"] == "beat"],
                          "downbeats": [c["time"] for c in ctx["cut_candidates"] if c["kind"] == "downbeat"],
                          "unreliable": ctx["rhythm_unreliable_regions"], "segments": ctx["segments"], "lines": ctx["lines"],
                          "scenes": m["scenes"], "shots": shots})
        if keep:
            self.tl.v0, self.tl.v1 = keep
        self.shot_clip.clear()
        for c in m["clips"]:
            self.shot_clip.addItem(f"{c['id']} ({c['scene_id']}, użyty {len(c['used_by_shots'])}×)", c["id"])
        if self.tl.sel:
            self._shot_clicked(self.tl.sel, None)

    def _shot_clicked(self, sid, t):
        if t is not None:
            self.main.player.setPosition(int(max(0.0, t) * 1000))
        if not sid:
            return
        d = self.director
        m = d.out("montage")
        s = next((x for x in m["shots"] if x["id"] == sid), None)
        if s is None:
            return
        p = ((d.out("prompts") or {}).get("clips") or {}).get(s["clip_id"]) or {}
        lines = {l["id"]: l for l in d.ctx["lines"]}
        flag = d.state["item_flags"].get(s["clip_id"])
        self.shot_info.setHtml(
            f"<h3>{s['id']} · {s['scene_id']} · {s['clip_id']}</h3>"
            f"<p>{s['timecode_in']} – {s['timecode_out']} ({s['duration']:.2f} s, {s['duration_frames']} klatek) · źródło w klipie "
            f"{s['source_in']:.2f}–{s['source_out']:.2f} s{' · ponowne użycie materiału' if s.get('reuses_material') else ''}"
            f"{' · 🔒' if s['id'] in d.state['locks']['shots'] else ''}{' · edytowane ręcznie' if s.get('manual') else ''}</p>"
            f"<p>Cięcie: {', '.join(s['cut_kinds'])} (siła {s['cut_strength']})</p>"
            + (f"<p style='color:#e0b84a'>♻ {flag['reason_pl']} — wymaga aktualizacji</p>" if flag else "")
            + f"<p><b>{_h(p.get('shot_type'))}</b>, kamera {_h(p.get('camera_movement'))}<br>{_h(p.get('description_pl'))}</p>"
            + "<p><b>Wersy:</b> " + ", ".join(f"{i} <span style='color:{TIER_COL[lines[i]['tier']]}'>({lines[i]['tier']})</span>" for i in s.get("lines") or [] if i in lines) + "</p>"
            + f"<p><b>Obraz:</b> {_h(p.get('image_prompt_en'))}</p><p><b>Ruch:</b> {_h(p.get('video_prompt_en'))}</p>")
        i = self.shot_clip.findData(s["clip_id"])
        if i >= 0:
            self.shot_clip.setCurrentIndex(i)
        while self.refs.count():
            w = self.refs.takeAt(0).widget()
            if w:
                w.deleteLater()
        refs = [f"ref_{x}" for x in p.get("character_ids") or []] + ([f"ref_{p['location_id']}"] if p.get("location_id") else []) + [f"keyframe {s['clip_id']}"]
        for k, name in enumerate(refs):
            lb = QLabel(f"{name}\n(brak obrazu)")
            lb.setAlignment(Qt.AlignCenter)
            lb.setFixedSize(120, 68)
            lb.setStyleSheet("border:1px dashed #666;color:#999;font-size:8pt;")
            self.refs.addWidget(lb, k // 4, k % 4)

    def _cut_moved(self, sid, frame):
        try:
            self.director.move_cut(sid, frame)
            self.status.setText(f"Przesunięto cięcie przed {sid} na klatkę {frame}; ujęcia zablokowane.")
        except (ValueError, PermissionError) as e:
            self.status.setText(f"⛔ Cięcie nie zmienione: {e}")
        self.refresh()

    def _reassign(self):
        sid = self.tl.sel
        if not sid:
            return
        try:
            self.director.reassign_clip(sid, self.shot_clip.currentData())
        except (ValueError, PermissionError) as e:
            QMessageBox.warning(self, "Storyboard", str(e))
        self.refresh()

    def _lock_shot(self):
        sid = self.tl.sel
        if sid:
            self.director.set_lock("shots", sid, not self.director.is_locked("shots", sid))
            self.refresh()

    def _regen_shot_clip(self):
        sid = self.tl.sel
        if not sid:
            return
        cid = next(s for s in self.director.out("montage")["shots"] if s["id"] == sid)["clip_id"]
        self._guarded(self.director.regenerate_clip, cid, label=f"Regeneracja promptu {cid}…")

    # ================================================================ 6 prompts
    def _build_prompts(self):
        w = QWidget()
        l = QHBoxLayout(w)
        self.plist = QListWidget()
        self.plist.currentItemChanged.connect(self._show_prompt)
        l.addWidget(self.plist, 1)
        right = QVBoxLayout()
        self.pfields = {}
        f = QFormLayout()
        for k, lab, hgt in (("description_pl", "Opis (PL)", 50), ("image_prompt_en", "Prompt obrazu (stan początkowy)", 90),
                            ("video_prompt_en", "Prompt wideo (ruch)", 70), ("negative_prompt_en", "Negatywny", 40)):
            e = QPlainTextEdit()
            e.setMaximumHeight(hgt + 20)
            self.pfields[k] = e
            f.addRow(lab, e)
        self.pmeta = QLabel("")
        self.pmeta.setWordWrap(True)
        right.addLayout(f)
        right.addWidget(self.pmeta)
        self.pinstr = QLineEdit()
        self.pinstr.setPlaceholderText("Polecenie dla regeneracji klipu (opcjonalnie)")
        right.addWidget(self.pinstr)
        row = QHBoxLayout()
        for txt, fn in (("Zapisz", self._save_prompt), ("Kopiuj obraz+wideo", self._copy_prompt), ("Zablokuj/odblokuj", self._lock_prompt),
                        ("Zatwierdź", self._approve_prompt), ("Regeneruj ten klip", self._regen_prompt)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            row.addWidget(b)
        right.addLayout(row)
        right.addStretch(1)
        l.addLayout(right, 2)
        self.tabs.addTab(w, "Prompty")

    def _fill_prompts(self):
        d = self.director
        pr = (d.out("prompts") or {}).get("clips") or {}
        m = d.out("montage") or {"clips": []}
        errs = ((d.out("prompts") or {}).get("validation") or {}).get("errors") or {}
        cur = self.plist.currentItem().data(Qt.UserRole) if self.plist.currentItem() else None
        self.plist.blockSignals(True)
        self.plist.clear()
        for c in m["clips"]:
            p = pr.get(c["id"])
            mark = ("🔒" if c["id"] in d.state["locks"]["clips"] else "") + ("✔" if c["id"] in d.state["approved"]["clips"] else "") \
                + ("♻" if c["id"] in d.state["item_flags"] else "") + ("⛔" if c["id"] in errs else "") + ("∅" if p is None else "")
            it = QListWidgetItem(f"{mark} {c['id']} · {c['scene_id']} · {(p or {}).get('shot_type') or '—'} · {len(c['used_by_shots'])} uj.")
            it.setData(Qt.UserRole, c["id"])
            self.plist.addItem(it)
        self.plist.blockSignals(False)
        for i in range(self.plist.count()):
            if self.plist.item(i).data(Qt.UserRole) == cur:
                self.plist.setCurrentRow(i)

    def _cur_clip(self):
        it = self.plist.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _show_prompt(self, *_):
        cid = self._cur_clip()
        if not cid:
            return
        d = self.director
        p = ((d.out("prompts") or {}).get("clips") or {}).get(cid) or {}
        for k, e in self.pfields.items():
            e.setPlainText(p.get(k) or "")
        errs = (((d.out("prompts") or {}).get("validation") or {}).get("errors") or {}).get(cid) or []
        flag = d.state["item_flags"].get(cid)
        self.pmeta.setText(f"Postacie {p.get('character_ids')}, lokalizacja {p.get('location_id')}, rekwizyty {p.get('prop_ids')} · "
                           f"{p.get('shot_type')}, {p.get('camera_movement')}, kamera: {p.get('camera_position_en')}\n"
                           f"Ruch postaci: {p.get('character_motion_en')} · światło: {p.get('lighting_en')} · kolor: {p.get('color_en')}\n"
                           f"Start: {p.get('action_start_en')} → koniec: {p.get('action_end_en')}\nCiągłość: {'; '.join(p.get('continuity_en') or [])}"
                           + (f"\n♻ {flag['reason_pl']}" if flag else "") + ("\n⛔ " + "\n⛔ ".join(errs) if errs else ""))

    def _save_prompt(self):
        cid = self._cur_clip()
        if not cid:
            return
        if self.director.is_locked("clips", cid):
            QMessageBox.information(self, "Prompty", f"{cid} jest zablokowany.")
            return
        p = dict(((self.director.out("prompts") or {}).get("clips") or {}).get(cid) or {"clip_id": cid})
        for k, e in self.pfields.items():
            p[k] = e.toPlainText().strip()
        self.director.edit_clip_prompt(cid, p)
        self.refresh()

    def _copy_prompt(self):
        QGuiApplication.clipboard().setText(self.pfields["image_prompt_en"].toPlainText() + "\n\n" + self.pfields["video_prompt_en"].toPlainText())
        self.status.setText("Skopiowano prompt obrazu i wideo do schowka.")

    def _lock_prompt(self):
        cid = self._cur_clip()
        if cid:
            self.director.set_lock("clips", cid, not self.director.is_locked("clips", cid))
            self.refresh()

    def _approve_prompt(self):
        cid = self._cur_clip()
        if cid:
            self.director.set_approved("clips", cid, cid not in self.director.state["approved"]["clips"])
            self.refresh()

    def _regen_prompt(self):
        cid = self._cur_clip()
        if cid:
            self._guarded(self.director.regenerate_clip, cid, self.pinstr.text().strip() or None, label=f"Regeneracja {cid}…")

    # ================================================================ 7 production
    def _build_production(self):
        w = QWidget()
        l = QHBoxLayout(w)
        f = QFormLayout()
        self.bp = QComboBox()
        for k, v in B.PROFILES.items():
            self.bp.addItem(f"{v['label_pl']} ({B.RANGES_PL[k]})", k)
        self.bp.currentIndexChanged.connect(self._profile_changed)
        self.bw = {}
        spec = [("max_clips", "Maks. liczba klipów", 1, 500, 0), ("clip_seconds", "Długość klipu [s]", 1, 20, 1),
                ("target_shot_seconds", "Docelowe średnie ujęcie [s] (0 = wg tempa)", 0, 20, 1),
                ("max_characters", "Maks. postaci", 0, 12, 0), ("max_locations", "Maks. lokalizacji", 1, 20, 0),
                ("max_reuse_ratio", "Dopuszczalne ponowne użycie (0–1)", 0, 1, 2), ("est_clip_minutes", "Czas generowania klipu [min]", 0.1, 120, 1),
                ("est_reference_image_minutes", "Czas obrazu referencyjnego [min]", 0, 60, 1), ("total_budget_hours", "Budżet czasu [h]", 0.1, 500, 1),
                ("fps", "FPS", 8, 60, 0), ("width", "Szerokość", 128, 4096, 0), ("height", "Wysokość", 128, 4096, 0),
                ("excerpt_seconds", "Fragment [s] (0 = cały utwór)", 0, 600, 0), ("excerpt_start", "Początek fragmentu [s]", 0, 3600, 1)]
        f.addRow("Profil", self.bp)
        self.intensity = QComboBox()
        for k, v in PACE.INTENSITY_PL.items():
            self.intensity.addItem(v, k)
        self.intensity.setToolTip("Intensywność montażu niezależna od muzyki: skaluje długości ujęć wszystkich scen. "
                                  "„Automatyczna” wybiera tempo z nastroju, energii i akcentów utworu (BPM to tylko jedna wskazówka).")
        f.addRow("Intensywność montażu", self.intensity)
        self.fill_budget = QCheckBox("Wykorzystaj cały limit klipów")
        self.fill_budget.setToolTip("Domyślnie „Maks. liczba klipów” jest limitem, nie celem: dodatkowe klipy powstają tylko, "
                                    "gdy scena pokazywałaby ten sam klip w zbyt wielu ujęciach.")
        f.addRow("", self.fill_budget)
        for k, lab, lo, hi, dec in spec:
            sb = QDoubleSpinBox() if dec else QSpinBox()
            sb.setRange(lo, hi)
            if dec:
                sb.setDecimals(dec)
                sb.setSingleStep(0.5 if dec == 1 else 0.05)
            self.bw[k] = sb
            f.addRow(lab, sb)
        self.asp = QComboBox()
        for a in ("16:9", "9:16", "1:1", "custom"):
            self.asp.addItem("własne" if a == "custom" else a, a)
        f.addRow("Proporcje", self.asp)
        self.casp = QLineEdit()
        self.casp.setPlaceholderText("np. 4:5")
        f.addRow("Własne proporcje", self.casp)
        # 1.0.3: band performance shots (the same settings as in the simple view)
        self.band_share = QDoubleSpinBox()
        self.band_share.setRange(0.0, 100.0)
        self.band_share.setDecimals(1)
        self.band_share.setSingleStep(5.0)
        self.band_share.setSuffix(" %")
        self.band_share.setToolTip("Część czasu ekranowego teledysku pokazująca zespół (nie liczba klipów). 0 % = sama fabuła.")
        f.addRow("Udział ujęć zespołu", self.band_share)
        self.band_venue = QComboBox()
        for k, t in (("concert", "Koncert"), ("studio", "Studio / sala prób"), ("mixed", "Mieszane")):
            self.band_venue.addItem(t, k)
        f.addRow("Miejsce występu", self.band_venue)
        self.band_ratio = QDoubleSpinBox()
        self.band_ratio.setRange(0.0, 100.0)
        self.band_ratio.setDecimals(0)
        self.band_ratio.setSingleStep(5.0)
        self.band_ratio.setSuffix(" % koncert")
        f.addRow("Koncert / studio (mieszane)", self.band_ratio)
        self.band_a2v = QCheckBox("Audio-to-Video (eksperymentalne, bez gwarancji lip-sync)")
        self.band_a2v_vocals = QCheckBox("wokal z P2 dla wokalisty")
        self.lipsync_enabled = QCheckBox("Synchronizacja ust")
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
        self.lipsync_isolated = QCheckBox("Używaj izolowanego wokalu (Demucs z P2)")
        self.lipsync_isolated.setChecked(True)
        f.addRow("Lip-Sync", self.lipsync_enabled)
        f.addRow("Silnik Lip-Sync", self.lipsync_engine)
        f.addRow("Wokal", self.lipsync_gender)
        f.addRow("Udział ujęć wokalnych", self.lipsync_vocal_share)
        f.addRow("", self.lipsync_isolated)
        f.addRow("Występ", self.band_a2v)
        f.addRow("", self.band_a2v_vocals)

        def band_enable(*_):
            on = self.band_share.value() > 0
            self.band_venue.setEnabled(on)
            self.band_ratio.setEnabled(on and self.band_venue.currentData() == "mixed")
            self.band_a2v.setEnabled(on)
            self.band_a2v_vocals.setEnabled(on and self.band_a2v.isChecked())
            self.lipsync_enabled.setEnabled(on)
            ls_on = on and self.lipsync_enabled.isChecked()
            for wdg in (self.lipsync_engine, self.lipsync_gender, self.lipsync_vocal_share, self.lipsync_isolated):
                wdg.setEnabled(ls_on)
        for sig in (self.band_share.valueChanged, self.band_venue.currentIndexChanged, self.band_a2v.toggled,
                    self.lipsync_enabled.toggled):
            sig.connect(band_enable)
        self._band_enable = band_enable
        box = QWidget()
        box.setLayout(f)
        sc = QScrollArea()
        sc.setWidget(box)
        sc.setWidgetResizable(True)
        left = QVBoxLayout()
        left.addWidget(sc, 1)
        self.btn_replan = QPushButton("Zastosuj budżet i przelicz montaż (bez LLM)")
        self.btn_replan.clicked.connect(self._replan)
        left.addWidget(self.btn_replan)
        l.addLayout(left, 1)
        self.prod = QTextBrowser()
        l.addWidget(self.prod, 2)
        self.tabs.addTab(w, "Produkcja")

    def _profile_changed(self, _):
        if getattr(self, "_loading", False):
            return
        b = B.make(self.bp.currentData())
        self._put_budget(b)

    def _put_budget(self, b):
        for k, sb in self.bw.items():
            v = b.get(k)
            sb.setValue(float(v or 0) if isinstance(sb, QDoubleSpinBox) else int(v or 0))
        i = self.asp.findData(b.get("aspect") or "16:9")
        self.asp.setCurrentIndex(max(0, i))
        ca = b.get("custom_aspect")
        self.casp.setText(f"{ca[0]}:{ca[1]}" if ca else "")
        self.intensity.setCurrentIndex(max(0, self.intensity.findData(b.get("edit_intensity") or "auto")))
        self.fill_budget.setChecked(bool(b.get("fill_clip_budget")))
        from src.director import performance as PERF
        bs = PERF.settings_of(b)
        self.band_share.setValue(100.0 * bs["band_share"])
        self.band_venue.setCurrentIndex(max(0, self.band_venue.findData(bs["band_venue"])))
        self.band_ratio.setValue(100.0 * bs["band_concert_ratio"])
        self.band_a2v.setChecked(bool(bs["band_a2v"]))
        self.band_a2v_vocals.setChecked(bool(bs["band_a2v_vocals"]))
        self.lipsync_enabled.setChecked(bool(bs.get("lipsync_enabled", False)))
        self.lipsync_engine.setCurrentIndex(max(0, self.lipsync_engine.findData(bs.get("lipsync_engine") or "ltx_a2v")))
        self.lipsync_gender.setCurrentIndex(max(0, self.lipsync_gender.findData(bs.get("lipsync_vocal_gender") or "auto")))
        self.lipsync_vocal_share.setValue(int(round(100.0 * float(bs.get("lipsync_vocal_share", 0.40)))))
        self.lipsync_isolated.setChecked(bool(bs.get("lipsync_use_isolated_vocals", True)))
        self._band_enable()

    # ------------------------------------------------------------------ 1.0.18: shared Ollama server, director model
    def _build_llm_row(self):
        from src.llm import ollama_runtime as OR
        row = QHBoxLayout()
        self._llm_rows = []
        self.llm_model = QComboBox()
        self.llm_model.setMinimumWidth(380)
        self.llm_model.setToolTip("Model językowy reżysera P3 (lista z wspólnego serwera Ollama, /api/tags). Wybór jest zapisywany "
                                  "w ustawieniach projektu. Domyślnie Qwen3.5 9B Q4_K_M; Qwen4 35B A3B dostępny we wszystkich "
                                  "zainstalowanych kwantyzacjach. VClipMk nie pobiera modeli.")
        self.llm_model.activated.connect(self._llm_model_chosen)
        self.btn_llm_refresh = QPushButton("Odśwież modele")
        self.btn_llm_refresh.clicked.connect(self.refresh_llm_models)
        self.llm_host = QLineEdit()
        self.llm_host.setPlaceholderText(OR.DEFAULT_HOST.replace("http://", "") + " (domyślnie)")
        self.llm_host.setMaximumWidth(220)
        self.llm_host.setText("" if not OR.load_config().get("host") else OR.load_config()["host"])
        self.llm_host.setToolTip("Opcjonalny adres serwera Ollama (zapisywany w J:\\VClipMk\\config\\ollama.json). "
                                 "Puste pole = 127.0.0.1:11434. VClipMk nie uruchamia ani nie zamyka serwera Ollama.")
        self.btn_llm_host = QPushButton("Zapisz adres")
        self.btn_llm_host.clicked.connect(self._save_llm_host)
        self.llm_info = QLabel("Ollama: sprawdzanie…")
        self.llm_info.setStyleSheet("color:#9aa;")
        self.llm_info.setWordWrap(True)
        for w in (QLabel("Model reżysera:"), self.llm_model, self.btn_llm_refresh, QLabel("Serwer Ollama:"), self.llm_host,
                  self.btn_llm_host):
            row.addWidget(w)
        row.addWidget(self.llm_info, 1)
        self.refresh_llm_models()
        return row

    def refresh_llm_models(self):
        from src.llm import ollama_runtime as OR

        def fn():
            return OR.detect()
        t = Task(fn)
        t.sig.done.connect(self._fill_llm_models)
        t.sig.error.connect(lambda e: self._fill_llm_models({"error": e, "models": [], "host": OR.server_url(), "warnings": []}))
        self._llm_task = t
        self.pool.start(t)

    def _fill_llm_models(self, rep):
        from src.llm import ollama_runtime as OR
        self._llm_report = rep
        self._llm_rows = OR.director_choices(rep.get("models") or [])
        self.llm_model.blockSignals(True)
        self.llm_model.clear()
        for tag, label, installed in self._llm_rows:
            self.llm_model.addItem(label, tag)
            if not installed:
                self.llm_model.setItemData(self.llm_model.count() - 1, QColor("#e0a050"), Qt.ForegroundRole)
        self.llm_model.blockSignals(False)
        cur = self.director.settings.get("model") if self.director is not None else None
        self._select_llm_model(cur)
        host = (rep.get("host") or "").replace("http://", "")
        store = (rep.get("store") or {}).get("path")
        if rep.get("version"):
            txt = f"Ollama {rep['version']} · {host} · {len(rep.get('models') or [])} modeli" + (f" · magazyn {store}" if store else "")
        else:
            txt = f"⛔ Serwer Ollama nie odpowiada ({host}) — uruchom aplikację Ollama."
        if rep.get("version") and not OR.is_installed(OR.DEFAULT_MODEL, rep.get("models")):
            txt += f"<br>⚠ Domyślny {OR.DEFAULT_MODEL} nie jest zainstalowany na tym serwerze — wybierz inny model reżysera."
        for w in rep.get("warnings") or []:
            txt += "<br>⚠ " + _h(w)
        self.llm_info.setTextFormat(Qt.RichText)
        self.llm_info.setText(txt)

    def _select_llm_model(self, tag):
        from src.llm import ollama_runtime as OR
        if not hasattr(self, "llm_model"):
            return
        tag = tag or OR.DEFAULT_MODEL
        self.llm_model.blockSignals(True)
        i = self.llm_model.findData(tag)
        if i < 0 and self._llm_rows:
            # model saved in the project but not on this server (removed, or another server address)
            self.llm_model.addItem(f"{tag} — BRAK na serwerze Ollama", tag)
            i = self.llm_model.count() - 1
            self.llm_model.setItemData(i, QColor("#e0a050"), Qt.ForegroundRole)
        if i >= 0:
            self.llm_model.setCurrentIndex(i)
        self.llm_model.blockSignals(False)

    def _llm_model_chosen(self, i):
        d = self._d()
        tag = self.llm_model.itemData(i)
        if d is None or not tag or self.busy:
            return
        if tag == (d.settings.get("model") or None):
            return
        d.update_settings({"model": tag})  # saved in the project's state.json
        self.status.setText(f"Model reżysera dla tego projektu: {tag}")

    def _save_llm_host(self):
        from src.llm import ollama_runtime as OR
        try:
            url = OR.save_config(self.llm_host.text())
        except ValueError as e:
            QMessageBox.warning(self, "Serwer Ollama", str(e))
            return
        self.llm_host.setText("" if url == OR.DEFAULT_HOST else url)
        if self.director is not None and not self.busy:
            self.director._llm = None  # the next call uses the new address
        self.status.setText(f"Adres serwera Ollama: {url}")
        self.refresh_llm_models()

    def _settings_changed_elsewhere(self, d):
        import json
        try:
            disk = json.loads((d.work / "state.json").read_text(encoding="utf-8")).get("settings") or {}
        except (OSError, ValueError):
            return False
        mem = d.settings
        return any(disk.get(k) != mem.get(k) for k in ("video_type", "aesthetic", "directions", "concept_mode", "model")) or             any((disk.get("budget") or {}).get(k) != (mem.get("budget") or {}).get(k)
                for k in ("aspect", "width", "height", "profile", "max_clips", "excerpt_seconds", "excerpt_start",
                          "band_share", "band_venue", "band_concert_ratio", "band_a2v", "band_a2v_vocals",
                          "lipsync_enabled", "lipsync_engine", "lipsync_vocal_gender", "lipsync_vocal_share",
                          "lipsync_use_isolated_vocals"))

    def _load_settings(self):
        s = self.director.settings
        self._loading = True
        for combo, key in ((self.vt, "video_type"), (self.ae, "aesthetic"), (self.cmode, "concept_mode")):
            i = combo.findData(s.get(key))
            combo.setCurrentIndex(max(0, i))
        self.ae_custom.setText(s.get("custom_aesthetic") or "")
        if self.dirs.toPlainText() != (s.get("directions") or ""):
            self.dirs.setPlainText(s.get("directions") or "")
        b = s["budget"]
        self.bp.setCurrentIndex(max(0, self.bp.findData(b.get("profile"))))
        self._put_budget(b)
        self._select_llm_model(s.get("model"))
        self._loading = False
        self._settings_for = self._audio

    def _budget_from_ui(self):
        b = {"profile": self.bp.currentData()}
        for k, sb in self.bw.items():
            v = sb.value()
            b[k] = (float(v) if isinstance(sb, QDoubleSpinBox) else int(v))
        for k in ("target_shot_seconds", "excerpt_seconds", "excerpt_start"):
            if not b[k]:
                b[k] = None
        b["aspect"] = self.asp.currentData()
        b["edit_intensity"] = self.intensity.currentData() or "auto"
        b["fill_clip_budget"] = self.fill_budget.isChecked()
        b.update(band_share=round(self.band_share.value() / 100.0, 4), band_venue=self.band_venue.currentData(),
                 band_concert_ratio=round(self.band_ratio.value() / 100.0, 4), band_a2v=self.band_a2v.isChecked(),
                 band_a2v_vocals=self.band_a2v_vocals.isChecked(),
                 lipsync_enabled=self.lipsync_enabled.isChecked(),
                 lipsync_engine=self.lipsync_engine.currentData() or "ltx_a2v",
                 lipsync_vocal_gender=self.lipsync_gender.currentData() or "auto",
                 lipsync_vocal_share=round(self.lipsync_vocal_share.value() / 100.0, 4),
                 lipsync_use_isolated_vocals=self.lipsync_isolated.isChecked())
        b["custom_aspect"] = None
        if b["aspect"] == "custom":
            try:
                w_, h_ = (int(x) for x in self.casp.text().split(":"))
                b["custom_aspect"] = [w_, h_]
            except ValueError:
                b["aspect"] = "16:9"
        return b

    def _save_settings(self):
        d = self._d()
        if d is None:
            return
        from src.director import performance as PERF
        old_b = dict(d.settings.get("budget") or {})
        new_b = self._budget_from_ui()
        d.update_settings({"video_type": self.vt.currentData(), "aesthetic": self.ae.currentData(),
                           "custom_aesthetic": self.ae_custom.text().strip(), "directions": self.dirs.toPlainText().strip(),
                           "concept_mode": self.cmode.currentData(), "budget": new_b})
        # 1.0.13: Keep Simple mode production.json and acceptance gate synchronized when band / Lip-Sync settings change
        try:
            from src.production.orchestrator import Orchestrator
            from src.production.state import ProductionState
            ps = ProductionState(d.pdir)
            band_patch = {k: new_b[k] for k in Orchestrator.BAND_KEYS if k in new_b}
            if band_patch:
                ps.update(lambda data: data["inputs"].update(band_patch))
            if PERF.deps(old_b, "montage") != PERF.deps(new_b, "montage"):
                if d.accepted:
                    d.accept_scenario(value=False)
                if ps.gate("scenario").get("accepted"):
                    ps.unaccept("scenario")
        except Exception:
            pass

    def _replan(self):
        d = self._d()
        if d is None:
            return
        if d.accepted:
            QMessageBox.information(self, "Montaż", f"Scenariusz {d.accepted.get('version')} jest zaakceptowany — montaż nie "
                                    "zostanie przeliczony. Cofnij akceptację, aby go zmienić.")
            return
        self._save_settings()
        if not d.out("story") or not d.out("bible"):
            self.prod.setHtml("<p>Montaż wymaga scenariusza (etap 4). Szacunek pokazany po wygenerowaniu scen.</p>")
            return
        if d.state["locks"]["shots"]:
            if QMessageBox.question(self, "Montaż", "Są zablokowane (ręcznie edytowane) ujęcia. Przeliczyć montaż i je odblokować?") != QMessageBox.Yes:
                return
            d.state["locks"]["shots"] = []
        d.load_context()
        st = d.state["stages"].get("montage")
        if st:
            st["status"] = "pending"
        d.save()
        try:
            d.run(from_stage="montage", until="montage")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Montaż", str(e))
        self.refresh()
        self.tabs.setCurrentIndex(6)

    def _fill_production(self):
        d = self.director
        m = d.out("montage")
        b = d.settings["budget"]
        res = B.resolution(b)
        h = [f"<h3>Budżet: {B.PROFILES[b['profile']]['label_pl']}</h3>",
             f"<p>{res['width']}×{res['height']} ({res['aspect']}{'' if res['matches_aspect'] else ' — ⚠ rozdzielczość nie pasuje do proporcji'}), {b['fps']} fps</p>"]
        if m:
            e = m["estimate"]
            st = m["statistics"]
            bible = (d.out("bible") or {}).get("data") or {}
            h.append(f"<p>Zakres: {m['range_seconds'][0]:.1f}–{m['range_seconds'][1]:.1f} s · sceny {e['scenes']} · ujęcia {e['shots']} · "
                     f"<b>unikalne klipy {e['unique_clips']}</b> / maks. {b['max_clips']} · obrazy referencyjne {e['reference_images']}</p>"
                     f"<p>Ponowne użycie materiału: {m['allocation']['reuse_ratio']:.0%} (dozwolone {b['max_reuse_ratio']:.0%}) · "
                     f"minimum klipów bez powtórzeń: {m['allocation']['minimum_clips_without_reuse']}</p>"
                     f"<p>Ujęcia: średnio {st['shot_seconds']['mean']:.2f} s (min {st['shot_seconds']['min']:.2f}, maks {st['shot_seconds']['max']:.2f}), "
                     f"&lt;1 s: {st['sub_second_shots']} · cięcia muzyczne {st['musical_cut_ratio']:.0%} · rodzaje: "
                     f"{_h(', '.join(f'{k} {v}' for k, v in (st.get('cut_kinds') or {}).items()) or '–')}</p>"
                     f"<p>Szacowany czas generowania: <b>{e['estimated_generation_hours']} h</b> (budżet {e['total_budget_hours']} h) · "
                     f"materiał {e['material_seconds_generated']} s na {e['timeline_seconds']} s osi.<br><i>{_h(e['note_pl'])}</i></p>")
            sp = m.get("song_profile")
            if sp:
                h.append(f"<p>Profil utworu: <b>{'spokojny' if sp.get('calm') else 'nie spokojny'}</b> (wynik {sp.get('score')}; "
                         f"{_h('; '.join(sp.get('evidence_pl') or []))}) · intensywność montażu: "
                         f"{_h(PACE.INTENSITY_PL.get(sp.get('intensity'), sp.get('intensity')))} (×{sp.get('intensity_factor')})<br>"
                         + "<br>".join(f"{_h(sc['id'])}: tempo {_h(sc.get('pace'))}"
                                       + (f" (LLM: {_h(sc.get('pace_llm'))})" if sc.get('pace_llm') and sc.get('pace_llm') != sc.get('pace') else "")
                                       + (f" — {_h('; '.join(sc.get('pace_reasons_pl') or []))}" if sc.get('pace_reasons_pl') else "")
                                       for sc in m.get("scenes") or []) + "</p>")
            perf = m.get("performance") or {}
            if perf.get("stats"):  # 1.0.3: band performance shots — target vs planned screen time
                pst, pb = perf["stats"], perf.get("budget") or {}
                kpl = {"narrative": "fabuła", "performance_concert": "koncert", "performance_studio": "studio"}
                h.append("<p><b>Ujęcia zespołu</b> — cel / plan: " + " · ".join(
                    f"{kpl[k]} {100 * (pst.get('target') or {}).get(k, 0):.0f} % / <b>{100 * (pst.get('planned') or {}).get(k, 0):.1f} %</b>"
                    for k in kpl) + (" ✓" if pst.get("within_tolerance") else " ⚠ poza tolerancją")
                    + f" (tolerancja ±{100 * pst.get('tolerance_share', 0):.1f} pp) · w tercjach: "
                    + ", ".join(f"{100 * x:.0f} %" for x in pst.get("performance_by_third") or [])
                    + f"<br>Budżet klipów {pb.get('max_clips')}: fabuła {pb.get('narrative')}, zespół {pb.get('performance')} · "
                    f"skład: {_h(', '.join(x.get('role_pl', '') for x in perf.get('lineup') or []))}"
                    + (f"<br><i>{_h(perf['lipsync_note_pl'])}</i>" if perf.get("lipsync_note_pl") else "") + "</p>")
            for c in (m.get("conflicts") or []) + (m.get("budget_warnings") or []):
                h.append(f"<p style='color:#e0b84a'>⚠ {_h(c.get('message_pl'))}" + ("<br>→ " + "<br>→ ".join(_h(x) for x in c.get("suggestions_pl") or []) if c.get("suggestions_pl") else "") + "</p>")
            for x in m.get("timeline_errors") or []:
                h.append(f"<p style='color:#e66'>⛔ {_h(x)}</p>")
            if m.get("notes"):
                h.append("<p style='color:#999'>" + "<br>".join(_h(x) for x in m["notes"][:12]) + "</p>")
            h.append("<h3>Wymagane obrazy referencyjne</h3><ul>" + "".join(f"<li>ref_{x['id']}.png — {_h(x.get('name_pl'))}</li>"
                                                                       for g in ("characters", "locations") for x in bible.get(g) or []) + "</ul>")
            cons = d.out("consistency")
            if cons:
                v = cons["validation"]
                h.append(f"<h3>Walidacja pakietu</h3><p>błędy: {len(v['errors'])}, ostrzeżenia: {len(v['warnings'])}, uwagi modelu: {len(cons['llm_issues'])}, "
                         f"poprawione po kontroli: {', '.join(cons['regenerated_after_review']) or '—'}</p>"
                         + "".join(f"<p style='color:#e66'>⛔ {_h(x)}</p>" for x in v["errors"][:20])
                         + "".join(f"<p style='color:#e0b84a'>⚠ {_h(x)}</p>" for x in v["warnings"][:20])
                         + "".join(f"<p>• {_h(i.get('clip_id'))} [{i.get('severity')}] {_h(i.get('issue_pl'))}</p>" for i in cons["llm_issues"][:30]))
        else:
            h.append("<p>Brak montażu.</p>")
        st = {k: v for k, v in d.state["stages"].items() if v.get("llm")}
        if st:
            h.append("<h3>Etapy LLM</h3><table border=1 cellspacing=0 cellpadding=3><tr><th>Etap</th><th>Wywołania</th><th>Cache</th><th>Tokeny</th>"
                     "<th>tok/s</th><th>Czas LLM [s]</th><th>Czas etapu [s]</th><th>VRAM maks. (globalnie)</th></tr>"
                     + "".join(f"<tr><td>{STAGES_PL[k]}</td><td>{v['llm']['calls']}</td><td>{v['llm']['cache_hits']}</td><td>{v['llm']['output_tokens']}</td>"
                               f"<td>{v['llm']['tokens_per_second'] or '—'}</td><td>{v['llm']['llm_seconds']}</td><td>{v.get('seconds')}</td>"
                               f"<td>{(v['llm']['global_vram_peak_sampled_bytes'] or 0) / 2**30:.1f} GB</td></tr>" for k, v in st.items()) + "</table>")
        ex = d.state.get("exports") or []
        if ex:
            h.append("<h3>Zapisane wersje</h3><p>" + "<br>".join(f"{x['version']} · {x['at']} · {x['status']}" for x in ex[-10:]) + "</p>")
        self.prod.setHtml("".join(h))
