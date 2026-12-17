"""1.0.20 evidence: real P6 plan for intensities 0/25/50/75/100 % AFTER the fix — plan validation + the real FFmpeg
filter graph (trim / setpts) for every LTX A2V anchor. The project's final_editing_plan.json is restored afterwards."""
import src  # noqa: F401
import json, shutil, sys
from pathlib import Path
from src.editing import auto as AUTO
from src.editing import sync_verify as SV

P = Path(sys.argv[1]); out = Path(sys.argv[2])
plan_file = P / "editing" / "final_editing_plan.json"
backup = plan_file.with_suffix(".json.matrix_bak")
if plan_file.exists():
    shutil.copy2(plan_file, backup)
rows = []
try:
    for mode in ("script", "dynamic"):
        for inten in (0.0, 0.25, 0.5, 0.75, 1.0):
            for tr in (False, True):
                prep = AUTO.prepare_plan(P, mode=mode, intensity=inten, width=480, height=854,
                                         enable_transitions=tr, allow_draft=True)
                plan, bundle = prep["plan"], prep["bundle"]
                anchors = SV.anchors_from_assets(bundle.video_assets)
                vp = SV.validate_plan(plan, anchors, bundle.clip_probes)
                vg = SV.validate_render_graph(plan, bundle, anchors, 480, 854, "crop")
                cover = {}
                for s in plan["shots"]:
                    if s.get("clip_id") in anchors:
                        cover[s["clip_id"]] = cover.get(s["clip_id"], 0) + int(s["end_frame"]) - int(s["start_frame"])
                rows.append({"mode": mode, "intensity": inten, "transitions": tr, "shots": len(plan["shots"]),
                             "a2v_shots": vp["checked_shots"], "plan_pass": vp["pass"],
                             "plan_max_abs_error_frames": vp["max_abs_error_frames"],
                             "ffmpeg_pass": vg["pass"],
                             "ffmpeg_max_abs_error_frames": max((abs(r["error_frames"]) for r in vg["rows"]), default=0),
                             "ffmpeg_speed_filters_on_anchors": sum(1 for r in vg["rows"] if r["ffmpeg_speed_filter"]),
                             "anchor_frames": cover, "anchor_frames_total": sum(cover.values()),
                             "issues": [i["message_pl"] for i in vp["issues"] + vg["issues"]],
                             "ffmpeg_rows": vg["rows"] if (inten in (0.0, 1.0) and tr) else None})
                r = dict(rows[-1]); r.pop("ffmpeg_rows")
                print(json.dumps(r, ensure_ascii=False))
finally:
    if backup.exists():
        shutil.copy2(backup, plan_file); backup.unlink()
out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
