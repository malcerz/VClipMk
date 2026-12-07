"""P4 §13 benchmark of the image generators on this GPU (runs in environments/comfyui).

    environments\\comfyui\\Scripts\\python.exe scripts\\benchmark_images.py --out reports\\p4_evidence\\benchmark
        [--configs zimage_turbo_bf16,...] [--n 5]

Per configuration a fresh ComfyUI server is started (cold), then:
  * cold image (model load + first image),
  * ≥5 warm images per resolution (1280×720, 1280×704, 1024×576) without reloading,
  * VRAM / RAM peaks, GPU power, energy per image (NVML counter), VRAM release
    time (POST /free and process stop).
Same prompts and seeds for every configuration → the outputs are also used
for the precision comparison (DINOv2 similarity to the BF16 result + boards).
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
from src.imagegen import models as M  # noqa: E402
from src.imagegen import workflows as W  # noqa: E402
from src.imagegen.client import ComfyClient  # noqa: E402
from src.imagegen.runner import Telemetry  # noqa: E402
from src.imagegen.server import ComfyServer  # noqa: E402

PROMPTS = [
    "Cinematic medium shot of a fictional woman in her thirties with short copper-red hair and freckles, wearing a mustard "
    "yellow raincoat, standing on a wet tram platform at dusk, sodium street lights, shallow depth of field, 35mm film look.",
    "Wide establishing shot of an empty brutalist concrete stairwell with a single tall window, cold morning light, dust in the "
    "air, muted teal and grey palette, no people.",
    "Product photo of an old brass pocket compass with a cracked glass lid lying on a dark wooden table, soft side light.",
    "Night street in a rainy port town, neon reflections on cobblestones, a lone cyclist in a dark coat seen from behind, "
    "cinematic composition, anamorphic look.",
    "Close-up portrait of a fictional elderly man with a white beard and round glasses, warm tungsten light, kitchen interior "
    "background slightly out of focus.",
]
SIZES = [(1280, 720), (1280, 704), (1024, 576)]
EDIT_PROMPT = ("The person from image 1 keeps exactly the same face, hair and clothes, now sitting on a bench in a sunny park, "
               "medium shot, natural light.")


def run_config(gid, out, n, refs_mode=None, ref_image=None):
    srv = ComfyServer()
    tel = Telemetry()
    base_vram = tel.sample().get("vram_used")
    t0 = time.perf_counter()
    srv.start()
    t_ready = time.perf_counter() - t0
    tel.pid = srv.pid
    tel.start(0.2)
    cl = ComfyClient(srv.base)
    info = cl.object_info()
    res = {"config": gid, "label": M.GENERATORS[gid]["label"], "precision": M.GENERATORS[gid]["precision"],
           "files": {k: M.file_name(v) for k, v in M.GENERATORS[gid]["files"].items()},
           "file_bytes": sum(M.FILES[f]["size"] for f in M.GENERATORS[gid]["files"].values()),
           "server_start_seconds": round(t_ready, 2), "baseline_vram": base_vram, "images": [], "refs": refs_mode or 0}
    odir = out / "images" / (gid + (f"_edit{refs_mode}" if refs_mode else ""))
    odir.mkdir(parents=True, exist_ok=True)
    names = []
    if refs_mode:
        for i in range(refs_mode):
            names.append(cl.upload_image(str(ref_image[i % len(ref_image)]), name=f"bench_ref_{i}.png"))

    def one(prompt, w, h, seed, tag):
        g = W.build(gid, prompt if not refs_mode else EDIT_PROMPT, w, h, seed, refs=names, prefix=f"vclipmk_bench/{gid}_{tag}")
        g, _ = W.adapt(g, info)
        e0 = tel.energy_mj()
        a = time.time()
        pid, hist, tm = cl.run(g)
        b = time.time()
        e1 = tel.energy_mj()
        imgs = cl.output_images(hist)
        p = odir / f"{tag}.png"
        p.write_bytes(imgs[0]["bytes"])
        rec = {"tag": tag, "w": w, "h": h, "seconds": round(tm["total"], 3), "energy_j": round((e1 - e0) / 1000, 1) if e0 and e1 else None,
               "path": str(p.relative_to(paths.ROOT)), **tel.window(a, b)}
        res["images"].append(rec)
        print(json.dumps(rec), flush=True)
        return rec

    try:
        return _measure(res, one, tel, cl, srv, n)
    finally:
        tel.stop()
        cl.close()
        srv.stop()
        _clean_outputs()


def _clean_outputs():
    """ComfyUI keeps its own copy of every output; the benchmark already saved the
    PNGs to the evidence folder, so drop the copies (VClipMk-created only)."""
    d = paths.CACHE / "comfyui" / "output" / "vclipmk_bench"
    for f in d.glob("*.png"):
        try:
            f.unlink()
        except OSError:
            pass


def _measure(res, one, tel, cl, srv, n):
    # own seed: an identical graph would be served from ComfyUI's execution cache
    cold = one(PROMPTS[0], 1280, 720, 999, "cold_0")
    res["cold_seconds"] = cold["seconds"]
    for w, h in SIZES:
        for i in range(n):
            one(PROMPTS[i % len(PROMPTS)], w, h, 1000 + i, f"warm_{w}x{h}_{i}")
    warm = [r for r in res["images"] if r["tag"].startswith("warm_1280x720")]
    res["warm_mean_seconds"] = round(stx.mean(r["seconds"] for r in warm), 3)
    res["load_seconds_estimate"] = round(cold["seconds"] - res["warm_mean_seconds"], 2)
    res["per_size"] = {}
    for w, h in SIZES:
        xs = [r for r in res["images"] if r["tag"].startswith(f"warm_{w}x{h}")]
        res["per_size"][f"{w}x{h}"] = {"n": len(xs), "mean_s": round(stx.mean(r["seconds"] for r in xs), 3),
                                        "min_s": round(min(r["seconds"] for r in xs), 3), "max_s": round(max(r["seconds"] for r in xs), 3),
                                        "energy_mean_j": round(stx.mean(r["energy_j"] for r in xs if r["energy_j"]), 1)
                                        if any(r["energy_j"] for r in xs) else None}
    allw = [r for r in res["images"] if r["tag"].startswith("warm")]
    res["vram_peak"] = max(r["vram_peak"] or 0 for r in res["images"])
    res["vram_peak_above_baseline"] = res["vram_peak"] - (res["baseline_vram"] or 0)
    res["server_rss_peak"] = max(r["server_rss_peak"] or 0 for r in res["images"])
    res["ram_peak_system"] = max(r["ram_peak"] or 0 for r in res["images"])
    res["power_mean_w"] = round(stx.mean(r["power_mean_w"] for r in allw if r["power_mean_w"]), 1)
    res["energy_per_image_j"] = round(stx.mean(r["energy_j"] for r in allw if r["energy_j"]), 1)
    # release: /free (unload) then stop
    v0 = tel.sample().get("vram_used")
    a = time.perf_counter()
    cl.free()
    for _ in range(40):
        time.sleep(0.25)
        if (tel.sample().get("vram_used") or 0) < v0 - 1e9:
            break
    res["free_seconds"] = round(time.perf_counter() - a, 2)
    res["vram_after_free"] = tel.sample().get("vram_used")
    a = time.perf_counter()
    cl.close()
    srv.stop()
    time.sleep(0.5)
    res["stop_seconds"] = round(time.perf_counter() - a, 2)
    res["vram_after_stop"] = tel.sample().get("vram_used")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--configs", default="zimage_turbo_bf16,zimage_turbo_int8,zimage_turbo_nvfp4,flux2_klein_4b,flux2_klein_4b_fp8")
    ap.add_argument("--edit-refs", default="1,3", help="FLUX.2 Klein edit runs with this many reference images")
    ap.add_argument("--n", type=int, default=5)
    a = ap.parse_args()
    out = paths.ensure_inside(Path(a.out).resolve(), "benchmark")
    out.mkdir(parents=True, exist_ok=True)
    results = []
    jf = out / "benchmark.json"
    if jf.exists():
        results = json.loads(jf.read_text(encoding="utf-8"))["results"]
    done = {(r["config"], r.get("refs", 0)) for r in results}
    for gid in a.configs.split(","):
        if (gid, 0) not in done and "t2i" in M.GENERATORS[gid]["modes"]:
            results.append(run_config(gid, out, a.n))
            jf.write_text(json.dumps({"results": results}, indent=1), encoding="utf-8")
    ref_imgs = sorted((out / "images" / "zimage_turbo_bf16").glob("warm_1280x720_*.png"))[:3]
    if not ref_imgs:  # e.g. a one-model test from the GUI: reuse the main benchmark's images
        ref_imgs = sorted((paths.REPORTS / "p4_evidence" / "benchmark" / "images" / "zimage_turbo_bf16").glob("warm_1280x720_*.png"))[:3]
    for gid in [g for g in a.configs.split(",") if "edit" in M.GENERATORS[g]["modes"]]:
        for k in [int(x) for x in a.edit_refs.split(",") if x]:
            if (gid, k) not in done and ref_imgs and k <= M.GENERATORS[gid]["max_refs"]:
                results.append(run_config(gid, out, a.n, refs_mode=k, ref_image=ref_imgs))
                jf.write_text(json.dumps({"results": results}, indent=1), encoding="utf-8")
    print("DONE", jf)


if __name__ == "__main__":
    main()
