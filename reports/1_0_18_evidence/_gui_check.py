"""1.0.18 GUI check (offscreen): director model list from /api/tags, project-level choice, optional server address."""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication(sys.argv)
from src.gui.app import MainWindow  # noqa: E402
from src.llm import ollama_runtime as OR  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="t1018gui_", dir=paths.ROOT / "temp"))
audio = tmp / "dummy_1018.wav"
audio.write_bytes(b"RIFF0000WAVE")
cfg_before = OR.CONFIG.read_text(encoding="utf-8") if OR.CONFIG.exists() else None
pdir = paths.project_dir(audio)
res = {}
try:
    w = MainWindow()
    w.resize(1500, 900)
    w.show()
    tab = w.director_tab
    t = time.time()
    while time.time() - t < 15 and tab.llm_model.count() == 0:
        app.processEvents()
        time.sleep(0.05)
    res["items"] = [(tab.llm_model.itemText(i), tab.llm_model.itemData(i)) for i in range(tab.llm_model.count())]
    res["current"] = tab.llm_model.currentData()
    res["info"] = tab.llm_info.text()
    # project-level choice
    w.current = audio
    d = tab._d()
    i = next(k for k in range(tab.llm_model.count()) if OR.QWEN4_35B_A3B.search(tab.llm_model.itemData(k) or ""))
    tab.llm_model.setCurrentIndex(i)
    tab._llm_model_chosen(i)
    disk = json.loads((d.work / "state.json").read_text(encoding="utf-8"))["settings"]
    res["saved_model"] = disk.get("model")
    tab.director = None
    tab._d()
    tab._load_settings()
    res["after_reopen"] = tab.llm_model.currentData()
    # optional server address (restored afterwards)
    tab.llm_host.setText("127.0.0.1:11434")
    tab._save_llm_host()
    res["host_saved_default"] = OR.server_url()
    tab.tabs.setCurrentIndex(1)
    w.tabs.setCurrentWidget(tab) if hasattr(w, "tabs") else None
    for _ in range(20):
        app.processEvents()
        time.sleep(0.05)
    pass  # offscreen grabs have no fonts
finally:
    if cfg_before is None:
        OR.CONFIG.unlink(missing_ok=True)
    else:
        OR.CONFIG.write_text(cfg_before, encoding="utf-8")
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.rmtree(pdir, ignore_errors=True)
Path(__file__).with_name("gui_check.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(res, ensure_ascii=False, indent=1))
os._exit(0)
