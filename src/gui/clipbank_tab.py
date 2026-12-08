"""1.0.6: 'Bank klipów' tab and Vocal Timeline widget for Simple & Advanced UI."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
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
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.clipbank.store import ClipBank, ClipInUseError, default_bank
from src.lyrics import vocal_timeline as VT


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


class _ImportClipDialog(QDialog):
    def __init__(self, bands: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Importuj klip do Banku klipów")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.cb_band = QComboBox()
        for b in bands:
            self.cb_band.addItem(f"{b['name']} ({b['band_id']})", b["band_id"])
        form.addRow("Zespół:", self.cb_band)

        file_row = QHBoxLayout()
        self.ed_path = QLineEdit()
        btn_browse = QPushButton("Wybierz plik…")
        btn_browse.clicked.connect(self._browse)
        file_row.addWidget(self.ed_path)
        file_row.addWidget(btn_browse)
        form.addRow("Plik wideo:", file_row)

        self.cb_venue = QComboBox()
        self.cb_venue.addItem("Koncert", "concert")
        self.cb_venue.addItem("Studio", "studio")
        form.addRow("Miejsce:", self.cb_venue)

        self.cb_framing = QComboBox()
        for f in ("full_band", "single_musician", "drums", "instrument_closeup", "hands",
                  "vocalist_silent", "backlit_silhouette", "stage_pov", "crowd_pov", "control_room", "gear_detail"):
            self.cb_framing.addItem(f, f)
        form.addRow("Kadr:", self.cb_framing)

        self.ed_genre = QLineEdit()
        form.addRow("Gatunek:", self.ed_genre)
        self.ed_instr = QLineEdit()
        self.ed_instr.setPlaceholderText("np. electric guitar, bass guitar, drums")
        form.addRow("Instrumenty:", self.ed_instr)
        lay.addLayout(form)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "Wybierz klip wideo", "", "Wideo (*.mp4 *.mov *.mkv *.webm)")
        if p:
            self.ed_path.setText(p)

    def values(self) -> dict:
        return {
            "band_id": self.cb_band.currentData(),
            "video_path": self.ed_path.text().strip(),
            "venue": self.cb_venue.currentData(),
            "framing": self.cb_framing.currentData(),
            "genre": self.ed_genre.text().strip(),
            "instruments": [x.strip() for x in self.ed_instr.text().split(",") if x.strip()],
        }


class ClipBankTab(QWidget):
    """Dedicated 'Bank klipów' tab with preview, filtering, import, accept, and safe delete."""

    bank_changed = Signal()

    def __init__(self, bank: ClipBank | None = None, parent=None):
        super().__init__(parent)
        self.bank = bank or default_bank()
        self._clips: list[dict] = []

        lay = QVBoxLayout(self)

        # Header & actions
        top = QHBoxLayout()
        self.lbl_root = QLabel(f"<b>Globalny Bank klipów zespołu:</b> {self.bank.root}")
        top.addWidget(self.lbl_root)
        top.addStretch(1)
        self.btn_new_band = QPushButton("Utwórz nowy zespół")
        self.btn_new_band.clicked.connect(self._on_new_band)
        top.addWidget(self.btn_new_band)
        self.btn_import = QPushButton("Importuj klip…")
        self.btn_import.clicked.connect(self._on_import)
        top.addWidget(self.btn_import)
        self.btn_refresh = QPushButton("Odśwież")
        self.btn_refresh.clicked.connect(self.refresh)
        top.addWidget(self.btn_refresh)
        lay.addLayout(top)

        # Filters
        flt = QHBoxLayout()
        flt.addWidget(QLabel("Zespół:"))
        self.cb_band = QComboBox()
        self.cb_band.currentIndexChanged.connect(self._reload_table)
        flt.addWidget(self.cb_band)

        flt.addWidget(QLabel("Format:"))
        self.cb_aspect = QComboBox()
        self.cb_aspect.addItem("Wszystkie", None)
        self.cb_aspect.addItem("16:9 (poziomy)", "16:9")
        self.cb_aspect.addItem("9:16 (pionowy)", "9:16")
        self.cb_aspect.currentIndexChanged.connect(self._reload_table)
        flt.addWidget(self.cb_aspect)

        flt.addWidget(QLabel("Miejsce:"))
        self.cb_venue = QComboBox()
        self.cb_venue.addItem("Wszystkie", None)
        self.cb_venue.addItem("Koncert", "concert")
        self.cb_venue.addItem("Studio", "studio")
        self.cb_venue.currentIndexChanged.connect(self._reload_table)
        flt.addWidget(self.cb_venue)

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Filtruj po gatunku, instrumencie, prompcie…")
        self.ed_search.textChanged.connect(self._reload_table)
        flt.addWidget(self.ed_search, 1)
        lay.addLayout(flt)

        # Main split: table + preview
        mid = QHBoxLayout()
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "ID klipu", "Zespół", "Format", "Miejsce", "Kadr", "Wokal", "Długość", "Akceptacja", "Użycia"
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.itemSelectionChanged.connect(self._on_select)
        mid.addWidget(self.table, 3)

        prev_box = QGroupBox("Podgląd i metadane")
        pv = QVBoxLayout(prev_box)
        self.lbl_thumb = QLabel("Wybierz klip")
        self.lbl_thumb.setAlignment(Qt.AlignCenter)
        self.lbl_thumb.setMinimumSize(280, 180)
        pv.addWidget(self.lbl_thumb)
        self.lbl_meta = QLabel("")
        self.lbl_meta.setWordWrap(True)
        pv.addWidget(self.lbl_meta, 1)

        act = QHBoxLayout()
        self.btn_open = QPushButton("Otwórz wideo")
        self.btn_open.clicked.connect(self._on_open_video)
        act.addWidget(self.btn_open)
        self.btn_accept = QPushButton("Akceptuj / Cofnij")
        self.btn_accept.clicked.connect(self._on_toggle_accept)
        act.addWidget(self.btn_accept)
        self.btn_delete = QPushButton("Usuń klip")
        self.btn_delete.clicked.connect(self._on_delete)
        act.addWidget(self.btn_delete)
        pv.addLayout(act)
        mid.addWidget(prev_box, 2)
        lay.addLayout(mid, 1)

        self.refresh()

    def refresh(self):
        cur_bid = self.cb_band.currentData()
        self.cb_band.blockSignals(True)
        self.cb_band.clear()
        self.cb_band.addItem("Wszystkie zespoły", None)
        for b in self.bank.list_bands():
            cnt = b.get("clip_counts") or {}
            self.cb_band.addItem(
                f"{b['name']} (16:9: {cnt.get('16:9', 0)}, 9:16: {cnt.get('9:16', 0)})",
                b["band_id"],
            )
        if cur_bid:
            idx = self.cb_band.findData(cur_bid)
            if idx >= 0:
                self.cb_band.setCurrentIndex(idx)
        self.cb_band.blockSignals(False)
        self._reload_table()

    def _reload_table(self):
        self._clips = self.bank.list_clips(
            band_id=self.cb_band.currentData(),
            aspect=self.cb_aspect.currentData(),
            venue=self.cb_venue.currentData(),
            search=self.ed_search.text(),
        )
        self.table.setRowCount(len(self._clips))
        for r, c in enumerate(self._clips):
            vals = [
                c["clip_id"],
                c["band_id"],
                f"{c['aspect']} ({c['width']}×{c['height']})",
                "Koncert" if c["venue"] == "concert" else "Studio",
                c["framing"],
                c["vocal_mode"],
                f"{c['duration_seconds']:.1f} s",
                "TAK" if c["accepted"] else "NIE",
                str(len(c.get("usage_history") or [])),
            ]
            for col, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(r, col, it)
        self._on_select()

    def _selected_clip(self) -> dict | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._clips):
            return self._clips[row]
        return None

    def _on_select(self):
        c = self._selected_clip()
        if not c:
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText("Wybierz klip")
            self.lbl_meta.setText("")
            return
        if c.get("thumb_path") and Path(c["thumb_path"]).exists():
            pm = QPixmap(c["thumb_path"]).scaled(280, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.lbl_thumb.setPixmap(pm)
        else:
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText(f"{c['aspect']} · {c['width']}×{c['height']}")
        used = sorted({u["project_id"] for u in c.get("usage_history") or []})
        self.lbl_meta.setText(
            f"<b>{c['clip_id']}</b> ({c['band_id']})<br>"
            f"Gatunek: {c['genre'] or '—'} · Styl: {c['style'] or '—'}<br>"
            f"Instrumenty: {', '.join(c['instruments']) or '—'}<br>"
            f"BPM: {c['bpm'] or '—'} · Ruch: {c['motion_intensity']}<br>"
            f"Model: {c['model'] or '—'} · Seed: {c['seed'] if c['seed'] is not None else '—'}<br>"
            f"SHA-256: <code>{c['sha256'][:16]}…</code><br>"
            f"Użyty w projektach: {', '.join(used) or 'brak'}"
        )

    def _on_new_band(self):
        name, ok = QInputDialog.getText(self, "Nowy zespół w Banku klipów", "Nazwa wirtualnego zespołu:")
        if not ok or not name.strip():
            return
        genre, _ = QInputDialog.getText(self, "Gatunek zespołu", "Gatunek muzyczny (opcjonalnie):")
        self.bank.create_band(name=name.strip(), genre=genre.strip())
        self.refresh()
        self.bank_changed.emit()

    def _on_import(self):
        bands = self.bank.list_bands()
        if not bands:
            QMessageBox.information(self, "Bank klipów", "Najpierw utwórz zespół w Banku klipów.")
            return
        dlg = _ImportClipDialog(bands, self)
        if dlg.exec() != QDialog.Accepted:
            return
        v = dlg.values()
        if not v["video_path"]:
            return
        try:
            self.bank.add_clip(
                band_id=v["band_id"],
                video_path=v["video_path"],
                venue=v["venue"],
                vocal_mode="no_vocals",
                accepted=True,
                genre=v["genre"],
                instruments=v["instruments"],
                framing=v["framing"],
            )
            self.refresh()
            self.bank_changed.emit()
        except Exception as e:
            QMessageBox.warning(self, "Błąd importu", str(e))

    def _on_open_video(self):
        c = self._selected_clip()
        if c and Path(c["file_path"]).exists():
            try:
                os.startfile(c["file_path"])
            except Exception as e:
                QMessageBox.warning(self, "Podgląd", str(e))

    def _on_toggle_accept(self):
        c = self._selected_clip()
        if not c:
            return
        self.bank.set_accepted(c["clip_id"], not c["accepted"])
        self._reload_table()
        self.bank_changed.emit()

    def _on_delete(self):
        c = self._selected_clip()
        if not c:
            return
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
            else:
                return
        self.refresh()
        self.bank_changed.emit()
