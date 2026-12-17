"""1.0.20 evidence: offscreen check of the storyboard action „Obraz z banku…” (dialog contents + chosen picture goes to
orchestrator.choose_a2v_bank_image) against the redistribution copy — nothing is generated."""
import src  # noqa: F401
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QDialog, QListWidget, QWidget
from src.gui.production_view import ProductionView
from src.production.orchestrator import Orchestrator

P = Path(sys.argv[1]); out = Path(sys.argv[2])
app = QApplication(sys.argv)
pj = json.loads((P / "production/production.json").read_text(encoding="utf-8"))
orch = Orchestrator(P, pj["audio"])
calls, seen = [], {}
orig = orch.choose_a2v_bank_image
fake = QWidget()
fake.orch = SimpleNamespace(a2v_bank_candidates=orch.a2v_bank_candidates,
                            choose_a2v_bank_image=lambda cid, sha: calls.append((cid, sha)))
fake._sb_cur = lambda: {"clip_id": "CLIP_021", "slot": "clip:CLIP_021:start"}
fake.busy = lambda: False
fake._sb_after_decision = lambda: calls.append("refresh")


def fake_exec(dlg):
    lst = dlg.findChild(QListWidget)
    seen["items"] = [lst.item(i).text().replace("\n", " | ") for i in range(lst.count())]
    seen["title"] = dlg.windowTitle()
    pick = next(i for i in range(lst.count()) if "obecny" not in lst.item(i).text() and "⚠" not in lst.item(i).text())
    lst.setCurrentRow(pick)
    return QDialog.Accepted


with patch.object(QDialog, "exec", fake_exec):
    ProductionView._sb_a2v_pick(fake)
ids = ProductionView._a2v_clip_ids(SimpleNamespace(orch=orch))
rep = {"dialog": seen, "orchestrator_calls": calls, "a2v_clip_ids": sorted(ids)}
out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(rep, ensure_ascii=False, indent=1))
