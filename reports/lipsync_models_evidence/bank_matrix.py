"""1.0.14: ClipBank × band/venue/share/Lip-Sync matrix on the deterministic Director montage (no LLM, no generation)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import src  # noqa
import copy, json, sys
from collections import Counter
from pathlib import Path
from src.director.engine import Director
from src import paths
P = Path(sys.argv[1])  # katalog projektu
A = Path(sys.argv[2])  # plik utworu
d = Director(A, project_dir=P)
base_budget = copy.deepcopy(d.settings["budget"])
rows = []
for band_id in ("auto", "malcerzpostwave_41508f"):
    for venue in ("studio", "concert", "mixed"):
        for share in (0.0, 0.5, 1.0):
            for ls in (True, False):
                b = {**base_budget, "band_share": 1.0, "band_venue": venue, "use_clip_bank": True,
                     "clip_bank_band_id": band_id, "clip_bank_max_share": share, "lipsync_enabled": ls, "aspect": "9:16"}
                d.state["settings"]["budget"] = b  # in memory only: nothing saved
                d.ctx = None
                d.load_context()
                r = d.compute_montage()
                perf = r.get("performance") or {}
                cb = perf.get("clip_bank") or {}
                ls_a = (perf.get("allocation") or {}).get("lipsync") or {}
                kinds = Counter(c.get("shot_kind") for c in r["clips"])
                agg = Counter()
                for rs in (cb.get("rejections") or {}).values():
                    agg.update(rs)
                row = {"band": band_id, "venue": venue, "share": share, "lipsync": ls, "selected_band": cb.get("band_id"),
                       "perf_clips": kinds.get("performance_studio", 0) + kinds.get("performance_concert", 0),
                       "studio": kinds.get("performance_studio", 0), "concert": kinds.get("performance_concert", 0),
                       "matched": cb.get("matched"), "to_generate": cb.get("to_generate"), "unavailable": cb.get("unavailable"),
                       "timeline_share": cb.get("timeline_share"), "lipsync_clips": ls_a.get("lipsync_clips_count"),
                       "lipsync_s": ls_a.get("planned_singing_seconds"), "reason": cb.get("reason_pl"),
                       "top_rejections": agg.most_common(4)}
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False))
Path(sys.argv[1]).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
