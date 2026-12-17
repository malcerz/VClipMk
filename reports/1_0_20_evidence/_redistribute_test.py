"""1.0.20 evidence: even spread of the GothicMetal A2V start images over the six singing shots (copy of the project).
Before / after: bank picture SHA-256, look (near-duplicate group), crop, film currency; camera moves of the A2V jobs."""
import src  # noqa: F401
import json, sys
from pathlib import Path
from src.production.orchestrator import Orchestrator
from src.videogen import currency as CUR
from src.lipsync import a2v as A2V

P = Path(sys.argv[1]); out = Path(sys.argv[2])
pj = json.loads((P / "production/production.json").read_text(encoding="utf-8"))
o = Orchestrator(P, pj["audio"])
clips, band, aspect = o._a2v_plan()
ids = [c["id"] for c in clips]


def snap():
    from src.clipbank.store import default_bank
    store = o.image_store()
    cur = o._a2v_current(store, clips, default_bank(), band)
    ia, va = o.state.images(), o.state.videos()
    rows = []
    for cid in ids:
        im = store.chosen_image(f"clip:{cid}:start") or {}
        cc = CUR.clip_currency(ia, va, cid)
        rows.append({"clip_id": cid, "image_id": im.get("id"), "image_sha256": im.get("sha256"),
                     "bank_sha256": cur.get(cid, (None,))[0], "crop": im.get("a2v_crop"), "look": im.get("a2v_look"),
                     "size": [im.get("width"), im.get("height")], "manual": bool(im.get("a2v_manual")),
                     "film": (va["clips"].get(cid) or {}).get("chosen"), "film_status": (va["clips"].get(cid) or {}).get("status"),
                     "film_current": cc["current"]})
    return rows


rep = {"band": band, "aspect": aspect, "timeline_order": ids, "before": snap()}
rep["candidates_CLIP_018"] = o.a2v_bank_candidates("CLIP_018")
rep["changes"] = o.redistribute_a2v_start_images()
rep["after"] = snap()
rep["second_run_changes"] = o.redistribute_a2v_start_images()  # idempotent
rep["pending_a2v"] = o.pending_a2v()
rep["camera_moves"] = A2V.camera_moves(ids)
# manual alternative: CLIP_023 -> the other near-duplicate of its look
cand = o.a2v_bank_candidates("CLIP_023")
alt = next(r for r in cand["rows"] if not r["current"] and not r["neighbour_conflict"])
o.choose_a2v_bank_image("CLIP_023", alt["sha256"])
rep["manual_choice"] = {"clip_id": "CLIP_023", "chosen_bank_sha256": alt["sha256"], "crop": alt["crop"]}
rep["after_manual"] = snap()
rep["third_run_keeps_manual"] = o.redistribute_a2v_start_images()
for r in rep["candidates_CLIP_018"]["rows"]:
    r.pop("path", None)
out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
for k in ("before", "after", "after_manual"):
    print(k)
    for r in rep[k]:
        print("  ", r["clip_id"], (r["bank_sha256"] or "")[:10], r["look"], r["crop"], r["size"], r["film_status"], r["film_current"], "manual" if r["manual"] else "")
print("changes", [(c["clip_id"], c["from"][:10], c["to"][:10]) for c in rep["changes"]])
print("second", rep["second_run_changes"], "third", rep["third_run_keeps_manual"])
print("pending_a2v", rep["pending_a2v"]); print("camera", rep["camera_moves"])
