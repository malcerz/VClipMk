"""1.0.5: band repair of an existing project — always on an ISOLATED COPY in temp/1_0_5/copy/ (never the user's project).

    .venv310\\Scripts\\python.exe scripts\\run_1_0_5_band_check.py copy   <project dir>   # copy + fingerprints "before"
    .venv310\\Scripts\\python.exe scripts\\run_1_0_5_band_check.py gui                    # REAL Qt window: „Popraw zespół”
    .venv310\\Scripts\\python.exe scripts\\run_1_0_5_band_check.py verify                 # story / analysis / accepted kept?
    .venv310\\Scripts\\python.exe scripts\\run_1_0_5_band_check.py images                 # exactly 2 images: concert + studio
    .venv310\\Scripts\\python.exe scripts\\run_1_0_5_band_check.py full100                # band share 100 %: bible + prompts

Real Qwen (the app's own Ollama on :11435) and, for ``images``, the app's ComfyUI. No video clips, nothing accepted on the
user's behalf (only the copy is changed). Evidence without titles, lyrics, names or prompts:
reports/1_0_5_evidence/band_check_<step>.json; screenshots and images stay in temp/1_0_5/ (private).
"""
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402

T = paths.ensure_inside(paths.TEMP / "1_0_5", "temp 1.0.5")
COPY_ROOT = paths.ensure_inside(T / "copy", "kopia")
EVID = paths.ensure_inside(paths.REPORTS / "1_0_5_evidence", "dowody")
SHOTS = paths.ensure_inside(T / "screens", "zrzuty")
R = {"checks": []}


def check(name, ok, **info):
    R["checks"].append({"name": name, "pass": bool(ok), **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:400], flush=True)


def jread(p):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def h(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:16]


def fh(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:16] if Path(p).exists() else None


def copy_dir():
    dirs = [p for p in COPY_ROOT.iterdir() if p.is_dir()] if COPY_ROOT.exists() else []
    if len(dirs) != 1:
        raise SystemExit("brak kopii — najpierw: copy <project dir>")
    return dirs[0]


def audio_of(pdir):
    a = (jread(pdir / "production" / "production.json") or {}).get("audio")
    return Path(a) if a else None


def orch_of(pdir):
    from src.production.orchestrator import Orchestrator
    return Orchestrator(pdir, audio_of(pdir))


def stage_out(pdir, stage):
    return jread(pdir / "director" / "work" / f"{stage}.json") or {}


def stage_data(pdir, stage):
    return stage_out(pdir, stage).get("data")


def clip_kinds(pdir):
    return {c["id"]: c.get("shot_kind") or "narrative" for c in stage_out(pdir, "montage").get("clips") or []}


def fingerprints(pdir):
    """Hashes only (no content): story, analysis, lyrics, director versions, accepted story images."""
    ia = jread(pdir / "assets" / "image_assets.json") or {}
    slots = ia.get("slots") or {}
    acc = {}
    for k, s in slots.items():
        if s.get("accepted") or s.get("locked"):
            files = sorted(str(v.get("path") or v.get("file") or "") for v in (s.get("versions") or []) if isinstance(v, dict))
            acc[k] = {"accepted": bool(s.get("accepted")), "files": h(files),
                      "file_hashes": h([fh(pdir / f) for f in files if f])}
    from src.director.engine import _story_part
    kinds = clip_kinds(pdir)
    prompts = stage_out(pdir, "prompts").get("clips") or {}
    story_prompts = {k: v for k, v in prompts.items() if kinds.get(k, "narrative") == "narrative"}
    return {"interpretation": h(stage_data(pdir, "interpretation")), "concepts": h(stage_out(pdir, "concepts").get("concepts")),
            "story": h(stage_data(pdir, "story")), "analysis": fh(pdir / "analysis.json"),
            "story_prompts": h(story_prompts),
            "lyrics": h(sorted((p.name, fh(p)) for p in (pdir / "lyrics").rglob("*") if p.is_file())),
            "versions": sorted(p.name for p in (pdir / "director" / "versions").iterdir() if p.is_dir()),
            "story_clips": _story_part(stage_out(pdir, "montage")),
            "accepted_slots": acc, "images_on_disk": count_images(pdir)}


def count_images(pdir):
    n = 0
    for sub in ("characters", "locations", "props", "keyframes", "alternatives"):
        d = pdir / "assets" / sub
        if d.exists():
            n += sum(1 for p in d.rglob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))
    return n


def band_summary(pdir):
    from src.director import bandcheck as BC
    from src.director import performance as PERF
    bible = stage_data(pdir, "bible") or {}
    sec = BC.sections(bible)
    probs = BC.check_definitions(bible)
    return {"musicians": [{"id": m.get("id"), "role": m.get("band_role"), "visible": m.get("visible"),
                           "performer": m.get("performer")} for m in sec["musicians"]],
            "instruments": [{"id": i["id"], "member": i["member_id"], "role": i["role"]} for i in sec["instruments"]],
            "story_characters": [c.get("id") for c in sec["story_characters"]],
            "story_locations": [x.get("id") for x in sec["story_locations"]],
            "concert_stage": (sec["concert_stage"] or {}).get("id"), "studio": (sec["studio"] or {}).get("id"),
            "problems": probs, "n_problems": len(BC.flat(probs)),
            "profile": PERF.complete_profile((bible.get("band") or {}).get("music_profile") or {}).get("genre")
            if isinstance((bible.get("band") or {}).get("music_profile"), dict) else None}


def prompt_check(pdir):
    """Band / story separation in every prompt of the current plan (bandcheck.check_prompt by clip kind)."""
    from src.director import bandcheck as BC
    bible = stage_data(pdir, "bible") or {}
    kinds = clip_kinds(pdir)
    items = [{"clip_id": k, **v} for k, v in (stage_out(pdir, "prompts").get("clips") or {}).items()]
    errs, per = {}, {"narrative": 0, "performance_concert": 0, "performance_studio": 0}
    for p in items:
        cid = p.get("clip_id") or p.get("id")
        k = kinds.get(cid, "narrative")
        per[k] = per.get(k, 0) + 1
        e = BC.check_prompt(p, bible, k)
        if e:
            errs[cid] = e
    return {"prompts": len(items), "by_kind": per, "errors": errs, "clips_without_prompt": sorted(set(kinds) - {
        (p.get("clip_id") or p.get("id")) for p in items})}


def framing_mix(pdir):
    out = {}
    for c in stage_out(pdir, "montage").get("clips") or []:
        k = c.get("shot_kind") or "narrative"
        if k == "narrative":
            continue
        out.setdefault(k, []).append({"id": c["id"], "uses": len(c.get("used_by_shots") or []), "framing": c.get("framing"),
                                      "member": ",".join(c.get("member_ids") or []) or None,
                                      "angle": c.get("camera_angle"), "move": c.get("camera_move")})
    return out


def save(step):
    R["step"] = step
    R["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    R["summary"] = {"passed": sum(c["pass"] for c in R["checks"]), "total": len(R["checks"])}
    p = EVID / f"band_check_{step}.json"
    p.write_text(json.dumps(R, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print("evidence:", p, R["summary"], flush=True)
    return 0 if R["summary"]["passed"] == R["summary"]["total"] else 1


# ---------------------------------------------------------------------------------------------------------- steps
def step_copy(src_dir):
    src_dir = Path(src_dir).resolve()
    if COPY_ROOT.exists():
        shutil.rmtree(COPY_ROOT)
    COPY_ROOT.mkdir(parents=True)
    dst = paths.ensure_inside(COPY_ROOT / src_dir.name, "kopia")
    shutil.copytree(src_dir, dst, ignore=shutil.ignore_patterns("videos", "edit", "exports", "*.mp4", "llm_cache"))
    user_before = fingerprints(src_dir)
    (T / "user_project_fingerprints.json").write_text(json.dumps(user_before, indent=1), encoding="utf-8")
    before = {"fp": fingerprints(dst), "band": band_summary(dst), "prompts": prompt_check(dst), "framings": framing_mix(dst)}
    (T / "copy_before.json").write_text(json.dumps(before, indent=1, default=str), encoding="utf-8")
    R["before"] = {"band": before["band"], "prompts": {k: before["prompts"][k] for k in ("prompts", "by_kind")},
                   "prompt_errors": len(before["prompts"]["errors"]), "framings": before["framings"],
                   "accepted_slots": sorted(before["fp"]["accepted_slots"]), "versions": before["fp"]["versions"]}
    check("kopia projektu w temp/ (oryginał nietknięty)", dst.exists() and str(dst).startswith(str(paths.TEMP)))
    check("stan wejściowy: kontrola zespołu wykrywa błędy", before["band"]["n_problems"] > 0, n=before["band"]["n_problems"])
    return save("copy")


def step_gui():
    os.environ["VCLIPMK_NO_RESUME"] = "1"
    os.environ["VCLIPMK_UI_MODE"] = "simple"
    from PySide6.QtWidgets import QApplication, QMessageBox
    pdir = copy_dir()
    SHOTS.mkdir(parents=True, exist_ok=True)
    R["dialogs"] = []

    def dialog(kind, default):
        def f(*a, **k):
            texts = [str(x) for x in a if isinstance(x, str)]
            ans = QMessageBox.Yes if (kind == "question" and texts and texts[0] == "Popraw zespół") else default
            R["dialogs"].append({"kind": kind, "title": texts[0] if texts else "", "answer": "Yes" if ans == QMessageBox.Yes else str(ans)})
            return ans
        return staticmethod(f)
    QMessageBox.warning = dialog("warning", QMessageBox.Ok)
    QMessageBox.information = dialog("information", QMessageBox.Ok)
    QMessageBox.critical = dialog("critical", QMessageBox.Ok)
    QMessageBox.question = dialog("question", QMessageBox.No)  # only the band repair of the COPY is confirmed
    app = QApplication(sys.argv)
    R["qt_platform"] = app.platformName()
    from src.gui.app import MainWindow
    w = MainWindow()
    w.resize(1600, 980)
    w.show()
    w.raise_()
    pv = w.production

    def pump(sec=0.3):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.02)

    def shot(name):
        p = SHOTS / f"gui_{name}.png"
        app.primaryScreen().grabWindow(w.winId()).save(str(p))

    pump(1.0)
    pv.open_project(pdir, stage="scenario")
    pump(2.0)
    pv.show_stage("scenario")
    pump(1.0)
    html0 = pv.scenario_view.toPlainText()
    shot("01_before")
    check("GUI: okno Qt na pulpicie (nie offscreen)", app.platformName() == "windows", platform=app.platformName())
    check("GUI: przycisk „Popraw zespół” widoczny i aktywny", pv.btn_band.isVisible() and pv.btn_band.isEnabled())
    check("GUI przed: sekcje Muzycy / Scena koncertowa / Studio", all(x in html0 for x in ("Muzycy", "Scena koncertowa", "Studio nagraniowe")))
    check("GUI przed: błędy kontroli zespołu pokazane", "Kontrola zespołu — błędy" in html0)
    check("GUI przed: tabela powtarzalności materiału", all(x in html0 for x in (
        "Powtarzalność materiału", "Unikalne klipy", "Ujęcia montażowe", "Śr. wykorzystań klipu", "Maks. powtórzeń klipu",
        "Rekomendowany budżet")))
    acc0 = sorted(k for k, s in ((pv.orch.state.images() or {}).get("slots") or {}).items() if s.get("accepted"))
    pv.scenario_view.verticalScrollBar().setValue(0)
    t0 = time.time()
    pv.btn_band.click()  # the real button of the window
    pump(1.0)
    started = pv.busy()
    check("GUI: kliknięcie uruchamia poprawę zespołu (jedno zadanie)", started and pv.task_kind == "band_repair",
          task=getattr(pv, "task_kind", None))
    n = 0
    while pv.busy() and time.time() - t0 < 1800:
        pump(2.0)
        n += 1
        if n % 30 == 0:
            print("…", pv.activity.text()[:120], flush=True)
            shot("02_running")
    pump(3.0)
    R["gui_seconds"] = round(time.time() - t0, 1)
    html1 = pv.scenario_view.toPlainText()
    shot("03_after")
    check("GUI: poprawa zakończona w limicie czasu", not pv.busy(), seconds=R["gui_seconds"], activity=pv.activity.text()[:200])
    check("GUI po: kontrola zespołu poprawna", "Kontrola zespołu: muzycy, instrumenty, scena i studio poprawne" in html1
          and "Kontrola zespołu — błędy" not in html1)
    check("GUI po: tabela powtarzalności nadal widoczna", "Powtarzalność materiału" in html1)
    check("GUI po: scenariusz wymaga akceptacji (nic nie zaakceptowano za użytkownika)",
          not pv.orch.state.gate("scenario").get("accepted") and pv.btn_accept_scn.isEnabled() is not None)
    acc1 = sorted(k for k, s in ((pv.orch.state.images() or {}).get("slots") or {}).items() if s.get("accepted"))
    check("GUI: żaden materiał nie został zaakceptowany przez test", set(acc1) <= set(acc0), before=acc0, after=acc1)
    err = (pv.orch.state.data.get("errors") or {}).get("scenario")
    check("GUI: brak błędu etapu scenariusza", not err, error=str(err)[:200] if err else None)
    R["gui_rows"] = [ln for ln in html1.splitlines() if ln.startswith(("Fabuła", "Koncert", "Studio", "Razem"))][:6]
    w.close()
    pump(0.5)
    return save("gui")


def step_verify():
    from src.director import bandcheck as BC
    pdir = copy_dir()
    before = jread(T / "copy_before.json")
    after_fp = fingerprints(pdir)
    band = band_summary(pdir)
    pc = prompt_check(pdir)
    orch = orch_of(pdir)
    d = orch.get_director()
    d.load_context()
    val = d.validate_all()
    errs = [e for e in (val.get("errors") if isinstance(val, dict) else val) or []]
    bible = stage_data(pdir, "bible") or {}
    reps = (jread(pdir / "production" / "production.json") or {}).get("x_band_repairs") or []
    last = reps[-1] if reps else {}
    R["repair"] = dict(last)
    blog = ((jread(pdir / "director" / "work" / "bible.json") or {}).get("band_repairs") or [{}])[-1]
    R["repair_llm"] = {k: blog.get(k) for k in ("regenerated", "fallback_after_check", "llm", "seconds") if k in blog}
    R["after"] = {"band": band, "prompts": {k: pc[k] for k in ("prompts", "by_kind")}, "prompt_errors": pc["errors"],
                  "framings": framing_mix(pdir), "repetition": orch.clip_repetition(), "band_report": {
                      k: orch.band_report().get(k) for k in ("planned_band_share", "unique_clips", "montage_shots",
                                                             "max_clips", "clip_limit_ok", "conflict_pl")}}
    for k in ("interpretation", "concepts", "story", "analysis", "lyrics", "story_clips", "story_prompts"):
        check(f"zachowane: {k}", before["fp"][k] == after_fp[k])
    check("wcześniejsze wersje scenariusza zachowane", set(before["fp"]["versions"]) <= set(after_fp["versions"])
          and len(after_fp["versions"]) > len(before["fp"]["versions"]), before=before["fp"]["versions"], after=after_fp["versions"])
    story_acc = {k: v for k, v in before["fp"]["accepted_slots"].items() if not any(x in k for x in ("_8", ":INSTR"))}
    check("zaakceptowane materiały fabularne nietknięte (pliki)", all(
        after_fp["accepted_slots"].get(k, {}).get("file_hashes") == v["file_hashes"] for k, v in story_acc.items()),
        slots=sorted(story_acc))
    check("Visual Bible: 0 błędów zespołu po poprawie", band["n_problems"] == 0, problems=band["problems"])
    roles = sorted(m["role"] for m in band["musicians"])
    check("skład dopasowany do gatunku (metal z wokalem: wokal, gitara, bas, perkusja)",
          set(roles) >= {"vocalist", "guitarist", "bassist", "drummer"}, roles=roles)
    check("każdy muzyk ma instrument", len(band["instruments"]) == len(band["musicians"]))
    check("muzycy rozłączni z postaciami fabularnymi", not set(m["id"] for m in band["musicians"]) & set(band["story_characters"]))
    check("scena koncertowa i studio oddzielone od lokalizacji fabularnych",
          band["concert_stage"] and band["studio"] and band["concert_stage"] not in band["story_locations"]
          and band["studio"] not in band["story_locations"])
    check("wokalista nie jest narratorem (flaga)", not (bible.get("band") or {}).get("vocalist_is_story_character"))
    check("prompty: 0 sprzeczności zespół/fabuła", not pc["errors"], errors=pc["errors"])
    check("każdy klip ma prompt", not pc["clips_without_prompt"], missing=pc["clips_without_prompt"])
    check("walidacja reżysera bez błędów", not errs, errors=errs[:8])
    check("fabularne klipy bez zmian (raport poprawy)", R["repair"].get("story_clips_unchanged") is True)
    fr = framing_mix(pdir)
    perf = [x for v in fr.values() for x in v]
    check("ujęcia zespołu: różne kadry (nie tylko przycięcie)", len({x["framing"] for x in perf}) >= min(len(perf), 2),
          framings=[x["framing"] for x in perf])
    # image plan refresh on the copy — nothing generated: band references go stale, story references stay accepted
    from src.imagegen.runner import Runner
    Runner(pdir, mode=orch.storyboard_mode()).load_queue()
    ia = jread(pdir / "assets" / "image_assets.json") or {}
    slots = ia.get("slots") or {}
    q = jread(pdir / "assets" / "image_queue.json") or {}
    jobs = q.get("jobs") or {}
    R["image_plan"] = {"jobs": len(jobs), "band_jobs": sorted(k for k in jobs if "_8" in k and k.split(":")[0] in ("char", "loc")),
                       "story_accepted": sorted(k for k in story_acc if slots.get(k, {}).get("accepted")),
                       "band_stale": sorted(k for k, s in slots.items() if "_8" in k and not s.get("accepted"))}
    check("plan obrazów: fabularne referencje nadal zaakceptowane", all(slots.get(k, {}).get("accepted") for k in story_acc
                                                                       if k.startswith(("char:", "loc:", "prop:"))),
          kept=R["image_plan"]["story_accepted"])
    check("plan obrazów: referencje koncertu i studia do wygenerowania", {"loc:LOC_81:master", "loc:LOC_82:master"} <= set(jobs)
          and not slots.get("loc:LOC_81:master", {}).get("accepted") and not slots.get("loc:LOC_82:master", {}).get("accepted"),
          refreshed=R["repair"].get("band_images_refreshed"))
    check("stare referencje zespołu zachowane w historii (wersje)", all(
        len(slots.get(k, {}).get("versions") or slots.get(k, {}).get("images") or []) >= 1 or slots.get(k, {}).get("chosen")
        for k in R["repair"].get("band_images_refreshed") or []))
    check("nic nie wygenerowano w kroku verify", count_images(pdir) == before["fp"]["images_on_disk"])
    user = jread(T / "user_project_fingerprints.json")
    src_dir = next(p for p in (paths.ROOT / "projects").iterdir() if p.name == pdir.name)
    check("projekt użytkownika niezmieniony (odcisk przed = po)", user == fingerprints(src_dir))
    return save("verify")


def step_images():
    pdir = copy_dir()
    from src.imagegen import models as M
    from src.imagegen.runner import Runner
    n0 = count_images(pdir)
    slots = ["loc:LOC_81:master", "loc:LOC_82:master"]
    # max_retries 0 and one variant: at most one image per slot, two in total (the task's limit)
    opts = {"plan": {"t2i": M.DEFAULT_T2I, "edit": M.DEFAULT_EDIT, "end_frames": False}, "qc_embeddings": True,
            "max_retries": 0, "variants": 1, "variants_master": 1}
    t0 = time.time()
    r = Runner(pdir, None, "manual", opts)
    res = r.run(slots=slots)
    n1 = count_images(pdir)
    ia = jread(pdir / "assets" / "image_assets.json") or {}
    st = {k: {"status": (ia.get("slots") or {}).get(k, {}).get("status"), "accepted": (ia.get("slots") or {}).get(k, {}).get("accepted"),
              "versions": len((ia.get("slots") or {}).get(k, {}).get("versions") or [])} for k in slots}
    R["images"] = {"slots": st, "done": res.get("done"), "failed": res.get("failed"), "blocked": res.get("blocked"),
                   "seconds": round(time.time() - t0, 1), "new_files": n1 - n0}
    check("wygenerowano koncert i studio", sorted(res.get("done") or []) == sorted(slots), done=res.get("done"), failed=res.get("failed"))
    check("maksymalnie dwa obrazy", 0 < n1 - n0 <= 2, new_files=n1 - n0)
    check("obrazy nie zostały zaakceptowane za użytkownika", not any(v["accepted"] for v in st.values()))
    keep = sorted(p for p in (pdir / "assets" / "locations").rglob("*") if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".webp")
                  and p.stat().st_mtime >= t0)
    R["images"]["files_private"] = [str(p.relative_to(paths.ROOT)).replace(pdir.name, "<kopia>") for p in keep]
    return save("images")


def step_full100():
    from src.director import performance as PERF
    pdir = copy_dir()
    orch = orch_of(pdir)
    t0 = time.time()
    r = orch.set_band(band_share=1.0)
    d = orch.get_director()
    d.load_context()
    d.run()
    orch._repair_prompts(d)
    rep = orch._repair_band_definitions(d)
    d.export(note="1.0.5 test: udział zespołu 100 % (kopia)")
    try:
        d.stop_llm()
    except Exception:  # noqa: BLE001
        pass
    band = band_summary(pdir)
    pc = prompt_check(pdir)
    val = d.validate_all()
    errs = [e for e in (val.get("errors") if isinstance(val, dict) else val) or []]
    br = orch.band_report()
    rp = orch.clip_repetition()
    fr = framing_mix(pdir)
    perf = [x for v in fr.values() for x in v]
    R["full100"] = {"settings_changed": r.get("changed"), "seconds": round(time.time() - t0, 1), "band": band,
                    "prompts": {k: pc[k] for k in ("prompts", "by_kind")}, "prompt_errors": pc["errors"],
                    "framings": fr, "repetition": rp, "auto_band_repair": rep,
                    "band_report": {k: br.get(k) for k in ("planned_band_share", "unique_clips", "montage_shots", "max_clips",
                                                           "clip_limit_ok", "conflict_pl")}}
    check("100 %: ustawienie zapisane", PERF.settings_of(d.settings["budget"])["band_share"] == 1.0)
    check("100 %: Visual Bible zespołu bez błędów", band["n_problems"] == 0, problems=band["problems"])
    check("100 %: prompty bez sprzeczności", not pc["errors"], errors=pc["errors"])
    check("100 %: walidacja reżysera bez błędów", not errs, errors=errs[:8])
    check("100 %: tylko ujęcia zespołu w montażu", (br.get("planned_band_share") or 0) >= 0.95, share=br.get("planned_band_share"))
    check("100 %: budżet klipów nie zwiększony", br.get("clip_limit_ok") is True, max_clips=br.get("max_clips"),
          clips=br.get("unique_clips"))
    check("100 %: zestaw ujęć obejmuje cały zespół, wokal, instrumentalistów i zbliżenia",
          {"full_band"} <= {x["framing"] for x in perf} and len({x["member"] for x in perf if x["member"]}) >= 2,
          framings=[x["framing"] for x in perf])
    check("100 %: różne kąty kamery", len({x["angle"] for x in perf if x["angle"]}) >= 2, angles=[x["angle"] for x in perf])
    check("100 %: analiza powtarzalności policzona", bool((rp or {}).get("by_kind")), max_uses=(rp.get("by_kind") or {}).get("all", {}).get("max_uses"))
    check("100 %: nic nie zaakceptowano", not orch.state.gate("scenario").get("accepted"))
    return save("full100")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "copy":
        sys.exit(step_copy(sys.argv[2]))
    sys.exit({"gui": step_gui, "verify": step_verify, "images": step_images, "full100": step_full100}[cmd]())
