"""1.0.20 evidence: real P6 plan for intensities 0/25/50/75/100 % — A2V anchor drift BEFORE the fix."""
import src  # noqa: F401
import json, sys
from pathlib import Path
from src.editing import auto as AUTO

P = Path(sys.argv[1]); out = Path(sys.argv[2])
va = json.loads((P / "assets/video_assets.json").read_text(encoding="utf-8"))
anchors = {}
for cid, c in va["clips"].items():
    ls = (va["videos"].get(c.get("chosen")) or {}).get("lipsync") or {}
    if ls.get("active"):
        anchors[cid] = float(ls["audio_start_s"])
rows = []
for mode in ("script", "dynamic"):
    for inten in (0.0, 0.25, 0.5, 0.75, 1.0):
        for tr in (False, True):
            prep = AUTO.prepare_plan(P, mode=mode, intensity=inten, width=480, height=854, enable_transitions=tr,
                                     allow_draft=True)
            plan = prep["plan"]
            worst = 0.0; bad = []; cover = {}
            for s in plan["shots"]:
                cid = s.get("clip_id")
                if cid not in anchors:
                    continue
                fps = 24.0
                exp_in = (float(s["start"]) - anchors[cid]) * fps
                drift = int(s.get("source_in_frame", 0)) - exp_in
                worst = max(worst, abs(drift))
                cover[cid] = cover.get(cid, 0) + int(s["end_frame"]) - int(s["start_frame"])
                if abs(drift) > 1 or abs(float(s.get("speed") or 1) - 1) > 1e-6:
                    bad.append(f"{s['id']}:{cid} drift={drift:+.1f}f speed={s.get('speed')}")
            rows.append({"mode": mode, "intensity": inten, "transitions": tr, "shots": len(plan["shots"]),
                         "a2v_shots": sum(1 for s in plan["shots"] if s.get("clip_id") in anchors),
                         "worst_drift_frames": round(worst, 2), "bad": bad, "anchor_frames": cover})
            print(json.dumps(rows[-1], ensure_ascii=False))
out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
