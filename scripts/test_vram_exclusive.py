"""P4 regression: the Director's Qwen (Ollama, port 11435) and the ComfyUI
image generators are never resident in VRAM at the same time.

python scripts/test_vram_exclusive.py <project_dir> <slot> --out <json>

1. Starts the VClipMk Ollama server and loads Qwen with one short chat call.
2. Runs the image runner (environments/comfyui) for one forced slot.
3. Every 0.5 s samples Ollama /api/ps, ComfyUI processes and GPU memory.
PASS when no sample shows Qwen loaded while a ComfyUI server process exists,
and Qwen was really loaded before the run.
"""
import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402


def comfy_running():
    import psutil
    return any("src.imagegen.comfy_boot" in (p.info["cmdline"] or []) for p in psutil.process_iter(["cmdline"]))


def vram_used():
    try:
        import pynvml
        pynvml.nvmlInit()
        return pynvml.nvmlDeviceGetMemoryInfo(pynvml.nvmlDeviceGetHandleByIndex(0)).used
    except Exception:  # noqa: BLE001
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("slot")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    from src.director.llm import OllamaBackend
    llm = OllamaBackend()
    info = llm.start()
    llm.chat([{"role": "user", "content": "Reply with {\"ok\": true}."}],
             {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}, num_predict=16)
    loaded_before = llm.loaded()
    vram_before = vram_used()
    samples, stop = [], threading.Event()

    def sampler():
        while not stop.is_set():
            try:
                q = llm.loaded()
            except Exception:  # noqa: BLE001
                q = None
            samples.append({"t": round(time.time(), 2), "qwen_loaded": bool(q), "comfy": comfy_running(), "vram": vram_used()})
            stop.wait(0.5)

    th = threading.Thread(target=sampler, daemon=True)
    th.start()
    py = paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe"
    t0 = time.time()
    rc = subprocess.call([str(py), "-m", "src.imagegen.runner", "--project", a.project, "--mode", "auto", "--slots", a.slot,
                          "--force"], cwd=str(ROOT), env=paths.child_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    stop.set()
    th.join()
    both = [s for s in samples if s["qwen_loaded"] and s["comfy"]]
    res = {"ollama": {k: info.get(k) for k in ("model", "port", "server_version")}, "qwen_loaded_before": bool(loaded_before),
           "vram_before_run": vram_before, "runner_rc": rc, "run_seconds": round(time.time() - t0, 1),
           "samples": len(samples), "samples_with_comfy": sum(s["comfy"] for s in samples),
           "samples_both_resident": len(both), "qwen_loaded_after": bool(llm.loaded())}
    res["status"] = "PASS" if (rc == 0 and loaded_before and res["samples_with_comfy"] > 0 and not both) else "FAIL"
    llm.stop()
    out = paths.ensure_inside(Path(a.out).resolve(), "wynik testu")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({**res, "timeline": samples}, indent=1), encoding="utf-8")
    print(json.dumps(res, indent=1))
    return 0 if res["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
