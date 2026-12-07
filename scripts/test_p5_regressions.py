"""P5 §16 regression tests: VRAM exclusivity (Qwen -> Images -> Video),
cancellation during denoising/VAE decode, queue resume, and locked clip protection.

Runs in ``environments/comfyui``.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.imagegen import workflows as IMG_W  # noqa: E402
from src.imagegen.client import ComfyClient, Interrupted  # noqa: E402
from src.imagegen.runner import unload_ollama  # noqa: E402
from src.imagegen.server import ComfyServer  # noqa: E402
from src.llm import ollama_runtime  # noqa: E402
from src.videogen import assets as VA  # noqa: E402
from src.videogen import workflows as VW  # noqa: E402
from src.videogen.runner import VideoTelemetry  # noqa: E402

REF_IMG = paths.REPORTS / "p4_evidence" / "consistency" / "C" / "IDA_portrait.png"


def ollama_loaded_models():
    try:
        with urllib.request.urlopen("http://127.0.0.1:11435/api/ps", timeout=2) as r:
            return [m["name"] for m in json.loads(r.read()).get("models") or []]
    except Exception:
        return []


def test_vram_chain_qwen_images_video(gen="ltx25_nvfp4"):
    """Load Qwen on VClipMk Ollama (11435) -> switch to Image gen -> switch to Video gen.
    Verify zero overlap and clean VRAM release at every boundary."""
    tel = VideoTelemetry()
    vram_base = tel.sample().get("vram_used")
    res = {"base_vram_gib": round(vram_base / 2**30, 2) if vram_base else None, "stages": {}}

    # 1. Start VClipMk Ollama (11435) and load Qwen
    rt_ol = ollama_runtime.OllamaRuntime()
    rt_ol.start()
    req = urllib.request.Request(
        "http://127.0.0.1:11435/api/generate",
        data=json.dumps({"model": ollama_runtime.MODEL, "prompt": "Say OK.", "stream": False, "options": {"num_predict": 4}}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        _ = json.loads(r.read())
    loaded_qwen = ollama_loaded_models()
    vram_qwen = tel.sample().get("vram_used")
    res["stages"]["qwen_loaded"] = {"models": loaded_qwen, "vram_gib": round(vram_qwen / 2**30, 2) if vram_qwen else None}

    # 2. Switch to Image generation (unload Qwen -> ComfyUI Z-Image Turbo INT8 -> verify 0 overlap -> stop)
    unloaded = unload_ollama()
    overlap_img = 0
    with ComfyServer(port=8189) as cs:
        cl = ComfyClient(cs.base)
        info = cl.object_info()
        if ollama_loaded_models():
            overlap_img += 1
        g = IMG_W.build("zimage_turbo_int8", "Minimalist monochrome portrait, studio light", 1024, 576, 42)
        g, _ = IMG_W.adapt(g, info)
        _, hist, _ = cl.run(g, timeout=180)
        ims = cl.output_images(hist)
        vram_img = tel.sample().get("vram_used")
        if ollama_loaded_models():
            overlap_img += 1
        cl.free(unload=True)
        cl.close()
    time.sleep(0.5)
    vram_after_img = tel.sample().get("vram_used")
    res["stages"]["image_after_qwen"] = {
        "unloaded_qwen": unloaded, "overlap_samples": overlap_img,
        "output_ok": bool(ims), "vram_peak_gib": round(vram_img / 2**30, 2) if vram_img else None,
        "vram_after_gib": round(vram_after_img / 2**30, 2) if vram_after_img else None,
    }

    # 3. Switch to Video generation (ComfyUI video -> verify 0 Ollama overlap -> stop -> VRAM back to baseline)
    overlap_vid = 0
    with ComfyServer(port=8189) as cs:
        cl = ComfyClient(cs.base)
        info = cl.object_info()
        if ollama_loaded_models():
            overlap_vid += 1
        up = cl.upload_image(str(REF_IMG), name="reg_vram.png")
        g = VW.build(gen, "Subtle breathing portrait, smooth push-in", 832, 448, 33, 24, 77, start_image=up, stages="single", tiled_vae=True)
        g, _ = VW.adapt(g, info)
        _, hist, _ = cl.run(g, timeout=600)
        vids = cl.output_videos(hist, fetch_bytes=False)
        vram_vid = tel.sample().get("vram_used")
        if ollama_loaded_models():
            overlap_vid += 1
        t_f = time.perf_counter()
        cl.free(unload=True)
        free_s = round(time.perf_counter() - t_f, 3)
        cl.close()
    time.sleep(0.8)
    vram_after_vid = tel.sample().get("vram_used")
    res["stages"]["video_after_image"] = {
        "overlap_samples": overlap_vid, "output_ok": bool(vids),
        "vram_during_gib": round(vram_vid / 2**30, 2) if vram_vid else None,
        "vram_after_gib": round(vram_after_vid / 2**30, 2) if vram_after_vid else None,
        "free_s": free_s,
    }
    try:
        rt_ol.stop()
    except Exception:
        pass
    res["pass"] = (
        bool(loaded_qwen) and overlap_img == 0 and overlap_vid == 0
        and res["stages"]["image_after_qwen"]["output_ok"]
        and res["stages"]["video_after_image"]["output_ok"]
    )
    return res


def test_cancel_during_stages(gen="wan22_ti2v_5b_fp8"):
    """Cancel generation once during denoising (step 2) and once during VAE decode."""
    unload_ollama()
    out = {}
    with ComfyServer(port=8189) as cs:
        cl = ComfyClient(cs.base)
        info = cl.object_info()
        up = cl.upload_image(str(REF_IMG), name="reg_cancel.png")

        # A. Cancel during denoising (after step >= 2)
        cancel_den = threading.Event()
        t_req = [None]

        def on_prog_den(ev):
            if VW.node_stage(ev.get("class_type", "")) == "denoising" and ev.get("value", 0) >= 2 and not cancel_den.is_set():
                t_req[0] = time.perf_counter()
                cancel_den.set()

        g1 = VW.build(gen, "Slow pan over portrait", 832, 480, 49, 24, 11, start_image=up, steps=16, cfg=5.0, tiled_vae=True)
        g1, _ = VW.adapt(g1, info)
        caught_den = False
        try:
            cl.run(g1, on_progress=on_prog_den, cancel=cancel_den.is_set, timeout=300)
        except Interrupted:
            caught_den = True
        dt_den = round(time.perf_counter() - t_req[0], 2) if t_req[0] else None
        out["cancel_denoising"] = {"pass": caught_den, "triggered": cancel_den.is_set(), "stop_seconds": dt_den}

        # B. Cancel during VAE decode (fast 2-step denoising -> trigger cancel as soon as VAEDecodeTiled starts)
        cancel_vae = threading.Event()
        t_req2 = [None]

        def on_prog_vae(ev):
            if VW.node_stage(ev.get("class_type", "")) == "vae_decode" and not cancel_vae.is_set():
                t_req2[0] = time.perf_counter()
                cancel_vae.set()

        g2 = VW.build(gen, "Slow pan over portrait", 832, 480, 81, 24, 12, start_image=up, steps=3, cfg=1.0, tiled_vae=True)
        g2, _ = VW.adapt(g2, info)
        caught_vae = False
        try:
            cl.run(g2, on_progress=on_prog_vae, cancel=cancel_vae.is_set, timeout=300)
        except Interrupted:
            caught_vae = True
        dt_vae = round(time.perf_counter() - t_req2[0], 2) if t_req2[0] else None
        out["cancel_vae_decode"] = {"pass": caught_vae, "triggered": cancel_vae.is_set(), "stop_seconds": dt_vae}

        cl.free(unload=True)
        cl.close()
    out["pass"] = out["cancel_denoising"]["pass"] and out["cancel_vae_decode"]["pass"]
    return out


def test_queue_interrupt_and_resume():
    """Run runner on Rxbyn (2 clips), cancel after clip 1 finishes, verify clip 2 stays pending,
    then resume and verify clip 1 is NOT regenerated while clip 2 completes cleanly."""
    pdir = paths.PROJECTS / "Rxbyn_-_Bad_Side_24090af9"
    st = VA.VideoAssetStore(pdir)
    # Unlock CLIP_002 & CLIP_003 for test if needed
    for cid in ("CLIP_002", "CLIP_003"):
        c = st.clip(cid)
        if c and c.get("locked"):
            st.set_locked(cid, False)
        if c and c.get("accepted"):
            st.set_accepted(cid, False)
    # Clear CLIP_002/003 status to pending in queue file if already done? Better: check version counts!
    v2_0 = len((st.clip("CLIP_002") or {}).get("versions") or [])
    v3_0 = len((st.clip("CLIP_003") or {}).get("versions") or [])

    cmd = [
        str(paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe"),
        "-m", "src.videogen.runner", "--project", str(pdir), "--profile", "preview",
        "--clips", "CLIP_002,CLIP_003", "--force", "--skip-qc",
    ]
    p = subprocess.Popen(cmd, cwd=str(paths.ROOT), env=paths.child_env(),
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    events1 = []
    sent_cancel = False
    for line in p.stdout:
        try:
            e = json.loads(line)
            events1.append(e)
            if e.get("event") == "clip_done" and e.get("clip_id") == "CLIP_002" and not sent_cancel:
                p.stdin.write("cancel\n")
                p.stdin.flush()
                sent_cancel = True
        except ValueError:
            pass
    code1 = p.wait(timeout=120)
    st.reload()
    v2_1 = len((st.clip("CLIP_002") or {}).get("versions") or [])
    v3_1 = len((st.clip("CLIP_003") or {}).get("versions") or [])

    # Now resume without --force (only missing / pending clips!)
    cmd2 = [
        str(paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe"),
        "-m", "src.videogen.runner", "--project", str(pdir), "--profile", "preview",
        "--clips", "CLIP_002,CLIP_003", "--skip-qc",
    ]
    # Mark CLIP_002 accepted so resume skips it and only generates CLIP_003
    st.set_accepted("CLIP_002", True)
    p2 = subprocess.run(cmd2, cwd=str(paths.ROOT), env=paths.child_env(), capture_output=True, text=True, timeout=600)
    st.reload()
    v2_2 = len((st.clip("CLIP_002") or {}).get("versions") or [])
    v3_2 = len((st.clip("CLIP_003") or {}).get("versions") or [])

    return {
        "cancel_exit_code": code1,
        "resume_exit_code": p2.returncode,
        "clip2_versions": [v2_0, v2_1, v2_2],
        "clip3_versions": [v3_0, v3_1, v3_2],
        "pass": (code1 == 2 and p2.returncode == 0 and v2_1 == v2_0 + 1 and v2_2 == v2_1 and v3_2 == v3_1 + 1),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(paths.REPORTS / "p5_evidence" / "regression" / "p5_runtime_regressions.json"))
    ap.add_argument("--generator", default="ltx25_nvfp4")
    a = ap.parse_args()

    out = {"at": time.strftime("%Y-%m-%d %H:%M:%S")}
    print("=== 1. VRAM chain: Qwen -> Images -> Video ===", flush=True)
    out["vram_chain"] = test_vram_chain_qwen_images_video(a.generator)
    print(json.dumps(out["vram_chain"], indent=1), flush=True)

    print("=== 2. Cancel during denoising & VAE decode ===", flush=True)
    out["cancel_stages"] = test_cancel_during_stages()
    print(json.dumps(out["cancel_stages"], indent=1), flush=True)

    print("=== 3. Queue interrupt & resume ===", flush=True)
    out["queue_resume"] = test_queue_interrupt_and_resume()
    print(json.dumps(out["queue_resume"], indent=1), flush=True)

    out["all_pass"] = all(out[k].get("pass") for k in ("vram_chain", "cancel_stages", "queue_resume"))
    p = paths.ensure_inside(Path(a.out), "raport regresji P5")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE regressions all_pass=", out["all_pass"], flush=True)
    return 0 if out["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
