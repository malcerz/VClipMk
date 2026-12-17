"""1.0.20 evidence: the export guard refuses a plan whose A2V shot was shifted (+3 source frames), sped up (1.1x) or
trimmed past the take — the cases the old selector clamp / GUI edits could produce. Nothing is rendered."""
import src  # noqa: F401
import copy, json, sys
from pathlib import Path
from src.editing import renderer as REND
from src.editing.validation import load_project_bundle

P, out = Path(sys.argv[1]), Path(sys.argv[2])
plan = json.loads((P / "editing/final_editing_plan.json").read_text(encoding="utf-8"))
b = load_project_bundle(P, probe_clips=True)
W, H = int(plan["video"]["width"]), int(plan["video"]["height"])
idx = next(i for i, s in enumerate(plan["shots"]) if s.get("clip_id") == "CLIP_019")
cases = {"ok": lambda s: None,
         "source_in_plus_3": lambda s: s.update(source_in_frame=int(s["source_in_frame"]) + 3),
         "speed_1_1": lambda s: s.update(speed=1.1),
         "past_take_end": lambda s: s.update(source_in_frame=100)}
rep = {}
for name, fn in cases.items():
    p = copy.deepcopy(plan)
    fn(p["shots"][idx])
    try:
        g = REND.export_guard(p, b, W, H, "crop")
        rep[name] = {"result": "PASS", "ffmpeg_rows": len((g.get("ffmpeg") or {}).get("rows") or [])}
    except RuntimeError as e:
        rep[name] = {"result": "BLOCKED", "message": str(e)}
out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
for k, v in rep.items():
    print(k, v["result"], v.get("message", "")[:220])
