"""1.0.20 evidence: the regenerated A2V take starts from the CURRENT (redistributed, cropped) start image."""
import src  # noqa: F401
import json, subprocess, sys
from pathlib import Path
import cv2
import numpy as np
from src import paths
from src.videogen import currency as CUR

P = Path(sys.argv[1]); cid = sys.argv[2]; out = Path(sys.argv[3]); sheet = Path(sys.argv[4]) if len(sys.argv) > 4 else None
ia = json.loads((P / "assets/image_assets.json").read_text(encoding="utf-8"))
va = json.loads((P / "assets/video_assets.json").read_text(encoding="utf-8"))
slot = ia["slots"][f"clip:{cid}:start"]
im = ia["images"][slot["chosen"]]
c = va["clips"][cid]
v = va["videos"][c["chosen"]]
prev = va["videos"].get(f"{cid}_v001") or {}
vid = P / "assets" / v["path"] if not Path(v["path"]).is_absolute() else Path(v["path"])
if not vid.is_file():
    vid = P / v["path"]
raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(vid), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                     capture_output=True, check=True, env=paths.child_env()).stdout
f0 = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
def load(rel):
    p = Path(rel) if Path(rel).is_absolute() else P / rel
    if not p.is_file():
        p = P / "assets" / rel
    return cv2.imdecode(np.fromfile(str(p), np.uint8), cv2.IMREAD_COLOR), p
cur_img, cur_p = load(im["path"])
def diff(a, b):
    a = cv2.resize(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), (90, 160), interpolation=cv2.INTER_AREA).astype("float32")
    b = cv2.resize(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), (90, 160), interpolation=cv2.INTER_AREA).astype("float32")
    return round(float(np.mean((a - b) ** 2)), 1)
old_imgs = {}
for iid in slot.get("versions") or []:
    if iid != slot["chosen"]:
        r = ia["images"][iid]
        try:
            old_imgs[iid] = diff(f0, load(r["path"])[0])
        except Exception:  # noqa: BLE001
            pass
rep = {"clip_id": cid, "chosen_image": {"id": im["id"], "sha256": im["sha256"], "a2v_bank_sha256": im.get("a2v_bank_sha256"),
                                         "crop": im.get("a2v_crop"), "size": [im["width"], im["height"]],
                                         "video_ready_sha256": (im.get("video_ready") or {}).get("sha256")},
       "film": {"version": c["chosen"], "status": c.get("status"), "start_frame_sha256": v.get("start_frame_sha256"),
                "size": [v.get("width"), v.get("height")], "num_frames": v.get("num_frames"),
                "audio_start_s": (v.get("lipsync") or {}).get("audio_start_s"), "camera": None,
                "qc_warnings": [w.get("message_pl") or w.get("code") or str(w) for w in ((v.get("qc") or {}).get("warnings") or [])][:6]},
       "previous_film": {"version": prev.get("version_id"), "start_frame_sha256": prev.get("start_frame_sha256"),
                         "audio_start_s": (prev.get("lipsync") or {}).get("audio_start_s")},
       "currency": CUR.clip_currency(ia, va, cid),
       "first_frame_mse_vs_current_image": diff(f0, cur_img),
       "first_frame_mse_vs_previous_images": old_imgs}
out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(rep, ensure_ascii=False, indent=1))
if sheet:
    h = 400
    tiles = [cv2.resize(x, (int(x.shape[1] * h / x.shape[0]), h)) for x in
             [load(ia["images"][i]["path"])[0] for i in old_imgs][:1] + [cur_img, f0]]
    cv2.imencode(".jpg", np.hstack(tiles))[1].tofile(str(sheet))
