"""VClipMk 1.0.4 — storyboard dependency graph, automatic queue, progress, shot variety and band share (no GPU).

Pure data tests of ``src/production/sbgraph.py``, ``src/imagegen/plan.py`` (variety, identity-only reference wording),
``src/director/clipcheck.implied_characters`` and a throw-away project in cache/test_1_0_4/ for the orchestrator
(automatic session, continuation after acceptance, band report). Nothing is generated, nothing touches a user project.

Usage: .venv310\\Scripts\\python.exe scripts\\test_1_0_4_units.py [out.json]
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src  # noqa: E402,F401  (J: isolation + write guard)
from src import paths  # noqa: E402

RESULTS = []
TMP = paths.ROOT / "cache" / "test_1_0_4"


def check(name, cond, detail=""):
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:600]})
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""), flush=True)


def _png(p, color, size="96x160"):
    hexc = "0x%02x%02x%02x" % color
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={hexc}:size={size}", "-frames:v", "1", str(p)],
                   env=paths.child_env(), check=True, capture_output=True)
    return p


# ---------------------------------------------------------------------------------------------- graph (pure data)
def _job(slot, deps, stage):
    return {"slot": slot, "stage": stage, "depends_on": deps, "generator": "flux2_klein", "status": "pending"}


def _jobs():
    J = {}
    for k, d, s in [("char:CHAR_82:master", [], 0), ("char:CHAR_82:full_body", ["char:CHAR_82:master"], 1),
                    ("char:CHAR_82:three_quarter", ["char:CHAR_82:master"], 1), ("loc:LOC_82:master", [], 0),
                    ("char:CHAR_90:master", [], 0),
                    ("clip:CLIP_004:start", ["char:CHAR_82:full_body", "loc:LOC_82:master"], 2),
                    ("clip:CLIP_005:start", ["char:CHAR_82:three_quarter"], 2),
                    ("clip:CLIP_006:start", ["char:CHAR_90:master"], 2),
                    ("clip:CLIP_007:start", [], 2), ("clip:CLIP_008:start", [], 2)]:
        J[k] = _job(k, d, s)
    return J


def _slot(img=None, **kw):
    return {"chosen": img, "versions": [img] if img else [], **kw}


def test_graph():
    from src.production import sbgraph as G
    names = G.target_names({"characters": [{"id": "CHAR_82", "role": "guitarist"}, {"id": "CHAR_90", "name_pl": "Stary"}],
                            "locations": [{"id": "LOC_82", "name_pl": "Studio"}]})
    check("nazwy referencji: rola muzyka w dopełniaczu", names["CHAR_82"] == "gitarzysty CHAR_82", names)
    jobs = _jobs()
    images = {f"I{i}": {"path": f"x{i}.png"} for i in range(1, 20)}
    # master of the guitarist generated, not accepted; its full body + 3/4 already generated (same run)
    slots = {"char:CHAR_82:master": _slot("I1", status="generated"), "char:CHAR_82:full_body": _slot("I2", status="generated"),
             "char:CHAR_82:three_quarter": _slot("I3", status="generated"), "loc:LOC_82:master": _slot("I4", accepted=True),
             "clip:CLIP_007:start": _slot("I7", status="rejected"), "clip:CLIP_008:start": _slot(None, status="failed",
                                                                                                    error="CUDA OOM")}
    g = G.Graph(jobs, slots, images, mode="manual", regen_open=["clip:CLIP_007:start"], names=names)
    it = g.item("clip:CLIP_004:start")
    check("klatka czeka na akceptację mastera (nie na widok pochodny) — konkretny powód",
          it["status"] == "waiting_acceptance" and it["reason_pl"] ==
          "Oczekuje na zaakceptowanie referencji gitarzysty CHAR_82 (referencja główna)", it)
    check("status PL „Oczekuje na akceptację”", it["status_pl"] == "Oczekuje na akceptację", it["status_pl"])
    it6 = g.item("clip:CLIP_006:start")
    check("brak referencji → „Oczekuje na referencję …”",
          it6["status"] == "waiting_reference" and it6["reason_pl"].startswith("Oczekuje na referencję postaci „Stary” CHAR_90"), it6)
    check("odrzucony z otwartą regeneracją → „Odrzucony – regeneracja w kolejce”",
          g.item("clip:CLIP_007:start")["status_pl"] == "Odrzucony – regeneracja w kolejce", g.item("clip:CLIP_007:start"))
    it8 = g.item("clip:CLIP_008:start")
    check("nieudane generowanie → „Błąd” z treścią błędu", it8["status"] == "error" and "CUDA OOM" in it8["reason_pl"], it8)
    check("widok pochodny przy niezaakceptowanym masterze nie jest używalny",
          g.usable("char:CHAR_82:full_body")[:2] == (False, False), g.usable("char:CHAR_82:full_body"))
    ov = g.overview(["CLIP_004", "CLIP_005", "CLIP_006", "CLIP_007", "CLIP_008"])
    check("postęp < 100 % przy brakujących klatkach", ov["percent"] < 100 and not ov["complete"], ov["percent"])
    check("osobne liczniki referencji i klatek", ov["references"]["total"] == 5 and ov["frames"]["total"] == 5,
          (ov["references"], ov["frames"]))
    check("kolejność klatek = kolejność montażu", ov["frame_order"][0] == "clip:CLIP_004:start", ov["frame_order"])
    check("master do akceptacji na liście „references_to_accept”", "char:CHAR_82:master" in ov["references_to_accept"],
          ov["references_to_accept"])
    check("w trakcie regeneracji brak komunikatu sukcesu / akcji (kolejka pracuje)",
          ov["user_action_pl"] is None, ov["user_action_pl"])

    # nothing runnable, nothing regenerating: the required user action instead of success
    g2 = G.Graph({k: v for k, v in jobs.items() if k not in ("clip:CLIP_007:start", "clip:CLIP_008:start", "clip:CLIP_006:start",
                                                               "char:CHAR_90:master")},
                 slots, images, mode="manual", names=names)
    ov2 = g2.overview()
    check("brak zadań do uruchomienia → wymagana akcja użytkownika (akceptacja referencji)",
          not ov2["runnable"] and (ov2["user_action_pl"] or "").startswith("Zaakceptuj referencje")
          and "gitarzysty CHAR_82 (referencja główna)" in ov2["user_action_pl"], ov2["user_action_pl"])
    check("brak klatek → nie „complete”, procent < 100", not ov2["complete"] and ov2["percent"] < 100, ov2["percent"])

    # user accepts the master: the derived views become provisional references, both frames runnable at once
    slots2 = json.loads(json.dumps(slots))
    slots2["char:CHAR_82:master"]["accepted"] = True
    g3 = G.Graph(g2.jobs, slots2, images, mode="manual", names=names)
    check("po akceptacji mastera: pełna sylwetka = referencja tymczasowa",
          g3.usable("char:CHAR_82:full_body") == (True, True, None), g3.usable("char:CHAR_82:full_body"))
    ov3 = g3.overview()
    check("po akceptacji mastera CLIP_004 i CLIP_005 od razu w kolejce (bez czekania na widoki)",
          set(ov3["runnable"]) == {"clip:CLIP_004:start", "clip:CLIP_005:start"}, ov3["runnable"])
    check("widoki tymczasowe nie blokują i są oznaczone", set(ov3["references_provisional"]) ==
          {"char:CHAR_82:full_body", "char:CHAR_82:three_quarter"} and not ov3["references_to_accept"], ov3)
    # rejected derived view → pending, the frame waits for its regeneration (no stale reference)
    slots3 = json.loads(json.dumps(slots2))
    slots3["char:CHAR_82:full_body"]["status"] = "rejected"
    g4 = G.Graph(g2.jobs, slots3, images, mode="manual", names=names, regen_open=["char:CHAR_82:full_body"])
    it4 = g4.item("clip:CLIP_004:start")
    check("odrzucona referencja → klatka czeka na jej nową wersję",
          it4["status"] == "waiting_reference" and "pełna sylwetka" in it4["reason_pl"], it4)
    # all frames ready, not accepted → no 100 % success, ask for acceptance
    slots4 = json.loads(json.dumps(slots2))
    slots4["clip:CLIP_004:start"] = _slot("I10", status="generated")
    slots4["clip:CLIP_005:start"] = _slot("I11", status="generated")
    ov5 = G.Graph(g2.jobs, slots4, images, mode="manual", names=names).overview()
    check("wszystkie klatki gotowe → complete, akcja = akceptacja klatek",
          ov5["complete"] and ov5["percent"] == 100.0 and "zaakceptuj" in (ov5["user_action_pl"] or ""), ov5["user_action_pl"])
    check("klatka gotowa ma status „Gotowy”", ov5["items"]["clip:CLIP_004:start"]["status_pl"] == "Gotowy",
          ov5["items"]["clip:CLIP_004:start"])
    # work mode A (auto): no acceptance needed
    g6 = G.Graph(g2.jobs, slots, images, mode="auto", names=names)
    check("tryb automatyczny: niezaakceptowany master jest używalny", g6.usable("char:CHAR_82:master")[0], g6.usable("char:CHAR_82:master"))
    return {"reason_example": it["reason_pl"], "percent_missing": ov["percent"]}


# ---------------------------------------------------------------------------------------------- implied characters
def test_implied():
    from src.director import clipcheck as CC
    common = CC.COMMON_TEXT[0]
    bible = {"characters": [
        {"id": "CHAR_01", "reference_prompt_en": common + " An old fisherman with a grey beard and a worn yellow raincoat "
                                                          "standing on a wooden pier at dawn."},
        {"id": "CHAR_82", "reference_prompt_en": common + " A young guitarist with long black hair in a leather jacket playing "
                                                          "a red electric guitar on stage."}],
        "locations": [{"id": "LOC_01", "reference_prompt_en": "A quiet lake shore with reeds and a wooden pier in the morning mist."}]}
    clip = {"clip_id": "CLIP_001", "character_ids": ["CHAR_01"],
            "image_prompt_en": common + " An old fisherman sits at the lake shore looking at the water."}
    check("wspólne zdanie 9:16 nie „sugeruje” innych postaci", CC.implied_characters(clip, bible) == [],
          CC.implied_characters(clip, bible))
    clip2 = {"clip_id": "CLIP_002", "character_ids": [],
             "image_prompt_en": "A young guitarist with long black hair in a leather jacket playing a red electric guitar on stage, "
                                "smoke and lights."}
    check("dosłowny opis jednej postaci nadal ją dodaje", CC.implied_characters(clip2, bible) == ["CHAR_82"],
          CC.implied_characters(clip2, bible))


# ---------------------------------------------------------------------------------------------- variety + prompt
def _clip(cid, prompt, shot="medium", chars=("CHAR_01",), loc="LOC_01", kind="narrative"):
    return {"neutral": {"clip_id": cid, "keyframe_prompt_en": prompt, "motion_prompt_en": "slow push in",
                        "character_ids": list(chars), "location_id": loc, "prop_ids": [], "shot_type": shot,
                        "shot_kind": kind, "material": "generated"}}


def test_variety():
    from src.imagegen import plan as P
    s = "Vertical 9:16 composition, subject centred, full figure fits the tall frame. "
    base = "An old fisherman with a grey beard sits on the wooden pier by the calm lake at dawn, mist over the water."
    exp = {"queue": {"clips": [
        _clip("CLIP_001", s + base),
        _clip("CLIP_002", s + base.replace("sits", "stands")),
        _clip("CLIP_003", s + base + " He looks down."),
        _clip("CLIP_004", s + "A crowded city market at noon with colourful stalls.", chars=(), loc="LOC_02"),
        _clip("CLIP_010", s + "The band plays on a big stage, lights and smoke.", chars=("CHAR_81", "CHAR_82"), loc="LOC_81",
              kind="performance_concert"),
        _clip("CLIP_011", s + "The band plays on a big stage, lights and smoke, crowd.", chars=("CHAR_81", "CHAR_82"), loc="LOC_81",
              kind="performance_concert")]}}
    v = P.diversify(exp)
    check("pierwsze ujęcie grupy zachowuje kadr reżysera", "CLIP_001" not in v, v)
    check("kolejne prawie identyczne ujęcia dostają różne plany",
          "CLIP_002" in v and "CLIP_003" in v and v["CLIP_002"]["class"] != v["CLIP_003"]["class"]
          and "medium" not in (v["CLIP_002"]["class"], v["CLIP_003"]["class"]), v)
    check("inne miejsce / inne postacie — bez zmian", "CLIP_004" not in v, v)
    check("ujęcia zespołu: wariant z listy zespołu (cały zespół / muzyk / instrument)",
          "CLIP_011" in v and v["CLIP_011"]["framing_en"] in [t for _, _, t in P.PERFORMANCE_VARIANTS], v.get("CLIP_011"))
    p = P._clip_prompt(exp["queue"]["clips"][1])
    q = P.apply_variety(p, v["CLIP_002"])
    check("wariant: kadr na początku, zdanie „full figure” usunięte, akcja zachowana",
          q["image_prompt_en"].startswith(v["CLIP_002"]["framing_en"]) and "full figure" not in q["image_prompt_en"]
          and "stands on the wooden pier" in q["image_prompt_en"] and q["shot_type"] == v["CLIP_002"]["shot_type"], q)
    pc = P._clip_prompt(_clip("CLIP_020", s + base, shot="close_up"))
    check("zbliżenie bez wariantu: zdanie „full figure” usunięte", "full figure" not in P.apply_variety(pc, None)["image_prompt_en"],
          P.apply_variety(pc, None)["image_prompt_en"])
    check("brak wariantu przy innym planie: prompt nietknięty", P.apply_variety(p, None) is p)
    bible = {"characters": [{"id": "CHAR_01", "hair_en": "grey hair", "wardrobe_en": "yellow raincoat"}]}
    kp = P.keyframe_prompt(q, ["char:CHAR_01:full_body", "loc:LOC_01:master"], bible, exp)
    check("referencja = tylko tożsamość (bez pozy, kadru, tła)",
          "not its pose, framing or background" in kp and "do not copy the composition or backgrounds" in kp
          and "not from the viewpoint of that image" in kp, kp)
    check("PLAN_VERSION 1.0.4 (stare kolejki są przebudowywane)", P.PLAN_VERSION == "1.0.4")
    return {"variants": {k: x["class"] for k, x in v.items()}}


# ---------------------------------------------------------------------------------------------- orchestrator
def _project(shots, clips, band_share=0.5, max_clips=5):
    if TMP.exists():
        shutil.rmtree(TMP)
    pdir = TMP / "proj"
    src_dir = TMP / "src"
    pdir.mkdir(parents=True)
    src_dir.mkdir(parents=True)
    audio = src_dir / "song.wav"
    audio.write_bytes(b"")
    ver = pdir / "director" / "versions" / "v001"
    ver.mkdir(parents=True)
    ep = {"range_seconds": [0.0, 60.0], "clips": clips, "shots": shots, "config": {"budget": {"max_clips": max_clips}},
          "performance": {"settings": {"band_share": band_share}, "budget": {"narrative": 3, "performance": 2}}}
    (ver / "editing_plan.json").write_text(json.dumps(ep), encoding="utf-8")
    from src.production.orchestrator import Orchestrator
    return Orchestrator(pdir, audio, on_event=lambda e: None), src_dir


def _plan(band_from=30.0):
    clips = [{"id": "CLIP_001", "shot_kind": "narrative"}, {"id": "CLIP_002", "shot_kind": "narrative"},
             {"id": "CLIP_003", "shot_kind": "narrative"}, {"id": "CLIP_004", "shot_kind": "performance_studio"},
             {"id": "CLIP_005", "shot_kind": "performance_concert"}]
    shots, t, n = [], 0.0, 0
    while t < 60.0:  # 2 s shots; story before band_from, band after (alternating studio/concert)
        if t < band_from:
            cid = f"CLIP_00{1 + n % 3}"
        else:
            cid = "CLIP_004" if n % 2 else "CLIP_005"
        shots.append({"id": f"SHOT_{n:03d}", "start": t, "end": t + 2.0, "clip_id": cid})
        t += 2.0
        n += 1
    return shots, clips


def test_band():
    shots, clips = _plan(30.0)
    o, _ = _project(shots, clips)
    r = o.band_report()
    check("udział zespołu: zadane 50 % = zaplanowane 50 %", r["planned_band_share"] == 0.5 and r["within_tolerance"]
          and r["conflict_pl"] is None, r)
    check("unikalne klipy ≠ ujęcia montażowe (nie mylone)", r["unique_clips_total"] == 5 and r["montage_shots_total"] == 30
          and r["unique_clips"]["performance_concert"] == 1 and r["montage_shots"]["performance_concert"] >= 7, r)
    check("rozkład w czasie piosenki (tercje)", r["band_by_third"][0] == 0.0 and r["band_by_third"][2] == 1.0, r["band_by_third"])
    check("limit klipów AI sprawdzony", r["clip_limit_ok"] and r["max_clips"] == 5, r)
    shots2, clips2 = _plan(48.0)
    o2, _ = _project(shots2, clips2)
    r2 = o2.band_report()
    check("odchylenie > 5 pkt → konkretny konflikt budżetu, budżet bez zmian",
          not r2["within_tolerance"] and "nie jest zmieniany" in (r2["conflict_pl"] or "") and r2["max_clips"] == 5, r2)
    return {"ok": {k: r[k] for k in ("planned_band_share", "seconds", "unique_clips", "montage_shots", "band_by_third")},
            "conflict": {k: r2[k] for k in ("planned_band_share", "deviation_points", "conflict_pl")}}


def test_auto_queue():
    from src.imagegen import plan as P
    shots, clips = _plan(30.0)
    o, src_dir = _project(shots, clips)
    st = o.state
    st.accept("scenario")
    jobs = {k: v for k, v in _jobs().items() if k in ("char:CHAR_82:master", "char:CHAR_82:full_body", "loc:LOC_82:master",
                                                      "clip:CLIP_004:start")}
    q = {"planner": P.PLAN_VERSION, "jobs": jobs}
    (o.pdir / "assets").mkdir(parents=True, exist_ok=True)
    (o.pdir / "assets" / "image_queue.json").write_text(json.dumps(q), encoding="utf-8")
    ims = o.image_store()
    for n, k in enumerate(("char:CHAR_82:master", "char:CHAR_82:full_body", "loc:LOC_82:master"), 1):
        ims.add_image(k, src_path=_png(src_dir / f"r{n}.png", (40 * n, 90, 160)), meta={"seed": n})
    o.accept_images(["loc:LOC_82:master"])
    check("bez sesji automatycznej storyboard_next = []", o.storyboard_next() == [], o.storyboard_next())
    o.set_storyboard_auto(True)
    from src.production.state import ProductionState
    check("sesja automatyczna przetrwa ponowne wczytanie projektu (klucz x_)",
          bool((ProductionState(o.pdir).data.get("x_storyboard_auto") or {}).get("active")))
    ov = o.storyboard_overview()
    check("przed akceptacją mastera: brak zadań, wymagana akcja wskazuje mastera",
          o.storyboard_next() == [] and
          "CHAR_82 (referencja główna)" in (ov["user_action_pl"] or ""), ov["user_action_pl"])
    o.accept_images(["char:CHAR_82:master"])  # the user's decision (synthetic project)
    nxt = o.storyboard_next()
    check("po akceptacji mastera kolejka rusza sama: CLIP_004 do wygenerowania", nxt == ["clip:CLIP_004:start"], nxt)
    check("widok pochodny niezaakceptowany = tymczasowa referencja (nie akceptowany za użytkownika)",
          not o.image_store().slot("char:CHAR_82:full_body").get("accepted")
          and "char:CHAR_82:full_body" in o.storyboard_overview()["references_provisional"])
    calls = []
    import src.imagegen.runner as RUN
    real = RUN.Runner

    class FakeRunner:
        def __init__(self, pdir, mode="manual", **kw):
            calls.append(mode)

        def load_queue(self):
            calls.append("load")
    RUN.Runner = FakeRunner
    try:
        check("kolejka z aktualnego planera nie jest przebudowywana", o.refresh_image_plan() is False and not calls, calls)
        q["planner"] = "1.0.3"
        (o.pdir / "assets" / "image_queue.json").write_text(json.dumps(q), encoding="utf-8")
        check("kolejka starego planera przebudowana (bez generowania)", o.refresh_image_plan() is True and calls == ["manual", "load"],
              calls)
    finally:
        RUN.Runner = real
    st.accept("storyboard")
    check("po akceptacji storyboardu brak automatycznej kontynuacji", o.storyboard_next() == [])
    return {"next_after_accept": nxt}


def test_worker_robustness():
    """Two faults found in the real-GUI repair run of 1.0.4."""
    import threading
    from types import SimpleNamespace
    from src.imagegen.runner import Runner
    TMP.mkdir(parents=True, exist_ok=True)
    qf = TMP / "image_queue.json"
    qf.write_text("{}", encoding="utf-8")
    fake = SimpleNamespace(q={"jobs": {"a": 1}}, qfile=qf)
    fh = open(qf, "r", encoding="utf-8")  # the GUI reading the queue at its refresh (no FILE_SHARE_DELETE on Windows)
    threading.Timer(0.6, fh.close).start()
    err = None
    try:
        Runner.save_queue(fake)
    except Exception as e:  # noqa: BLE001
        err = e
    check("zapis kolejki P4 przy otwartym pliku przez GUI nie kończy procesu (ponawianie)",
          err is None and json.loads(qf.read_text(encoding="utf-8"))["jobs"] == {"a": 1}, err)
    # a slot regenerated after it went stale: status generated + old stale reason -> not stale any more
    shots, clips = _plan(30.0)
    o, src_dir = _project(shots, clips)
    ims = o.image_store()
    rec = ims.add_image("clip:CLIP_001:start", src_path=_png(src_dir / "s1.png", (10, 20, 30), "192x108"), meta={"seed": 1})
    with ims.transaction():
        ims.slot("clip:CLIP_001:start")["stale_reason_pl"] = "nowy plan kadrów 1.0.4"
    st = {i["clip_id"]: i["status"] for i in o.state.storyboard_items()}
    check("pozostałość powodu „nieaktualny” przy nowej wersji nie oznacza klatki jako nieaktualnej",
          st.get("CLIP_001") == "review", st)
    check("„Akceptuj wszystkie poprawne” obejmuje taką klatkę (tylko w projekcie testowym)",
          "clip:CLIP_001:start" in o.accept_all_valid_images(), rec["id"])


def main(argv):
    out = {"started": time.strftime("%Y-%m-%d %H:%M:%S")}
    test_worker_robustness()
    out["graph"] = test_graph()
    test_implied()
    out["variety"] = test_variety()
    out["band"] = test_band()
    out["auto_queue"] = test_auto_queue()
    out["results"] = RESULTS
    out["passed"] = sum(r["ok"] for r in RESULTS)
    out["failed"] = sum(not r["ok"] for r in RESULTS)
    print(f"\n{out['passed']} PASS, {out['failed']} FAIL")
    if len(argv) > 1:
        Path(argv[1]).parent.mkdir(parents=True, exist_ok=True)
        Path(argv[1]).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    if TMP.exists():
        shutil.rmtree(TMP)
    return 0 if not out["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
