"""Summarise monitor_c_writes.py results (temp/p4/monitor/*.json) into one
evidence file: per run the non-noise C: writers grouped by top directory and
the Python write-guard violations. Paths are already anonymised (%USERPROFILE%).

python scripts/summarize_c_monitor.py <monitor dir> <out.json>
"""
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402

B = "\\"


def main():
    src_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
    runs = []
    for f in sorted(src_dir.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if "groups" not in d:
            continue
        by_dir = Counter()
        for g in d["groups"]:
            if g["class"] != "noise":
                by_dir[B.join(g["dir"].split(B)[:4])] += g["count"]
        runs.append({"label": d["label"], "started": d["started"], "seconds": d["seconds"], "events": d["events"],
                     "classes": d["classes"], "exit_code": d.get("exit_code"),
                     "write_guard_violations": len(d.get("write_guard_log") or []),
                     "non_noise_by_dir": dict(by_dir.most_common())})
    out = paths.ensure_inside(out.resolve(), "podsumowanie monitora")
    out.write_text(json.dumps({"runs": runs}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(runs)} runs → {out}")


if __name__ == "__main__":
    main()
