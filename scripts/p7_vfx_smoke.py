"""P7: smoke test of NVIDIA RTX VSR / VFG, Real-ESRGAN and RIFE in environments\\comfyui (all quality modes load)."""
import src  # noqa: F401
import json, sys, time
import torch
from src import paths

sys.path.insert(0, str(paths.ROOT))
from src.postprocess import worker as W

res = {}
x = torch.rand(3, 702, 1248, device="cuda")
y = torch.rand(3, 702, 1248, device="cuda")
for q in ["LOW", "MEDIUM", "HIGH", "ULTRA", "HIGHBITRATE_LOW", "HIGHBITRATE_MEDIUM", "HIGHBITRATE_HIGH", "HIGHBITRATE_ULTRA"]:
    for (w, h) in [(1920, 1080), (2560, 1440), (3840, 2160)]:
        try:
            up = W.VsrUp(q, 1.0 if "HIGHBITRATE" not in q else None)
            t = time.perf_counter(); o = up(x, w, h); torch.cuda.synchronize(); t1 = time.perf_counter() - t
            t = time.perf_counter()
            for _ in range(5):
                o = up(x, w, h)
            torch.cuda.synchronize()
            res[f"vsr_{q}_{h}p"] = {"ok": list(o.shape) == [3, h, w], "first_s": round(t1, 3), "fps": round(5 / (time.perf_counter() - t), 1)}
            up.close()
        except Exception as e:
            res[f"vsr_{q}_{h}p"] = {"ok": False, "error": str(e)[:200]}
for m in ["LOW", "MEDIUM", "HIGH"]:
    try:
        vi = W.VfgInterp(m)
        o = vi(x, y, 0.4); torch.cuda.synchronize()
        t = time.perf_counter()
        for k in range(5):
            o = vi(x, y, 0.2 * (k % 4 + 1))
        torch.cuda.synchronize()
        res[f"vfg_{m}"] = {"ok": list(o.shape) == [3, 702, 1248], "fps": round(5 / (time.perf_counter() - t), 1)}
        vi.close()
    except Exception as e:
        res[f"vfg_{m}"] = {"ok": False, "error": str(e)[:200]}
for name, mk in [("esrgan_x4", lambda: W.EsrganUp("RealESRGAN_x4plus.pth")), ("esrgan_x2", lambda: W.EsrganUp("RealESRGAN_x2plus.pth")),
                 ("esrgan_anime", lambda: W.EsrganUp("realesr-animevideov3.pth"))]:
    try:
        u = mk(); o = u(x, 1920, 1080); torch.cuda.synchronize(); res[name] = {"ok": list(o.shape) == [3, 1080, 1920], "scale": u.scale}
    except Exception as e:
        res[name] = {"ok": False, "error": str(e)[:300]}
for name, f in [("rife", "rife_v4.26.safetensors"), ("film", "film_net_fp16.safetensors")]:
    try:
        r = W.ComfyInterp(f); o = r(x, y, 0.4); torch.cuda.synchronize(); res[name] = {"ok": list(o.shape) == [3, 702, 1248]}
    except Exception as e:
        res[name] = {"ok": False, "error": str(e)[:300]}
res["peak_vram_gib"] = round(torch.cuda.max_memory_allocated() / 2 ** 30, 3)
out = paths.REPORTS / "p7_evidence" / "vfx_smoke.json"
out.write_text(json.dumps(res, indent=1), encoding="utf-8")
print(json.dumps(res, indent=1))
