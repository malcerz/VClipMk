"""P3.0 component runs used under scripts/monitor_c_writes.py.

  app_start    real Qt window (not offscreen) for 20 s, then closes
  qwen         dedicated Ollama server: start, chat, pull of the existing model (manifest check only), stop
  hf_download  download a tiny public test model into cache/huggingface/hub, load it, delete it
  temp         temp files in the GUI process and in a worker of each environment
  guard        the guard blocks a write to C: in the main and the lyrics environment
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402

OUT = {}


def app_start():
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from src.gui.app import MainWindow
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    QTimer.singleShot(20000, app.quit)
    t = time.perf_counter()
    app.exec()
    OUT.update(platform=app.platformName(), tabs=w.tabs.count(), seconds=round(time.perf_counter() - t, 1))
    w.close()


def qwen():
    from src.llm.ollama_runtime import OllamaRuntime, MODEL
    rt = OllamaRuntime()
    OUT["start"] = rt.start()
    try:
        OUT["show_ok"] = rt.show() is not None
        r = rt.chat([{"role": "user", "content": "Odpowiedz jednym słowem: jaki kolor ma niebo w pogodny dzień?"}],
                    num_predict=16, num_ctx=2048)
        OUT["answer"] = r["message"]["content"].strip()[:60]
        OUT["eval_count"] = r.get("eval_count")
        events = []
        rt.pull(progress=lambda ev: events.append(ev.get("status")))  # existing blobs: manifest check only
        OUT["pull_statuses"] = sorted(set(s for s in events if s))[:10]
        OUT["model"] = MODEL
    finally:
        OUT["stopped_pids"] = rt.stop()
    OUT["ollama_home"] = sorted(str(p.relative_to(paths.OLLAMA_HOME)) for p in paths.OLLAMA_HOME.rglob("*"))[:20]


def hf_download():
    from huggingface_hub import snapshot_download
    repo = "hf-internal-testing/tiny-random-bert"
    hub = paths.ensure_inside(paths.CACHE / "huggingface" / "hub", "pobieranie modelu")
    local = snapshot_download(repo_id=repo, cache_dir=str(hub))
    from transformers import AutoModel, AutoTokenizer
    AutoTokenizer.from_pretrained(repo)
    m = AutoModel.from_pretrained(repo)
    OUT.update(repo=repo, local=local, inside=paths.is_inside(local), params=sum(p.numel() for p in m.parameters()))
    shutil.rmtree(hub / ("models--" + repo.replace("/", "--")), ignore_errors=True)
    OUT["removed_after_test"] = not (hub / ("models--" + repo.replace("/", "--"))).exists()


def temp():
    with tempfile.NamedTemporaryFile(delete=False, suffix=".probe") as f:
        f.write(b"x")
    OUT["gui_process_tempdir"] = tempfile.gettempdir()
    OUT["gui_tempfile_inside"] = paths.is_inside(f.name)
    os.remove(f.name)
    code = ("import sys; sys.path.insert(0, r'%s'); import src, tempfile, os; f = tempfile.NamedTemporaryFile(delete=False); "
            "f.close(); print(f.name); os.remove(f.name)" % ROOT)
    for name, py in (("main", ROOT / ".venv310" / "Scripts" / "python.exe"),
                     ("lyrics", ROOT / "environments" / "lyrics" / "Scripts" / "python.exe")):
        r = subprocess.run([str(py), "-c", code], capture_output=True, text=True, env=paths.child_env(), cwd=str(ROOT))
        OUT[f"{name}_worker_tempfile"] = r.stdout.strip()
        OUT[f"{name}_inside"] = paths.is_inside(r.stdout.strip()) if r.stdout.strip() else False


def guard():
    target = os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "vclipmk_guard_probe.txt")
    code = ("import sys; sys.path.insert(0, r'%s'); import src\n"
            "try:\n    open(r'%s', 'w')\n    print('WRITTEN')\nexcept PermissionError as e:\n    print('BLOCKED', type(e).__name__)" % (ROOT, target))
    for name, py in (("main", ROOT / ".venv310" / "Scripts" / "python.exe"),
                     ("lyrics", ROOT / "environments" / "lyrics" / "Scripts" / "python.exe")):
        r = subprocess.run([str(py), "-c", code], capture_output=True, text=True, env=paths.child_env(), cwd=str(ROOT))
        OUT[name] = r.stdout.strip()
    OUT["file_exists_after"] = os.path.exists(target)


if __name__ == "__main__":
    what = sys.argv[1]
    globals()[what]()
    out = paths.TEMP / "p3_0" / "components"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{what}.json").write_text(json.dumps(OUT, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(OUT, ensure_ascii=False))
