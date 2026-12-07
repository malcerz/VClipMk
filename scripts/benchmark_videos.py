"""P5 §7 RTX 5070 Ti video generator benchmark & kernel/attention/offload verifier.

Runs inside ``environments/comfyui``:

    environments\\comfyui\\Scripts\\python.exe scripts\\benchmark_videos.py
        --out reports\\p5_evidence\\benchmark [--suite ab|c|attention|offload|kernels|modes]

Measures per run:
* server start time, cold vs warm (min 3 real generations per primary config),
* per-stage timings: loading, text_encoder, denoising, vae_decode, encoding,
* total time, generation FPS, sec/video-sec,
* peak VRAM, peak RAM, peak server RSS, GPU power (mean/peak W), energy (J via NVML),
* disk size, VRAM release time (/free and process stop),
* ffprobe verification of actual video output.
"""
import argparse
import json
import statistics as stx
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.imagegen.client import ComfyClient  # noqa: E402
from src.imagegen.runner import unload_ollama  # noqa: E402
from src.imagegen.server import ComfyServer  # noqa: E402
from src.videogen import models as VM  # noqa: E402
from src.videogen import procedural as PROC  # noqa: E402
from src.videogen import profiles as PROF  # noqa: E402
from src.videogen import workflows as VW  # noqa: E402
from src.videogen.qc import extract_frames_cv2, make_contact_strip  # noqa: E402
from src.videogen.runner import VideoTelemetry  # noqa: E402

REF_IMG_1 = paths.REPORTS / "p4_evidence" / "consistency" / "C" / "IDA_portrait.png"
REF_IMG_2 = paths.REPORTS / "p4_evidence" / "consistency" / "C" / "IDA_walking.png"
REF_IMG_3 = paths.PROJECTS / "Rxbyn_-_Bad_Side_24090af9" / "assets" / "keyframes" / "CLIP_001" / "CLIP_001_start_v001_video.png"
REF_END_IMG = paths.REPORTS / "p4_evidence" / "consistency" / "C" / "IDA_profile.png"

PROMPTS = [
    "Cinematic medium shot of the woman from the start frame slowly turning her head slightly toward the camera, blinking naturally as soft wind moves strands of her hair. Smooth subtle camera push-in, film grain, stable lighting. No text, no watermark.",
    "The woman walks slowly forward along the quiet street, coat moving gently with her steps, natural gait and steady gaze. Smooth tracking camera follows at eye level, consistent wardrobe and background. No text, no watermark.",
    "Cinematic portrait in cool studio light, subtle breathing and gentle head motion, slow smooth dolly-in on face, consistent facial features and shadows. No text, no watermark.",
]
SEEDS = [101, 202, 303, 404]


def verify_native_kernels():
    """Verify actual FP8 / INT8 / NVFP4 CUDA kernel execution on RTX 5070 Ti Blackwell (§7)."""
    import torch
    import comfy_kitchen as ck

    out = {
        "gpu": torch.cuda.get_device_name(0),
        "compute_capability": list(torch.cuda.get_device_capability(0)),
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "cudnn": torch.backends.cudnn.version(),
        "comfy_kitchen_backends": {},
        "kernel_tests": {},
    }
    bks = ck.list_backends()
    for name, info in bks.items():
        out["comfy_kitchen_backends"][name] = {
            "available": info.get("available"),
            "has_nvfp4": "scaled_mm_nvfp4" in (info.get("capabilities") or []),
            "has_int8_linear": "int8_linear" in (info.get("capabilities") or []),
            "has_fp8_quant": "quantize_per_tensor_fp8" in (info.get("capabilities") or []),
            "has_sol_attn": "sol_attn" in (info.get("capabilities") or []),
        }

    # 1. PyTorch native FP8 _scaled_mm vs BF16 (4096x4096 realistic transformer projection)
    M, K, N = 4096, 4096, 4096
    try:
        af = torch.randn(M, K, device="cuda", dtype=torch.bfloat16)
        bf = torch.randn(N, K, device="cuda", dtype=torch.bfloat16)
        for _ in range(5):
            _ = torch.nn.functional.linear(af, bf)
        torch.cuda.synchronize()
        t0 = time.perf_counter()
        for _ in range(30):
            _ = torch.nn.functional.linear(af, bf)
        torch.cuda.synchronize()
        dt_bf16 = (time.perf_counter() - t0) * 1000 / 30.0  # ms/op
        tflops_bf16 = (2.0 * M * K * N) / (dt_bf16 * 1e-3) / 1e12

        a8 = af.to(torch.float8_e4m3fn)
        b8 = bf.to(torch.float8_e4m3fn).t()
        sa = torch.tensor(1.0, device="cuda", dtype=torch.float32)
        sb = torch.tensor(1.0, device="cuda", dtype=torch.float32)
        for _ in range(5):
            y = torch._scaled_mm(a8, b8, scale_a=sa, scale_b=sb, out_dtype=torch.bfloat16)
        torch.cuda.synchronize()
        t0 = time.perf_counter()
        for _ in range(30):
            y = torch._scaled_mm(a8, b8, scale_a=sa, scale_b=sb, out_dtype=torch.bfloat16)
        torch.cuda.synchronize()
        dt_fp8 = (time.perf_counter() - t0) * 1000 / 30.0
        tflops_fp8 = (2.0 * M * K * N) / (dt_fp8 * 1e-3) / 1e12
        out["kernel_tests"]["fp8_scaled_mm"] = {
            "native_cuda_ok": True, "matrix": f"{M}x{K}x{N}",
            "ms_bf16": round(dt_bf16, 3), "tflops_bf16": round(tflops_bf16, 1),
            "ms_fp8": round(dt_fp8, 3), "tflops_fp8": round(tflops_fp8, 1),
            "speedup_vs_bf16": round(dt_bf16 / max(1e-6, dt_fp8), 2),
        }
    except Exception as e:
        out["kernel_tests"]["fp8_scaled_mm"] = {"native_cuda_ok": False, "error": repr(e)}

    # 2. comfy_kitchen native NVFP4 scaled_mm_nvfp4 test on Blackwell (SM 12.0)
    try:
        with ck.use_backend("cuda"):
            x = torch.randn(M, K, device="cuda", dtype=torch.bfloat16)
            w = torch.randn(N, K, device="cuda", dtype=torch.bfloat16)
            s_x = torch.tensor(1.0, device="cuda", dtype=torch.float32)
            s_w = torch.tensor(1.0, device="cuda", dtype=torch.float32)
            qx, bkx = ck.quantize_nvfp4(x, s_x)
            qw, bkw = ck.quantize_nvfp4(w, s_w)
            for _ in range(5):
                yn = ck.scaled_mm_nvfp4(qx, qw, s_x, s_w, bkx, bkw, out_dtype=torch.bfloat16)
            torch.cuda.synchronize()
            t0 = time.perf_counter()
            for _ in range(30):
                yn = ck.scaled_mm_nvfp4(qx, qw, s_x, s_w, bkx, bkw, out_dtype=torch.bfloat16)
            torch.cuda.synchronize()
            dt_fp4 = (time.perf_counter() - t0) * 1000 / 30.0
            tflops_fp4 = (2.0 * M * K * N) / (dt_fp4 * 1e-3) / 1e12
        out["kernel_tests"]["nvfp4_comfy_kitchen_cuda"] = {
            "native_cuda_ok": True, "matrix": f"{M}x{K}x{N}",
            "ms_nvfp4": round(dt_fp4, 3), "tflops_nvfp4": round(tflops_fp4, 1),
            "speedup_vs_bf16": round(dt_bf16 / max(1e-6, dt_fp4), 2),
        }
    except Exception as e:
        out["kernel_tests"]["nvfp4_comfy_kitchen_cuda"] = {"native_cuda_ok": False, "error": repr(e)}

    # 3. comfy_kitchen native INT8 linear (ConvRot) test
    try:
        with ck.use_backend("cuda"):
            x = torch.randn(M, K, device="cuda", dtype=torch.bfloat16)
            qw = torch.randint(-127, 127, (N, K), device="cuda", dtype=torch.int8)
            sw = torch.ones((N, 1), device="cuda", dtype=torch.float32) * 0.01
            for _ in range(5):
                yi = ck.int8_linear(x, qw, sw, out_dtype=torch.bfloat16, convrot=True)
            torch.cuda.synchronize()
            t0 = time.perf_counter()
            for _ in range(30):
                yi = ck.int8_linear(x, qw, sw, out_dtype=torch.bfloat16, convrot=True)
            torch.cuda.synchronize()
            dt_i8 = (time.perf_counter() - t0) * 1000 / 30.0
            tflops_i8 = (2.0 * M * K * N) / (dt_i8 * 1e-3) / 1e12
        out["kernel_tests"]["int8_convrot_comfy_kitchen_cuda"] = {
            "native_cuda_ok": True, "matrix": f"{M}x{K}x{N}",
            "ms_int8_convrot": round(dt_i8, 3), "tflops_int8": round(tflops_i8, 1),
            "speedup_vs_bf16": round(dt_bf16 / max(1e-6, dt_i8), 2),
        }
    except Exception as e:
        out["kernel_tests"]["int8_convrot_comfy_kitchen_cuda"] = {"native_cuda_ok": False, "error": repr(e)}

    # 4. PyTorch SDPA backends (Flash / cuDNN / Efficient)
    try:
        q = torch.randn(1, 16, 1024, 128, device="cuda", dtype=torch.bfloat16)
        k = torch.randn_like(q)
        v = torch.randn_like(q)
        sdp_res = {}
        from torch.nn.attention import SDPBackend, sdpa_kernel
        for bname, bk in [("flash", SDPBackend.FLASH_ATTENTION), ("cudnn", SDPBackend.CUDNN_ATTENTION), ("efficient", SDPBackend.EFFICIENT_ATTENTION)]:
            try:
                with sdpa_kernel(bk):
                    for _ in range(3):
                        _ = torch.nn.functional.scaled_dot_product_attention(q, k, v)
                    torch.cuda.synchronize()
                    t0 = time.perf_counter()
                    for _ in range(30):
                        _ = torch.nn.functional.scaled_dot_product_attention(q, k, v)
                    torch.cuda.synchronize()
                    sdp_res[bname] = {"ok": True, "ms_30x": round((time.perf_counter() - t0) * 1000, 2)}
            except Exception as e:
                sdp_res[bname] = {"ok": False, "error": str(e)[:120]}
        out["kernel_tests"]["sdpa_backends"] = sdp_res
    except Exception as e:
        out["kernel_tests"]["sdpa_backends"] = {"error": repr(e)}

    return out


def run_one_config(label, gid, tier, duration_s, stages="single", offload="default",
                   attention="default", n_runs=3, mode="i2v", steps=None, cfg=None,
                   tiled_vae=True, out_dir=None, port=8189):
    """Run one complete cold + warm benchmark configuration with fresh ComfyUI server."""
    unload_ollama()
    if not VM.generator_status(gid)["installed"]:
        return {"label": label, "generator": gid, "status": "NOT_INSTALLED"}

    ginfo = VM.GENERATORS[gid]
    resolved = PROF.resolve_params(
        profile_name="custom", generator_id=gid, req_width=1280, req_height=720,
        req_duration=duration_s, req_fps=ginfo["native_fps"],
        overrides={"resolution_tier": tier, "stages": stages, "steps": steps, "cfg": cfg,
                   "tiled_vae": tiled_vae, "offload": offload, "attention": attention},
    )
    act = resolved["actual"]
    flags = list(PROF.OFFLOAD_ARGS.get(offload, [])) + list(PROF.ATTENTION_ARGS.get(attention, []))

    srv = ComfyServer(port=port, extra_args=flags)
    tel = VideoTelemetry()
    base_vram = tel.sample().get("vram_used")
    t_s0 = time.perf_counter()
    srv.start()
    server_start_s = round(time.perf_counter() - t_s0, 3)
    tel.pid = srv.pid
    tel.start(0.25)

    cl = ComfyClient(srv.base)
    obj_info = cl.object_info()
    disk_bytes = sum(VM.FILES[f]["size"] for f in ginfo["files"].values())
    vid_dir = (Path(out_dir) / "videos" / label) if out_dir else None
    if vid_dir:
        vid_dir.mkdir(parents=True, exist_ok=True)

    runs = []
    err = None
    imgs = [REF_IMG_1, REF_IMG_2, REF_IMG_3]
    try:
        for i in range(n_runs):
            src_img = imgs[i % len(imgs)]
            up_start = cl.upload_image(str(src_img), name=f"bench_{label}_{i}_s.png") if mode in ("i2v", "flf2v") else None
            up_end = cl.upload_image(str(REF_END_IMG), name=f"bench_{label}_{i}_e.png") if mode == "flf2v" else None
            prompt = PROMPTS[i % len(PROMPTS)]
            seed = SEEDS[i % len(SEEDS)]

            graph = VW.build(
                gid, prompt=prompt, width=act["width"], height=act["height"],
                num_frames=act["num_frames"], fps=act["fps"], seed=seed,
                start_image=up_start, end_image=up_end, steps=act["steps"], cfg=act["cfg"],
                stages=stages, tiled_vae=tiled_vae, prefix=f"bench/{label}_{i}",
            )
            graph, _ = VW.adapt(graph, obj_info)

            tw0 = time.time()
            tp0 = time.perf_counter()
            e0 = tel.energy_mj()
            _, hist, timings = cl.run(graph, timeout=2400)
            tp1 = time.perf_counter()
            tw1 = time.time()
            e1 = tel.energy_mj()

            vids = cl.output_videos(hist, fetch_bytes=True)
            if not vids:
                raise RuntimeError("No output video from ComfyUI")
            total_s = round(tp1 - tp0, 3)
            stages_t = VW.bucket_timings(graph, timings.get("nodes"))
            wstats = tel.window(tw0, tw1)
            energy_j = round((e1 - e0) / 1000.0, 1) if (e0 is not None and e1 is not None and e1 >= e0) else None

            probe = None
            saved_path = None
            if vid_dir:
                vp = vid_dir / f"run_{i}_{'cold' if i == 0 else 'warm'}.mp4"
                vp.write_bytes(vids[0]["bytes"])
                probe = PROC.probe_video(vp)
                saved_path = str(vp.resolve().relative_to(paths.ROOT.resolve()))
                if i == 0:
                    try:
                        fr, _ = extract_frames_cv2(vp)
                        make_contact_strip(fr, vid_dir / f"strip_{label}.jpg")
                    except Exception:
                        pass

            runs.append({
                "run": i, "cold": i == 0, "seed": seed, "total_s": total_s,
                "stages": stages_t,
                "gen_fps": round(act["num_frames"] / max(0.01, total_s), 3),
                "sec_per_video_sec": round(total_s / max(0.01, act["duration_seconds"]), 3),
                "vram_peak_gib": round(wstats["vram_peak_bytes"] / 2**30, 2) if wstats.get("vram_peak_bytes") else None,
                "ram_peak_gib": round(wstats["ram_peak_bytes"] / 2**30, 2) if wstats.get("ram_peak_bytes") else None,
                "server_rss_peak_gib": round(wstats["server_rss_peak_bytes"] / 2**30, 2) if wstats.get("server_rss_peak_bytes") else None,
                "power_mean_w": wstats.get("power_mean_w"),
                "power_peak_w": wstats.get("power_peak_w"),
                "energy_j": energy_j,
                "probe": probe, "video": saved_path,
            })
            print(f"  [{label}] run {i} ({'cold' if i==0 else 'warm'}): {total_s}s "
                  f"(load={stages_t['loading']}s te={stages_t['text_encoder']}s den={stages_t['denoising']}s vae={stages_t['vae_decode']}s enc={stages_t['encoding']}s) "
                  f"VRAM={runs[-1]['vram_peak_gib']}GiB E={energy_j}J", flush=True)
    except Exception as e:  # noqa: BLE001
        err = repr(e)
        print(f"  [{label}] ERROR: {err}", flush=True)
    finally:
        tf0 = time.perf_counter()
        try:
            cl.free(unload=True)
        except Exception:
            pass
        free_s = round(time.perf_counter() - tf0, 3)
        cl.close()
        tel.stop()
        srv.stop()
        stop_s = round(time.perf_counter() - tf0, 3)
        after_vram = VideoTelemetry().sample().get("vram_used")

    warms = [r for r in runs if not r["cold"]]
    cold = runs[0] if runs else None
    return {
        "label": label, "generator": gid, "model_label": ginfo["label"], "precision": ginfo["precision"],
        "mode": mode, "resolution_tier": tier, "stages": stages, "offload": offload, "attention": attention,
        "width": act["width"], "height": act["height"], "fps": act["fps"],
        "num_frames": act["num_frames"], "duration_s": act["duration_seconds"],
        "steps": act["steps"], "cfg": act["cfg"], "tiled_vae": tiled_vae,
        "disk_gb": round(disk_bytes / 1e9, 2),
        "server_start_s": server_start_s,
        "cold_total_s": cold["total_s"] if cold else None,
        "warm_mean_s": round(stx.mean(r["total_s"] for r in warms), 2) if warms else (cold["total_s"] if cold else None),
        "warm_gen_fps": round(stx.mean(r["gen_fps"] for r in warms), 3) if warms else (cold["gen_fps"] if cold else None),
        "warm_sec_per_vid_s": round(stx.mean(r["sec_per_video_sec"] for r in warms), 2) if warms else (cold["sec_per_video_sec"] if cold else None),
        "vram_peak_gib": max((r["vram_peak_gib"] for r in runs if r["vram_peak_gib"]), default=None),
        "ram_peak_gib": max((r["ram_peak_gib"] for r in runs if r["ram_peak_gib"]), default=None),
        "server_rss_peak_gib": max((r["server_rss_peak_gib"] for r in runs if r["server_rss_peak_gib"]), default=None),
        "power_mean_w": round(stx.mean(r["power_mean_w"] for r in runs if r["power_mean_w"]), 1) if any(r["power_mean_w"] for r in runs) else None,
        "energy_mean_j": round(stx.mean(r["energy_j"] for r in warms if r["energy_j"]), 1) if any(r["energy_j"] for r in warms) else (cold["energy_j"] if cold else None),
        "vram_free_s": free_s, "vram_stop_s": stop_s,
        "vram_base_gib": round(base_vram / 2**30, 2) if base_vram else None,
        "vram_after_gib": round(after_vram / 2**30, 2) if after_vram else None,
        "n_runs": len(runs), "runs": runs, "error": err,
        "status": "PASS" if (not err and len(runs) == n_runs) else "FAIL",
    }


def _save(out_file, data):
    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(out_file)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(paths.REPORTS / "p5_evidence" / "benchmark"))
    ap.add_argument("--suite", default="ab", choices=["kernels", "ab", "c", "attention", "offload", "modes", "all"])
    ap.add_argument("--n", type=int, default=3)
    a = ap.parse_args()
    out = paths.ensure_inside(Path(a.out).resolve(), "benchmark wideo")
    out.mkdir(parents=True, exist_ok=True)
    bf = out / "benchmark.json"
    data = json.loads(bf.read_text(encoding="utf-8")) if bf.exists() else {"results": [], "extra": {}}

    def upsert(rec):
        data["results"] = [r for r in data["results"] if r["label"] != rec["label"]]
        data["results"].append(rec)
        _save(bf, data)

    if a.suite in ("kernels", "ab", "all"):
        print("=== Verifying native FP8 / INT8 / NVFP4 / SDPA kernels ===", flush=True)
        data["extra"]["kernels"] = verify_native_kernels()
        _save(bf, data)
        print(json.dumps(data["extra"]["kernels"], indent=1), flush=True)

    if a.suite in ("ab", "all"):
        # Primary matrix: 480p short (2s) & 720p standard (5s), min 3 runs each
        configs = [
            # Model A: Wan 2.2 TI2V 5B (FP16, FP8, FastWan LoRA)
            ("wan5b_fp16_480p_2s", "wan22_ti2v_5b_fp16", "480p", 2.0, "single", "default", "default", a.n, "i2v", 20, 5.0),
            ("wan5b_fp16_720p_5s", "wan22_ti2v_5b_fp16", "720p", 5.0, "single", "default", "default", a.n, "i2v", 20, 5.0),
            ("wan5b_fp8_480p_2s", "wan22_ti2v_5b_fp8", "480p", 2.0, "single", "default", "default", a.n, "i2v", 20, 5.0),
            ("wan5b_fp8_720p_5s", "wan22_ti2v_5b_fp8", "720p", 5.0, "single", "default", "default", a.n, "i2v", 20, 5.0),
            ("wan5b_fast_480p_2s", "wan22_ti2v_5b_fast", "480p", 2.0, "single", "default", "default", a.n, "i2v", 8, 1.0),
            ("wan5b_fast_720p_5s", "wan22_ti2v_5b_fast", "720p", 5.0, "single", "default", "default", a.n, "i2v", 8, 1.0),
            # Model B: LTX-2.5 Distilled (NVFP4 priority + INT8 ConvRot; single-stage 480p 2s & two-stage 720p 5s)
            ("ltx25_nvfp4_480p_2s_1s", "ltx25_nvfp4", "480p", 2.0, "single", "default", "default", a.n, "i2v", 8, 1.0),
            ("ltx25_nvfp4_720p_5s_2s", "ltx25_nvfp4", "720p", 5.0, "two_stage", "default", "default", a.n, "i2v", 8, 1.0),
            ("ltx25_int8_480p_2s_1s", "ltx25_int8", "480p", 2.0, "single", "default", "default", a.n, "i2v", 8, 1.0),
            ("ltx25_int8_720p_5s_2s", "ltx25_int8", "720p", 5.0, "two_stage", "default", "default", a.n, "i2v", 8, 1.0),
        ]
        for cfg_args in configs:
            print(f"\n=== BENCH: {cfg_args[0]} ===", flush=True)
            r = run_one_config(*cfg_args, out_dir=out)
            upsert(r)

    if a.suite in ("modes", "all"):
        # LTX-2.5 modes: single-stage 720p vs two-stage 720p, DiffVAE vs ConvVAE, FLF2V, Wan 5B T2V
        mode_cfgs = [
            ("ltx25_nvfp4_720p_5s_1s", "ltx25_nvfp4", "720p", 5.0, "single", "default", "default", 2, "i2v", 8, 1.0),
            ("ltx25_nvfp4_diffvae_720p_5s_2s", "ltx25_nvfp4_diffvae", "720p", 5.0, "two_stage", "default", "default", 2, "i2v", 8, 1.0),
            ("ltx25_nvfp4_flf2v_720p_3s", "ltx25_nvfp4", "720p", 3.0, "single", "default", "default", 2, "flf2v", 8, 1.0),
            ("wan5b_fp8_t2v_480p_2s", "wan22_ti2v_5b_fp8", "480p", 2.0, "single", "default", "default", 1, "t2v", 20, 5.0),
        ]
        for cfg_args in mode_cfgs:
            print(f"\n=== MODE: {cfg_args[0]} ===", flush=True)
            r = run_one_config(*cfg_args, out_dir=out)
            upsert(r)

    if a.suite in ("attention", "all"):
        # Compare attention backends on same model/resolution/seed
        attn_res = []
        for att in ("default", "pytorch", "ck_attention", "quad", "fp8_fast"):
            print(f"\n=== ATTN: {att} ===", flush=True)
            r = run_one_config(f"attn_wan5b_fp8_{att}", "wan22_ti2v_5b_fp8", "480p", 2.0, "single",
                               offload="default", attention=att, n_runs=2, mode="i2v", steps=20, cfg=5.0, out_dir=out)
            attn_res.append(r)
        data["extra"]["attention_compare"] = attn_res
        _save(bf, data)

    if a.suite in ("offload", "all"):
        # Compare LTX-2.5 offload configurations (§4)
        off_res = []
        for off in ("default", "async_offload", "no_async_offload", "lowvram", "reserve_3gb"):
            print(f"\n=== OFFLOAD: {off} ===", flush=True)
            r = run_one_config(f"offload_ltx25_nvfp4_{off}", "ltx25_nvfp4", "720p", 3.0, "two_stage",
                               offload=off, attention="default", n_runs=2, mode="i2v", steps=8, cfg=1.0, out_dir=out)
            off_res.append(r)
        data["extra"]["offload_compare"] = off_res
        _save(bf, data)

    if a.suite in ("c", "all"):
        # Model C: Wan 2.2 I2V A14B (FP8 standard + LightX2V 4-step)
        c_cfgs = [
            ("wan14b_lightx2v_480p_3s", "wan22_i2v_14b_lightx2v", "480p", 3.0, "single", "default", "default", a.n, "i2v", 4, 1.0),
            ("wan14b_lightx2v_720p_5s", "wan22_i2v_14b_lightx2v", "720p", 5.0, "single", "default", "default", a.n, "i2v", 4, 1.0),
            ("wan14b_fp8_480p_3s", "wan22_i2v_14b_fp8", "480p", 3.0, "single", "default", "default", 2, "i2v", 20, 3.5),
            ("wan14b_fp8_720p_5s", "wan22_i2v_14b_fp8", "720p", 5.0, "single", "default", "default", 2, "i2v", 20, 3.5),
        ]
        for cfg_args in c_cfgs:
            print(f"\n=== MODEL C: {cfg_args[0]} ===", flush=True)
            r = run_one_config(*cfg_args, out_dir=out)
            upsert(r)

    print("DONE benchmark:", bf)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
