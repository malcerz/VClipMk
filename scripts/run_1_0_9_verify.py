"""1.0.9 verification on a COPY of a real project (nothing is generated, no model is loaded).

A: the copy as the user has it (30/40 storyboard frames, 10 band shots without material) — the check before the
   storyboard, the early stop of the storyboard, the re-match of the missing shots only from the same band's bank and
   the automatic continuation of the queue.
B: a second copy with a temporary ClipBank (hard links of the real bank) that gets imported band references — the
   missing shots are planned as new generations of the band's own musicians (no image or video is generated).

Usage: python scripts/run_1_0_9_verify.py "<project folder name>"   — writes reports/1_0_9_evidence/verify.json
"""
import src

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
import zipfile
from pathlib import Path

from src import paths

EVID = paths.ensure_inside(paths.ROOT / "reports" / "1_0_9_evidence", "dowody 1.0.9")
NAMES = ["01_female_vocalist.png", "02_electric_guitarist.png", "03_bass_guitarist.png", "04_drummer.png",
         "05_full_band.png", "06_concert_stage.png", "07_recording_studio.png"]
KEEP = ["analysis.json", "vocal_timeline.json", "beats.csv", "sections.csv", "director/work/interpretation.json",
        "director/work/story.json", "director/work/concepts.json", "director/work/shot_plan.json"]


def make_png(path, i):
    """A valid small PNG of one colour (synthetic test material, no private data)."""
    from PySide6.QtGui import QColor, QImage
    im = QImage(64, 64, QImage.Format.Format_RGB888)
    im.fill(QColor((37 * i) % 256, (91 * i) % 256, (53 * i + 80) % 256))
    if not im.save(str(path), "PNG"):
        raise IOError(path)


def sha(p: Path):
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def fingerprints(pdir: Path):
    out = {k: sha(pdir / k) for k in KEEP}
    for p in sorted((pdir / "lyrics").rglob("*")) if (pdir / "lyrics").exists() else []:
        if p.is_file():
            out[p.relative_to(pdir).as_posix()] = sha(p)
    return out


def video_state(pdir: Path):
    va = json.loads((pdir / "assets" / "video_assets.json").read_text(encoding="utf-8"))
    return {cid: {"chosen": s.get("chosen"), "versions": list(s.get("versions") or []), "accepted": s.get("accepted")}
            for cid, s in (va.get("clips") or {}).items()}


def copy_project(src: Path, suffix: str) -> Path:
    dst = paths.ensure_inside(paths.PROJECTS / f"{src.name}_{suffix}", "kopia projektu")
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    return dst


def orchestrator(pdir: Path):
    from src.production.orchestrator import Orchestrator
    audio = json.loads((pdir / "production" / "production.json").read_text(encoding="utf-8"))["audio"]
    return Orchestrator(pdir, audio)


def plan_counts(pdir: Path):
    st = json.loads((pdir / "director" / "work" / "state.json").read_text(encoding="utf-8"))
    m = json.loads((pdir / "director" / "work" / "montage.json").read_text(encoding="utf-8"))
    clips = [c for c in m.get("clips") or [] if (c.get("shot_kind") or "narrative") != "narrative"]
    return {"band_shots": len(clips), "bank": sum(bool(c.get("bank_clip_id")) for c in clips),
            "over_cap": sum(bool(c.get("bank_over_cap")) for c in clips),
            "blocked": sum(c.get("material") == "bank_unavailable" for c in clips),
            "generate": sum(c.get("consumes_ai_budget", True) and c.get("material") != "bank_unavailable" for c in clips),
            "generate_with_members": sum(bool(c.get("member_ids")) for c in clips if c.get("consumes_ai_budget", True)
                                         and c.get("material") != "bank_unavailable"),
            "distinct_bank_clips": len({c["bank_clip_id"] for c in clips if c.get("bank_clip_id")}),
            "bank_bands": sorted({c["bank_band_id"] for c in clips if c.get("bank_band_id")}),
            "llm_stage_status": {k: v.get("status") for k, v in (st.get("stages") or {}).items()}}


def director_status(orch):
    """Status of every Director stage after a fresh load (needs_update would mean the scenario must be redone)."""
    from src.production.orchestrator import Orchestrator
    fresh = Orchestrator(orch.pdir, orch.audio)
    d = fresh.get_director()
    d.load_context()
    return {k: x.get("status") for k, x in d.status().items()}


def storyboard_summary(orch):
    items = orch.state.storyboard_items()
    ov = orch.storyboard_overview()
    return {"frames": len(items), "accepted": sum(i["status"] == "accepted" for i in items),
            "missing": [i["clip_id"] for i in items if i["status"] != "accepted"],
            "complete": ov["complete"], "percent": ov["percent"], "runnable": len(ov["runnable"]),
            "auto_active": orch.storyboard_auto_active()}


def phase_a(src: Path):
    pdir = copy_project(src, "109verify")
    before_fp, before_vid = fingerprints(pdir), video_state(pdir)
    orch = orchestrator(pdir)
    t0 = time.perf_counter()
    res = {"project_copy": "projekt_" + src.name.rsplit("_", 1)[-1] + "_109verify", "before": {"plan": plan_counts(pdir), "storyboard": storyboard_summary(orch)}}
    cov = orch.bank_coverage()
    res["coverage_before"] = {k: cov.get(k) for k in ("total", "from_bank", "over_cap", "to_generate", "blocked",
                                                      "needs_references_pl", "repairable", "ok", "planned")}
    res["coverage_before"]["proposals"] = [p["label_pl"] for p in cov.get("proposals") or []]
    res["coverage_text"] = orch.coverage_text(cov)
    res["director_status_before"] = director_status(orch)
    chk = orch.scenario_check()
    res["scenario_check_errors"] = chk["errors"][:3]
    res["scenario_check_blocks_accept"] = not chk["ok"] and any("Nierozwiązane ujęcia zespołu" in e for e in chk["errors"])
    try:
        orch.run_storyboard(mode="manual")
        res["storyboard_start_stopped_early"] = False
    except PermissionError as e:
        res["storyboard_start_stopped_early"] = "Uzupełnij brakujące ujęcia" in str(e)
    rep = orch.rematch_missing_bank(prefer_reuse=True, resume=True)
    res["rematch"] = {k: rep.get(k) for k in ("matched", "within_cap", "over_cap", "locked", "to_generate",
                                              "blocked_after", "bank_share_planned", "over_cap_note_pl")}
    res["seconds"] = round(time.perf_counter() - t0, 2)
    res["director_status_after"] = director_status(orch)
    res["after"] = {"plan": plan_counts(pdir), "storyboard": storyboard_summary(orch),
                    "storyboard_next": orch.storyboard_next(), "scenario_accepted": bool(orch.state.gate("scenario").get("accepted"))}
    after_vid = video_state(pdir)
    kept = [cid for cid, v in before_vid.items() if v["chosen"]]
    res["kept_frames"] = {"before_ready": len(kept),
                          "unchanged": sum(after_vid.get(c, {}).get("chosen") == before_vid[c]["chosen"] for c in kept),
                          "versions_kept": all(set(before_vid[c]["versions"]) <= set(after_vid.get(c, {}).get("versions") or [])
                                               for c in before_vid)}
    after_fp = fingerprints(pdir)
    res["unchanged_inputs"] = {"all": before_fp == after_fp, "changed": [k for k in before_fp if before_fp[k] != after_fp.get(k)]}
    return res


def temp_bank_with_references():
    """Hard-linked copy of the real ClipBank on J: (no copy of the MP4 data), with synthetic reference images."""
    real = paths.CLIP_BANK
    tmp = paths.ensure_inside(paths.TEMP / "clipbank_1_0_9", "tymczasowy ClipBank")
    if tmp.exists():
        shutil.rmtree(tmp)
    for sub in ("clips", "thumbnails", "originals", "metadata"):
        for p in (real / sub).rglob("*"):
            if p.is_file():
                d = tmp / p.relative_to(real)
                d.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(p, d)
                except OSError:
                    shutil.copy2(p, d)
    shutil.copytree(real / "bands", tmp / "bands")
    with sqlite3.connect(str(real / "clipbank.sqlite")) as a, sqlite3.connect(str(tmp / "clipbank.sqlite")) as b:
        a.backup(b)
    refs = tmp / "_ref_source"
    refs.mkdir()
    for i, n in enumerate(NAMES):
        make_png(refs / n, i)
    with zipfile.ZipFile(tmp / "_refs.zip", "w") as zf:
        for n in NAMES:
            zf.write(refs / n, f"MalcerzPostWave refs/{n}")
    from src.clipbank.store import ClipBank
    return ClipBank(tmp), tmp / "_refs.zip"


def phase_b(src: Path, band_id: str):
    import src.clipbank.integrate as CBI
    import src.clipbank.store as CBS
    import src.clipbank as CBP
    bank, zpath = temp_bank_with_references()
    patched = [(m, "default_bank", getattr(m, "default_bank")) for m in (CBS, CBI, CBP)]
    for m, name, _ in patched:
        setattr(m, name, lambda: bank)
    try:
        imp = bank.import_band_references(band_id, zpath)
        band = imp["band"]
        res = {"imported": imp["imported"], "unrecognized": imp["unrecognized"],
               "lineup": [{"id": m["id"], "role": m["band_role"], "sings": m["sings"], "instrument": m["instrument_en"],
                           "gender": m.get("gender")} for m in band["lineup"]],
               "venues_with_reference": bank.band_reference_status(band_id)["venues"],
               "references_shared_by_aspects": sorted({str(Path(r).parent) for v in band["references"].values() for r in v})}
        pdir = copy_project(src, "109refs")
        before_vid = video_state(pdir)
        orch = orchestrator(pdir)
        cov = orch.bank_coverage(prefer_reuse=False)
        res["coverage"] = {k: cov.get(k) for k in ("from_bank", "to_generate", "blocked", "needs_references_pl",
                                                   "missing_reference_warnings", "ok", "planned")}
        res["coverage"]["proposals"] = [p["label_pl"] for p in cov.get("proposals") or []]
        rep = orch.rematch_missing_bank(prefer_reuse=False, resume=True)
        res["rematch"] = {k: rep.get(k) for k in ("matched", "within_cap", "over_cap", "to_generate", "blocked_after")}
        res["plan"] = plan_counts(pdir)
        res["director_status_after"] = director_status(orch)
        bible = json.loads((pdir / "director" / "work" / "bible.json").read_text(encoding="utf-8"))["data"]
        res["bible_musicians"] = [{"id": c["id"], "role": c.get("band_role"), "reference": bool(c.get("bank_refs"))}
                                  for c in bible.get("characters") or [] if c.get("performer")]
        q = json.loads((pdir / "assets" / "image_queue.json").read_text(encoding="utf-8"))
        jobs = q.get("jobs") or {}
        res["image_queue"] = {"reference_jobs_from_bank": sum(1 for k, j in jobs.items() if not k.startswith("clip:")
                                                             and (j.get("external_reference") or (j.get("job") or {}).get("external_reference"))),
                              "clip_start_frames": sum(1 for k in jobs if k.startswith("clip:")),
                              "random_reference_generations": sum(1 for k, j in jobs.items() if k.startswith("char:")
                                                                  and not (j.get("external_reference") or (j.get("job") or {}).get("external_reference")))}
        res["storyboard"] = storyboard_summary(orch)
        after_vid = video_state(pdir)
        kept = [c for c, v in before_vid.items() if v["chosen"]]
        res["kept_frames"] = {"before_ready": len(kept),
                              "unchanged": sum(after_vid.get(c, {}).get("chosen") == before_vid[c]["chosen"] for c in kept)}
        return res
    finally:
        for m, name, fn in patched:
            setattr(m, name, fn)


def main():
    name = sys.argv[1]
    src_dir = paths.ensure_inside(paths.PROJECTS / name, "projekt")
    out = {"version": src.__version__, "source_project_sha8": name.rsplit("_", 1)[-1], "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    out["A_bank_reuse"] = phase_a(src_dir)
    band_id = json.loads((src_dir / "production" / "production.json").read_text(encoding="utf-8"))["inputs"]["clip_bank_band_id"]
    out["B_band_references"] = phase_b(src_dir, band_id)
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / "verify.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
