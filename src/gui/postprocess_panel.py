"""P7 §12 in the Montaż tab: subtitles drawn on the picture, A/B comparisons and P7 export without redoing P1–P5.

* ``OverlayVideoView`` — QGraphicsView + QGraphicsVideoItem; subtitle text is drawn on top of the video with the
  plan's style (font, size relative to the export height, colour, outline, position) — what you see is what libass
  burns in (same events from ``editing.subtitles``).
* ``CompareDialog`` — two synchronised players side by side (before/after AI upscale, 24 vs 60 FPS, any two
  renders), 100 % zoom (1 video pixel = 1 screen pixel) with panning.
* ``PostprocessPanel`` — P7 settings + "Porównaj fragment" + "Eksport P7"; uses the current P6 plan, never the
  P1–P5 engines.
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, QSizeF, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainterPath, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QGraphicsPathItem, QGraphicsScene,
                               QGraphicsView, QHBoxLayout, QLabel, QProgressBar, QPushButton, QScrollArea, QSlider,
                               QVBoxLayout, QWidget)

from src import paths

POS_V = {"bottom": 0.9, "lower_third": 0.78, "center": 0.5, "top": 0.1}


class OverlayVideoView(QGraphicsView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setStyleSheet("background:#000;border:0;")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.item = QGraphicsVideoItem()
        self.item.setAspectRatioMode(Qt.KeepAspectRatio)
        self.scene().addItem(self.item)
        self.subs = []
        self.style = {}
        self.export_h = 720
        self.zoom100 = False
        self.item.nativeSizeChanged.connect(lambda _s: self._layout())

    def video_sink_item(self):
        return self.item

    def set_zoom100(self, on):
        self.zoom100 = on
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded if on else Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if on else Qt.ScrollBarAlwaysOff)
        self.setDragMode(QGraphicsView.ScrollHandDrag if on else QGraphicsView.NoDrag)
        self._layout()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout()

    def _layout(self):
        ns = self.item.nativeSize()
        if self.zoom100 and ns.width() > 0:
            self.item.setSize(ns)
            self.scene().setSceneRect(QRectF(0, 0, ns.width(), ns.height()))
        else:
            self.item.setSize(QSizeF(self.viewport().size()))
            self.scene().setSceneRect(QRectF(0, 0, self.viewport().width(), self.viewport().height()))
        self._draw_subs()

    def set_subtitles(self, events, style, export_h):
        texts = [(e.get("text") or "", e.get("position") or style.get("position") or "bottom", e.get("font_size"),
                  e.get("color"), e.get("kind")) for e in events]
        if texts == getattr(self, "_last_texts", None) and style == self.style:
            return
        self._last_texts = texts
        self.subs, self.style, self.export_h = texts, dict(style or {}), max(1, int(export_h or 720))
        self._draw_subs()

    def _video_rect(self):
        r = self.item.boundingRect()
        ns = self.item.nativeSize()
        if ns.width() <= 0:
            return r
        s = min(r.width() / ns.width(), r.height() / ns.height())
        w, h = ns.width() * s, ns.height() * s
        return QRectF(r.x() + (r.width() - w) / 2, r.y() + (r.height() - h) / 2, w, h)

    def _draw_subs(self):
        for it in getattr(self, "_sub_items", []):
            self.scene().removeItem(it)
        self._sub_items = []
        if not self.subs:
            return
        vr = self._video_rect()
        k = vr.height() / self.export_h
        st = self.style
        for text, pos, fs, color, kind in self.subs:
            size = max(6.0, float(fs or st.get("font_size") or 44) * k * (1.05 if kind == "text_overlay" else 1.0))
            font = QFont(st.get("font_name") or "Segoe UI")
            font.setPixelSize(int(size))
            font.setItalic(kind == "text_overlay")
            lines = text.split("\n")
            y0 = vr.y() + vr.height() * POS_V.get("center" if kind == "text_overlay" else pos, 0.9)
            path = QPainterPath()
            lh = size * 1.2
            total = lh * len(lines)
            from PySide6.QtGui import QFontMetricsF
            fm = QFontMetricsF(font)
            for i, ln in enumerate(lines):
                w = fm.horizontalAdvance(ln)
                base = (y0 - total + lh * (i + 1) - size * 0.25) if pos in ("bottom", "lower_third") else (y0 - total / 2 + lh * (i + 1) - size * 0.25)
                path.addText(vr.x() + (vr.width() - w) / 2, base, font, ln)
            item = QGraphicsPathItem(path)
            col = QColor(color or st.get("color") or "#FFFFFF")
            col.setAlphaF(float(st.get("opacity", 1.0)))
            item.setBrush(QBrush(col))
            item.setPen(QPen(QColor(0, 0, 0, int(255 * float(st.get("opacity", 1.0)))), max(1.0, float(st.get("outline_width", 2.5)) * k * 1.6)))
            self.scene().addItem(item)
            self._sub_items.append(item)


# ------------------------------------------------------------------------------------------- comparison
class CompareDialog(QDialog):
    """Two renders side by side, one clock (A drives B), optional 100 % zoom and audio from A."""

    def __init__(self, a, b, label_a, label_b, parent=None, start_s=0.0):
        super().__init__(parent)
        self.setWindowTitle(f"Porównanie: {label_a}  vs  {label_b}")
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.views, self.players = [], []
        for path, lab in ((a, label_a), (b, label_b)):
            col = QVBoxLayout()
            cap = QLabel(lab)
            cap.setStyleSheet("font-weight:700;")
            col.addWidget(cap)
            v = OverlayVideoView()
            v.setMinimumSize(560, 315)
            p = QMediaPlayer(self)
            p.setVideoOutput(v.video_sink_item())
            p.setSource(QUrl.fromLocalFile(str(path)))
            col.addWidget(v, 1)
            row.addLayout(col, 1)
            self.views.append(v)
            self.players.append(p)
        lay.addLayout(row, 1)
        self.out = QAudioOutput(self)
        self.players[0].setAudioOutput(self.out)
        ctl = QHBoxLayout()
        pb = QPushButton("▶ / ❚❚")
        pb.clicked.connect(self.toggle)
        ctl.addWidget(pb)
        for d, t in ((-1, "◀ klatka"), (1, "klatka ▶")):
            b2 = QPushButton(t)
            b2.clicked.connect(lambda _, dd=d: self.step(dd))
            ctl.addWidget(b2)
        self.zoom = QCheckBox("Powiększenie 100 % (przeciągnij, aby przesunąć)")
        self.zoom.toggled.connect(lambda on: [v.set_zoom100(on) for v in self.views])
        ctl.addWidget(self.zoom)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.sliderMoved.connect(self.seek_to)
        self.players[0].durationChanged.connect(lambda d: self.seek.setRange(0, d))
        self.players[0].positionChanged.connect(self.seek.setValue)
        ctl.addWidget(self.seek, 1)
        lay.addLayout(ctl)
        self.sync = QTimer(self)
        self.sync.timeout.connect(self._sync)
        self.sync.start(250)
        self.resize(1500, 720)
        if start_s:
            self.seek_to(int(start_s * 1000))

    def toggle(self):
        if self.players[0].isPlaying():
            for p in self.players:
                p.pause()
        else:
            self.players[1].setPosition(self.players[0].position())
            for p in self.players:
                p.play()

    def seek_to(self, ms):
        for p in self.players:
            p.setPosition(int(ms))

    def step(self, d):
        for p in self.players:
            p.pause()
        self.seek_to(max(0, self.players[0].position() + d * 42))

    def _sync(self):
        a, b = self.players
        if a.isPlaying() and abs(a.position() - b.position()) > 60:
            b.setPosition(a.position())

    def closeEvent(self, e):
        for p in self.players:
            p.stop()
        super().closeEvent(e)


# ------------------------------------------------------------------------------------------- panel
class _Sig(QObject):
    progress = Signal(dict)
    done = Signal(object)
    failed = Signal(str)


class _Job(QThread):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.sig = _Sig()

    def run(self):
        try:
            self.sig.done.emit(self.fn(lambda ev: self.sig.progress.emit(ev)))
        except Exception as e:  # noqa: BLE001
            self.sig.failed.emit(str(e))


class PostprocessPanel(QWidget):
    """Lives in the Montaż right-hand tabs ("Produkcja P7")."""

    def __init__(self, tab):
        super().__init__()
        from src.postprocess import profiles as PF
        self.tab = tab
        self.job = None
        self._cancel = False
        outer = QVBoxLayout(self)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        w = QWidget()
        f = QFormLayout(w)
        self.profile = QComboBox()
        for k in PF.ORDER:
            self.profile.addItem(PF.DEFAULTS[k]["label_pl"], k)
        self.profile.setCurrentIndex(1)
        self.profile.currentIndexChanged.connect(self._load_profile)
        f.addRow("Profil", self.profile)
        self.res = QComboBox()
        for k in PF.RESOLUTIONS:
            self.res.addItem(k, k)
        f.addRow("Rozdzielczość", self.res)
        self.fps = QComboBox()
        for k in PF.FPS_CHOICES:
            self.fps.addItem(k.split("/")[0] + " kl./s", k)
        f.addRow("FPS", self.fps)
        self.up = QComboBox()
        for k, t in (("lanczos", "Bez AI (Lanczos)"), ("vsr:HIGH", "RTX VSR HIGH"), ("vsr:ULTRA", "RTX VSR ULTRA"),
                     ("vsr:MEDIUM", "RTX VSR MEDIUM"), ("esrgan:RealESRGAN_x2plus.pth", "Real-ESRGAN x2plus"),
                     ("esrgan:realesr-animevideov3.pth", "Real-ESRGAN anime")):
            self.up.addItem(t, k)
        f.addRow("Skalowanie", self.up)
        self.it = QComboBox()
        for k, t in (("none", "Bez interpolacji"), ("vfg:MEDIUM", "RTX VFG MEDIUM"), ("vfg:HIGH", "RTX VFG HIGH"),
                     ("rife", "RIFE 4.26"), ("film", "FILM")):
            self.it.addItem(t, k)
        f.addRow("Interpolacja", self.it)
        self.codec = QComboBox()
        self.codec.addItems(list(PF.CODECS))
        f.addRow("Kodek", self.codec)
        rr = QHBoxLayout()
        self.len_s = QDoubleSpinBox()
        self.len_s.setRange(2.0, 30.0)
        self.len_s.setValue(6.0)
        rr.addWidget(QLabel("Fragment od głowicy, długość [s]:"))
        rr.addWidget(self.len_s)
        f.addRow(rr)
        brow = QHBoxLayout()
        for t, fn in (("Przed / po skalowaniu", lambda: self.compare("upscale")), ("24 vs 60 kl./s", lambda: self.compare("fps")),
                      ("Podgląd fragmentu", lambda: self.compare("single"))):
            b = QPushButton(t)
            b.clicked.connect(fn)
            brow.addWidget(b)
        f.addRow(brow)
        erow = QHBoxLayout()
        self.btn_export = QPushButton("Eksport P7 (bez ponownego P1–P5)")
        self.btn_export.setStyleSheet("background:#2563eb;font-weight:700;")
        self.btn_export.clicked.connect(self.export)
        self.btn_cancel = QPushButton("Anuluj")
        self.btn_cancel.clicked.connect(self.cancel)
        self.btn_cancel.setEnabled(False)
        erow.addWidget(self.btn_export)
        erow.addWidget(self.btn_cancel)
        f.addRow(erow)
        self.bar = QProgressBar()
        f.addRow(self.bar)
        self.info = QLabel("Zmiana napisów nie przelicza skalowania/interpolacji — przetworzone ujęcia są w cache projektu.")
        self.info.setWordWrap(True)
        f.addRow(self.info)
        sc.setWidget(w)
        outer.addWidget(sc)
        self._load_profile()

    def _load_profile(self):
        from src.postprocess import profiles as PF
        p = PF.load()[self.profile.currentData()]
        self.res.setCurrentIndex(max(0, self.res.findData(p.get("resolution"))))
        self.fps.setCurrentIndex(max(0, self.fps.findData(p.get("fps"))))
        u = p.get("upscaler") or {}
        key = "lanczos" if u.get("kind") == "lanczos" else f"vsr:{u.get('quality', 'HIGH')}" if u.get("kind") == "vsr" else f"esrgan:{u.get('model')}"
        self.up.setCurrentIndex(max(0, self.up.findData(key)))
        i = p.get("interpolator") or {}
        ik = "none" if i.get("kind") in (None, "none") else f"vfg:{i.get('mode', 'MEDIUM')}" if i.get("kind") == "vfg" else i["kind"]
        self.it.setCurrentIndex(max(0, self.it.findData(ik)))
        self.codec.setCurrentText(p.get("codec", "h265"))

    def settings(self, up=None, it=None, fps=None, codec=None, quality=None):
        from src.postprocess import profiles as PF
        u = up or self.up.currentData()
        ud = {"kind": "lanczos"} if u == "lanczos" else {"kind": "vsr", "quality": u.split(":")[1]} if u.startswith("vsr") \
            else {"kind": "esrgan", "model": u.split(":", 1)[1], "tile": 768}
        i = it or self.it.currentData()
        idd = {"kind": "none"} if i == "none" else {"kind": "vfg", "mode": i.split(":")[1]} if i.startswith("vfg") else {"kind": i}
        prof = PF.load()[self.profile.currentData()]
        return PF.to_settings(prof, {"resolution": self.res.currentData(), "fps": fps or self.fps.currentData(), "upscaler": ud,
                                     "interpolator": idd, "codec": codec or self.codec.currentText(),
                                     "quality": quality or prof.get("quality", "standard")})

    def _run(self, fn, done, label):
        if self.job and self.job.isRunning():
            return
        if not self.tab.plan:
            self.info.setText("Brak planu montażu — otwórz projekt w zakładce Montaż.")
            return
        self._cancel = False
        self.btn_export.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.bar.setValue(0)
        self.info.setText(label)
        self._t0 = time.time()
        self.job = _Job(fn)
        self.job.sig.progress.connect(self._prog)
        self.job.sig.done.connect(lambda r: (self._finish(), done(r)))
        self.job.sig.failed.connect(lambda m: (self._finish(), self.info.setText(f"Błąd: {m}")))
        self.job.start()

    def _prog(self, ev):
        if ev.get("percent") is not None:
            self.bar.setValue(int(ev["percent"]))
        if ev.get("stage") == "postprocess":
            self.info.setText(f"Skalowanie/interpolacja: {ev.get('frame')}/{ev.get('total_frames')} kl. · {ev.get('fps')} kl./s")
        elif ev.get("stage") == "render":
            self.info.setText(f"Kodowanie: {ev.get('frame')}/{ev.get('total_frames')} kl.")

    def _finish(self):
        self.btn_export.setEnabled(True)
        self.btn_cancel.setEnabled(False)

    def cancel(self):
        self._cancel = True

    def _produce(self, settings, out, rng, on_prog):
        from src.postprocess import engine as ENG
        return ENG.produce(self.tab.project_dir(), self.tab.plan, settings, out, on_progress=on_prog,
                           cancel_check=lambda: self._cancel, range_seconds=rng, allow_missing_placeholder=True)

    def compare(self, kind):
        t = self.tab.main.player.position() / 1000.0
        rng = (round(t, 3), round(t + self.len_s.value(), 3))
        d = self.tab.project_dir() / "postprocess" / "compare"
        d.mkdir(parents=True, exist_ok=True)
        tag = f"{int(rng[0] * 1000)}_{int(rng[1] * 1000)}"
        if kind == "upscale":
            a_set, b_set = self.settings(up="lanczos"), self.settings()
            labels = ("Przed: Lanczos", f"Po: {self.up.currentText()}")
        elif kind == "fps":
            a_set = self.settings(fps="24/1", it="none")
            b_set = self.settings(fps="60/1", it=self.it.currentData() if self.it.currentData() != "none" else "vfg:MEDIUM")
            labels = ("24 kl./s", f"60 kl./s ({'RTX VFG' if b_set['interpolator']['kind'] == 'vfg' else b_set['interpolator']['kind']})")
        else:
            a_set = b_set = self.settings()
            labels = ("Fragment", "Fragment")
        for s in (a_set, b_set):
            s.update({"codec": "h264", "quality": "high"})
        a_out = d / f"A_{kind}_{tag}.mp4"
        b_out = d / f"B_{kind}_{tag}.mp4"

        def work(prog):
            self._produce(a_set, a_out, rng, lambda ev: prog({**ev, "percent": (ev.get("percent") or 0) / 2}))
            if b_set is not a_set:
                self._produce(b_set, b_out, rng, lambda ev: prog({**ev, "percent": 50 + (ev.get("percent") or 0) / 2}))
            return True

        def done(_r):
            self.info.setText(f"Gotowe ({time.time() - self._t0:.0f} s). Fragment {rng[0]:.1f}–{rng[1]:.1f} s.")
            if kind == "single":
                CompareDialog(a_out, a_out, *labels, parent=self).exec()
            else:
                CompareDialog(a_out, b_out, *labels, parent=self).exec()
        self._run(work, done, "Renderowanie fragmentów do porównania…")

    def export(self):
        s = self.settings()
        pdir = self.tab.project_dir()
        fps = s["fps"].split("/")[0]
        out = pdir / "exports" / f"{pdir.name}_P7_{s['height']}p{fps}.{s['container']}"

        def done(r):
            rr = (r or {}).get("render") or {}
            self.info.setText(f"Zapisano {out.name}: {rr.get('output_size_bytes', 0) / 2 ** 20:.0f} MB, "
                              f"sync {'OK' if (rr.get('sync_verification') or {}).get('pass') else '?'}, "
                              f"{(r or {}).get('total_seconds', 0):.0f} s. "
                              f"Cache P7: trafienia {((r or {}).get('postprocess') or {}).get('cache_hits')}.")
        self._run(lambda prog: self._produce(s, out, None, prog), done, f"Eksport P7 → {out.name}")
