"""1.0.20 evidence: REAL exports (orchestrator.run_edit -> P6 plan -> P7 VSR -> FFmpeg) of the test copy at montage
intensities 0/25/50/75/100 %, each measured: plan check, the FFmpeg trim of every A2V anchor, frame matching of the
rendered file against the A2V takes and the audio offset against the original song."""
import src  # noqa: F401
import copy, json, sys, time
from pathlib import Path
from src.editing import sync_verify as SV
from src.editing.validation import load_project_bundle
from src.production.orchestrator import Orchestrator

P, out = Path(sys.argv[1]), Path(sys.argv[2])
levels = [float(x) for x in (sys.argv[3] if len(sys.argv) > 3 else "0,0.25,0.5,0.75,1").split(",")]
trans = len(sys.argv) > 4 and sys.argv[4] == "transitions"
pj = json.loads((P / "production/production.json").read_text(encoding="utf-8"))
o = Orchestrator(P, pj["audio"])
base = copy.deepcopy((pj.get("x_edit") or {}).get("settings"))
rows = json.loads(out.read_text(encoding="utf-8")) if out.exists() else []
for lvl in levels:
    es = {**base, "intensity": lvl, "transitions": trans}
    dst = P / "exports" / f"matrix_i{int(lvl * 100):03d}{'_tr' if trans else ''}.mp4"
    t0 = time.time()
    rec = o.run_edit(es, output_path=dst)
    plan = json.loads((P / "editing/final_editing_plan.json").read_text(encoding="utf-8"))
    b = load_project_bundle(P, probe_clips=True)
    anchors = SV.anchors_from_assets(b.video_assets)
    W, H = int(plan["video"]["width"]), int(plan["video"]["height"])
    m = SV.measure_render_sync(dst, plan, dict(b.clip_paths), anchors, W, H)
    au = [SV.measure_audio_offset(dst, b.audio_path, at_s=t) for t in (35.0, 84.0, 129.0)]
    a2v = rec.get("a2v_sync") or {}
    row = {"intensity": lvl, "transitions": trans, "export": dst.name, "seconds": round(time.time() - t0, 1),
           "shots": len(plan["shots"]), "a2v_shots": sum(1 for s in plan["shots"] if s.get("clip_id") in anchors),
           "export_record_a2v_sync": a2v, "measured": m, "audio_offset": au,
           "anchors": [{"shot_id": s["id"], "clip_id": s["clip_id"], "timeline_frames": [s["start_frame"], s["end_frame"]],
                        "source_in_frame": s["source_in_frame"], "speed": s.get("speed"),
                        "song_anchor_s": anchors[s["clip_id"]]["audio_start_s"]}
                       for s in plan["shots"] if s.get("clip_id") in anchors]}
    rows = [r for r in rows if not (r["intensity"] == lvl and r["transitions"] == trans)] + [row]
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"intensity": lvl, "transitions": trans, "shots": row["shots"], "a2v": row["a2v_shots"],
                      "plan": a2v, "measured_max": m["max_abs_drift_frames"], "measured_pass": m["pass"],
                      "per_shot": [(r["clip_id"], r.get("measured_drift_frames"), r.get("confidence"), r["status"]) for r in m["shots"]],
                      "audio_lag_ms": [a["lag_ms"] for a in au]}, ensure_ascii=False))
