# 1.0.19 evidence: storyboard side-panel geometry (overlap before the fix). Args: <project_dir> <out.png>
import sys, os
sys.path.insert(0, r"J:\VClipMk")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import src
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEventLoop, QTimer
app = QApplication(sys.argv)
from src.gui.production_view import ProductionView
from src.production import projects as P
saved = P.ui_state()
pv = ProductionView(None); pv.resize(1450, 700); pv.show()
pv.open_project(sys.argv[1], stage="storyboard")
def wait(ms):
    l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()
wait(500)
side = pv.sb_preview.parentWidget()
print("side", side.geometry(), "min", side.minimumHeight(), "viewport", side.parentWidget().geometry())
for n in ("sb_preview", "sb_info", "sb_versions", "sb_prompt"):
    w = getattr(pv, n); print(n, w.geometry(), "min", w.minimumHeight(), "hint", w.sizeHint().height())
print("pixmap", pv.sb_preview.pixmap().size())
pv.grab().save(sys.argv[2])
P.save_ui_state(**{k: saved.get(k) for k in ("last_project", "last_audio", "stage")})
