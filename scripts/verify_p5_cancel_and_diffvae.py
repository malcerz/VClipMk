"""P6 §17 Verification:
1. Real P5 GPU cancellation check (denoising + VAE decode): verifies whether ComfyUI's
   GPU process ACTUALLY stops working (polling /queue queue_running + NVML gpu_util & power
   + server PID termination & VRAM release), not just HTTP /interrupt return latency.
2. Real benchmark of recommended quality config ``ltx25_int8_diffvae`` (720p 121f@24fps,
   two-stage x2, ``--reserve-vram 3.0``, 1 cold + 2 warm runs) using P5's exact benchmark harness.
"""
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.imagegen.client import ComfyClient, Interrupted  # noqa: E402
from src.imagegen.runner import unload_ollama  # noqa: E402
from src.imagegen.server import ComfyServer  # noqa: E402
from src.videogen import workflows as VW  # noqa: E402
from src.videogen.runner import VideoTelemetry  # noqa: E402
from scripts import benchmark_videos as BV  # noqa: E402

REF_IMG = paths.REPORTS / "p4_evidence" / "consistency" / "C" / "IDA_portrait.png"


def _wait_gpu_idle_and_queue_empty(cl: ComfyClient, tel: VideoTelemetry, t_req: float, timeout_s: float = 30.0) -> dict:
    """Poll ComfyUI /queue + NVML until queue_running is empty AND GPU util drops <= 5%."""
    t_queue_empty = None
    t_gpu_idle = None
    trace = []
    while time.perf_counter() - t_req < timeout_s:
        dt = round(time.perf_counter() - t_req, 3)
        try:
            q = cl.queue()
            running = len(q.get("queue_running") or [])
            pending = len(q.get("queue_pending") or [])
        except Exception:
            running = pending = -1
        s = tel.sample()
        gu = s.get("gpu_util", 0)
        pw = s.get("power_w", 0)
        vram_gib = round(s.get("vram_used", 0) / 2**30, 2) if s.get("vram_used") else None
        trace.append({"dt": dt, "running": running, "pending": pending, "gpu_util": gu, "power_w": pw, "vram_gib": vram_gib})
        if running == 0 and t_queue_empty is None:
            t_queue_empty = dt
        if running == 0 and gu <= 5 and t_gpu_idle is None:
            t_gpu_idle = dt
            break
        time.sleep(0.25)
    return {
        "queue_empty_seconds": t_queue_empty,
        "gpu_idle_seconds": t_gpu_idle,
        "gpu_actually_stopped": bool(t_queue_empty is not None and t_gpu_idle is not None),
        "samples_count": len(trace),
        "first_sample_after_cancel": trace[0] if trace else None,
        "last_sample": trace[-1] if trace else None,
    }


def verify_real_gpu_cancellation(gen: str = "wan22_ti2v_5b_fp8") -> dict:
    unload_ollama()
    tel = VideoTelemetry()
    vram_base = tel.sample().get("vram_used")
    out = {"generator": gen, "base_vram_gib": round(vram_base / 2**30, 2) if vram_base else None}

    srv = ComfyServer(port=8189)
    srv.start()
    pid = srv.pid
    try:
        cl = ComfyClient(srv.base)
        info = cl.object_info()
        up = cl.upload_image(str(REF_IMG), name="p6_cancel_verify.png")

        # 1. Cancel during denoising (step >= 2)
        cancel_den = threading.Event()
        t_req = [None]

        def on_prog_den(ev):
            if VW.node_stage(ev.get("class_type", "")) == "denoising" and ev.get("value", 0) >= 2 and not cancel_den.is_set():
                t_req[0] = time.perf_counter()
                cancel_den.set()

        g1 = VW.build(gen, "Slow camera pan over portrait", 832, 480, 49, 24, 11, start_image=up, steps=16, cfg=5.0, tiled_vae=True)
        g1, _ = VW.adapt(g1, info)
        caught_den = False
        try:
            cl.run(g1, on_progress=on_prog_den, cancel=cancel_den.is_set, timeout=300)
        except Interrupted:
            caught_den = True
        client_ret_den = round(time.perf_counter() - t_req[0], 3) if t_req[0] else None
        gpu_stop_den = _wait_gpu_idle_and_queue_empty(cl, tel, t_req[0] or time.perf_counter(), timeout_s=30.0)
        out["cancel_denoising"] = {
            "interrupted_caught": caught_den,
            "client_return_seconds": client_ret_den,
            **gpu_stop_den,
        }
        print("Denoising cancel:", json.dumps(out["cancel_denoising"], ensure_ascii=False), flush=True)

        # 2. Cancel during VAE decode (short 3-step denoise, cancel as soon as VAEDecodeTiled starts)
        cancel_vae = threading.Event()
        t_req2 = [None]

        def on_prog_vae(ev):
            if VW.node_stage(ev.get("class_type", "")) == "vae_decode" and not cancel_vae.is_set():
                t_req2[0] = time.perf_counter()
                cancel_vae.set()

        g2 = VW.build(gen, "Slow camera pan over portrait", 832, 480, 81, 24, 12, start_image=up, steps=3, cfg=1.0, tiled_vae=True)
        g2, _ = VW.adapt(g2, info)
        caught_vae = False
        try:
            cl.run(g2, on_progress=on_prog_vae, cancel=cancel_vae.is_set, timeout=300)
        except Interrupted:
            caught_vae = True
        client_ret_vae = round(time.perf_counter() - t_req2[0], 3) if t_req2[0] else None
        gpu_stop_vae = _wait_gpu_idle_and_queue_empty(cl, tel, t_req2[0] or time.perf_counter(), timeout_s=30.0)
        out["cancel_vae_decode"] = {
            "interrupted_caught": caught_vae,
            "client_return_seconds": client_ret_vae,
            **gpu_stop_vae,
        }
        print("VAE decode cancel:", json.dumps(out["cancel_vae_decode"], ensure_ascii=False), flush=True)

        cl.free(unload=True)
        cl.close()
    finally:
        t_stop0 = time.perf_counter()
        srv.stop()
        stop_s = round(time.perf_counter() - t_stop0, 3)

    time.sleep(0.8)
    import psutil
    pid_alive = psutil.pid_exists(pid)
    vram_after = tel.sample().get("vram_used")
    out["server_termination"] = {
        "server_pid": pid,
        "stop_seconds": stop_s,
        "pid_still_alive": pid_alive,
        "vram_after_gib": round(vram_after / 2**30, 2) if vram_after else None,
        "vram_released": (vram_after is not None and vram_base is not None and (vram_after - vram_base) < 512 * 2**20),
    }
    out["all_pass"] = (
        out["cancel_denoising"]["gpu_actually_stopped"]
        and out["cancel_vae_decode"]["gpu_actually_stopped"]
        and not pid_alive
        and out["server_termination"]["vram_released"]
    )
    return out


def verify_ltx25_int8_diffvae_benchmark() -> dict:
    """Confirm benchmark of recommended quality config: ltx25_int8_diffvae (720p 5s, two_stage, reserve_3gb)."""
    print("\n=== Running INT8 DiffVAE Benchmark (1 cold + 2 warm, 1280x704 121f@24, two-stage, reserve_3gb) ===", flush=True)
    res = BV.run_one_config(
        label="ltx25_int8_diffvae_720p_5s_r3gb",
        gid="ltx25_int8_diffvae",
        tier="720p",
        duration_s=5.0,
        stages="two_stage",
        offload="reserve_3gb",
        attention="default",
        n_runs=3,
        mode="i2v",
        tiled_vae=True,
        out_dir=paths.TEMP / "p6_diffvae_bench",
        port=8189,
    )
    print("INT8 DiffVAE result:", json.dumps({k: v for k, v in res.items() if k != "runs"}, ensure_ascii=False, indent=1), flush=True)
    return res


def main():
    out = {"at": time.strftime("%Y-%m-%d %H:%M:%S")}
    print("=== 1. P5 Real GPU Cancellation Verification ===", flush=True)
    out["p5_real_gpu_cancellation"] = verify_real_gpu_cancellation()
    print("=== 2. INT8 DiffVAE Recommended Quality Config Benchmark ===", flush=True)
    out["ltx25_int8_diffvae_benchmark"] = verify_ltx25_int8_diffvae_benchmark()

    dest = paths.ensure_inside(
        paths.REPORTS / "p6_evidence" / "regression" / "p5_cancel_and_diffvae_verify.json",
        "raport weryfikacji P5 cancel + DiffVAE",
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved -> {dest}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
