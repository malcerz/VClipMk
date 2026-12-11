"""Zakładka „Wideo” (P5 §11): Modele, Klipy, Kolejka, Storyboard wideo.

GUI (.venv310) nie ładuje modeli ani ciężkich bibliotek AI: generowanie wykonuje
proces roboczy ``src.videogen.runner`` w środowisku ``environments/comfyui``
(QProcess, zdarzenia JSON na stdout). Wspólnym stanem są pliki
``assets/video_assets.json`` i ``assets/video_queue.json``.
"""
import json
import time
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSlider, QSpinBox, QSplitter, QStackedWidget, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from src import paths
from src.imagegen import assets as IMG_A
from src.videogen import assets as VA
from src.videogen import models as VM
from src.videogen import plan as VP
from src.videogen import profiles as PROF

STATUS_PL = {
    "pending": "oczekuje",
    "generating": "generowanie",
    "generated": "wygenerowany",
    "qc_warning": "ostrzeżenie QC",
    "rejected": "odrzucony",
    "approved": "zaakceptowany",
    "locked": "zablokowany",
    "failed": "błąd",
    "needs_update": "wymaga aktualizacji",
    "running": "trwa",
    "done": "gotowy",
}
STATUS_COLOR = {
    "approved": "#2e7d32",
    "locked": "#1b5e20",
    "generated": "#1565c0",
    "qc_warning": "#ef6c00",
    "needs_update": "#f57c00",
    "rejected": "#c62828",
    "failed": "#c62828",
    "generating": "#6a1b9a",
    "pending": "#757575",
    "done": "#1565c0",
}
STAGE_PL = {
    "server_start": "start ComfyUI",
    "loading": "ładowanie modelu",
    "text_encoder": "koder tekstu",
    "denoising": "denoising",
    "vae_decode": "VAE decode",
    "encoding": "kodowanie wideo",
    "qc": "kontrola jakości QC",
}


def _pix(path, w=200, h=112):
    pm = QPixmap(str(path)) if path and Path(path).exists() else QPixmap()
    if pm.isNull():
        pm = QPixmap(w, h)
        pm.fill(QColor("#23262e"))
        return pm
    return pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


class CompareDialog(QDialog):
    """Porównanie klatki referencyjnej P4 z klatkami filmu (0/25/50/75/100%) lub alternatywną wersją."""

    def __init__(self, parent, title, ref_path, strip_a, label_a, strip_b=None, label_b=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        if ref_path and Path(ref_path).exists():
            lay.addWidget(QLabel("Klatka początkowa P4 (referencja):"))
            rl = QLabel()
            rl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            rl.setPixmap(_pix(ref_path, 480, 270))
            lay.addWidget(rl)
        lay.addWidget(QLabel(f"Wersja A — {label_a}:"))
        la = QLabel()
        la.setAlignment(Qt.AlignmentFlag.AlignCenter)
        la.setPixmap(_pix(strip_a, 1280, 220))
        lay.addWidget(la)
        if strip_b:
            lay.addWidget(QLabel(f"Wersja B — {label_b}:"))
            lb = QLabel()
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lb.setPixmap(_pix(strip_b, 1280, 220))
            lay.addWidget(lb)
        self.resize(1320, 760 if strip_b else 560)


class VideoStoryboardPlayer(QDialog):
    """Podgląd storyboardu wideo zsynchronizowany z oryginalną muzyką (§11).

    Dla ukończonego klipu odtwarza odpowiedni fragment (source_in..source_out)
    wg editing_plan.json; dla brakujących pokazuje klatkę początkową P4 z napisem
    „Wideo niegotowe”. Dźwięk pochodzi WYŁĄCZNIE z głównego odtwarzacza muzyki.
    """

    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.setWindowTitle("Storyboard wideo — podgląd teledysku (nie finalny rendering P6)")
        self.setStyleSheet("background:#000;color:#e8eaf0")
        lay = QVBoxLayout(self)

        self.stack = QStackedWidget()
        # Page 0: Video widget
        self.vwidget = QVideoWidget()
        self.vwidget.setMinimumSize(640, 360)
        self.stack.addWidget(self.vwidget)
        # Page 1: Fallback P4 keyframe with "Wideo niegotowe"
        fb = QWidget()
        fl = QVBoxLayout(fb)
        self.fb_banner = QLabel("WIDEO NIEGOTOWE — wyświetlana klatka początkowa P4")
        self.fb_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.fb_banner.setStyleSheet("background:#b71c1c;color:#fff;font-weight:700;padding:6px;")
        fl.addWidget(self.fb_banner)
        self.fb_img = QLabel()
        self.fb_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.fb_img.setMinimumSize(640, 360)
        fl.addWidget(self.fb_img, 1)
        self.stack.addWidget(fb)
        lay.addWidget(self.stack, 1)

        self.caption = QLabel("—")
        self.caption.setStyleSheet("padding:6px;background:#111;")
        lay.addWidget(self.caption)

        self.vplayer = QMediaPlayer(self)
        self.vaudio = QAudioOutput(self)
        self.vaudio.setVolume(0.0)  # NIGDY nie zastępujemy oryginalnego utworu dźwiękiem modelu
        self.vaudio.setMuted(True)
        self.vplayer.setAudioOutput(self.vaudio)
        self.vplayer.setVideoOutput(self.vwidget)

        self.cur_shot_id = None
        self.cur_video_path = None
        self.shown_log = []
        tab.main.player.positionChanged.connect(self.on_pos)
        self.resize(1280, 800)

    def on_pos(self, ms):
        if not self.isVisible():
            return
        t = ms / 1000.0
        shot = self.tab.shot_at(t)
        if shot is None:
            return
        sid = shot["shot_id"]
        cid = shot["clip_id"]
        vpath = self.tab.video_path_for(cid)
        if sid != self.cur_shot_id:
            self.cur_shot_id = sid
            src_in = float(shot.get("source_in") or 0.0)
            offset_in_shot = max(0.0, t - float(shot["start"]))
            target_ms = int(round((src_in + offset_in_shot) * 1000))
            if vpath and vpath.exists():
                self.stack.setCurrentIndex(0)
                if self.cur_video_path != str(vpath):
                    self.vplayer.setSource(QUrl.fromLocalFile(str(vpath)))
                    self.cur_video_path = str(vpath)
                self.vplayer.setPosition(target_ms)
                self.vplayer.play()
                kind = "WIDEO"
            else:
                self.vplayer.pause()
                self.stack.setCurrentIndex(1)
                kf = self.tab.keyframe_path_for(cid)
                self.fb_img.setPixmap(_pix(kf, max(640, self.fb_img.width()), max(360, self.fb_img.height())))
                kind = "BRAK WIDEO (klatka P4)"
            self.caption.setText(
                f"[{kind}] {sid} · {cid} · {shot['start']:.2f}–{shot['end']:.2f} s "
                f"(źródło {src_in:.2f}–{float(shot.get('source_out') or 0):.2f} s) · {shot.get('description_pl') or ''}"
            )
            self.shown_log.append({
                "shot": sid, "clip_id": cid, "has_video": bool(vpath and vpath.exists()),
                "player_s": round(t, 3), "shot_start": shot["start"],
            })

    def closeEvent(self, e):
        try:
            self.tab.main.player.positionChanged.disconnect(self.on_pos)
        except (RuntimeError, TypeError):
            pass
        self.vplayer.stop()
        super().closeEvent(e)


class VideoTab(QWidget):
    """Zakładka „Wideo” (P5): Modele, Klipy, Kolejka, Storyboard wideo."""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.exp = None
        self.img_store = None
        self.store = None
        self.proc = None
        self.sb_dialog = None
        self.events = []
        self.stats = {}
        self._selected_clip = None
        self._install_proc = None

        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.header = QLabel("Otwórz utwór ze scenariuszem P3 i klatkami P4.")
        self.header.setWordWrap(True)
        top.addWidget(self.header, 1)
        b_ref = QPushButton("Odśwież")
        b_ref.clicked.connect(self.refresh)
        top.addWidget(b_ref)
        lay.addLayout(top)

        self.sub = QTabWidget()
        lay.addWidget(self.sub, 1)
        self._build_models()
        self._build_clips()
        self._build_queue()
        self._build_storyboard()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(1500)

    # ------------------------------------------------------------ project state
    def project_dir(self):
        if not self.main.current:
            return None
        return paths.project_dir(self.main.current)

    def refresh(self, keep=False):
        self.fill_models()
        pdir = self.project_dir()
        if not pdir or not pdir.exists():
            self.exp = self.img_store = self.store = None
            self.header.setText("Otwórz utwór z analizą P1–P4.")
            return
        try:
            self.exp, self.img_store = VP.load_project_inputs(pdir)
            self.store = VA.VideoAssetStore(pdir)
            self.store.reload()
        except Exception as e:  # noqa: BLE001
            self.exp = None
            self.header.setText(f"Brak wejść P3/P4: {e}")
            return
        s = self.store.summary()
        self.header.setText(
            f"Projekt: {pdir.name} · Reżyser {self.exp['version']} · "
            f"Klipy: {s['clips']} · Wersje wideo: {s['videos']} · "
            f"Gotowe do produkcji: {s['production_ready']}"
        )
        self.fill_clips(keep=keep)
        self.fill_queue()
        self.fill_storyboard()

    def queue_jobs(self):
        if not self.exp or not self.img_store:
            return {}
        qf = self.store.assets_root / "video_queue.json"
        if qf.exists():
            try:
                data = json.loads(qf.read_text(encoding="utf-8"))
                if data.get("director_version") == self.exp["version"] and data.get("jobs"):
                    return data["jobs"]
            except ValueError:
                pass
        jobs = VP.order_jobs(VP.build_plan(
            self.exp, self.img_store, self.store,
            profile=self.profile_combo.currentData(), overrides=self.current_overrides(),
        ))
        return {j["clip_id"]: j for j in jobs}

    # ------------------------------------------------------------ 1. MODELE
    def _build_models(self):
        w = QWidget()
        l = QVBoxLayout(w)
        bar = QHBoxLayout()
        self.models_info = QLabel("—")
        bar.addWidget(self.models_info, 1)
        b_inst = QPushButton("Instaluj zaznaczony")
        b_inst.clicked.connect(self.install_selected_model)
        b_rm = QPushButton("Usuń zaznaczony")
        b_rm.clicked.connect(self.remove_selected_model)
        b_test = QPushButton("Test modelu (1 klip)")
        b_test.clicked.connect(self.test_selected_model)
        for b in (b_inst, b_rm, b_test):
            bar.addWidget(b)
        l.addLayout(bar)

        self.mtable = QTableWidget(0, 8)
        self.mtable.setHorizontalHeaderLabels([
            "Generator", "Status", "Rozmiar", "Precyzja", "Workflow / tryby",
            "Benchmark 480p / 720p", "Szczyt VRAM", "Licencja",
        ])
        self.mtable.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.mtable.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.mtable.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.mtable.horizontalHeader().setStretchLastSection(True)
        l.addWidget(self.mtable, 1)
        self.sub.addTab(w, "Modele")

    def _load_bench(self):
        p = paths.REPORTS / "p5_evidence" / "benchmark" / "benchmark.json"
        if not p.exists():
            return {}
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            out = {}
            for row in d.get("results") or []:
                gid = row.get("generator")
                if not gid:
                    continue
                b = out.setdefault(gid, {})
                tier = row.get("resolution_tier") or ""
                if row.get("warm_mean_s"):
                    b[tier] = f"{row['warm_mean_s']:.1f}s"
                if row.get("vram_peak_gib"):
                    b["vram"] = max(b.get("vram", 0.0), float(row["vram_peak_gib"]))
            return out
        except Exception:  # noqa: BLE001
            return {}

    def fill_models(self):
        bench = self._load_bench()
        gids = list(VM.GENERATORS.keys())
        self.mtable.setRowCount(len(gids))
        for r, gid in enumerate(gids):
            st = VM.generator_status(gid)
            b = bench.get(gid) or {}
            btxt = " / ".join(f"{k}:{v}" for k, v in b.items() if k != "vram") or "—"
            vtxt = f"{b['vram']:.1f} GiB" if b.get("vram") else "—"
            vals = [
                f"{st['label']} [{gid}]",
                "Zainstalowany" if st["installed"] else ("Opcjonalny (brak)" if st["optional"] else "Brak"),
                f"{st['size_bytes'] / 1e9:.2f} GB",
                st["precision"],
                f"{st['workflow']} ({', '.join(st['modes'])})",
                btxt, vtxt, st["license"],
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.ItemDataRole.UserRole, gid)
                if c == 1:
                    it.setForeground(QColor("#4caf50" if st["installed"] else "#ff9800"))
                self.mtable.setItem(r, c, it)
        used = VM.disk_usage()
        self.models_info.setText(f"Zajętość modeli wideo na J:: {used / 1e9:.2f} GB (ComfyUI: J:\\VClipMk\\models\\comfyui)")

    def _selected_model_id(self):
        r = self.mtable.currentRow()
        if r < 0:
            return None
        it = self.mtable.item(r, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def install_selected_model(self):
        gid = self._selected_model_id()
        if not gid:
            return
        if self._install_proc and self._install_proc.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, "Instalacja", "Pobieranie już trwa.")
            return
        from src import logging_hub as LH
        from src.process_utils import configure_qprocess
        fids = list(VM.GENERATORS[gid]["files"].values())
        p = QProcess(self)
        inst_args = ["-m", "src.videogen.models"] + fids
        exe = configure_qprocess(
            p,
            paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe",
            inst_args,
            log_module="videogen",
        )
        def _read_inst():
            txt = bytes(p.readAllStandardOutput()).decode("utf-8", "replace")
            if txt.strip():
                self.qlog.appendPlainText(txt)
                for ln in txt.splitlines():
                    if ln.strip():
                        LH.log("videogen", "INFO", ln)
        p.readyReadStandardOutput.connect(_read_inst)
        p.finished.connect(lambda *_: self.fill_models())
        p.start(exe, inst_args)
        self._install_proc = p
        self.qlog.appendPlainText(f"Pobieranie modelu wideo: {gid} ({fids})")

    def remove_selected_model(self):
        gid = self._selected_model_id()
        if not gid:
            return
        if QMessageBox.question(self, "Usuń model", f"Usunąć unikalne pliki generatora {gid}?") != QMessageBox.StandardButton.Yes:
            return
        removed = VM.remove_generator(gid)
        self.qlog.appendPlainText(f"Usunięto pliki {gid}: {removed}")
        self.fill_models()

    def test_selected_model(self):
        gid = self._selected_model_id()
        if not gid:
            return
        jobs = self.queue_jobs()
        if not jobs:
            QMessageBox.information(self, "Test modelu", "Otwórz projekt z klipami P3/P4 aby przetestować model.")
            return
        first_ai = next((cid for cid, j in jobs.items() if not j.get("procedural")), next(iter(jobs)))
        self.start_run(clips=[first_ai], force=True, override_extra={"generator": gid, "profile": "preview", "resolution_tier": "480p", "max_duration_seconds": 2.5})

    # ------------------------------------------------------------ 2. KLIPY
    def _build_clips(self):
        w = QWidget()
        lay = QHBoxLayout(w)
        sp = QSplitter()
        lay.addWidget(sp)

        # Left: gallery table
        left = QWidget()
        ll = QVBoxLayout(left)
        self.ctable = QTableWidget(0, 12)
        self.ctable.setHorizontalHeaderLabels([
            "Klatka P4", "Wideo", "CLIP_ID", "SHOT_ID", "Model", "Rozdz.",
            "FPS", "Długość", "Seed", "Czas gen.", "Status QC", "Akceptacja",
        ])
        self.ctable.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ctable.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.ctable.verticalHeader().setDefaultSectionSize(68)
        self.ctable.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.ctable.itemSelectionChanged.connect(self._clip_selected)
        ll.addWidget(self.ctable, 1)
        sp.addWidget(left)

        # Right: player, frame-by-frame, versions, prompt editor, approve/lock
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right = QWidget()
        rl = QVBoxLayout(right)

        self.clip_title = QLabel("Wybierz klip z tabeli.")
        self.clip_title.setStyleSheet("font-size:12pt;font-weight:600;")
        rl.addWidget(self.clip_title)

        self.cplayer_widget = QVideoWidget()
        self.cplayer_widget.setMinimumHeight(240)
        rl.addWidget(self.cplayer_widget)

        self.cplayer = QMediaPlayer(self)
        self.caudio = QAudioOutput(self)
        self.caudio.setMuted(True)
        self.cplayer.setAudioOutput(self.caudio)
        self.cplayer.setVideoOutput(self.cplayer_widget)
        self.cplayer.positionChanged.connect(self._on_clip_pos)
        self.cplayer.durationChanged.connect(self._on_clip_dur)

        pbar = QHBoxLayout()
        b_play = QPushButton("▶ / ❚❚")
        b_play.clicked.connect(self._clip_play_pause)
        self.chk_loop = QCheckBox("Pętla")
        self.chk_loop.setChecked(True)
        self.chk_loop.toggled.connect(lambda on: self.cplayer.setLoops(QMediaPlayer.Loops.Infinite if on else 1))
        self.cplayer.setLoops(QMediaPlayer.Loops.Infinite)
        b_prev = QPushButton("◀ −1 kl.")
        b_prev.clicked.connect(lambda: self._step_frame(-1))
        b_next = QPushButton("+1 kl. ▶")
        b_next.clicked.connect(lambda: self._step_frame(1))
        self.cframe_lbl = QLabel("0 / 0")
        for x in (b_play, self.chk_loop, b_prev, b_next, self.cframe_lbl):
            pbar.addWidget(x)
        pbar.addStretch()
        rl.addLayout(pbar)

        self.cslider = QSlider(Qt.Orientation.Horizontal)
        self.cslider.sliderMoved.connect(self.cplayer.setPosition)
        rl.addWidget(self.cslider)

        # Contact strip preview (0/25/50/75/100%)
        self.cstrip = QLabel("Plansza 0% / 25% / 50% / 75% / 100%")
        self.cstrip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cstrip.setMinimumHeight(96)
        self.cstrip.setStyleSheet("background:#111;border:1px solid #333;")
        rl.addWidget(self.cstrip)

        # Action row: compare, approve, reject, lock
        arow = QHBoxLayout()
        for txt, fn in (
            ("Porównaj z referencją P4", self.compare_with_ref),
            ("Porównaj wersje", self.compare_versions),
            ("Akceptuj ręcznie", lambda: self._set_accept(True)),
            ("Odrzuć", self._set_reject),
            ("Zablokuj / Odblokuj", self._toggle_lock),
        ):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            arow.addWidget(b)
        rl.addLayout(arow)

        # Versions list
        vrow = QHBoxLayout()
        self.ver_combo = QComboBox()
        b_use_v = QPushButton("Użyj wersji")
        b_use_v.clicked.connect(self._choose_version)
        vrow.addWidget(QLabel("Wersje:"))
        vrow.addWidget(self.ver_combo, 1)
        vrow.addWidget(b_use_v)
        rl.addLayout(vrow)

        # Edit prompt / generator / seed / force_ai / regenerate
        ebox = QGroupBox("Edycja i regeneracja klipu")
        ef = QFormLayout(ebox)
        self.ed_prompt = QPlainTextEdit()
        self.ed_prompt.setMaximumHeight(90)
        self.ed_gen = QComboBox()
        self.ed_gen.addItem("(domyślny z profilu)", "")
        for gid, g in VM.GENERATORS.items():
            self.ed_gen.addItem(f"{g['label']} [{gid}]", gid)
        self.ed_seed = QSpinBox()
        self.ed_seed.setRange(0, 2_147_483_647)
        self.ed_force_ai = QCheckBox("Wymuś generowanie AI (zamiast proceduralnego FFmpeg)")
        ef.addRow("Prompt wideo (EN):", self.ed_prompt)
        ef.addRow("Generator:", self.ed_gen)
        ef.addRow("Seed:", self.ed_seed)
        ef.addRow("", self.ed_force_ai)
        ebtns = QHBoxLayout()
        b_save_ed = QPushButton("Zapisz ustawienia klipu")
        b_save_ed.clicked.connect(self._save_clip_edits)
        b_regen = QPushButton("Regeneruj klip")
        b_regen.clicked.connect(self._regen_selected_clip)
        ebtns.addWidget(b_save_ed)
        ebtns.addWidget(b_regen)
        ef.addRow("", ebtns)
        rl.addWidget(ebox)

        self.cmeta = QPlainTextEdit()
        self.cmeta.setReadOnly(True)
        self.cmeta.setMaximumHeight(140)
        rl.addWidget(self.cmeta)

        right_scroll.setWidget(right)
        sp.addWidget(right_scroll)
        sp.setSizes([740, 560])
        self.sub.addTab(w, "Klipy")

    def fill_clips(self, keep=False):
        jobs = self.queue_jobs()
        cids = list(jobs.keys())
        self.ctable.setRowCount(len(cids))
        for r, cid in enumerate(cids):
            j = jobs[cid]
            c = self.store.clip(cid) if self.store else None
            v = self.store.chosen_video(cid) if self.store else None
            # Col 0: P4 start frame thumb
            l0 = QLabel()
            l0.setAlignment(Qt.AlignmentFlag.AlignCenter)
            l0.setPixmap(_pix(j.get("start_frame"), 100, 58))
            self.ctable.setCellWidget(r, 0, l0)
            # Col 1: Video thumb
            l1 = QLabel()
            l1.setAlignment(Qt.AlignmentFlag.AlignCenter)
            vthumb = self.store.abs(v["thumbnail"]) if (v and v.get("thumbnail")) else None
            l1.setPixmap(_pix(vthumb, 100, 58))
            self.ctable.setCellWidget(r, 1, l1)

            st = (c or {}).get("status", "pending")
            qc_txt = "—"
            if v and v.get("qc"):
                q = v["qc"]
                qc_txt = f"{q.get('score', 0):.2f} ({len(q.get('warnings_pl') or [])} uwag)"
            acc_txt = "ZABLOKOWANY" if (c and c.get("locked")) else ("ZAAKCEPTOWANY" if (c and c.get("accepted")) else STATUS_PL.get(st, st))
            if c and not c.get("source_keyframe_accepted") and not j.get("procedural"):
                acc_txt += " [klatka P4 niezaakc.]"
            b_sec = (v.get("benchmark") or {}).get("total_seconds") if v else None
            vals = [
                cid,
                ",".join(j.get("used_by_shots") or []),
                v["model"] if v else j.get("generator", "—"),
                f"{v['width']}×{v['height']}" if v else f"{j['actual']['width']}×{j['actual']['height']}",
                v["fps_rational"] if v else str(j["actual"]["fps"]),
                f"{v['duration_seconds']:.2f}s" if v else f"{j['actual']['duration_seconds']:.2f}s",
                str(v["seed"] if v else j.get("seed", "—")),
                f"{b_sec:.1f}s" if b_sec is not None else "—",
                qc_txt,
                acc_txt,
            ]
            for idx, val in enumerate(vals, 2):
                it = QTableWidgetItem(val)
                if idx == 11:
                    it.setForeground(QColor(STATUS_COLOR.get(st, "#ddd")))
                self.ctable.setItem(r, idx, it)
        if keep and self._selected_clip in cids:
            self.ctable.selectRow(cids.index(self._selected_clip))

    def select_clip(self, clip_id):
        """Programmatically jump to the Klipy sub-tab and highlight ``clip_id`` (used from P6 Montaż)."""
        self.sub.setCurrentIndex(1)
        for r in range(self.ctable.rowCount()):
            it = self.ctable.item(r, 2)
            if it and it.text() == clip_id:
                self.ctable.selectRow(r)
                self._clip_selected()
                return True
        return False

    def _clip_selected(self):
        r = self.ctable.currentRow()
        if r < 0 or not self.store:
            return
        it = self.ctable.item(r, 2)
        if not it:
            return
        cid = it.text()
        self._selected_clip = cid
        jobs = self.queue_jobs()
        j = jobs.get(cid) or {}
        c = self.store.clip(cid) or {}
        v = self.store.chosen_video(cid)
        self.clip_title.setText(f"{cid} · ujęcia: {', '.join(j.get('used_by_shots') or [])} · status: {STATUS_PL.get(c.get('status', 'pending'), '')}")
        self.ed_prompt.setPlainText((c.get("custom_prompt") or j.get("prompt") or ""))
        ov = c.get("override") or {}
        gi = self.ed_gen.findData(ov.get("generator") or "")
        self.ed_gen.setCurrentIndex(max(0, gi))
        self.ed_seed.setValue(int(ov.get("seed") if ov.get("seed") is not None else (j.get("seed") or 42)))
        self.ed_force_ai.setChecked(bool(c.get("force_ai")))

        self.ver_combo.clear()
        for vid in c.get("versions") or []:
            vr = self.store.data["videos"].get(vid) or {}
            mark = " ★" if vid == c.get("chosen") else ""
            self.ver_combo.addItem(f"{vid}{mark} ({vr.get('model')}, {vr.get('width')}×{vr.get('height')}, {vr.get('status')})", vid)

        if v:
            vp = self.store.abs(v["path"])
            if vp.exists():
                self.cplayer.setSource(QUrl.fromLocalFile(str(vp)))
                self.cplayer.pause()
            sp = self.store.abs(v["contact_strip"]) if v.get("contact_strip") else None
            self.cstrip.setPixmap(_pix(sp, 540, 110))
            info = {
                "version_id": v["version_id"], "model": v["model"], "precision": v["precision"],
                "size": f"{v['width']}×{v['height']}", "fps": v["fps_rational"], "frames": v["num_frames"],
                "duration_s": v["duration_seconds"], "codec": f"{v['codec']} ({v['pix_fmt']})",
                "production_ready": c.get("production_ready"), "source_keyframe_accepted": c.get("source_keyframe_accepted"),
                "benchmark": v.get("benchmark"),
                "qc_warnings": (v.get("qc") or {}).get("warnings_pl"),
                "qc_motion": ((v.get("qc") or {}).get("checks") or {}).get("motion"),
            }
            self.cmeta.setPlainText(json.dumps(info, ensure_ascii=False, indent=1))
        else:
            self.cplayer.stop()
            self.cstrip.setText("Brak wygenerowanego wideo")
            self.cmeta.setPlainText(json.dumps({"procedural_hint": j.get("procedural_reason_pl"), "requested": j.get("requested")}, ensure_ascii=False, indent=1))

    def _clip_play_pause(self):
        if self.cplayer.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.cplayer.pause()
        else:
            self.cplayer.play()

    def _step_frame(self, delta):
        self.cplayer.pause()
        v = self.store.chosen_video(self._selected_clip) if (self.store and self._selected_clip) else None
        fps = float(v["fps"]) if (v and v.get("fps")) else 24.0
        step_ms = max(1, int(round(1000.0 / fps)))
        pos = max(0, min(self.cplayer.duration(), self.cplayer.position() + delta * step_ms))
        self.cplayer.setPosition(pos)

    def _on_clip_dur(self, dur):
        self.cslider.setRange(0, max(0, dur))

    def _on_clip_pos(self, pos):
        self.cslider.blockSignals(True)
        self.cslider.setValue(pos)
        self.cslider.blockSignals(False)
        v = self.store.chosen_video(self._selected_clip) if (self.store and self._selected_clip) else None
        fps = float(v["fps"]) if (v and v.get("fps")) else 24.0
        cur_f = int(round((pos / 1000.0) * fps))
        tot_f = int(v["num_frames"]) if (v and v.get("num_frames")) else 0
        self.cframe_lbl.setText(f"kl. {cur_f} / {tot_f}")

    def compare_with_ref(self):
        if not self._selected_clip or not self.store:
            return
        v = self.store.chosen_video(self._selected_clip)
        if not v or not v.get("contact_strip"):
            QMessageBox.information(self, "Porównanie", "Brak wygenerowanego klipu lub planszy klatek.")
            return
        kf = self.keyframe_path_for(self._selected_clip)
        CompareDialog(self, f"Porównanie {self._selected_clip}", kf, self.store.abs(v["contact_strip"]), v["version_id"]).exec()

    def compare_versions(self):
        if not self._selected_clip or not self.store:
            return
        c = self.store.clip(self._selected_clip) or {}
        vers = c.get("versions") or []
        if len(vers) < 2:
            QMessageBox.information(self, "Porównanie wersji", "Klip musi mieć co najmniej 2 wersje.")
            return
        va = self.store.data["videos"][vers[-1]]
        vb = self.store.data["videos"][vers[-2]]
        kf = self.keyframe_path_for(self._selected_clip)
        CompareDialog(
            self, f"Porównanie wersji {self._selected_clip}", kf,
            self.store.abs(va["contact_strip"]) if va.get("contact_strip") else None, f"{va['version_id']} ({va['model']})",
            self.store.abs(vb["contact_strip"]) if vb.get("contact_strip") else None, f"{vb['version_id']} ({vb['model']})",
        ).exec()

    def _choose_version(self):
        if not self._selected_clip or not self.store:
            return
        vid = self.ver_combo.currentData()
        if not vid:
            return
        try:
            self.store.choose(self._selected_clip, vid)
            self.refresh(keep=True)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Wersja", str(e))

    def _set_accept(self, val):
        if not self._selected_clip or not self.store:
            return
        try:
            self.store.set_accepted(self._selected_clip, val)
            self.refresh(keep=True)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Akceptacja", str(e))

    def _set_reject(self):
        if not self._selected_clip or not self.store:
            return
        try:
            self.store.set_rejected(self._selected_clip, "odrzucony ręcznie w GUI")
            self.refresh(keep=True)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Odrzucenie", str(e))

    def _toggle_lock(self):
        if not self._selected_clip or not self.store:
            return
        c = self.store.clip(self._selected_clip) or {}
        try:
            self.store.set_locked(self._selected_clip, not bool(c.get("locked")))
            self.refresh(keep=True)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Blokada", str(e))

    def _save_clip_edits(self):
        if not self._selected_clip or not self.store:
            return
        cid = self._selected_clip
        with self.store.transaction():
            c = self.store.ensure_clip(cid)
            c["custom_prompt"] = self.ed_prompt.toPlainText().strip()
            c["force_ai"] = self.ed_force_ai.isChecked()
            ov = dict(c.get("override") or {})
            g = self.ed_gen.currentData()
            if g:
                ov["generator"] = g
            else:
                ov.pop("generator", None)
            ov["seed"] = int(self.ed_seed.value())
            c["override"] = ov
        self.store.mark_if_source_changed(cid, prompt_sha=VP.prompt_sha(self.ed_prompt.toPlainText().strip()))
        self.refresh(keep=True)

    def _regen_selected_clip(self):
        if not self._selected_clip:
            return
        self._save_clip_edits()
        self.start_run(clips=[self._selected_clip], force=True)

    # ------------------------------------------------------------ 3. KOLEJKA
    def _build_queue(self):
        w = QWidget()
        l = QVBoxLayout(w)

        # Profile & Custom settings bar
        pbox = QGroupBox("Profil i parametry generowania")
        pl = QGridLayout(pbox)
        self.profile_combo = QComboBox()
        for k, p in PROF.PROFILES.items():
            self.profile_combo.addItem(f"{p['label_pl']} — {p['description_pl'][:55]}", k)
        self.profile_combo.setCurrentIndex(1)  # Standard
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)

        self.gen_combo = QComboBox()
        for gid, g in VM.GENERATORS.items():
            self.gen_combo.addItem(f"{g['label']} [{gid}]", gid)
        idx_def = self.gen_combo.findData(VM.DEFAULT_STANDARD)
        if idx_def >= 0:
            self.gen_combo.setCurrentIndex(idx_def)

        self.res_combo = QComboBox()
        for lab, val in (("Domyślna z profilu", ""), ("480p", "480p"), ("720p", "720p")):
            self.res_combo.addItem(lab, val)
        self.stages_combo = QComboBox()
        self.stages_combo.addItem("Two-stage (LTX-2.5 x2)", "two_stage")
        self.stages_combo.addItem("Single-stage", "single")
        self.offload_combo = QComboBox()
        for k in PROF.OFFLOAD_ARGS:
            self.offload_combo.addItem(k, k)
        self.sp_steps = QSpinBox()
        self.sp_steps.setRange(0, 60)
        self.sp_steps.setSpecialValueText("auto")
        self.sp_cfg = QDoubleSpinBox()
        self.sp_cfg.setRange(0.0, 15.0)
        self.sp_cfg.setSingleStep(0.5)
        self.sp_cfg.setSpecialValueText("auto")
        self.chk_tiled = QCheckBox("Tiled VAE")
        self.chk_tiled.setChecked(True)
        self.chk_end = QCheckBox("Użyj klatki końcowej (FLF2V)")

        pl.addWidget(QLabel("Profil:"), 0, 0)
        pl.addWidget(self.profile_combo, 0, 1, 1, 3)
        pl.addWidget(QLabel("Generator:"), 0, 4)
        pl.addWidget(self.gen_combo, 0, 5, 1, 2)
        pl.addWidget(QLabel("Rozdzielczość:"), 1, 0)
        pl.addWidget(self.res_combo, 1, 1)
        pl.addWidget(QLabel("Etapy LTX:"), 1, 2)
        pl.addWidget(self.stages_combo, 1, 3)
        pl.addWidget(QLabel("Offloading:"), 1, 4)
        pl.addWidget(self.offload_combo, 1, 5)
        pl.addWidget(self.chk_tiled, 1, 6)
        pl.addWidget(QLabel("Kroki:"), 2, 0)
        pl.addWidget(self.sp_steps, 2, 1)
        pl.addWidget(QLabel("CFG:"), 2, 2)
        pl.addWidget(self.sp_cfg, 2, 3)
        pl.addWidget(self.chk_end, 2, 4, 1, 3)
        l.addWidget(pbox)

        # Control buttons
        row = QHBoxLayout()
        for txt, fn in (
            ("Generuj wszystkie brakujące", lambda: self.start_run()),
            ("Generuj zaznaczone", self.gen_selected_jobs),
            ("Generuj tylko zaakceptowane klatki", lambda: self.start_run(only_accepted_frames=True)),
            ("Ponów nieudane", lambda: self.start_run(retry_failed=True)),
            ("Synchronizuj usta (P5.5)", lambda: self.start_lipsync_run()),
            ("Pauza", lambda: self.send("pause")),
            ("Wznów", self.resume),
            ("Anuluj", lambda: self.send("cancel")),
            ("Priorytet +", lambda: self.bump(1)),
            ("Priorytet −", lambda: self.bump(-1)),
        ):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            row.addWidget(b)
        l.addLayout(row)

        mid = QHBoxLayout()
        self.qtable = QTableWidget(0, 8)
        self.qtable.setHorizontalHeaderLabels([
            "CLIP_ID", "Tryb / Generator", "Rozdz. / kl.", "Status", "Próby", "Priorytet", "Klatka P4", "Uwagi / błąd",
        ])
        self.qtable.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.qtable.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.qtable.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        mid.addWidget(self.qtable, 3)

        side = QVBoxLayout()
        side.addWidget(QLabel("Podgląd generowania (live)"))
        self.live = QLabel("—")
        self.live.setFixedSize(384, 216)
        self.live.setStyleSheet("background:#111;border:1px solid #333;")
        self.live.setAlignment(Qt.AlignmentFlag.AlignCenter)
        side.addWidget(self.live)
        self.step_bar = QProgressBar()
        self.step_bar.setRange(0, 100)
        side.addWidget(self.step_bar)
        self.qstats = QLabel("Oczekiwanie na uruchomienie kolejki…")
        self.qstats.setWordWrap(True)
        side.addWidget(self.qstats)
        side.addStretch(1)
        mid.addLayout(side, 1)
        l.addLayout(mid, 1)

        self.qlog = QPlainTextEdit()
        self.qlog.setReadOnly(True)
        self.qlog.setMaximumHeight(130)
        l.addWidget(self.qlog)
        self.sub.addTab(w, "Kolejka")

    def _on_profile_changed(self):
        p = PROF.PROFILES.get(self.profile_combo.currentData()) or {}
        idx = self.gen_combo.findData(p.get("generator"))
        if idx >= 0:
            self.gen_combo.setCurrentIndex(idx)
        self.chk_end.setChecked(bool(p.get("use_end_frame")))
        si = self.stages_combo.findData(p.get("stages", "two_stage"))
        if si >= 0:
            self.stages_combo.setCurrentIndex(si)
        self.fill_queue()

    def current_overrides(self):
        ov = {
            "generator": self.gen_combo.currentData(),
            "stages": self.stages_combo.currentData(),
            "offload": self.offload_combo.currentData(),
            "tiled_vae": self.chk_tiled.isChecked(),
            "use_end_frame": self.chk_end.isChecked(),
        }
        if self.res_combo.currentData():
            ov["resolution_tier"] = self.res_combo.currentData()
        if self.sp_steps.value() > 0:
            ov["steps"] = int(self.sp_steps.value())
        if self.sp_cfg.value() > 0:
            ov["cfg"] = float(self.sp_cfg.value())
        return ov

    def fill_queue(self):
        jobs = self.queue_jobs()
        self.qtable.setRowCount(len(jobs))
        for r, (cid, j) in enumerate(jobs.items()):
            c = self.store.clip(cid) if self.store else None
            st = (c or {}).get("status", j.get("status", "pending"))
            act = j.get("actual") or {}
            vals = [
                cid,
                f"{j.get('mode', '')} / {j.get('generator', '')}",
                f"{act.get('width', '?')}×{act.get('height', '?')} · {act.get('num_frames', '?')} kl. @ {act.get('fps', '?')}",
                STATUS_PL.get(st, st),
                str(j.get("attempts", 0)),
                str(j.get("priority", 0)),
                "OK" if j.get("start_frame_accepted") else ("proc." if j.get("procedural") else "niezaakc."),
                j.get("last_error") or j.get("procedural_reason_pl") or "",
            ]
            for col, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if col == 3:
                    it.setForeground(QColor(STATUS_COLOR.get(st, "#ddd")))
                self.qtable.setItem(r, col, it)

    def gen_selected_jobs(self):
        rows = sorted({i.row() for i in self.qtable.selectedItems()})
        cids = [self.qtable.item(r, 0).text() for r in rows if self.qtable.item(r, 0)]
        if cids:
            self.start_run(clips=cids, force=True)

    def bump(self, delta):
        if not self.store:
            return
        with self.store.transaction():
            for r in sorted({i.row() for i in self.qtable.selectedItems()}):
                it = self.qtable.item(r, 0)
                if not it:
                    continue
                c = self.store.ensure_clip(it.text())
                c["priority"] = int(c.get("priority", 0)) + delta
        qf = self.store.assets_root / "video_queue.json"
        if qf.exists() and not self.running():
            try:
                d = json.loads(qf.read_text(encoding="utf-8"))
                for cid, j in (d.get("jobs") or {}).items():
                    c = self.store.clip(cid)
                    if c:
                        j["priority"] = int(c.get("priority", 0))
                qf.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            except (OSError, ValueError):
                pass
        self.fill_queue()

    # ------------------------------------------------------------ 4. STORYBOARD WIDEO
    def _build_storyboard(self):
        w = QWidget()
        l = QVBoxLayout(w)
        bar = QHBoxLayout()
        self.sb_info = QLabel("—")
        bar.addWidget(self.sb_info, 1)
        b_play = QPushButton("▶ Odtwórz storyboard wideo z muzyką")
        b_play.clicked.connect(self.open_storyboard_player)
        bar.addWidget(b_play)
        l.addLayout(bar)

        self.sbtable = QTableWidget(0, 7)
        self.sbtable.setHorizontalHeaderLabels([
            "Ujęcie", "CLIP_ID", "Czas [s]", "Zakres źródła [s]", "Status wideo", "Długość klipu", "Opis",
        ])
        self.sbtable.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sbtable.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.sbtable.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.sbtable.cellClicked.connect(self._sb_clicked)
        l.addWidget(self.sbtable, 1)
        self.sub.addTab(w, "Storyboard wideo")

    def shots(self):
        if not self.exp:
            return []
        ep = self.exp.get("editing_plan") or self.exp.get("storyboard") or {}
        out = []
        for s in ep.get("shots") or []:
            out.append({
                "shot_id": s.get("id") or s.get("shot_id"),
                "clip_id": s.get("clip_id"),
                "start": float(s.get("start") or 0.0),
                "end": float(s.get("end") or 0.0),
                "source_in": float(s.get("source_in") or 0.0),
                "source_out": float(s.get("source_out") or 0.0),
                "description_pl": s.get("description_pl") or "",
            })
        return out

    def shot_at(self, t):
        shs = self.shots()
        for s in shs:
            if s["start"] <= t < s["end"]:
                return s
        return shs[-1] if shs and t >= shs[-1]["start"] else None

    def video_path_for(self, clip_id):
        return self.store.chosen_path(clip_id) if self.store else None

    def keyframe_path_for(self, clip_id):
        if not self.img_store:
            return None
        return self.img_store.chosen_path(f"clip:{clip_id}:start")

    def fill_storyboard(self):
        shs = self.shots()
        self.sbtable.setRowCount(len(shs))
        have = 0
        for r, s in enumerate(shs):
            cid = s["clip_id"]
            v = self.store.chosen_video(cid) if self.store else None
            c = self.store.clip(cid) if self.store else None
            if v:
                have += 1
            st = (c or {}).get("status", "pending")
            vals = [
                s["shot_id"], cid, f"{s['start']:.2f}–{s['end']:.2f}",
                f"{s['source_in']:.2f}–{s['source_out']:.2f}",
                STATUS_PL.get(st, st) if v else "Wideo niegotowe",
                f"{v['duration_seconds']:.2f}s" if v else "—",
                s.get("description_pl") or "",
            ]
            for col, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if col == 4:
                    it.setForeground(QColor(STATUS_COLOR.get(st, "#ef6c00") if v else "#ef6c00"))
                self.sbtable.setItem(r, col, it)
        uniq = len({s["clip_id"] for s in shs})
        self.sb_info.setText(f"{len(shs)} ujęć, {uniq} unikalnych klipów · ujęcia z gotowym wideo: {have}/{len(shs)} (podgląd przed P6)")

    def _sb_clicked(self, r, _c):
        shs = self.shots()
        if 0 <= r < len(shs):
            self.main.player.setPosition(int(round(shs[r]["start"] * 1000)))

    def open_storyboard_player(self):
        if self.sb_dialog is None:
            self.sb_dialog = VideoStoryboardPlayer(self)
        self.sb_dialog.cur_shot_id = None
        self.sb_dialog.show()
        self.sb_dialog.on_pos(self.main.player.position())
        self.main.player.play()

    # ------------------------------------------------------------ worker process
    def running(self):
        return self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning

    def start_run(self, clips=None, retry_failed=False, only_accepted_frames=False, force=False, override_extra=None):
        if self.running():
            QMessageBox.information(self, "Kolejka wideo", "Generowanie wideo już trwa.")
            return
        if hasattr(self.main, "images_tab") and self.main.images_tab.running():
            QMessageBox.warning(self, "Wyłączność GPU", "Trwa generowanie obrazów (P4). Poczekaj na zakończenie — obrazy i wideo nie mogą pracować jednocześnie na GPU.")
            return
        pdir = self.project_dir()
        if not pdir or not self.exp:
            return
        if hasattr(self.main, "director_tab"):
            try:
                self.main.director_tab.unload()  # Qwen (P3) nigdy nie dzieli GPU z wideo
            except Exception:  # noqa: BLE001
                pass
        ov = self.current_overrides()
        if override_extra:
            ov.update(override_extra)
        profile = ov.pop("profile", None) or self.profile_combo.currentData()
        args = [
            "-m", "src.videogen.runner", "--parent-pipe",
            "--project", str(pdir), "--version", Path(self.exp["dir"]).name,
            "--profile", profile, "--custom-json", json.dumps(ov),
        ]
        if clips:
            args += ["--clips", ",".join(clips)]
        if retry_failed:
            args.append("--retry-failed")
        if only_accepted_frames:
            args.append("--only-accepted-frames")
        if force:
            args.append("--force")

        from src import logging_hub as LH
        from src.process_utils import configure_qprocess
        p = QProcess(self)
        exe = configure_qprocess(
            p,
            paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe",
            args,
            log_module="videogen",
        )
        p.readyReadStandardOutput.connect(self._read)
        def _read_err():
            txt = bytes(p.readAllStandardError()).decode("utf-8", "replace")
            if txt.strip():
                self.qlog.appendPlainText(txt[-2000:])
                for ln in txt.splitlines():
                    if ln.strip():
                        LH.log("videogen", "WARNING", ln)
        p.readyReadStandardError.connect(_read_err)
        p.finished.connect(self._finished)
        self.events = []
        self.stats = {"started": time.monotonic(), "done": 0, "energy_j": 0.0}
        p.start(exe, args)
        self.proc = p
        self.qlog.appendPlainText("start: " + " ".join(args))
        self.sub.setCurrentIndex(2)  # Kolejka

    def send(self, cmd):
        if self.running():
            self.proc.write((cmd + "\n").encode())
            self.qlog.appendPlainText(f"→ {cmd}")

    def resume(self):
        if self.running():
            self.send("resume")
        else:
            self.start_run()

    def _read(self):
        buf = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        for line in buf.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                self.qlog.appendPlainText(line[:300])
                continue
            self.events.append(e)
            ev = e.get("event")
            if ev == "preview":
                pm = QPixmap(e["path"])
                if not pm.isNull():
                    self.live.setPixmap(pm.scaled(self.live.size(), Qt.AspectRatioMode.KeepAspectRatio))
            elif ev == "clip_start":
                self.stats.update({
                    "index": e.get("index"), "total": e.get("total"), "clip_id": e.get("clip_id"),
                    "avg_s": e.get("avg_seconds"), "eta_s": e.get("eta_seconds"),
                    "step": None, "max_steps": None, "stage": "loading",
                })
                self.step_bar.setValue(0)
            elif ev == "progress":
                if e.get("stage"):
                    self.stats["stage"] = e["stage"]
                if e.get("max_steps"):
                    self.stats["step"] = e.get("step")
                    self.stats["max_steps"] = e.get("max_steps")
                    self.step_bar.setMaximum(int(e["max_steps"]))
                    self.step_bar.setValue(int(e.get("step") or 0))
                if e.get("telemetry"):
                    self.stats["tel"] = e["telemetry"]
            elif ev == "clip_done":
                self.stats["done"] = self.stats.get("done", 0) + 1
                self.stats["last_s"] = e.get("seconds")
                self.stats["avg_s"] = e.get("avg_seconds")
                self.stats["eta_s"] = e.get("eta_seconds")
                self.qlog.appendPlainText(f"{e['clip_id']}: {e['version_id']} ({e['seconds']} s) [{e.get('status')}]")
            elif ev in ("clip_error", "fatal", "skip", "cancelled", "paused", "resumed", "oom_recovery", "oom_suggestion", "vram_released", "finished", "log", "server_ready"):
                self.qlog.appendPlainText(json.dumps({k: v for k, v in e.items() if k not in ("trace", "t")}, ensure_ascii=False)[:400])
        self._update_stats()

    def _update_stats(self):
        s = self.stats
        tel = s.get("tel") or {}
        gb = lambda b: f"{b / 2**30:.1f} GiB" if b else "—"
        el = time.monotonic() - s["started"] if s.get("started") else 0
        stg = STAGE_PL.get(s.get("stage", ""), s.get("stage") or "—")
        step_txt = f"{s['step']}/{s['max_steps']}" if s.get("max_steps") else "—"
        eta = f"{int(s['eta_s'] // 60)}m {int(s['eta_s'] % 60)}s" if s.get("eta_s") else "—"
        pw = tel.get("power_w")
        est_wh = (pw * el / 3600.0) if pw else None
        self.qstats.setText(
            f"<b>Klip {s.get('index') or 0}/{s.get('total') or '—'}: {s.get('clip_id') or '—'}</b><br>"
            f"Etap: {stg} · Krok: {step_txt}<br>"
            f"Czas: {int(el // 60)}:{int(el % 60):02d} · Średnio: {s.get('avg_s') or '—'} s · ETA: {eta}<br>"
            f"GPU: {tel.get('gpu_util', '—')}% · Temp: {tel.get('temp_c', '—')} °C · Moc: {pw or '—'} W<br>"
            f"VRAM: {gb(tel.get('vram_used'))} · RAM: {gb(tel.get('ram_used'))} · "
            f"Energia (szac.): {f'{est_wh:.2f} Wh' if est_wh is not None else '—'}"
        )

    def _finished(self, code, _status):
        self.qlog.appendPlainText(f"proces wideo zakończony (kod {code})")
        self.refresh(keep=True)
        # 1.0.13: Automatically run P5.5 Lip-Sync queue in Advanced mode after P5 completes cleanly
        if code == 0 and not any(e.get("event") == "cancelled" for e in getattr(self, "events", [])):
            self.start_lipsync_run(auto_after_p5=True)

    def start_lipsync_run(self, clips=None, auto_after_p5=False):
        """1.0.13: Run P5.5 MuseTalk Lip-Sync queue from Advanced VideoTab (never parallel with LTX)."""
        if self.running() or getattr(self, "_ls_thread", None) is not None:
            if not auto_after_p5:
                QMessageBox.information(self, "Lip-Sync (P5.5)", "Kolejka GPU już pracuje.")
            return
        pdir = self.project_dir()
        audio = getattr(self.main, "current_file", None)
        if not pdir or not audio:
            return
        from PySide6.QtCore import QThread, Signal
        from src.production.orchestrator import Orchestrator

        orch = Orchestrator(pdir, audio)
        pending = orch.check_pending_lipsync()
        if auto_after_p5 and not pending:
            return
        self.cplayer.stop()
        self.cplayer.setSource(QUrl())

        class _LSWorker(QThread):
            msg = Signal(str)
            done = Signal(dict)
            err = Signal(str)

            def run(self_w):
                try:
                    orch.on_event = lambda ev: self_w.msg.emit(ev.get("label_pl") or "")
                    res = orch.run_lipsync(clips=clips, force=not auto_after_p5 and bool(clips))
                    self_w.done.emit(res)
                except Exception as exc:  # noqa: BLE001
                    self_w.err.emit(str(exc))

        th = _LSWorker(self)
        th.msg.connect(lambda m: (self.qlog.appendPlainText(f"[P5.5] {m}") if m else None))

        def _ls_done(res):
            self._ls_thread = None
            self.qlog.appendPlainText(f"[P5.5] Lip-Sync zakończony: zsynchronizowano {res.get('processed', 0)} klipów.")
            self.refresh(keep=True)

        def _ls_err(msg):
            self._ls_thread = None
            self.qlog.appendPlainText(f"[P5.5] Błąd Lip-Sync: {msg}")
            self.refresh(keep=True)
            if not auto_after_p5:
                QMessageBox.warning(self, "Lip-Sync (P5.5)", msg)

        th.done.connect(_ls_done)
        th.err.connect(_ls_err)
        self._ls_thread = th
        self.qlog.appendPlainText("[P5.5] Start kolejki MuseTalk 1.5…")
        th.start()

    def _poll(self):
        if not self.isVisible() or not self.store:
            return
        if self.running():
            self.store.reload()
            self.fill_queue()

    def shutdown(self, wait_ms=15000):
        if self.sb_dialog is not None:
            self.sb_dialog.close()
        self.cplayer.stop()
        if self.running():
            self.send("cancel")
            self.proc.closeWriteChannel()
            if not self.proc.waitForFinished(wait_ms):
                self.proc.kill()
                self.proc.waitForFinished(3000)
