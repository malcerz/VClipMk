"""1.0.6 + 1.0.7: 'Bank klipów' tab (with Google Flow / ZIP / Takeout import,
drag-and-drop, Incoming/ watcher, batch accept/reject, metadata editor,
band gallery, library size stats, Flow Pack export) and Vocal Timeline widget.
"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.clipbank.flow_pack import export_band_flow_pack
from src.clipbank.importer import import_items, scan_incoming
from src.clipbank.store import ClipBank, ClipInUseError, ORIGINS, default_bank
from src.lyrics import vocal_timeline as VT

STATUS_PL = {"pending": "Oczekuje", "accepted": "Zaakceptowany", "rejected": "Odrzucony"}
ORIGIN_PL = {"Veo": "Veo (Flow)", "Omni": "Omni", "LTX": "LTX", "Wan": "Wan", "import": "Import własny"}


class VocalTimelineBar(QWidget):
    """Color-coded horizontal bar showing vocal activity states across the song."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.timeline: dict | None = None
        self.setMinimumHeight(28)
        self.setMaximumHeight(34)

    def set_timeline(self, tl: dict | None):
        self.timeline = tl
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#1F2937"))
        if not self.timeline or not self.timeline.get("regions"):
            p.setPen(QColor("#9CA3AF"))
            p.drawText(self.rect(), Qt.AlignCenter, "Brak mapy aktywności wokalnej (vocal_timeline.json)")
            return
        dur = max(0.1, float((self.timeline.get("summary") or {}).get("duration_seconds") or 1.0))
        for r in self.timeline["regions"]:
            x0 = int(round(w * float(r["start"]) / dur))
            x1 = max(x0 + 1, int(round(w * float(r["end"]) / dur)))
            col = QColor(VT.STATE_COLOR.get(r.get("state"), "#6B7280"))
            p.fillRect(x0, 2, x1 - x0, h - 4, col)
            if r.get("manual"):
                p.setPen(QColor("#FFFFFF"))
                p.drawRect(x0, 2, max(1, x1 - x0 - 1), h - 5)


class VocalTimelinePanel(QGroupBox):
    """Preview + manual correction controls for ``vocal_timeline.json`` (Simple UI)."""

    timeline_changed = Signal(dict)

    def __init__(self, parent=None):
        super().__init__("Aktywność wokalna (vocal_timeline.json)", parent)
        self.project_dir: Path | None = None
        self.timeline: dict | None = None

        lay = QVBoxLayout(self)
        self.summary_lbl = QLabel("Brak danych — uruchom analizę lub synchronizację tekstu.")
        self.summary_lbl.setWordWrap(True)
        lay.addWidget(self.summary_lbl)

        self.bar = VocalTimelineBar()
        lay.addWidget(self.bar)

        legend = QLabel(
            "Legenda: 🟦 Instrumentalny · 🟥 Śpiew · 🟧 Mowa · 🟪 Szept · 🟨 Niepewny · ⬜ Cisza"
        )
        legend.setStyleSheet("color: #9CA3AF; font-size: 11px;")
        lay.addWidget(legend)

        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Od (s):"))
        self.sp_start = QDoubleSpinBox()
        self.sp_start.setRange(0.0, 3600.0)
        self.sp_start.setDecimals(2)
        self.sp_start.setSingleStep(0.5)
        ctrl.addWidget(self.sp_start)

        ctrl.addWidget(QLabel("Do (s):"))
        self.sp_end = QDoubleSpinBox()
        self.sp_end.setRange(0.0, 3600.0)
        self.sp_end.setDecimals(2)
        self.sp_end.setSingleStep(0.5)
        self.sp_end.setValue(5.0)
        ctrl.addWidget(self.sp_end)

        ctrl.addWidget(QLabel("Stan:"))
        self.cb_state = QComboBox()
        for st in VT.STATES:
            self.cb_state.addItem(VT.STATE_PL[st], st)
        ctrl.addWidget(self.cb_state)

        self.btn_apply = QPushButton("Zastosuj korektę")
        self.btn_apply.clicked.connect(self._on_apply)
        ctrl.addWidget(self.btn_apply)

        self.btn_reset = QPushButton("Resetuj ręczne")
        self.btn_reset.clicked.connect(self._on_reset)
        ctrl.addWidget(self.btn_reset)
        ctrl.addStretch(1)
        lay.addLayout(ctrl)

    def load_project(self, project_dir: str | Path | None):
        self.project_dir = Path(project_dir) if project_dir else None
        if not self.project_dir or not (self.project_dir / "analysis.json").exists():
            self.timeline = None
            self.bar.set_timeline(None)
            self.summary_lbl.setText("Brak danych — uruchom analizę muzyki.")
            return
        try:
            tl = VT.load_or_build(self.project_dir)
            self._show(tl)
        except Exception as e:
            self.summary_lbl.setText(f"Nie udało się wczytać mapy wokalu: {e}")

    def _show(self, tl: dict):
        self.timeline = tl
        self.bar.set_timeline(tl)
        s = tl.get("summary") or {}
        dur = float(s.get("duration_seconds") or 0.0)
        self.sp_start.setMaximum(max(1.0, dur))
        self.sp_end.setMaximum(max(1.0, dur))
        sec = s.get("seconds_by_state") or {}
        off = tl.get("global_offset_seconds", 0.0)
        n_man = len(tl.get("manual_overrides") or [])
        self.summary_lbl.setText(
            f"Długość: {dur:.1f} s · Offset: {off:+.2f} s (1×) · "
            f"Instrumentalny: {sec.get('instrumental', 0):.1f} s · Śpiew: {sec.get('singing', 0):.1f} s · "
            f"Szept: {sec.get('whispered', 0):.1f} s · Mowa: {sec.get('spoken', 0):.1f} s · "
            f"Niepewny: {sec.get('uncertain', 0):.1f} s · Cisza: {sec.get('silence', 0):.1f} s"
            + (f" · Korekty ręczne: {n_man}" if n_man else "")
        )

    def _on_apply(self):
        if not self.project_dir:
            return
        a, b = self.sp_start.value(), self.sp_end.value()
        st = self.cb_state.currentData()
        if b <= a:
            QMessageBox.warning(self, "Korekta wokalu", "Koniec przedziału musi być większy od początku.")
            return
        try:
            tl = VT.apply_manual_override(self.project_dir, a, b, st)
            self._show(tl)
            self.timeline_changed.emit(tl)
        except Exception as e:
            QMessageBox.warning(self, "Błąd korekty", str(e))

    def _on_reset(self):
        if not self.project_dir:
            return
        try:
            tl = VT.clear_manual_overrides(self.project_dir)
            self._show(tl)
            self.timeline_changed.emit(tl)
        except Exception as e:
            QMessageBox.warning(self, "Błąd", str(e))


class _EditMetadataDialog(QDialog):
    def __init__(self, clip: dict, bands: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Edycja metadanych — {clip['clip_id']}")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.cb_band = QComboBox()
        for b in bands:
            self.cb_band.addItem(f"{b['name']} ({b['band_id']})", b["band_id"])
        idx = self.cb_band.findData(clip["band_id"])
        if idx >= 0:
            self.cb_band.setCurrentIndex(idx)
        form.addRow("Zespół:", self.cb_band)

        self.cb_venue = QComboBox()
        self.cb_venue.addItem("Koncert", "concert")
        self.cb_venue.addItem("Studio", "studio")
        self.cb_venue.setCurrentIndex(0 if clip["venue"] == "concert" else 1)
        form.addRow("Miejsce:", self.cb_venue)

        self.cb_framing = QComboBox()
        for f in ("full_band", "single_musician", "drums", "instrument_closeup", "hands",
                  "vocalist_silent", "backlit_silhouette", "stage_pov", "crowd_pov", "control_room", "gear_detail"):
            self.cb_framing.addItem(f, f)
        fi = self.cb_framing.findData(clip["framing"])
        if fi >= 0:
            self.cb_framing.setCurrentIndex(fi)
        form.addRow("Rodzaj ujęcia:", self.cb_framing)

        self.cb_origin = QComboBox()
        for o in ORIGINS:
            self.cb_origin.addItem(ORIGIN_PL.get(o, o), o)
        oi = self.cb_origin.findData(clip.get("origin") or "import")
        if oi >= 0:
            self.cb_origin.setCurrentIndex(oi)
        form.addRow("Pochodzenie:", self.cb_origin)

        self.ed_genre = QLineEdit(clip.get("genre") or "")
        form.addRow("Gatunek:", self.ed_genre)

        self.ed_instr = QLineEdit(", ".join(clip.get("instruments") or []))
        form.addRow("Instrumenty:", self.ed_instr)

        self.ed_model = QLineEdit(clip.get("model") or "")
        form.addRow("Model:", self.ed_model)

        self.sp_bpm = QDoubleSpinBox()
        self.sp_bpm.setRange(0.0, 300.0)
        self.sp_bpm.setDecimals(1)
        self.sp_bpm.setValue(float(clip["bpm"]) if clip.get("bpm") else 0.0)
        self.sp_bpm.setSpecialValueText("nieokreślony")
        form.addRow("BPM:", self.sp_bpm)

        self.ed_prompt = QTextEdit(clip.get("prompt") or "")
        self.ed_prompt.setMaximumHeight(90)
        form.addRow("Prompt:", self.ed_prompt)
        lay.addLayout(form)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> dict:
        return {
            "band_id": self.cb_band.currentData(),
            "venue": self.cb_venue.currentData(),
            "framing": self.cb_framing.currentData(),
            "origin": self.cb_origin.currentData(),
            "genre": self.ed_genre.text().strip(),
            "instruments": [x.strip() for x in self.ed_instr.text().split(",") if x.strip()],
            "model": self.ed_model.text().strip(),
            "bpm": self.sp_bpm.value() if self.sp_bpm.value() > 0 else None,
            "prompt": self.ed_prompt.toPlainText().strip(),
        }


class BandEditDialog(QDialog):
    """1.0.9: reference pictures of a band (shared by 16:9 and 9:16, kept globally in ClipBank).

    Every slot is optional — a production asks only for the references its missing shots need."""

    def __init__(self, bank: ClipBank, band_id: str, parent=None):
        super().__init__(parent)
        from src.clipbank import references as R
        self.R = R
        self.bank = bank
        self.band_id = band_id
        self.pending: dict[str, list[str]] = {}
        band = bank.get_band(band_id) or {}
        self.setWindowTitle(f"Edytuj zespół — {band.get('name') or band_id}")
        v = QVBoxLayout(self)
        v.addWidget(QLabel("Referencje zespołu są wspólne dla 16:9 i 9:16 i zapisywane globalnie w Banku klipów. "
                           "Żadna nie jest wymagana — uzupełnij te, których potrzebują brakujące ujęcia. "
                           "Wokaliści nie grają na instrumentach."))
        self.table = QTableWidget(len(R.SLOTS), 4)
        self.table.setHorizontalHeaderLabels(["Rola / miejsce", "Pliki", "", ""])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        for row, (slot, spec) in enumerate(R.SLOTS.items()):
            it = QTableWidgetItem(spec[0])
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(row, 0, it)
            pick = QPushButton("Wybierz…")
            pick.clicked.connect(lambda _=False, s=slot: self._pick(s))
            self.table.setCellWidget(row, 2, pick)
            clear = QPushButton("Wyczyść")
            clear.clicked.connect(lambda _=False, s=slot: self._set(s, []))
            self.table.setCellWidget(row, 3, clear)
        v.addWidget(self.table)
        h = QHBoxLayout()
        b_dir = QPushButton("Importuj katalog referencji…")
        b_dir.clicked.connect(lambda: self._import(QFileDialog.getExistingDirectory(self, "Katalog z referencjami zespołu")))
        h.addWidget(b_dir)
        b_zip = QPushButton("Importuj ZIP referencji…")
        b_zip.clicked.connect(lambda: self._import(QFileDialog.getOpenFileName(
            self, "ZIP z referencjami zespołu", "", "Archiwum ZIP (*.zip)")[0]))
        h.addWidget(b_zip)
        h.addStretch(1)
        v.addLayout(h)
        v.addWidget(self._a2v_box())
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        v.addWidget(self.lbl_status)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.resize(820, 760)
        self._show(band)
        self._a2v_show()

    # ------------------------------------------------------------------ 1.0.15 A2V start images
    def _a2v_box(self):
        from src.clipbank import a2v_images as AI
        box = QGroupBox("Obrazy startowe A2V (wokalista / wokalistka) — używane ponownie w kolejnych produkcjach")
        v = QVBoxLayout(box)
        self.a2v_table = QTableWidget(0, 6)
        self.a2v_table.setHorizontalHeaderLabels(["Wokal", "Miejsce", "Kadr", "Format", "Pochodzenie", "Zaakceptowany"])
        self.a2v_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.a2v_table.verticalHeader().setVisible(False)
        self.a2v_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.a2v_table.setSelectionMode(QTableWidget.SingleSelection)
        v.addWidget(self.a2v_table)
        h = QHBoxLayout()
        self.a2v_gender, self.a2v_venue, self.a2v_framing, self.a2v_origin = QComboBox(), QComboBox(), QComboBox(), QComboBox()
        for combo, values in ((self.a2v_gender, AI.GENDERS), (self.a2v_venue, AI.VENUES), (self.a2v_framing, AI.FRAMINGS),
                              (self.a2v_origin, {k: AI.ORIGINS[k] for k in ("google_flow", "import")})):
            for key, label in values.items():
                combo.addItem(label, key)
            h.addWidget(combo)
        for text, fn in (("Importuj obrazy…", self._a2v_import), ("Akceptuj / cofnij", self._a2v_toggle),
                         ("Usuń z listy", self._a2v_remove)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            h.addWidget(b)
        v.addLayout(h)
        return box

    def _a2v_show(self):
        from src.clipbank import a2v_images as AI
        rows = AI.entries(self.bank, self.band_id)
        self.a2v_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            vals = (AI.GENDERS.get(r["gender"], r["gender"]), AI.VENUES.get(r["venue"], r["venue"]),
                    AI.FRAMINGS.get(r["framing"], r["framing"]), r["aspect"], AI.ORIGINS.get(r["origin"], r["origin"]),
                    "tak" if r["accepted"] else "nie")
            for col, text in enumerate(vals):
                it = QTableWidgetItem(text)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                it.setData(Qt.UserRole, (r["sha256"], r["accepted"]))
                it.setToolTip(f"<img src='{r['path']}' width='240'>")
                self.a2v_table.setItem(i, col, it)

    def _a2v_current(self):
        it = self.a2v_table.item(self.a2v_table.currentRow(), 0)
        return it.data(Qt.UserRole) if it else None

    def _a2v_import(self):
        from src.clipbank import a2v_images as AI
        files, _ = QFileDialog.getOpenFileNames(self, "Obrazy startowe A2V", "", "Obrazy (*.png *.jpg *.jpeg *.webp *.bmp)")
        for f in files:
            try:
                AI.add(self.bank, self.band_id, f, venue=self.a2v_venue.currentData(),
                       framing=self.a2v_framing.currentData(), gender=self.a2v_gender.currentData(),
                       origin=self.a2v_origin.currentData())
            except (ValueError, OSError, KeyError) as e:
                QMessageBox.warning(self, "Obrazy startowe A2V", str(e))
        self._a2v_show()

    def _a2v_toggle(self):
        from src.clipbank import a2v_images as AI
        cur = self._a2v_current()
        if cur:
            AI.set_accepted(self.bank, self.band_id, cur[0], not cur[1])
            self._a2v_show()

    def _a2v_remove(self):
        from src.clipbank import a2v_images as AI
        cur = self._a2v_current()
        if cur and QMessageBox.question(self, "Obrazy startowe A2V", "Usunąć obraz z listy zespołu? Plik zostanie "
                                        "w katalogu zespołu.") == QMessageBox.Yes:
            AI.remove(self.bank, self.band_id, cur[0])
            self._a2v_show()

    def _current(self, band) -> dict[str, list[str]]:
        cur = {k: [str(self.bank.root / x) for x in val] for k, val in (band.get("references") or {}).items()}
        cur.update(self.pending)
        return cur

    def _show(self, band=None):
        band = band or self.bank.get_band(self.band_id) or {}
        cur = self._current(band)
        for row, slot in enumerate(self.R.SLOTS):
            files = cur.get(slot) or []
            mark = " (nowe)" if slot in self.pending else ""
            it = QTableWidgetItem((", ".join(Path(f).name for f in files) or "—") + mark)
            it.setToolTip("\n".join(files))
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(row, 1, it)
        st = self.R.status(band, root=self.bank.root)
        members = ", ".join(f"{m['name_pl'] or m['role']}{'' if m['has_reference'] else ' (bez zdjęcia)'}"
                            for m in st["members"]) or "brak"
        self.lbl_status.setText(f"<b>Skład zespołu w banku:</b> {members}<br>"
                                f"Scena koncertowa: {'jest' if st['venues'].get('concert') else 'brak'} · "
                                f"Studio: {'jest' if st['venues'].get('studio') else 'brak'}"
                                + ("<br><i>Zmiany zostaną zapisane po kliknięciu „Zapisz”.</i>" if self.pending else ""))

    def _set(self, slot, files):
        self.pending[slot] = list(files)
        self._show()

    def _pick(self, slot):
        multi = slot in self.R.MULTI_SLOTS
        flt = "Obrazy (*.png *.jpg *.jpeg *.webp *.bmp)"
        if multi:
            files, _ = QFileDialog.getOpenFileNames(self, self.R.SLOTS[slot][0], "", flt)
        else:
            f, _ = QFileDialog.getOpenFileName(self, self.R.SLOTS[slot][0], "", flt)
            files = [f] if f else []
        if files:
            self._set(slot, files)

    def _import(self, source):
        if not source:
            return
        try:
            found = self.R.scan_source(source)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Import referencji", str(e))
            return
        for slot, files in found["assignments"].items():
            self.pending[slot] = [str(f) for f in files]
        self._show()
        msg = "Rozpoznano: " + (", ".join(f"{self.R.SLOTS[k][0]} ({len(v)})" for k, v in found["assignments"].items())
                                or "nic")
        if found["unrecognized"]:
            msg += "\nNierozpoznane nazwy (przypisz ręcznie): " + ", ".join(found["unrecognized"][:12])
        QMessageBox.information(self, "Import referencji", msg)

    def _save(self):
        if self.pending:
            try:
                self.bank.set_band_references(self.band_id, self.pending)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Edytuj zespół", str(e))
                return
        self.accept()


class ClipBankTab(QWidget):
    """Dedicated 'Bank klipów' tab with Google Flow / ZIP / Takeout import,
    drag-and-drop, Incoming/ watcher, band gallery, batch accept/reject, metadata
    editing, library size stats, and Google Flow production pack export.
    """

    bank_changed = Signal()

    def __init__(self, bank: ClipBank | None = None, parent=None, auto_scan_incoming: bool = False):
        super().__init__(parent)
        self.bank = bank or default_bank()
        self._clips: list[dict] = []
        self._bands: list[dict] = []
        self.setAcceptDrops(True)

        lay = QVBoxLayout(self)

        # Header & primary actions
        top = QHBoxLayout()
        self.lbl_stats = QLabel("")
        top.addWidget(self.lbl_stats, 1)
        self.btn_new_band = QPushButton("Utwórz zespół")
        self.btn_new_band.clicked.connect(self._on_new_band)
        top.addWidget(self.btn_new_band)
        self.btn_edit_band = QPushButton("Edytuj zespół")
        self.btn_edit_band.setToolTip("Referencje muzyków, sceny i studia wybranego zespołu (import katalogu lub ZIP)")
        self.btn_edit_band.clicked.connect(self._on_edit_band)
        top.addWidget(self.btn_edit_band)
        self.btn_import_files = QPushButton("Importuj pliki / ZIP / JSON…")
        self.btn_import_files.clicked.connect(self._on_import_files)
        top.addWidget(self.btn_import_files)
        self.btn_import_dir = QPushButton("Importuj katalog…")
        self.btn_import_dir.clicked.connect(self._on_import_dir)
        top.addWidget(self.btn_import_dir)
        self.btn_scan_inc = QPushButton("Skanuj Incoming/")
        self.btn_scan_inc.setToolTip(f"Skanuj {self.bank.incoming_dir} bez usuwania plików źródłowych")
        self.btn_scan_inc.clicked.connect(lambda: self._scan_incoming(notify_empty=True))
        top.addWidget(self.btn_scan_inc)
        self.cb_watch_inc = QCheckBox("Monitoruj Incoming/")
        self.cb_watch_inc.toggled.connect(self._toggle_watcher)
        top.addWidget(self.cb_watch_inc)
        self.btn_export_flow = QPushButton("Eksportuj pakiet (Google Flow)…")
        self.btn_export_flow.clicked.connect(self._on_export_flow_pack)
        top.addWidget(self.btn_export_flow)
        lay.addLayout(top)

        # Band gallery (horizontal strip)
        gal_box = QGroupBox("Zespoły w banku (przeciągnij pliki MP4 / JSON / ZIP / katalog na okno, aby zaimportować)")
        gl = QVBoxLayout(gal_box)
        self.band_gallery = QListWidget()
        self.band_gallery.setFlow(QListWidget.LeftToRight)
        self.band_gallery.setMaximumHeight(68)
        self.band_gallery.itemClicked.connect(self._on_gallery_click)
        gl.addWidget(self.band_gallery)
        lay.addWidget(gal_box)

        # Filters row
        flt = QHBoxLayout()
        flt.addWidget(QLabel("Zespół:"))
        self.cb_band = QComboBox()
        self.cb_band.currentIndexChanged.connect(self._reload_table)
        flt.addWidget(self.cb_band)

        flt.addWidget(QLabel("Format:"))
        self.cb_aspect = QComboBox()
        self.cb_aspect.addItem("Wszystkie", None)
        self.cb_aspect.addItem("16:9", "16:9")
        self.cb_aspect.addItem("9:16", "9:16")
        self.cb_aspect.currentIndexChanged.connect(self._reload_table)
        flt.addWidget(self.cb_aspect)

        flt.addWidget(QLabel("Miejsce:"))
        self.cb_venue = QComboBox()
        self.cb_venue.addItem("Wszystkie", None)
        self.cb_venue.addItem("Koncert", "concert")
        self.cb_venue.addItem("Studio", "studio")
        self.cb_venue.currentIndexChanged.connect(self._reload_table)
        flt.addWidget(self.cb_venue)

        flt.addWidget(QLabel("Status:"))
        self.cb_status = QComboBox()
        self.cb_status.addItem("Wszystkie", None)
        self.cb_status.addItem("Oczekuje na akceptację", "pending")
        self.cb_status.addItem("Zaakceptowane", "accepted")
        self.cb_status.addItem("Odrzucone", "rejected")
        self.cb_status.currentIndexChanged.connect(self._reload_table)
        flt.addWidget(self.cb_status)

        flt.addWidget(QLabel("Pochodzenie:"))
        self.cb_origin = QComboBox()
        self.cb_origin.addItem("Wszystkie", None)
        for o in ORIGINS:
            self.cb_origin.addItem(ORIGIN_PL.get(o, o), o)
        self.cb_origin.currentIndexChanged.connect(self._reload_table)
        flt.addWidget(self.cb_origin)

        self.ed_genre = QLineEdit()
        self.ed_genre.setPlaceholderText("Gatunek…")
        self.ed_genre.setMaximumWidth(120)
        self.ed_genre.textChanged.connect(self._reload_table)
        flt.addWidget(self.ed_genre)

        self.ed_instr = QLineEdit()
        self.ed_instr.setPlaceholderText("Instrument…")
        self.ed_instr.setMaximumWidth(120)
        self.ed_instr.textChanged.connect(self._reload_table)
        flt.addWidget(self.ed_instr)

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Szukaj (prompt, ID)…")
        self.ed_search.textChanged.connect(self._reload_table)
        flt.addWidget(self.ed_search, 1)
        lay.addLayout(flt)

        # Main split: multi-select table + preview & actions
        mid = QHBoxLayout()
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels([
            "ID klipu", "Zespół", "Format", "Miejsce", "Kadr", "Pochodzenie", "Audio", "Długość", "Status", "Użycia"
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.itemSelectionChanged.connect(self._on_select)
        mid.addWidget(self.table, 3)

        prev_box = QGroupBox("Podgląd i zarządzanie")
        pv = QVBoxLayout(prev_box)
        self.lbl_thumb = QLabel("Wybierz klip")
        self.lbl_thumb.setAlignment(Qt.AlignCenter)
        self.lbl_thumb.setMinimumSize(280, 170)
        pv.addWidget(self.lbl_thumb)
        self.lbl_meta = QLabel("")
        self.lbl_meta.setWordWrap(True)
        pv.addWidget(self.lbl_meta, 1)

        act1 = QHBoxLayout()
        self.btn_open = QPushButton("Podgląd wideo")
        self.btn_open.clicked.connect(self._on_open_video)
        act1.addWidget(self.btn_open)
        self.btn_edit = QPushButton("Edytuj metadane…")
        self.btn_edit.clicked.connect(self._on_edit_meta)
        act1.addWidget(self.btn_edit)
        pv.addLayout(act1)

        act2 = QHBoxLayout()
        self.btn_accept = QPushButton("Akceptuj zaznaczone")
        self.btn_accept.clicked.connect(lambda: self._on_bulk_status("accepted"))
        act2.addWidget(self.btn_accept)
        self.btn_reject = QPushButton("Odrzuć zaznaczone")
        self.btn_reject.clicked.connect(lambda: self._on_bulk_status("rejected"))
        act2.addWidget(self.btn_reject)
        self.btn_delete = QPushButton("Usuń")
        self.btn_delete.clicked.connect(self._on_delete)
        act2.addWidget(self.btn_delete)
        pv.addLayout(act2)
        mid.addWidget(prev_box, 2)
        lay.addLayout(mid, 1)

        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(8000)
        self._watch_timer.timeout.connect(lambda: self._scan_incoming(notify_empty=False))

        self.refresh()
        if auto_scan_incoming:
            QTimer.singleShot(500, lambda: self._scan_incoming(notify_empty=False))

    # ------------------------------------------------------------------ drag & drop
    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        paths_in = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        if paths_in:
            self._run_import(paths_in)

    # ------------------------------------------------------------------ data & filters
    def refresh(self):
        st = self.bank.library_stats()
        self.lbl_stats.setText(
            f"<b>Bank klipów:</b> {self.bank.root} · Zespoły: {st['bands']} · "
            f"Klipy: {st['total_clips']} (zaakceptowane: {st['accepted']}, oczekujące: {st['pending']}, odrzucone: {st['rejected']}) · "
            f"16:9: {st['aspect_16_9']} / 9:16: {st['aspect_9_16']} · Rozmiar: {st['size_mb']:.1f} MB"
        )
        self._bands = self.bank.list_bands()

        cur_bid = self.cb_band.currentData()
        self.cb_band.blockSignals(True)
        self.cb_band.clear()
        self.cb_band.addItem("Wszystkie zespoły", None)
        self.band_gallery.clear()
        all_it = QListWidgetItem("Wszystkie zespoły")
        all_it.setData(Qt.UserRole, None)
        self.band_gallery.addItem(all_it)

        for b in self._bands:
            cnt = b.get("clip_counts") or {}
            label = f"{b['name']} (16:9: {cnt.get('16:9', 0)}, 9:16: {cnt.get('9:16', 0)})"
            self.cb_band.addItem(label, b["band_id"])
            git = QListWidgetItem(f"{b['name']}\n{b['genre'] or '—'} · {cnt.get('total', 0)} kl.")
            git.setData(Qt.UserRole, b["band_id"])
            self.band_gallery.addItem(git)

        if cur_bid:
            idx = self.cb_band.findData(cur_bid)
            if idx >= 0:
                self.cb_band.setCurrentIndex(idx)
        self.cb_band.blockSignals(False)
        self._reload_table()

    def _on_gallery_click(self, item: QListWidgetItem):
        bid = item.data(Qt.UserRole)
        idx = self.cb_band.findData(bid)
        if idx >= 0:
            self.cb_band.setCurrentIndex(idx)

    def _reload_table(self):
        self._clips = self.bank.list_clips(
            band_id=self.cb_band.currentData(),
            aspect=self.cb_aspect.currentData(),
            venue=self.cb_venue.currentData(),
            status=self.cb_status.currentData(),
            origin=self.cb_origin.currentData(),
            genre=self.ed_genre.text(),
            instrument=self.ed_instr.text(),
            search=self.ed_search.text(),
        )
        self.table.setRowCount(len(self._clips))
        for r, c in enumerate(self._clips):
            audio_lbl = "usunięte (kopia)" if c.get("has_original_audio") else "brak"
            vals = [
                c["clip_id"],
                c["band_id"],
                f"{c['aspect']} ({c['width']}×{c['height']})",
                "Koncert" if c["venue"] == "concert" else "Studio",
                c["framing"],
                ORIGIN_PL.get(c.get("origin"), c.get("origin") or "import"),
                audio_lbl,
                f"{c['duration_seconds']:.1f} s",
                STATUS_PL.get(c.get("status"), c.get("status") or ""),
                str(len(c.get("usage_history") or [])),
            ]
            for col, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(r, col, it)
        self._on_select()

    def _selected_clips(self) -> list[dict]:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()})
        return [self._clips[r] for r in rows if 0 <= r < len(self._clips)]

    def _selected_clip(self) -> dict | None:
        sel = self._selected_clips()
        return sel[0] if sel else None

    def _on_select(self):
        c = self._selected_clip()
        if not c:
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText("Wybierz klip")
            self.lbl_meta.setText("")
            return
        if c.get("thumb_path") and Path(c["thumb_path"]).exists():
            pm = QPixmap(c["thumb_path"]).scaled(280, 190, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.lbl_thumb.setPixmap(pm)
        else:
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText(f"{c['aspect']} · {c['width']}×{c['height']}")
        used = sorted({u["project_id"] for u in c.get("usage_history") or []})
        self.lbl_meta.setText(
            f"<b>{c['clip_id']}</b> ({c['band_id']}) · <b>{STATUS_PL.get(c.get('status'), c.get('status'))}</b><br>"
            f"Pochodzenie: {ORIGIN_PL.get(c.get('origin'), c.get('origin'))} · Model: {c['model'] or '—'}<br>"
            f"Wideo: {c['width']}×{c['height']} ({c['aspect']}) · {c['fps']} fps · {c.get('codec') or c['format']}<br>"
            f"Gatunek: {c['genre'] or '—'} · Instrumenty: {', '.join(c['instruments']) or '—'}<br>"
            f"BPM: {c['bpm'] or '—'} · ID zewn.: {c.get('external_id') or '—'}<br>"
            f"SHA-256: <code>{c['sha256'][:16]}…</code> · Użycia ({len(c.get('usage_history') or [])}): {', '.join(used) or 'brak'}<br>"
            f"<i>Prompt: {(c.get('prompt') or '—')[:180]}</i>"
        )

    # ------------------------------------------------------------------ actions
    def _on_new_band(self):
        name, ok = QInputDialog.getText(self, "Nowy zespół w Banku klipów", "Nazwa wirtualnego zespołu:")
        if not ok or not name.strip():
            return
        genre, _ = QInputDialog.getText(self, "Gatunek zespołu", "Gatunek muzyczny (opcjonalnie):")
        self.bank.create_band(name=name.strip(), genre=genre.strip())
        self.refresh()
        self.bank_changed.emit()

    def _on_edit_band(self):
        bid = self.cb_band.currentData()
        if not bid:
            bands = self.bank.list_bands()
            if len(bands) == 1:
                bid = bands[0]["band_id"]
            elif bands:
                names = [b["name"] for b in bands]
                name, ok = QInputDialog.getItem(self, "Edytuj zespół", "Zespół:", names, 0, False)
                if not ok:
                    return
                bid = bands[names.index(name)]["band_id"]
            else:
                QMessageBox.information(self, "Edytuj zespół", "Najpierw utwórz zespół.")
                return
        if BandEditDialog(self.bank, bid, self).exec() == QDialog.Accepted:
            self.refresh()
            self.bank_changed.emit()

    def _run_import(self, items: list[str]):
        bid = self.cb_band.currentData()
        rep = import_items(self.bank, items, band_id=bid)
        self.refresh()
        if rep["pending_ids"]:
            idx = self.cb_status.findData("pending")
            if idx >= 0:
                self.cb_status.setCurrentIndex(idx)
        self.bank_changed.emit()
        msg = (
            f"Zaimportowano (oczekujące na akceptację): {len(rep['imported'])}\n"
            f"Pominięto duplikaty (SHA-256): {len(rep['duplicates'])}\n"
            f"Pominięto niekompletne / nieobsługiwane: {len(rep['skipped_incomplete'])}\n"
            f"Błędy: {len(rep['errors'])}"
        )
        QMessageBox.information(self, "Import do Banku klipów", msg)

    def _on_import_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Importuj klipy / manifest JSON / ZIP / Takeout", "",
            "Obsługiwane (*.mp4 *.mov *.mkv *.webm *.json *.zip);;Wszystkie (*.*)",
        )
        if files:
            self._run_import(files)

    def _on_import_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Wybierz katalog z klipami i manifestami")
        if d:
            self._run_import([d])

    def _toggle_watcher(self, on: bool):
        if on:
            self._watch_timer.start()
        else:
            self._watch_timer.stop()

    def _scan_incoming(self, notify_empty: bool = False):
        rep = scan_incoming(self.bank, band_id=self.cb_band.currentData(), stability_wait_s=0.1)
        if rep["imported"]:
            self.refresh()
            idx = self.cb_status.findData("pending")
            if idx >= 0:
                self.cb_status.setCurrentIndex(idx)
            self.bank_changed.emit()
            QMessageBox.information(
                self, "Katalog Incoming/",
                f"Wykryto i zaimportowano {len(rep['imported'])} nowych klipów z Incoming/.\n"
                "Klipy oczekują na ręczną akceptację. Pliki źródłowe nie zostały usunięte.",
            )
        elif notify_empty:
            QMessageBox.information(
                self, "Katalog Incoming/",
                f"Brak nowych plików do zaimportowania w {self.bank.incoming_dir}\n"
                f"(duplikaty: {len(rep['duplicates'])}, niekompletne: {len(rep['skipped_incomplete'])}).",
            )

    def _on_export_flow_pack(self):
        bid = self.cb_band.currentData()
        if not bid:
            if not self._bands:
                QMessageBox.information(self, "Eksport zespołu", "Najpierw utwórz zespół w Banku klipów.")
                return
            labels = [f"{b['name']} ({b['band_id']})" for b in self._bands]
            chosen, ok = QInputDialog.getItem(self, "Eksport pakietu Google Flow", "Wybierz zespół:", labels, 0, False)
            if not ok:
                return
            bid = self._bands[labels.index(chosen)]["band_id"]
        try:
            res = export_band_flow_pack(self.bank, bid, create_zip=True)
            QMessageBox.information(
                self, "Pakiet Google Flow wyeksportowany",
                f"Zespół: {bid}\n"
                f"Folder: {res['export_dir']}\n"
                f"ZIP: {res['zip_path']}\n"
                f"Prompty instrumentalne (bez śpiewu): 16:9 ({res['prompts_16x9_count']}), 9:16 ({res['prompts_9x16_count']}).",
            )
        except Exception as e:
            QMessageBox.warning(self, "Błąd eksportu", str(e))

    def _on_open_video(self):
        c = self._selected_clip()
        if c and Path(c["file_path"]).exists():
            try:
                os.startfile(c["file_path"])
            except Exception as e:
                QMessageBox.warning(self, "Podgląd", str(e))

    def _on_edit_meta(self):
        c = self._selected_clip()
        if not c:
            return
        dlg = _EditMetadataDialog(c, self._bands, self)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            self.bank.update_clip_metadata(c["clip_id"], **dlg.values())
            self.refresh()
            self.bank_changed.emit()
        except Exception as e:
            QMessageBox.warning(self, "Błąd edycji", str(e))

    def _on_bulk_status(self, status: str):
        sel = self._selected_clips()
        if not sel:
            return
        self.bank.bulk_set_status([c["clip_id"] for c in sel], status)
        self.refresh()
        self.bank_changed.emit()

    def _on_delete(self):
        sel = self._selected_clips()
        if not sel:
            return
        for c in sel:
            try:
                self.bank.delete_clip(c["clip_id"], force=False)
            except ClipInUseError as e:
                ans = QMessageBox.warning(
                    self,
                    "Klip używany w zapisanych projektach",
                    str(e) + "\n\nCzy na pewno chcesz usunąć ten klip z Banku klipów?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if ans == QMessageBox.Yes:
                    self.bank.delete_clip(c["clip_id"], force=True)
        self.refresh()
        self.bank_changed.emit()
