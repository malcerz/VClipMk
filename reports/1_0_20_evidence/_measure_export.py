"""1.0.20 evidence: measure the real A2V drift + audio offset of an exported file against its plan."""
import src  # noqa: F401
import json, sys
from pathlib import Path
from src.editing import sync_verify as SV
from src.editing.validation import load_project_bundle

P, mp4, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
plan = json.loads((P / "editing/final_editing_plan.json").read_text(encoding="utf-8"))
b = load_project_bundle(P, probe_clips=True)
anchors = SV.anchors_from_assets(b.video_assets)
pv = SV.validate_plan(plan, anchors, b.clip_probes)
W, H = int(plan["video"]["width"]), int(plan["video"]["height"])
rg = SV.validate_render_graph(plan, b, anchors, W, H)
m = SV.measure_render_sync(mp4, plan, {k: v for k, v in b.clip_paths.items()}, anchors, W, H)
au = [SV.measure_audio_offset(mp4, b.audio_path, at_s=t) for t in (35.0, 84.0, 129.0)]
res = {"export": mp4.name, "plan_check": {k: pv[k] for k in ("pass", "checked_shots", "max_abs_error_frames", "issues")},
       "ffmpeg_graph": rg, "measured": m, "audio_offset": au}
out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps({"plan": pv["pass"], "plan_max": pv["max_abs_error_frames"], "graph": rg["pass"],
                  "measured": [(r["shot_id"], r["clip_id"], r.get("measured_drift_frames"), r.get("confidence"), r.get("status"))
                               for r in m["shots"]], "audio": au}, ensure_ascii=False, indent=0))
