"""P7 §11 model manager + §13 production profiles (advanced mode tab)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QLabel, QMessageBox, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from src.gui.production_view import fmt_bytes

COLS = ["Model", "Etap", "Zastosowanie", "Wersja / repozytorium", "Precyzja", "Rozmiar", "Status", "Licencja", "Benchmark",
        "Używany przez", "Domyślny", "Lokalizacja"]


class ModelsPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._entries = []
        v = QVBoxLayout(self)
        split = QSplitter(Qt.Vertical)
        top = QWidget()
        tv = QVBoxLayout(top)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        tv.addWidget(self.summary)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.setSortingEnabled(True)
        tv.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.allow_default = QCheckBox("Pozwól usuwać modele domyślne profili")
        self.allow_shared = QCheckBox("Pozwól usuwać współdzielone enkodery / VAE")
        b_ref = QPushButton("Odśwież")
        b_ref.clicked.connect(self.refresh)
        b_plan = QPushButton("Usuń zaznaczone…")
        b_plan.clicked.connect(self.remove_selected)
        for w in (self.allow_default, self.allow_shared):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(b_ref)
        row.addWidget(b_plan)
        tv.addLayout(row)
        split.addWidget(top)
        split.addWidget(self._profiles_box())
        split.setSizes([620, 300])
        v.addWidget(split)

    # ------------------------------------------------------------------ models
    def refresh(self):
        from src.model_manager import registry as R
        es = R.entries()
        self._entries = es
        s = R.summary(es)
        self.summary.setText(f"Modele: {s['models']} (zainstalowane {s['installed']}) · zajęte {fmt_bytes(s['bytes'])} · "
                             f"wolne na J: {fmt_bytes(s['free_bytes_j'])} "
                             f"{'(rezerwa 100 GB zachowana)' if s['reserve_ok'] else '— PONIŻEJ rezerwy 100 GB'} · "
                             + " · ".join(f"{k}: {fmt_bytes(b)}" for k, b in sorted(s["by_stage"].items())))
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        for e in sorted(es, key=lambda x: (x["stage"], -x["size_bytes"])):
            r = self.table.rowCount()
            self.table.insertRow(r)
            vals = [e["name"], e["stage"], e["purpose"], e.get("version") or "", e.get("precision") or "", fmt_bytes(e["size_bytes"]),
                    e["status"], e["license"] + ("" if e.get("license_verified") else " (do weryfikacji)"), e.get("benchmark") or "",
                    ", ".join(e["used_by"]), "tak" if e["default"] else "", "; ".join(e["paths"])[:200]]
            for c, val in enumerate(vals):
                it = QTableWidgetItem(str(val))
                if c == 0:
                    it.setData(Qt.UserRole, e["id"])
                if c == 5:
                    it.setData(Qt.UserRole + 1, e["size_bytes"])
                self.table.setItem(r, c, it)
        self.table.setSortingEnabled(True)
        self.table.resizeColumnsToContents()

    def remove_selected(self):
        from src.model_manager import registry as R
        ids = sorted({self.table.item(i.row(), 0).data(Qt.UserRole) for i in self.table.selectedIndexes()})
        if not ids:
            return
        plan = R.plan_removal(ids, allow_default=self.allow_default.isChecked(), allow_shared=self.allow_shared.isChecked(),
                              es=self._entries or None)
        msg = [f"Do usunięcia: {', '.join(plan['remove']) or 'nic'}",
               f"Odzyskane miejsce: {fmt_bytes(plan['freed_bytes'])}",
               "Utracone funkcje: " + (", ".join(plan["lost_features"]) or "brak")]
        if plan["kept_shared"]:
            msg.append("Zachowane (współdzielone): " + "; ".join(f"{k['id']} — {k['reason']}" for k in plan["kept_shared"]))
        if plan["blocked"]:
            msg.append("Zablokowane: " + "; ".join(f"{k['id']} — {k['reason']}" for k in plan["blocked"]))
        if not plan["remove"]:
            QMessageBox.information(self, "Usuwanie modeli", "\n\n".join(msg))
            return
        msg.append("Pliki zostaną trwale usunięte z J:\\VClipMk. Kontynuować?")
        if QMessageBox.question(self, "Usuwanie modeli — potwierdzenie", "\n\n".join(msg)) != QMessageBox.Yes:
            return
        try:
            r = R.execute_removal(plan, consent=True, token=plan["token"])
            QMessageBox.information(self, "Usuwanie modeli", f"Usunięto {len(r['removed'])} plików/katalogów, "
                                                             f"odzyskano {fmt_bytes(r['freed_bytes'])}.")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Usuwanie modeli", str(e))
        self.refresh()

    # ------------------------------------------------------------------ profiles (§13)
    def _profiles_box(self):
        from src.postprocess import profiles as PF
        from src.videogen import models as VM
        box = QGroupBox("Profile produkcji (wspólne dla trybu prostego i zaawansowanego)")
        h = QHBoxLayout(box)
        self.p_list = QComboBox()
        for k in PF.ORDER:
            self.p_list.addItem(PF.DEFAULTS[k]["label_pl"], k)
        self.p_list.currentIndexChanged.connect(self._load_profile)
        f = QFormLayout()
        f.addRow("Profil", self.p_list)
        self.p_gen = QComboBox()
        for gid, g in VM.GENERATORS.items():
            if gid.startswith("ltx25"):
                self.p_gen.addItem(g["label"], gid)
        f.addRow("Generator wideo", self.p_gen)
        self.p_res = QComboBox()
        self.p_res.addItems(list(PF.RESOLUTIONS))
        f.addRow("Rozdzielczość", self.p_res)
        self.p_fps = QComboBox()
        self.p_fps.addItems(list(PF.FPS_CHOICES))
        f.addRow("FPS", self.p_fps)
        h.addLayout(f)
        f2 = QFormLayout()
        self.p_up = QComboBox()
        for k, t in (("lanczos", PF.UPSCALERS_PL["lanczos"]), ("vsr:LOW", "RTX VSR LOW"), ("vsr:MEDIUM", "RTX VSR MEDIUM"),
                     ("vsr:HIGH", "RTX VSR HIGH"), ("vsr:ULTRA", "RTX VSR ULTRA"), ("esrgan:RealESRGAN_x2plus.pth", "Real-ESRGAN x2plus"),
                     ("esrgan:RealESRGAN_x4plus.pth", "Real-ESRGAN x4plus"), ("esrgan:realesr-animevideov3.pth", "Real-ESRGAN anime")):
            self.p_up.addItem(t, k)
        f2.addRow("Skalowanie", self.p_up)
        self.p_it = QComboBox()
        for k, t in (("none", PF.INTERPOLATORS_PL["none"]), ("vfg:LOW", "RTX VFG LOW"), ("vfg:MEDIUM", "RTX VFG MEDIUM"),
                     ("vfg:HIGH", "RTX VFG HIGH"), ("rife", "RIFE 4.26"), ("film", "FILM")):
            self.p_it.addItem(t, k)
        f2.addRow("Interpolacja", self.p_it)
        self.p_codec = QComboBox()
        self.p_codec.addItems(list(PF.CODECS))
        f2.addRow("Kodek", self.p_codec)
        self.p_quality = QComboBox()
        self.p_quality.addItems(["draft", "standard", "high"])
        f2.addRow("Jakość", self.p_quality)
        h.addLayout(f2)
        bv = QVBoxLayout()
        self.p_desc = QLabel()
        self.p_desc.setWordWrap(True)
        bv.addWidget(self.p_desc)
        bs = QPushButton("Zapisz profil")
        bs.clicked.connect(self._save_profile)
        br = QPushButton("Przywróć domyślny")
        br.clicked.connect(self._reset_profile)
        bv.addWidget(bs)
        bv.addWidget(br)
        bv.addStretch(1)
        h.addLayout(bv, 1)
        self._load_profile()
        return box

    def _load_profile(self):
        from src.postprocess import profiles as PF
        p = PF.load()[self.p_list.currentData()]
        self.p_gen.setCurrentIndex(max(0, self.p_gen.findData(p.get("video_generator"))))
        self.p_res.setCurrentText(p.get("resolution", "1080p"))
        self.p_fps.setCurrentText(p.get("fps", "24/1"))
        up = p.get("upscaler") or {}
        key = "lanczos" if up.get("kind") == "lanczos" else f"vsr:{up.get('quality', 'HIGH')}" if up.get("kind") == "vsr" \
            else f"esrgan:{up.get('model')}"
        self.p_up.setCurrentIndex(max(0, self.p_up.findData(key)))
        it = p.get("interpolator") or {}
        ik = "none" if it.get("kind") in (None, "none") else f"vfg:{it.get('mode', 'MEDIUM')}" if it.get("kind") == "vfg" else it["kind"]
        self.p_it.setCurrentIndex(max(0, self.p_it.findData(ik)))
        self.p_codec.setCurrentText(p.get("codec", "h265"))
        self.p_quality.setCurrentText(p.get("quality", "standard"))
        self.p_desc.setText(PF.describe_pl(p))

    def _save_profile(self):
        from src.postprocess import profiles as PF
        up = self.p_up.currentData()
        upd = {"kind": "lanczos"} if up == "lanczos" else {"kind": "vsr", "quality": up.split(":")[1]} if up.startswith("vsr") \
            else {"kind": "esrgan", "model": up.split(":", 1)[1], "tile": 768}
        it = self.p_it.currentData()
        itd = {"kind": "none"} if it == "none" else {"kind": "vfg", "mode": it.split(":")[1]} if it.startswith("vfg") else {"kind": it}
        gen = self.p_gen.currentData()
        PF.save_override(self.p_list.currentData(), {
            "video_generator": gen, "video_profile": "quality" if "diffvae" in gen else "standard",
            "resolution": self.p_res.currentText(), "fps": self.p_fps.currentText(), "upscaler": upd, "interpolator": itd,
            "codec": self.p_codec.currentText(), "quality": self.p_quality.currentText()})
        self._load_profile()

    def _reset_profile(self):
        from src.postprocess import profiles as PF
        PF.reset(self.p_list.currentData())
        self._load_profile()
