"""Zakładka „Obrazy” (P4): modele, referencje postaci / świata, storyboard
graficzny z pokazem zsynchronizowanym z muzyką, kolejka generowania.

GUI (.venv310) nie ładuje modeli ani Pillow: generowanie robi proces
roboczy ``src.imagegen.runner`` w środowisku ``environments/comfyui``
(QProcess, zdarzenia JSON w stdout). Pliki ``assets/image_assets.json`` i
``assets/image_queue.json`` są wspólnym stanem (blokada międzyprocesowa).
"""
import json
import time
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer, QSize
from PySide6.QtGui import QPixmap, QIcon, QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QGridLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QPushButton, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout,
                               QWidget, QScrollArea, QSpinBox)

from src import paths
from src.imagegen import assets as A
from src.imagegen import models as M
from src.imagegen import plan as P

STATUS_PL = {"missing": "brak", "queued": "w kolejce", "generating": "generowanie", "generated": "wygenerowany",
             "failed": "błąd", "stale": "nieaktualny", "accepted": "zaakceptowany", "pending": "oczekuje", "running": "trwa",
             "done": "gotowy", "blocked": "zablokowany zależnością"}
STATUS_COLOR = {"accepted": "#2e7d32", "generated": "#1565c0", "failed": "#c62828", "stale": "#ef6c00", "generating": "#6a1b9a",
                "missing": "#616161", "blocked": "#8d6e63", "done": "#1565c0"}
THUMB = 150


def _pix(path, w=THUMB, h=THUMB):
    pm = QPixmap(str(path)) if path and Path(path).exists() else QPixmap()
    if pm.isNull():
        pm = QPixmap(w, h)
        pm.fill(QColor("#2b2b2b"))
        return pm
    return pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


class Preview(QDialog):
    """Pełny podgląd obrazu z metadanymi."""

    def __init__(self, parent, path, info=""):
        super().__init__(parent)
        self.setWindowTitle(Path(path).name if path else "Podgląd")
        lay = QVBoxLayout(self)
        lab = QLabel()
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        scr = self.screen().availableGeometry() if self.screen() else None
        mw, mh = (int(scr.width() * 0.8), int(scr.height() * 0.75)) if scr else (1400, 800)
        lab.setPixmap(_pix(path, mw, mh))
        lay.addWidget(lab, 1)
        if info:
            t = QPlainTextEdit(info)
            t.setReadOnly(True)
            t.setMaximumHeight(160)
            lay.addWidget(t)
        self.resize(min(mw + 40, 1600), min(mh + 220, 1000))


class SlideShow(QDialog):
    """Pokaz storyboardu: obraz ujęcia aktualnego wg pozycji odtwarzacza (rzeczywiste czasy ujęć)."""

    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.setWindowTitle("Pokaz storyboardu — podgląd teledysku bez animacji")
        self.setStyleSheet("background:#000;color:#ddd")
        lay = QVBoxLayout(self)
        self.img = QLabel()
        self.img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img.setMinimumSize(640, 360)
        lay.addWidget(self.img, 1)
        self.cap = QLabel()
        lay.addWidget(self.cap)
        self.cur = None
        self.cache = {}
        tab.main.player.positionChanged.connect(self.on_pos)
        self.resize(1280, 800)
        self.shown_log = []

    def on_pos(self, ms):
        if not self.isVisible():
            return
        t = ms / 1000.0
        shot = self.tab.shot_at(t)
        if shot is None or shot["shot_id"] == self.cur:
            return
        self.cur = shot["shot_id"]
        path = self.tab.keyframe_path(shot["clip_id"])
        key = (str(path), self.img.width(), self.img.height())
        if key not in self.cache:
            self.cache[key] = _pix(path, max(320, self.img.width()), max(180, self.img.height()))
        self.img.setPixmap(self.cache[key])
        self.cap.setText(f"{shot['shot_id']} · {shot['clip_id']} · {shot['start']:.2f}–{shot['end']:.2f} s · "
                         f"{shot.get('description_pl') or ''}")
        self.shown_log.append({"shot": shot["shot_id"], "player_s": round(t, 3), "shot_start": shot["start"]})

    def closeEvent(self, e):
        try:
            self.tab.main.player.positionChanged.disconnect(self.on_pos)
        except (RuntimeError, TypeError):
            pass
        super().closeEvent(e)


class RefPanel(QWidget):
    """Postacie albo lokalizacje/rekwizyty: lista elementów Visual Bible, galeria widoków, wersje."""

    def __init__(self, tab, kinds):
        super().__init__()
        self.tab, self.kinds = tab, kinds
        lay = QHBoxLayout(self)
        sp = QSplitter()
        lay.addWidget(sp)
        left = QWidget()
        ll = QVBoxLayout(left)
        self.items = QListWidget()
        self.items.currentRowChanged.connect(lambda _: self.show_item())
        ll.addWidget(self.items, 1)
        self.card = QTextEdit()
        self.card.setReadOnly(True)
        ll.addWidget(self.card, 1)
        sp.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        self.views = QListWidget()
        self.views.setViewMode(QListWidget.ViewMode.IconMode)
        self.views.setIconSize(QSize(THUMB, THUMB))
        self.views.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.views.setMinimumHeight(THUMB + 60)
        self.views.currentRowChanged.connect(lambda _: self.show_slot())
        self.views.itemDoubleClicked.connect(lambda it: self.tab.preview_slot(it.data(Qt.ItemDataRole.UserRole)))
        rl.addWidget(QLabel("Widoki (podwójne kliknięcie: pełny podgląd)"))
        rl.addWidget(self.views)
        rl.addWidget(QLabel("Wersje wybranego widoku (kliknij, aby wybrać jako główną)"))
        self.versions = QListWidget()
        self.versions.setViewMode(QListWidget.ViewMode.IconMode)
        self.versions.setIconSize(QSize(THUMB, THUMB))
        self.versions.setMinimumHeight(THUMB + 60)
        self.versions.itemClicked.connect(self.choose_version)
        self.versions.itemDoubleClicked.connect(lambda it: self.tab.preview_image(it.data(Qt.ItemDataRole.UserRole)))
        rl.addWidget(self.versions)
        self.prompt = QPlainTextEdit()
        self.prompt.setMaximumHeight(110)
        rl.addWidget(self.prompt)
        self.qc = QLabel()
        self.qc.setWordWrap(True)
        rl.addWidget(self.qc)
        row = QHBoxLayout()
        for text, fn in (("Generuj ten widok", self.gen_slot), ("Generuj kolejne widoki", self.gen_views),
                         ("Zapisz prompt", self.save_prompt), ("Wczytaj własny obraz…", self.import_img),
                         ("Akceptuj", lambda: self.accept(True)), ("Cofnij akceptację", lambda: self.accept(False)),
                         ("Zablokuj", lambda: self.lock(True)), ("Odblokuj", lambda: self.lock(False))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        rl.addLayout(row)
        sp.addWidget(right)
        sp.setSizes([360, 900])
        self._ids = []

    def fill(self):
        cur = self.items.currentRow()
        self.items.clear()
        self._ids = []
        exp, used = self.tab.exp, self.tab.used
        if not exp:
            return
        b = exp["bible"]
        groups = {"char": b.get("characters") or [], "loc": b.get("locations") or [], "prop": b.get("props") or []}
        for kind in self.kinds:
            for it in groups[kind]:
                u = used.get(kind, {}).get(it["id"]) or []
                name = it.get("name_pl") or it["id"]
                txt = f"{it['id']} — {name}" + ("" if u else "  (nieużywany w klipach — bez referencji)")
                li = QListWidgetItem(txt)
                if not u:
                    li.setForeground(QColor("#888"))
                self.items.addItem(li)
                self._ids.append((kind, it))
        if self._ids:
            self.items.setCurrentRow(max(0, min(cur, len(self._ids) - 1)))

    def cur_item(self):
        r = self.items.currentRow()
        return self._ids[r] if 0 <= r < len(self._ids) else (None, None)

    def show_item(self):
        kind, it = self.cur_item()
        prev = self.cur_slot()  # 1.0.19: an automatic refresh keeps the selected view
        self.views.clear()
        if not it:
            return
        u = self.tab.used.get(kind, {}).get(it["id"]) or []
        skip = {"reference_prompt_en"}
        rows = "".join(f"<tr><td><b>{k}</b></td><td>{v if not isinstance(v, list) else ', '.join(map(str, v))}</td></tr>"
                       for k, v in it.items() if k not in skip)
        pres = ""
        if kind == "char":
            from src.director.clipcheck import PRESENCE_PL
            pres = "<br>".join(f"{x['clip']}: {PRESENCE_PL.get(x['presence'], x['presence'])}"
                               f"{'' if x.get('face_visible') else ' (twarz niewidoczna)'}" for x in u)
        self.card.setHtml(f"<table>{rows}</table><p><b>Klipy:</b> {', '.join(x['clip'] for x in u) or '—'}</p><p>{pres}</p>")
        st = self.tab.store
        for view, spec in P.VIEWS[kind].items():
            key = f"{kind}:{it['id']}:{view}"
            s = st.slot(key) if st else None
            im = st.chosen_image(key) if st else None
            status = (s or {}).get("status", "missing")
            flags = (" 🔒" if (s or {}).get("locked") else "") + (" ✓" if (s or {}).get("accepted") else "")
            li = QListWidgetItem(QIcon(_pix(st.abs(im["thumbnail"]) if im else None)),
                                 f"{spec['pl']}{' (opcj.)' if spec.get('optional') else ''}\n{STATUS_PL.get(status, status)}{flags}")
            li.setData(Qt.ItemDataRole.UserRole, key)
            li.setForeground(QColor(STATUS_COLOR.get(status, "#ddd")))
            self.views.addItem(li)
        keys = [self.views.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.views.count())]
        self.views.setCurrentRow(keys.index(prev) if prev in keys else 0)

    def cur_slot(self):
        it = self.views.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def show_slot(self):
        self.versions.clear()
        key = self.cur_slot()
        st = self.tab.store
        if not key or not st:
            return
        st.reload()  # 1.0.19: the index may have been written by the simple view's worker since the last refresh
        s = st.slot(key) or {}
        job = (self.tab.queue_jobs() or {}).get(key) or {}
        self.prompt.setPlainText(s.get("prompt_override") or job.get("prompt") or "")
        for iid in s.get("versions") or []:
            im = st.data["images"][iid]
            mark = "★ " if s.get("chosen") == iid else ""
            q = im.get("qc") or {}
            li = QListWidgetItem(QIcon(_pix(st.abs(im["thumbnail"]))), f"{mark}{iid}\nQC {q.get('score', '–')}")
            li.setData(Qt.ItemDataRole.UserRole, iid)
            self.versions.addItem(li)
        im = st.chosen_image(key)
        if im:
            q = im.get("qc") or {}
            refs = ", ".join(r["slot"] for r in im.get("references") or []) or "—"
            self.qc.setText(f"<b>{im['id']}</b> · {im.get('model')} · {im.get('precision')} · {im['width']}×{im['height']} · "
                            f"seed {im.get('seed')} · {im.get('generation_seconds')} s · referencje: {refs}<br>"
                            f"QC: {'OK' if q.get('pass', True) else 'ODRZUCONY'} wynik {q.get('score', '–')} "
                            f"{'; '.join(q.get('notes_pl') or [])}" + (f"<br><b>Nieaktualny:</b> {s.get('stale_reason_pl')}"
                                                                        if s.get("status") == "stale" else "")
                            + ("<br><b>Uwaga:</b> scenariusz zmienił opis tego elementu — obraz zachowany, bo jest "
                               "zaakceptowany/zablokowany." if s.get("scenario_changed") else ""))
        else:
            self.qc.setText(s.get("blocked_pl") or "Brak obrazu.")

    def choose_version(self, it):
        key = self.cur_slot()
        try:
            with self.tab.store.transaction():
                self.tab.store.choose(key, it.data(Qt.ItemDataRole.UserRole))
        except PermissionError as e:
            QMessageBox.warning(self, "Zablokowany", str(e))
        self.tab.refresh(keep=True)

    def gen_slot(self):
        if self.cur_slot():
            self.tab.start_run(slots=[self.cur_slot()], force=True, variants=self.tab.variants.value())

    def gen_views(self):
        kind, it = self.cur_item()
        if not it:
            return
        jobs = self.tab.queue_jobs() or {}
        keys = [k for k in jobs if k.startswith(f"{kind}:{it['id']}:")]
        self.tab.start_run(slots=keys or [f"{kind}:{it['id']}:master"])

    def save_prompt(self):
        key = self.cur_slot()
        if key:
            with self.tab.store.transaction():
                self.tab.store.ensure_slot(key, prompt_override=self.prompt.toPlainText().strip() or None)
            self.tab.main.log(f"Obrazy: zapisano prompt {key}")

    def import_img(self):
        key = self.cur_slot()
        if not key:
            return
        f, _ = QFileDialog.getOpenFileName(self, "Wczytaj obraz", "", "Obrazy (*.png *.jpg *.jpeg *.webp)")
        if f:
            self.tab.store.import_image(key, f, choose=True)
            self.tab.refresh(keep=True)

    def accept(self, v):
        key = self.cur_slot()
        if not key or not self.tab.store:
            return
        self.tab.store.reload()  # 1.0.19: a stale copy of the index made "Akceptuj" a silent no-op
        if not self.tab.store.chosen_image(key):
            QMessageBox.information(self, "Akceptacja", "Ten widok nie ma jeszcze obrazu — nie można go zaakceptować.")
            return
        self.tab.store.set_accepted(key, v)
        self.tab.refresh(keep=True)

    def lock(self, v):
        key = self.cur_slot()
        if key and self.tab.store:
            self.tab.store.reload()
        if key and self.tab.store and self.tab.store.chosen_image(key):
            self.tab.store.set_locked(key, v)
            self.tab.refresh(keep=True)


class ImagesTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.store = None
        self.exp = None
        self.used = {}
        self.proc = None
        self.events = []
        self.stats = {}
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.src = QLabel("Brak projektu")
        top.addWidget(self.src, 1)
        top.addWidget(QLabel("Tryb"))
        self.mode = QComboBox()
        self.mode.addItem("Ręczny (akceptacja referencji)", "manual")
        self.mode.addItem("Automatyczny", "auto")
        top.addWidget(self.mode)
        top.addWidget(QLabel("Warianty referencji"))
        self.variants = QSpinBox()
        self.variants.setRange(1, 6)
        self.variants.setValue(3)
        top.addWidget(self.variants)
        top.addWidget(QLabel("Tekst→obraz"))
        self.t2i = QComboBox()
        top.addWidget(self.t2i)
        top.addWidget(QLabel("Z referencjami"))
        self.edit = QComboBox()
        top.addWidget(self.edit)
        self.end_frames = QCheckBox("Klatki końcowe")
        top.addWidget(self.end_frames)
        rb = QPushButton("Odśwież")
        rb.clicked.connect(lambda: self.refresh())
        top.addWidget(rb)
        lay.addLayout(top)
        self.sub = QTabWidget()
        lay.addWidget(self.sub, 1)
        self._build_models()
        self.chars = RefPanel(self, ["char"])
        self.sub.addTab(self.chars, "Postacie")
        self.world = RefPanel(self, ["loc", "prop"])
        self.sub.addTab(self.world, "Lokalizacje i rekwizyty")
        self._build_storyboard()
        self._build_queue()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(1000)
        self._fill_generators()

    # ------------------------------------------------------------ project
    def project_dir(self):
        return paths.project_dir(self.main.current) if getattr(self.main, "current", "") else None

    def audio_changed(self):
        self.store = None
        self.exp = None
        self.refresh()

    def refresh(self, keep=False):
        pdir = self.project_dir()
        if not pdir:
            self.src.setText("Wybierz plik audio z gotowym scenariuszem P3.")
            return
        try:
            st = json.loads((pdir / "director" / "work" / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        vdir = P.latest_version(pdir, (st.get("accepted") or {}).get("version"))
        if vdir is None:
            self.src.setText("Brak eksportu Reżysera — wyeksportuj scenariusz w zakładce „Reżyser”.")
            return
        if self.store is None or Path(self.store.pdir) != Path(pdir):
            self.store = A.AssetStore(pdir)
        else:
            self.store.reload()
        if self.exp is None or self.exp["dir"] != str(vdir) or not keep:
            self.exp = P.load_export(vdir)
            self.used = P.usage(self.exp)
        acc = (st.get("accepted") or {}).get("version")
        self.src.setText(f"Projekt {pdir.name} · scenariusz {vdir.name}{' (zaakceptowany)' if acc == vdir.name else ''} · "
                         f"{self.store.summary()['images']} obrazów")
        self.chars.fill()
        self.world.fill()
        self.fill_storyboard()
        self.fill_queue()

    def queue_jobs(self):
        if not self.store:
            return {}
        f = self.store.root / "image_queue.json"
        try:
            return json.loads(f.read_text(encoding="utf-8")).get("jobs") or {}
        except (OSError, ValueError):
            return {}

    def keyframe_path(self, clip_id):
        if not self.store:
            return None
        return self.store.chosen_path(f"clip:{clip_id}:start")

    def preview_slot(self, key):
        im = self.store.chosen_image(key) if self.store and key else None
        if im:
            self.preview_image(im["id"])

    def preview_image(self, iid):
        im = self.store.data["images"].get(iid)
        if im:
            info = json.dumps({k: im.get(k) for k in ("id", "slot", "model", "precision", "seed", "resolution", "generation_seconds",
                                                       "references", "qc", "prompt")}, ensure_ascii=False, indent=1, default=str)
            Preview(self, self.store.abs(im["path"]), info).exec()

    # ------------------------------------------------------------ models
    def _build_models(self):
        w = QWidget()
        l = QVBoxLayout(w)
        self.mtable = QTableWidget(0, 8)
        self.mtable.setHorizontalHeaderLabels(["Generator", "Status", "Rozmiar [GB]", "Precyzja", "Workflow", "Tryby", "VRAM szczyt [GB]",
                                               "Obraz 1280×720 [s]"])
        self.mtable.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.mtable.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        l.addWidget(self.mtable, 1)
        row = QHBoxLayout()
        for text, fn in (("Instaluj", self.install_model), ("Testuj (1 obraz)", self.test_model), ("Usuń", self.remove_model),
                         ("Benchmark (5 obrazów × 3 rozdzielczości)", self.bench_model)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        self.mstatus = QLabel()
        row.addWidget(self.mstatus, 1)
        l.addLayout(row)
        self.minfo = QLabel()
        self.minfo.setWordWrap(True)
        l.addWidget(self.minfo)
        self.sub.addTab(w, "Modele")
        self.fill_models()

    def _bench(self):
        f = paths.REPORTS / "p4_evidence" / "benchmark" / "benchmark.json"
        try:
            return {(r["config"], r.get("refs", 0)): r for r in json.loads(f.read_text(encoding="utf-8"))["results"]}
        except (OSError, ValueError, KeyError):
            return {}

    def fill_models(self):
        bench = self._bench()
        self.mtable.setRowCount(0)
        for gid in M.GENERATORS:
            st = M.generator_status(gid)
            b = bench.get((gid, 0)) or {}
            vals = [st["label"], "zainstalowany" if st["installed"] else "brak plików", f"{st['size_bytes'] / 1e9:.2f}", st["precision"],
                    st["workflow"], ", ".join(st["modes"]),
                    f"{b['vram_peak_above_baseline'] / 2**30:.1f}" if b.get("vram_peak_above_baseline") else "–",
                    f"{b['per_size']['1280x720']['mean_s']:.2f}" if b.get("per_size") else "–"]
            r = self.mtable.rowCount()
            self.mtable.insertRow(r)
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                it.setData(Qt.ItemDataRole.UserRole, gid)
                self.mtable.setItem(r, c, it)
        from src.imagegen import server
        self.minfo.setText(f"ComfyUI {server.comfy_version() or '—'} ({'zainstalowany' if server.installed() else 'brak'}) · "
                           f"modele: {M.COMFY_MODELS} ({M.disk_usage() / 1e9:.1f} GB) · serwer lokalny 127.0.0.1:{server.PORT}, "
                           f"uruchamiany tylko na czas generowania.")

    def _fill_generators(self):
        for combo, mode, default in ((self.t2i, "t2i", M.DEFAULT_T2I), (self.edit, "edit", M.DEFAULT_EDIT)):
            combo.clear()
            for gid, g in M.GENERATORS.items():
                if mode in g["modes"]:
                    combo.addItem(g["label"], gid)
            combo.setCurrentIndex(max(0, combo.findData(default)))

    def _sel_gen(self):
        it = self.mtable.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _proc(self, args, py=None, done=None, label=""):
        from src import logging_hub as LH
        from src.process_utils import configure_qprocess
        p = QProcess(self)
        exe = configure_qprocess(
            p,
            py or (paths.ROOT / ".venv310" / "Scripts" / "python.exe"),
            args,
            log_module="imagegen",
            merge_channels=True,
        )
        def show():
            lines = bytes(p.readAllStandardOutput()).decode("utf-8", "replace").strip().splitlines()
            for ln in lines:
                LH.log("imagegen", "INFO", ln)
            if lines:
                self.mstatus.setText(f"{label} {lines[-1][:160]}")
        p.readyReadStandardOutput.connect(show)
        p.finished.connect(lambda code, _s: (self.mstatus.setText(f"{label}: zakończono (kod {code})"), self.fill_models(),
                                             done and done(code)))
        p.start(exe, args)
        self._mproc = p

    def install_model(self):
        gid = self._sel_gen()
        if gid:
            self._proc(["-m", "src.imagegen.models", *M.GENERATORS[gid]["files"].values()], label=f"Instalacja {gid}")

    def remove_model(self):
        gid = self._sel_gen()
        if gid and QMessageBox.question(self, "Usuń model", f"Usunąć pliki {gid} (wspólne pliki zostają)?") == QMessageBox.StandardButton.Yes:
            self.mstatus.setText(f"Usunięto: {M.remove_generator(gid)}")
            self.fill_models()

    def test_model(self, n=1):
        gid = self._sel_gen()
        if gid:
            out = paths.TEMP / "p4" / "gui_model_test"
            refs = "" if "t2i" in M.GENERATORS[gid]["modes"] else "1"  # edit-only model: one reference image
            self._proc(["scripts/benchmark_images.py", "--out", str(out), "--configs", gid, "--n", str(n), "--edit-refs", refs],
                       py=paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe", label=f"Test {gid}")

    def bench_model(self):
        gid = self._sel_gen()
        if gid:
            self._proc(["scripts/benchmark_images.py", "--out", str(paths.REPORTS / "p4_evidence" / "benchmark"), "--configs", gid],
                       py=paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe", label=f"Benchmark {gid}")

    # ------------------------------------------------------------ storyboard
    def _build_storyboard(self):
        w = QWidget()
        l = QVBoxLayout(w)
        row = QHBoxLayout()
        b = QPushButton("▶ Pokaz storyboardu z muzyką")
        b.clicked.connect(self.slideshow)
        row.addWidget(b)
        b2 = QPushButton("Generuj klatki zaznaczonych ujęć")
        b2.clicked.connect(self.gen_selected_shots)
        row.addWidget(b2)
        self.sb_info = QLabel()
        row.addWidget(self.sb_info, 1)
        l.addLayout(row)
        self.sb = QTableWidget(0, 9)
        self.sb.setHorizontalHeaderLabels(["Miniatura", "SHOT_ID", "CLIP_ID", "Początek", "Koniec", "Długość", "Status", "Opis sceny",
                                           "Postacie i lokalizacja"])
        self.sb.setIconSize(QSize(192, 108))
        self.sb.verticalHeader().setDefaultSectionSize(112)
        self.sb.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sb.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.sb.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.sb.cellClicked.connect(self._sb_clicked)
        l.addWidget(self.sb, 1)
        self.sub.addTab(w, "Storyboard graficzny")
        self.slides = None

    def shots(self):
        return (self.exp or {}).get("storyboard", {}).get("shots") or []

    def shot_at(self, t):
        for s in self.shots():
            if s["start"] - 1e-6 <= t < s["end"]:
                return s
        return None

    def fill_storyboard(self):
        shots = self.shots()
        clips = {c["neutral"]["clip_id"]: c["neutral"] for c in (self.exp or {}).get("queue", {}).get("clips") or []}
        self.sb.setRowCount(len(shots))
        have = 0
        for r, s in enumerate(shots):
            key = f"clip:{s['clip_id']}:start"
            slot = self.store.slot(key) if self.store else None
            im = self.store.chosen_image(key) if self.store else None
            have += bool(im)
            it = QTableWidgetItem()
            it.setIcon(QIcon(_pix(self.store.abs(im["thumbnail"]) if im else None, 192, 108)))
            it.setData(Qt.ItemDataRole.UserRole, key)
            self.sb.setItem(r, 0, it)
            n = clips.get(s["clip_id"]) or {}
            status = (slot or {}).get("status", "missing")
            vals = [s["shot_id"], s["clip_id"], f"{s['start']:.2f} s", f"{s['end']:.2f} s", f"{s['end'] - s['start']:.2f} s",
                    STATUS_PL.get(status, status) + (" 🔒" if (slot or {}).get("locked") else ""),
                    s.get("description_pl") or n.get("description_pl") or "",
                    ", ".join(n.get("character_ids") or []) + (" @ " + n["location_id"] if n.get("location_id") else "")]
            for c, v in enumerate(vals, 1):
                x = QTableWidgetItem(v)
                if c == 6:
                    x.setForeground(QColor(STATUS_COLOR.get(status, "#ddd")))
                self.sb.setItem(r, c, x)
        uniq = len({s["clip_id"] for s in shots})
        self.sb_info.setText(f"{len(shots)} ujęć, {uniq} unikalnych klipów, ujęcia z obrazem: {have}/{len(shots)}")

    def _sb_clicked(self, r, c):
        shots = self.shots()
        if not 0 <= r < len(shots):
            return
        if c == 0:
            self.preview_slot(f"clip:{shots[r]['clip_id']}:start")
        else:
            self.main.player.setPosition(int(round(shots[r]["start"] * 1000)))

    def slideshow(self):
        if self.slides is None:
            self.slides = SlideShow(self)
        self.slides.cur = None
        self.slides.show()
        self.slides.on_pos(self.main.player.position())
        self.main.player.play()

    def gen_selected_shots(self):
        rows = sorted({i.row() for i in self.sb.selectedItems()})
        keys = list(dict.fromkeys(f"clip:{self.shots()[r]['clip_id']}:start" for r in rows))
        if keys:
            self.start_run(slots=keys, force=True)

    # ------------------------------------------------------------ queue
    def _build_queue(self):
        w = QWidget()
        l = QVBoxLayout(w)
        row = QHBoxLayout()
        for text, fn in (("Generuj wszystkie brakujące", lambda: self.start_run()),
                         ("Generuj zaznaczone", self.gen_selected_jobs), ("Ponów nieudane", lambda: self.start_run(retry_failed=True)),
                         ("Pauza", lambda: self.send("pause")), ("Wznów", self.resume), ("Anuluj", lambda: self.send("cancel")),
                         ("Priorytet +", lambda: self.bump(1)), ("Priorytet −", lambda: self.bump(-1))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        l.addLayout(row)
        mid = QHBoxLayout()
        self.qtable = QTableWidget(0, 7)
        self.qtable.setHorizontalHeaderLabels(["Slot", "Opis", "Generator", "Status", "Próby", "Priorytet", "Błąd / uwagi"])
        self.qtable.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.qtable.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.qtable.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        mid.addWidget(self.qtable, 3)
        side = QVBoxLayout()
        self.live = QLabel()
        self.live.setFixedSize(384, 216)
        self.live.setStyleSheet("background:#111")
        self.live.setAlignment(Qt.AlignmentFlag.AlignCenter)
        side.addWidget(QLabel("Podgląd generowania"))
        side.addWidget(self.live)
        self.qstats = QLabel("—")
        self.qstats.setWordWrap(True)
        side.addWidget(self.qstats)
        side.addStretch(1)
        mid.addLayout(side, 1)
        l.addLayout(mid, 1)
        self.qlog = QPlainTextEdit()
        self.qlog.setReadOnly(True)
        self.qlog.setMaximumHeight(140)
        l.addWidget(self.qlog)
        self.sub.addTab(w, "Kolejka generowania")

    def fill_queue(self):
        jobs = self.queue_jobs()
        self.qtable.setRowCount(len(jobs))
        for r, (k, j) in enumerate(jobs.items()):
            s = self.store.slot(k) if self.store else None
            st = j.get("status", "pending")
            if s and s.get("accepted"):
                st = "accepted"
            elif s and s.get("status") == "stale":
                st = "stale"
            vals = [k, j.get("label_pl", ""), j.get("generator", ""), STATUS_PL.get(st, st), str(j.get("attempts", 0)),
                    str(j.get("priority", 0)), (j.get("last_error") or "") + " ".join(j.get("notes_pl") or [])]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 3:
                    it.setForeground(QColor(STATUS_COLOR.get(st, "#ddd")))
                self.qtable.setItem(r, c, it)

    def gen_selected_jobs(self):
        rows = sorted({i.row() for i in self.qtable.selectedItems()})
        keys = [self.qtable.item(r, 0).text() for r in rows]
        if keys:
            self.start_run(slots=keys, force=True)

    def bump(self, d):
        if not self.store:
            return
        pf = self.store.root / "image_queue.priorities.json"
        try:
            pri = json.loads(pf.read_text(encoding="utf-8")) if pf.exists() else {}
        except ValueError:
            pri = {}
        for r in sorted({i.row() for i in self.qtable.selectedItems()}):
            k = self.qtable.item(r, 0).text()
            pri[k] = int(pri.get(k, 0)) + d
        pf.write_text(json.dumps(pri, indent=1), encoding="utf-8")
        q = self.store.root / "image_queue.json"
        try:
            data = json.loads(q.read_text(encoding="utf-8"))
            if not (self.proc and self.proc.state() != QProcess.ProcessState.NotRunning):
                for k, v in pri.items():
                    if k in data["jobs"]:
                        data["jobs"][k]["priority"] = v
                q.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        except (OSError, ValueError):
            pass
        self.fill_queue()

    def running(self):
        return self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning

    def start_run(self, slots=None, retry_failed=False, force=False, variants=None):
        if self.running():
            QMessageBox.information(self, "Kolejka", "Generowanie już trwa — poczekaj, wstrzymaj albo anuluj.")
            return
        if hasattr(self.main, "video_tab") and self.main.video_tab.running():
            QMessageBox.warning(self, "Wyłączność GPU", "Trwa generowanie wideo (P5). Obrazy i wideo nie mogą pracować jednocześnie na GPU.")
            return
        pdir = self.project_dir()
        if not pdir or not self.exp:
            return
        if hasattr(self.main, "director_tab"):
            try:
                self.main.director_tab.unload()  # Qwen (P3) and image generators never share VRAM
            except Exception:  # noqa: BLE001
                pass
        args = ["-m", "src.imagegen.runner", "--parent-pipe", "--project", str(pdir), "--version", Path(self.exp["dir"]).name,
                "--mode", self.mode.currentData(), "--t2i", self.t2i.currentData(), "--edit", self.edit.currentData()]
        if slots:
            args += ["--slots", ",".join(slots)]
        if retry_failed:
            args.append("--retry-failed")
        if force:
            args.append("--force")
        if variants or (self.mode.currentData() == "manual" and not slots):
            args += ["--variants", str(variants or self.variants.value())]
        if self.end_frames.isChecked():
            args.append("--end-frames")
        from src import logging_hub as LH
        from src.process_utils import configure_qprocess
        p = QProcess(self)
        exe = configure_qprocess(
            p,
            paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe",
            args,
            log_module="imagegen",
        )
        p.readyReadStandardOutput.connect(self._read)
        def _read_err():
            txt = bytes(p.readAllStandardError()).decode("utf-8", "replace")
            if txt.strip():
                self.qlog.appendPlainText(txt[-2000:])
                for ln in txt.splitlines():
                    if ln.strip():
                        LH.log("imagegen", "WARNING", ln)
        p.readyReadStandardError.connect(_read_err)
        p.finished.connect(self._finished)
        self.events = []
        self.stats = {"done": 0, "started": time.monotonic()}
        p.start(exe, args)
        self.proc = p
        self.qlog.appendPlainText("start: " + " ".join(args))
        self.sub.setCurrentIndex(self.sub.count() - 1)

    def send(self, cmd):
        if self.running():
            self.proc.write((cmd + "\n").encode())
            self.qlog.appendPlainText(f"→ {cmd}")

    def resume(self):
        if self.running():
            self.send("resume")
        else:
            self.start_run()  # continue the persistent queue: missing / stale images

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
            elif ev == "image":
                self.stats["done"] += 1
                self.stats["last_s"] = e.get("seconds")
                pm = QPixmap(e["path"])
                if not pm.isNull():
                    self.live.setPixmap(pm.scaled(self.live.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                self.qlog.appendPlainText(f"{e['slot']}: {e['image']} {e['seconds']} s QC {e.get('qc_score')} {e.get('qc_notes') or ''}")
            elif ev == "job":
                self.stats.update({k: e.get(k) for k in ("index", "total", "slot", "average_seconds", "eta_seconds", "telemetry")})
            elif ev == "step":
                self.stats["step"] = f"{e['value']}/{e['max']}"
            elif ev in ("error", "fatal", "blocked", "skip", "server", "cancelled", "paused", "resumed", "finished", "vram_release", "log"):
                self.qlog.appendPlainText(json.dumps({k: v for k, v in e.items() if k not in ("trace", "t")}, ensure_ascii=False)[:400])
        self._stats()

    def _stats(self):
        s = self.stats
        tel = s.get("telemetry") or {}
        gb = lambda b: f"{b / 2**30:.1f} GB" if b else "–"
        el = time.monotonic() - s["started"] if s.get("started") else 0
        self.qstats.setText(
            f"Czas: {int(el // 60)}:{int(el % 60):02d} · "
            f"obraz {(s.get('index') or 0) + 1}/{s.get('total') or '–'}: {s.get('slot') or '–'} krok {s.get('step') or '–'}<br>"
            f"Ostatni: {s.get('last_s') or '–'} s · średnio: {s.get('average_seconds') or '–'} s · ETA: {s.get('eta_seconds') or '–'} s<br>"
            f"Ukończone: {s.get('done', 0)} · VRAM: {gb(tel.get('vram_used'))} · RAM: {gb(tel.get('ram_used'))} · "
            f"GPU: {tel.get('power_w') and round(tel['power_w'])} W")

    def shutdown(self, wait_ms=15000):
        """Main window closing: cancel the runner (it stops its ComfyUI server and
        releases VRAM), then wait; kill only as a last resort."""
        if self.slides is not None:
            self.slides.close()
        if self.running():
            self.send("cancel")
            self.proc.closeWriteChannel()
            if not self.proc.waitForFinished(wait_ms):
                self.proc.kill()
                self.proc.waitForFinished(3000)

    def _finished(self, code, _status):
        self.qlog.appendPlainText(f"proces zakończony (kod {code})")
        self.refresh(keep=True)

    def _poll(self):
        if not self.isVisible() or not self.store:
            return
        if self.running():
            self.store.reload()
            self.fill_queue()
            return
        # 1.0.19: images made by another process (the simple view's storyboard worker) appear here too — before, this
        # tab kept its old copy of image_assets.json and showed „Brak obrazu.” for finished references
        try:
            mt = self.store.file.stat().st_mtime_ns
        except OSError:
            return
        if mt != getattr(self.store, "_mtime", None):
            self.refresh(keep=True)
