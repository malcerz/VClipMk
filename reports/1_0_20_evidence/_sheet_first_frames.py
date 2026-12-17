"""1.0.20 evidence: accepted start image (slot.chosen) vs real first frame of the chosen video."""
import src  # noqa: F401  (paths + write guard)
import json, subprocess, sys, hashlib, io
from pathlib import Path
from PIL import Image, ImageDraw

P = Path(sys.argv[1]); out = Path(sys.argv[2])
ia = json.loads((P / "assets/image_assets.json").read_text(encoding="utf-8"))
va = json.loads((P / "assets/video_assets.json").read_text(encoding="utf-8"))
rows = []
for cid, c in sorted(va["clips"].items()):
    v = va["videos"].get(c.get("chosen")) or {}
    if v.get("generator") == "clip_bank" or not v:
        continue
    slot = ia["slots"].get(f"clip:{cid}:start") or {}
    im = ia["images"].get(slot.get("chosen")) or {}
    vp = P / v["path"]
    png = subprocess.run(["ffmpeg", "-v", "error", "-i", str(vp), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                         capture_output=True).stdout
    f0 = Image.open(io.BytesIO(png)).convert("RGB")
    k = Image.open(P / im["path"]).convert("RGB") if im else Image.new("RGB", f0.size)
    rows.append((cid, k, f0, im.get("id"), (im.get("sha256") or "")[:10], (v.get("start_frame_sha256") or "")[:10]))
W = 180; H = 320
sheet = Image.new("RGB", (W * 2 * 4 + 30, (H + 40) * ((len(rows) + 3) // 4)), "white")
d = ImageDraw.Draw(sheet)
for n, (cid, k, f0, iid, s1, s2) in enumerate(rows):
    x = (n % 4) * (2 * W + 8); y = (n // 4) * (H + 40)
    sheet.paste(k.resize((W, H)), (x, y + 30)); sheet.paste(f0.resize((W, H)), (x + W, y + 30))
    d.text((x + 2, y + 2), f"{cid} slot={iid}", fill="black"); d.text((x + 2, y + 15), f"img {s1} | video src {s2}", fill="black")
sheet.save(out, quality=85)
print("rows", len(rows), out)
