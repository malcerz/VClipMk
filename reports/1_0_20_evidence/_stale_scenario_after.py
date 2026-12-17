"""1.0.20 evidence: user replaces + accepts the start image of a plain clip (CLIP_003) and of an A2V shot (CLIP_016)
after the films exist. What do the stage status, the P5 queue (runner.select, no generation) and the export use?"""
import src  # noqa: F401
import json, sys
from pathlib import Path
from src.production.orchestrator import Orchestrator

P = Path(sys.argv[1]); out = Path(sys.argv[2])
pj = json.loads((P / "production/production.json").read_text(encoding="utf-8"))
o = Orchestrator(P, pj["audio"])
rep = {}
alt_plain = P / "assets/keyframes/CLIP_002/CLIP_002_start_v001.png"           # any other picture = "own image"
alt_a2v = Path("J:/VClipMk/ClipBank/bands/gothicmetal/a2v_start/a2v_female_concert_medium_closeup_60693f9460.jpg")
before = {c: (o.state.videos()["clips"][c]["chosen"]) for c in ("CLIP_003", "CLIP_016")}
o.replace_image("clip:CLIP_003:start", str(alt_plain))
o.replace_image("clip:CLIP_016:start", str(alt_a2v))
o.accept_images(["clip:CLIP_003:start", "clip:CLIP_016:start"])
o.state.accept("storyboard", "manual")
ia = o.state.images()
cur = {c: ia["images"][ia["slots"][f"clip:{c}:start"]["chosen"]] for c in ("CLIP_003", "CLIP_016")}
va = o.state.videos()
items = {i["clip_id"]: i for i in o.state.shot_items()}
rep["chosen_image"] = {c: {"id": r["id"], "sha256": r["sha256"], "video_ready": (r.get("video_ready") or {}).get("sha256")} for c, r in cur.items()}
rep["chosen_video"] = {c: {"version": va["clips"][c]["chosen"], "status": va["clips"][c].get("status"),
                           "accepted": va["clips"][c].get("accepted"),
                           "video_start_frame_sha256": va["videos"][va["clips"][c]["chosen"]].get("start_frame_sha256")}
                       for c in ("CLIP_003", "CLIP_016")}
rep["shot_items"] = {c: {k: items[c].get(k) for k in ("status", "stale", "lipsync_status")} for c in ("CLIP_003", "CLIP_016")}
rep["stage_status"] = o.state.summary()
rep["pending_a2v"] = o.pending_a2v()
try:
    from src.videogen.runner import VideoRunner
    r = VideoRunner(P)
    r.load_queue()
    rep["p5_select_default"] = r.select()
    va2 = json.loads((P / "assets/video_assets.json").read_text(encoding="utf-8"))
    rep["after_p5_queue_scan"] = {c: {k: va2["clips"][c].get(k) for k in ("status", "accepted", "stale_reason_pl")}
                                  for c in ("CLIP_003", "CLIP_016")}
except Exception as e:  # noqa: BLE001
    rep["p5_select_default"] = f"ERR {e!r}"
from src.postprocess import engine as ENG
plan = json.loads((P / "editing/final_editing_plan.json").read_text(encoding="utf-8"))
b = ENG.load_project_bundle(P)
rep["export_would_use"] = {c: str(b.clip_paths.get(c).name) for c in ("CLIP_003", "CLIP_016")}
try:
    rep["check_pending_lipsync"] = o.check_pending_lipsync()
except Exception as e:  # noqa: BLE001
    rep["check_pending_lipsync"] = f"ERR {e!r}"
out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(rep, ensure_ascii=False, indent=1))

# ---- 1.0.20: what blocks the export now
rep2 = {}
try:
    o.check_current_sources(plan=plan)
    rep2["check_current_sources"] = "PASS (nothing stale)"
except Exception as e:  # noqa: BLE001
    rep2["check_current_sources"] = f"BLOCKED: {e}"
from src.editing import renderer as REND
try:
    REND.export_guard(plan, b, 480, 854, "crop")
    rep2["renderer_export_guard"] = "PASS"
except Exception as e:  # noqa: BLE001
    rep2["renderer_export_guard"] = f"BLOCKED: {e}"
rep["export_guard_1_0_20"] = rep2
out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(rep2, ensure_ascii=False, indent=1))
