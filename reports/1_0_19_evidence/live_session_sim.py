"""Live-session simulation: storyboard run with a fake worker that writes the real final state of the project."""
import sys, os, json, time, shutil
sys.path.insert(0, r"J:\VClipMk")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import src
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt, QEventLoop, QTimer
app = QApplication(sys.argv)
from src.gui.production_view import ProductionView
orig = Path(sys.argv[1]); sim = Path(sys.argv[2])
if sim.exists():
    shutil.rmtree(sim)
shutil.copytree(orig, sim)
REFS = ["char:CHAR_01:master", "char:CHAR_02:master", "loc:LOC_01:master", "prop:PROP_01:master", "prop:PROP_02:master"]
fa, fq = sim / "assets/image_assets.json", sim / "assets/image_queue.json"
final_a, final_q = fa.read_text(encoding="utf-8"), fq.read_text(encoding="utf-8")
a, q = json.loads(final_a), json.loads(final_q)
for k in REFS:
    for iid in a["slots"][k]["versions"]:
        a["images"].pop(iid, None)
    a["slots"][k].update(chosen=None, versions=[], status="missing")
    q["jobs"][k].update(status="pending", attempts=0)
fa.write_text(json.dumps(a, ensure_ascii=False, indent=1), encoding="utf-8")
fq.write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")

def wait(ms):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()

pv = ProductionView(None)
pv.open_project(str(sim), stage="storyboard")
wait(300)
print("BEFORE: tab", pv.sb_tabs.currentIndex(), "| count:", pv.sb_count.text()[:200])
g = pv.sb_tabs.currentWidget(); g.setCurrentRow(0); wait(50)
print("BEFORE: selected", (pv._sb_cur() or {}).get("slot"), "preview:", repr(pv.sb_preview.text()))

def fake_run(**kw):
    o = pv.orch
    o.emit("storyboard", label_pl="Generowanie storyboardu", percent=0.0, event={"event": "start", "total": 22})
    for i in range(15):
        time.sleep(0.15)
        o.emit("storyboard", label_pl=f"obraz {i+1}", percent=100 * (i + 1) / 22, event={"event": "image", "slot": "x"})
    fa.write_text(final_a, encoding="utf-8"); fq.write_text(final_q, encoding="utf-8")
    ov = o.storyboard_overview(mode="manual")
    o.last_storyboard = {"overview": ov, "made": 15}
    o.emit("storyboard", "done", label_pl="Storyboard niekompletny — " + (ov["user_action_pl"] or ""), percent=ov["percent"])
    return {}
pv.orch.run_storyboard = fake_run
pv._confirm_bank_zero = lambda: True
pv.run_storyboard()
t0 = time.time()
while pv.busy() and time.time() - t0 < 30:
    wait(100)
wait(800)
print("AFTER: busy", pv.busy(), "tab", pv.sb_tabs.currentIndex(), "progress", pv.progress.value())
print("AFTER: activity:", pv.activity.text())
print("AFTER: eta:", pv.eta.text())
print("AFTER: count:", pv.sb_count.text()[:600])
print("AFTER: selected", (pv._sb_cur() or {}).get("slot"), "preview:", repr(pv.sb_preview.text()), "pix null", pv.sb_preview.pixmap().isNull())
print("AFTER: stage status", pv.orch.state.summary().get("storyboard"))
print("AFTER: cancel enabled", pv.cancel_btn.isEnabled(), "pause", pv.pause_btn.isEnabled())
