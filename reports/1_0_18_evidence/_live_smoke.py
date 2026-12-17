"""1.0.18 live smoke: director backend on the shared Ollama server (no video, no images).
1) Qwen4 35B A3B (custom quantization from /api/tags): one JSON-schema answer through OllamaBackend (think off);
2) cancellation: a long generation is aborted by closing the connection — the server keeps running;
3) unload only VClipMk's models; the server process is never stopped."""
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import src  # noqa: E402,F401
from src.director.llm import OllamaBackend  # noqa: E402
from src.llm import ollama_runtime as OR  # noqa: E402

out = {"host": OR.server_url(), "version_before": OR.server_version()}
pids_before = sorted(p["pid"] for p in OR.detect()["processes"])
q4 = next(m["name"] for m in OR.list_models() if OR.QWEN4_35B_A3B.search(m["name"]))
schema = {"type": "object", "properties": {"mood_pl": {"type": "string"}, "shot_seconds": {"type": "number"}},
          "required": ["mood_pl", "shot_seconds"]}
b = OllamaBackend(model=q4)
out["backend_info"] = b.start()
t = time.perf_counter()
content, stats = b.chat([{"role": "user", "content": "Gothic metal ballad, 70 BPM. Podaj nastrój po polsku (2-3 słowa) "
                                                     "i typową długość ujęcia w sekundach. Odpowiedz JSON."}],
                        schema, num_predict=120, num_ctx=4096)
out["qwen4"] = {"model": q4, "json": json.loads(content), "stats": stats, "seconds": round(time.perf_counter() - t, 1)}
print("qwen4 ok", out["qwen4"], flush=True)

# cancellation on the already-loaded model
flag = {"c": False}
threading.Timer(4.0, lambda: flag.update(c=True)).start()
t = time.perf_counter()
try:
    b.rt.chat([{"role": "user", "content": "Napisz bardzo długi, szczegółowy scenariusz teledysku, 3000 słów."}],
              num_predict=4000, cancelled=lambda: flag["c"])
    out["cancel"] = {"cancelled": False}
except InterruptedError as e:
    out["cancel"] = {"cancelled": True, "after_s": round(time.perf_counter() - t, 1), "message": str(e)}
time.sleep(1.0)
out["cancel"]["server_alive_after"] = OR.server_version()
print("cancel", out["cancel"], flush=True)

out["stop_result"] = b.stop()
out["loaded_after_unload"] = OR.loaded_models()
pids_after = sorted(p["pid"] for p in OR.detect()["processes"])
out["ollama_pids_unchanged"] = pids_before == pids_after
out["version_after"] = OR.server_version()
p = Path(__file__).with_name("live_smoke.json")
p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=1))
