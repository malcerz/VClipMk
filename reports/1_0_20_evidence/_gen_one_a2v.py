"""1.0.20 evidence: generate ONE A2V take (P5, LTX-2.5 A2V) on the project copy after the start image changed, through
the real orchestrator path (run_shots -> ComfyUI worker with paths.child_env())."""
import src  # noqa: F401
import json, sys, time
from pathlib import Path
from src.production.orchestrator import Orchestrator

P = Path(sys.argv[1]); cids = sys.argv[2].split(",")
pj = json.loads((P / "production/production.json").read_text(encoding="utf-8"))
o = Orchestrator(P, pj["audio"])
print("storyboard gate", o.state.gate("storyboard"))
t0 = time.time()
o.run_shots(clips=cids)
print("done in", round(time.time() - t0, 1), "s")
va = json.loads((P / "assets/video_assets.json").read_text(encoding="utf-8"))
for cid in cids:
  c = va["clips"][cid]
  v = va["videos"][c["chosen"]]
  print(json.dumps({"chosen": c["chosen"], "status": c.get("status"), "start_frame_sha256": v.get("start_frame_sha256"),
                  "lipsync": v.get("lipsync"), "prompt": v.get("prompt")}, ensure_ascii=False, indent=1))
