"""1.0.15 GUI check (offscreen): default engine, settings propagation, shot labels, band A2V images.

    .venv310\\Scripts\\python.exe reports/1_0_15_evidence/gui_check.py [project_copy]

Run after ``e2e_a2v.py all`` — it uses the throwaway copy in ``temp/e2e_1015``.
"""
import json
import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from src import paths  # noqa: E402


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    from src.clipbank.store import ClipBank
    from src.gui.clipbank_tab import BandEditDialog
    from src.gui.production_view import ProductionView

    pdir = Path(sys.argv[1]) if len(sys.argv) > 1 else paths.TEMP / "e2e_1015" / "project_copy"
    prod = json.loads((pdir / "production" / "production.json").read_text(encoding="utf-8"))
    audio = prod["audio"]["path"] if isinstance(prod.get("audio"), dict) else prod["audio"]
    out = {}
    v = ProductionView()
    out["new_default"] = {"enabled": v.lipsync_enabled.isChecked(), "engine": v.lipsync_engine.currentText(),
                          "engines": [v.lipsync_engine.itemText(i) for i in range(v.lipsync_engine.count())]}
    v.open_project(str(pdir), audio, stage="shots")
    app.processEvents()
    out["legacy_project_engine"] = v.lipsync_engine.currentData()
    v.lipsync_vocal_share.setValue(55)
    v.lipsync_gender.setCurrentIndex(v.lipsync_gender.findData("female"))
    v.lipsync_isolated.setChecked(False)
    inp = v._band_inputs()
    v.orch.set_band(**{k: inp[k] for k in inp if k in v.orch.BAND_KEYS})
    bs = v.orch.band_settings()
    director = v.orch.get_director().settings["budget"]
    keys = ("lipsync_engine", "lipsync_vocal_share", "lipsync_vocal_gender", "lipsync_use_isolated_vocals")
    out["propagated_orchestrator"] = {k: bs[k] for k in keys}
    out["propagated_director"] = {k: director.get(k) for k in keys}
    v.refresh_all()
    texts = [v.sh_gallery.item(i).text() for i in range(v.sh_gallery.count())]
    out["labels"] = sorted({part.strip() for t in texts for part in t.split("\n")[0].split("·")
                            if part.strip().startswith(("AI", "BANK", "LIP-SYNC"))})

    bank = ClipBank(paths.TEMP / "e2e_1015" / "bank")
    band = bank.create_band("GUI check")
    pic = paths.TEMP / "e2e_1015" / "singer.png"
    img = QImage(448, 832, QImage.Format_RGB32)
    img.fill(QColor(90, 60, 40))
    img.save(str(pic))
    from src.clipbank import a2v_images as AI
    AI.add(bank, band["band_id"], pic, venue="studio", framing="closeup", gender="female", origin="google_flow")
    dlg = BandEditDialog(bank, band["band_id"])
    out["band_dialog_rows"] = [[dlg.a2v_table.item(r, c).text() for c in range(dlg.a2v_table.columnCount())]
                               for r in range(dlg.a2v_table.rowCount())]
    v.timer.stop()
    (Path(__file__).parent / "gui_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
