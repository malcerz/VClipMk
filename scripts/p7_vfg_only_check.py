"""P7: Frame Generation + Real-ESRGAN only (checks that VFG does not touch the NGX store on C:)."""
import src  # noqa: F401
import json, time, torch
from src import paths
from src.postprocess import worker as W
x = torch.rand(3, 702, 1248, device="cuda"); y = torch.rand(3, 702, 1248, device="cuda")
res = {}
for m in ["LOW", "MEDIUM", "HIGH"]:
    vi = W.VfgInterp(m); o = vi(x, y, 0.4); torch.cuda.synchronize(); res["vfg_" + m] = list(o.shape); vi.close()
for f in ["RealESRGAN_x4plus.pth", "RealESRGAN_x2plus.pth", "realesr-animevideov3.pth"]:
    u = W.EsrganUp(f); t = time.perf_counter(); o = u(x, 1920, 1080); torch.cuda.synchronize()
    res[f] = {"shape": list(o.shape), "scale": u.scale, "s": round(time.perf_counter() - t, 3)}
print(json.dumps(res))
