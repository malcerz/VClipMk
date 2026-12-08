"""P4 unit tests: image asset store, plan, workflows, queue rules (no GPU, no model).

    environments\\comfyui\\Scripts\\python.exe scripts\\test_p4_units.py [out.json]
    .venv310\\Scripts\\python.exe scripts\\test_p4_units.py      (Qt image fallback, no Pillow)

Uses the CC BY project (JamendoLyrics "Rxbyn - Bad Side") director export when it
exists, synthetic clips otherwise. Work files: temp/p4/unit (removed at the end).
"""
import copy
import json
import shutil
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.director import clipcheck as CC  # noqa: E402
from src.imagegen import assets as A  # noqa: E402
from src.imagegen import imgutil  # noqa: E402
from src.imagegen import models as M  # noqa: E402
from src.imagegen import plan as P  # noqa: E402
from src.imagegen import workflows as W  # noqa: E402

RESULTS = []
WORK = paths.TEMP / "p4" / "unit"
CCBY = paths.ROOT / "projects" / "Rxbyn_-_Bad_Side_24090af9"


def check(name, cond, detail=""):
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""), flush=True)


def png(path, w, h, color="#336699"):
    imgutil.solid(path, w, h, color)
    return path


# ------------------------------------------------------------------ geometry
def t_geometry():
    for (w, h) in [(1280, 720), (1280, 704), (1024, 576), (1920, 1080), (720, 1280)]:
        kw, kh, err = W.work_size(w, h, 1.0)
        check(f"work_size {w}x{h} → {kw}x{kh} wielokrotność 16", kw % 16 == 0 and kh % 16 == 0)
        check(f"work_size {w}x{h} ≈1 MP", 0.8e6 <= kw * kh <= 1.1e6, kw * kh)
        check(f"work_size {w}x{h} zachowuje proporcje (błąd {err})", abs(err) < 0.02, err)
    # cover crop: a 2:1 image with a red left half and a blue right half → 16:9, never stretched
    src_p = WORK / "two_halves.png"
    try:
        from PIL import Image
        im = Image.new("RGB", (800, 400), (255, 0, 0))
        im.paste((0, 0, 255), (400, 0, 800, 400))
        im.save(src_p)
        dst = WORK / "two_halves_16x9.png"
        imgutil.cover_crop(src_p, dst, 640, 360)
        o = Image.open(dst).convert("RGB")
        check("cover_crop: rozmiar docelowy", o.size == (640, 360), o.size)
        # scale factor = 360/400 = 0.9 → 720 px wide, crop 40 px each side → boundary stays exactly at x=320
        check("cover_crop: bez rozciągania (granica połówek w środku)", o.getpixel((316, 180))[0] > 200 and o.getpixel((324, 180))[2] > 200,
              (o.getpixel((316, 180)), o.getpixel((324, 180))))
        sq = WORK / "square.png"
        Image.new("RGB", (1000, 1000), (0, 255, 0)).save(sq)
        imgutil.cover_crop(sq, WORK / "square_16x9.png", 1280, 720)
        check("cover_crop: kwadrat → 1280×720 (kadrowanie, nie rozciąganie)", imgutil.size(WORK / "square_16x9.png") == (1280, 720))
    except ImportError:
        png(src_p, 800, 400)
        imgutil.cover_crop(src_p, WORK / "x.png", 640, 360)
        check("cover_crop (Qt): rozmiar docelowy", imgutil.size(WORK / "x.png") == (640, 360))


# ------------------------------------------------------------------ asset store
def t_assets():
    proj = WORK / "proj_assets"
    st = A.AssetStore(proj, "unit_test")
    m1 = st.add_image("char:c1:master", src_path=png(WORK / "a.png", 64, 64, "#aa0000"), meta={"model": "test", "seed": 1})
    check("pierwsza wersja wybrana automatycznie", st.slot("char:c1:master")["chosen"] == m1["id"])
    m2 = st.add_image("char:c1:master", src_path=png(WORK / "b.png", 64, 64, "#00aa00"), meta={"model": "test", "seed": 2})
    check("kolejna wersja nie zastępuje wybranej", st.slot("char:c1:master")["chosen"] == m1["id"])
    check("niewybrana wersja w alternatives/", "/alternatives/" in "/" + st.data["images"][m2["id"]]["path"],
          st.data["images"][m2["id"]]["path"])
    # keyframe depending on master v1
    k1 = st.add_image("clip:CL01:start", src_path=png(WORK / "k.png", 1280, 704), video_size=(1280, 720),
                      meta={"references": [{"slot": "char:c1:master", "image": m1["id"], "sha256": m1["sha256"]}]})
    k2 = st.add_image("clip:CL02:start", src_path=png(WORK / "k2.png", 1280, 704), video_size=(1280, 720),
                      meta={"references": [{"slot": "char:c1:master", "image": m1["id"], "sha256": m1["sha256"]}]})
    vr = k1.get("video_ready") or {}
    check("wersja dla generatora wideo 1280×720 obok oryginału", (vr.get("width"), vr.get("height")) == (1280, 720)
          and st.abs(vr["path"]).exists() and st.abs(k1["path"]).exists() and imgutil.size(st.abs(k1["path"])) == (1280, 704))
    st.set_accepted("clip:CL02:start", True)
    st.choose("char:c1:master", m2["id"])
    check("zmiana referencji → zależny obraz nieaktualny", st.slot("clip:CL01:start")["status"] == "stale")
    check("zaakceptowany zależny obraz nie jest nadpisywany (tylko znacznik)",
          st.slot("clip:CL02:start")["status"] == "accepted" and "reference_changed" in st.slot("clip:CL02:start"))
    check("niezależne sloty bez zmian", all(s["status"] != "stale" for k, s in st.data["slots"].items()
                                            if k not in ("clip:CL01:start",)))
    files = [p for p in (proj / "assets").rglob("*.png")]
    check("żaden plik nie został usunięty (4 oryginały + 2 wersje wideo)", len(files) == 6, len(files))
    check("verify(): ścieżki i SHA-256 zgodne", st.verify() == [], st.verify())
    st.set_locked("char:c1:master", True)
    try:
        st.choose("char:c1:master", m1["id"])
        check("zablokowany slot odrzuca zmianę wyboru", False)
    except PermissionError:
        check("zablokowany slot odrzuca zmianę wyboru", True)
    check("blokada ⇒ akceptacja", st.slot("char:c1:master")["accepted"] and not st.can_overwrite("char:c1:master"))
    # second process view: reload sees the same state
    st2 = A.AssetStore(proj)
    check("stan trwały w image_assets.json", st2.slot("char:c1:master")["locked"] and len(st2.data["images"]) == 4)
    imp = st2.import_image("loc:L1:master", png(WORK / "own.png", 300, 200), note="import użytkownika")
    check("import własnego obrazu (PNG, metadane import)", imp["model"] == "import" and imp["width"] == 300)
    need = {"id", "slot", "path", "sha256", "width", "height", "created_at", "status", "qc", "accepted", "locked", "clip_ids",
            "char_ids", "loc_ids", "prop_ids", "thumbnail"}
    check("rekord obrazu zawiera wymagane pola", need <= set(imp), need - set(imp))


# ------------------------------------------------------------------ plan
def synthetic_export():
    bible = {"characters": [
        {"id": "CHAR_A", "name_pl": "A", "face_en": "oval face", "hair_en": "short red hair", "wardrobe_en": "yellow raincoat",
         "invariant_traits_en": ["red hair", "yellow raincoat"]},
        {"id": "CHAR_B", "name_pl": "B", "face_en": "square face", "hair_en": "grey beard", "wardrobe_en": "dark coat",
         "invariant_traits_en": ["grey beard"]},
        {"id": "CHAR_UNUSED", "name_pl": "Nieużywana"}],
        "locations": [{"id": "LOC_1", "name_pl": "peron"}, {"id": "LOC_UNUSED", "name_pl": "x"}],
        "props": [{"id": "PROP_1", "name_pl": "kompas", "description_en": "brass compass"}]}

    def clip(cid, **kw):
        n = {"clip_id": cid, "keyframe_prompt_en": kw.get("img", "A woman on a platform."), "motion_prompt_en": "the camera slowly pushes in",
             "character_ids": kw.get("chars", []), "location_id": kw.get("loc"), "prop_ids": kw.get("props", []),
             "shot_type": kw.get("shot", "medium"), "camera_movement": "dolly_in", "description_pl": "opis",
             "used_by_shots": [f"S_{cid}"]}
        for k in ("character_presence", "material"):
            if k in kw:
                n[k] = kw[k]
        return {"neutral": n}
    clips = [clip("CL1", chars=["CHAR_A"], loc="LOC_1", props=["PROP_1"], shot="close_up"),
             clip("CL2", chars=["CHAR_A", "CHAR_B"], loc="LOC_1", shot="wide"),
             clip("CL3", img="Black screen.", material="black_screen"),
             clip("CL4", chars=["CHAR_B"], img="Only the shadow of the man falls on the wall.",
                  character_presence=[{"character_id": "CHAR_B", "presence": "shadow", "face_visible": False}]),
             clip("CL5", img="Empty platform at dawn, no people.", loc="LOC_1"),
             clip("CL6", chars=["CHAR_A"], img="The woman seen from behind walking away.", shot="medium",
                  character_presence=[{"character_id": "CHAR_A", "presence": "physical", "face_visible": False}])]
    return {"dir": "synthetic", "version": "v000", "bible": bible, "storyboard": {"shots": []},
            "queue": {"clips": clips, "config": {"budget": {"profile": "economy", "width": 1280, "height": 720}}}}


def t_plan():
    exp = synthetic_export()
    jobs = P.build_plan(exp, {"profile": "economy", "width": 1280, "height": 720})
    slots = {j["slot"]: j for j in jobs}
    check("nieużywane elementy bez referencji", not any("UNUSED" in s for s in slots), [s for s in slots if "UNUSED" in s])
    u = P.usage(exp)
    check("użycie postaci rozróżnia cień od obecności",
          [x["presence"] for x in u["char"]["CHAR_B"] if x["clip"] == "CL4"] == ["shadow"], u["char"]["CHAR_B"])
    sh = copy.deepcopy(exp)
    sh["queue"]["clips"] = [c for c in sh["queue"]["clips"] if c["neutral"]["clip_id"] != "CL2"]
    sj = {j["slot"] for j in P.build_plan(sh, {"profile": "economy"})}
    check("postać widoczna wyłącznie jako cień nie dostaje referencji", not any(s.startswith("char:CHAR_B") for s in sj),
          [s for s in sj if "CHAR_B" in s])
    check("CL4 (cień) bez referencji twarzy", not [r for r in slots["clip:CL4:start"]["refs"] if r.startswith("char:")],
          slots["clip:CL4:start"]["refs"])
    check("czarny ekran → proceduralnie, bez modelu AI", slots["clip:CL3:start"]["generator"] == "procedural")
    check("jedna klatka startowa na unikalny CLIP_ID", sum(1 for s in slots if s.startswith("clip:")) == 6)
    check("referencja nadrzędna postaci najpierw (etap 0), widoki z niej (etap 1)",
          slots["char:CHAR_A:master"]["stage"] == 0 and slots["char:CHAR_A:three_quarter"]["refs"] == ["char:CHAR_A:master"])
    check("widoki pochodne generuje model z referencjami",
          slots["char:CHAR_A:three_quarter"]["generator"] == M.DEFAULT_EDIT and slots["char:CHAR_A:master"]["generator"] == M.DEFAULT_T2I)
    check("zbliżenie używa portretu frontalnego", "char:CHAR_A:master" in slots["clip:CL1:start"]["refs"], slots["clip:CL1:start"]["refs"])
    check("plan szeroki używa pełnej sylwetki", "char:CHAR_A:full_body" in slots["clip:CL2:start"]["refs"], slots["clip:CL2:start"]["refs"])
    check("widok z tyłu (twarz niewidoczna) → sylwetka, nie portret",
          "char:CHAR_A:full_body" in slots["clip:CL6:start"]["refs"] and "char:CHAR_A:master" not in slots["clip:CL6:start"]["refs"],
          slots["clip:CL6:start"]["refs"])
    check("ujęcie bez postaci → tekst→obraz", slots["clip:CL5:start"]["generator"] == M.DEFAULT_T2I)
    check("limit referencji na obraz", all(len(j["refs"]) <= P.MAX_REFS for j in jobs))
    check("rozmiar roboczy ≈1 MP, wideo 1280×720", slots["clip:CL1:start"]["video_size"] == [1280, 720]
          and slots["clip:CL1:start"]["width"] * slots["clip:CL1:start"]["height"] <= 1.1e6)
    check("prompt klatki opisuje role obrazów referencyjnych", "image 1" in slots["clip:CL1:start"]["prompt"])
    for j in jobs:
        for d in j["depends_on"]:
            if d not in slots:
                check(f"zależność {j['slot']} → {d} istnieje w planie", False)
    order = [j["slot"] for j in P.order_jobs(jobs)]
    check("kolejność: zależności przed zależnymi",
          all(order.index(d) < order.index(j["slot"]) for j in jobs for d in j["depends_on"] if d in order))
    ends = P.build_plan(exp, {"profile": "economy", "width": 1280, "height": 720}, {"end_frames": True})
    e = {j["slot"]: j for j in ends}
    check("klatka końcowa opcjonalna, z klatki startowej", "clip:CL1:end" in e and e["clip:CL1:end"]["refs"] == ["clip:CL1:start"]
          and "clip:CL1:end" not in slots)
    hi = {j["slot"] for j in P.build_plan(exp, {"profile": "high"})}
    check("profil high: dodatkowe widoki (profil, ubiór, drugi kąt lokalizacji)",
          {"char:CHAR_A:profile", "char:CHAR_A:outfit", "loc:LOC_1:angle_2"} <= hi)
    # real CC BY export (if present)
    vd = P.latest_version(CCBY) if CCBY.exists() else None
    if vd:
        rexp = P.load_export(vd)
        rj = P.build_plan(rexp, (rexp["queue"].get("config") or {}).get("budget") or {})
        uniq = {c["neutral"]["clip_id"] for c in rexp["queue"]["clips"]}
        check(f"CC BY {vd.name}: klatka dla każdego unikalnego klipu ({len(uniq)})",
              {j["target"] for j in rj if j["kind"] == "clip"} == uniq)
        used = P.usage(rexp)
        check("CC BY: referencje tylko dla użytych elementów",
              all(j["target"] in used[j["kind"]] for j in rj if j["kind"] != "clip"))
    else:
        check("CC BY export (pominięty — brak projektu)", True)


# ------------------------------------------------------------------ clipcheck (P3 fixes used by P4)
def t_clipcheck():
    b = synthetic_export()["bible"]
    c = {"clip_id": "X", "image_prompt_en": "A solid red frame with nothing else.", "video_prompt_en": "static", "character_ids": []}
    check("jednolity kolor → proceduralny", CC.is_procedural(c), CC.material_of(c))
    c2 = {"clip_id": "Y", "image_prompt_en": "Her reflection in a rainy shop window.", "video_prompt_en": "static",
          "character_ids": ["CHAR_A"]}
    pres = CC.presence_of(c2, b)
    check("odbicie rozpoznane jako odbicie, nie obecność", pres and pres[0]["presence"] == "reflection", pres)
    c3 = {"clip_id": "Z", "image_prompt_en": "Static shot of a door.", "video_prompt_en": "Fast dolly in towards the door.",
          "camera_movement": "static", "character_ids": []}
    err, _warn = CC.check_camera(c3)
    check("ruch kamery niezgodny z promptem wideo → błąd", bool(err), err)
    c4 = dict(c3, camera_movement="dolly_in")
    err4, _ = CC.check_camera(c4)
    check("zgodny ruch kamery (dolly_in ~ 'dolly in') → bez błędu", not err4, err4)
    # a character described verbatim in the prompt but missing from character_ids (P3 slip seen in the P4 test)
    bi = {"characters": [{"id": "CHAR_N", "reference_prompt_en": "A sketch-style illustration of a young adult with messy hair "
                                                                 "and expressive eyes, wearing simple layered clothes, holding a pen"},
                         {"id": "CHAR_O", "reference_prompt_en": "An old fisherman with a white beard and a blue knitted cap"}]}
    c5 = {"clip_id": "I", "character_ids": [], "image_prompt_en": "Extreme close-up. A sketch-style illustration of a young adult "
          "with messy hair and expressive eyes, wearing simple layered clothes in muted tones, by a window."}
    check("postać opisana w prompcie bez character_ids → wykryta", CC.implied_characters(c5, bi) == ["CHAR_N"],
          CC.implied_characters(c5, bi))
    c6 = {"clip_id": "J", "character_ids": [], "image_prompt_en": "A sketch-style illustration of an empty park with trees."}
    check("krótka wspólna fraza stylu nie oznacza postaci", CC.implied_characters(c6, bi) == [], CC.implied_characters(c6, bi))
    check("postać już w character_ids nie jest dublowana", CC.implied_characters(dict(c5, character_ids=["CHAR_N"]), bi) == [])
    check("napis żądany w kadrze wykryty", CC.requested_text("A notebook page with the text 'all the words' in ink.") == ["all the words"])
    check("apostrof dzierżawczy to nie napis", CC.requested_text("The title of the artist's book and the painter's hat.") == [])
    exp = synthetic_export()
    exp["bible"]["characters"][0]["reference_prompt_en"] = bi["characters"][0]["reference_prompt_en"]
    n = exp["queue"]["clips"][4]["neutral"]
    n["keyframe_prompt_en"] = c5["image_prompt_en"]
    jobs = {j["slot"]: j for j in P.build_plan(exp, {"profile": "economy", "width": 1280, "height": 720})}
    j5 = jobs["clip:CL5:start"]
    check("plan: postać opisana w prompcie dostaje referencję (edycja, nie tekst→obraz)",
          any(r.startswith("char:CHAR_A") for r in j5["refs"]) and j5["generator"] != M.DEFAULT_T2I, (j5["generator"], j5["refs"]))
    # requested caption: removed from the model prompt, kept as a procedural overlay
    cap = "Top-down view of an open notebook. The center of the page contains the text 'all the breaths and words' in a hand-drawn font. Faint pencil hearts."
    clean, texts = CC.without_requested_text(cap)
    check("napis usunięty z promptu modelu, zachowany jako overlay", texts == ["all the breaths and words"]
          and "all the breaths" not in clean and "notebook" in clean and "hearts" in clean and "no text" in clean, clean)
    exp2 = synthetic_export()
    exp2["queue"]["clips"][4]["neutral"]["keyframe_prompt_en"] = cap
    j = {x["slot"]: x for x in P.build_plan(exp2, {"profile": "economy", "width": 1280, "height": 720})}["clip:CL5:start"]
    check("plan: klatka z napisem → text_overlay, prompt bez napisu", j.get("text_overlay") == ["all the breaths and words"]
          and "all the breaths" not in j["prompt"], j.get("text_overlay"))
    # one character in the bible: an unnamed person in the prompt is that character
    sole = {"characters": [{"id": "CHAR_N", "name_pl": "Narrator"}]}
    cl = {"image_prompt_en": "A sketch-style illustration of a young adult with messy hair holding a pen.", "character_ids": []}
    check("jedyna postać Visual Bible: anonimowa osoba w prompcie = ta postać", CC.implied_sole_character(cl, sole) == ["CHAR_N"])
    check("jedyna postać: cień / brak ludzi nie są postacią",
          CC.implied_sole_character({"image_prompt_en": "The shadow of a man on the wall.", "character_ids": []}, sole) == []
          and CC.implied_sole_character({"image_prompt_en": "Empty park, no person in sight.", "character_ids": []}, sole) == [])
    check("kilka postaci: anonimowa osoba niejednoznaczna (bez przypisania)",
          CC.implied_sole_character(cl, exp2["bible"]) == [] and CC.describes_unnamed_person(cl, exp2["bible"]))


# ------------------------------------------------------------------ workflows
def t_workflows():
    g = W.build("zimage_turbo_bf16", "a cat", 1280, 704, 5, prefix="vclipmk/u")
    types = {n["class_type"] for n in g.values()}
    check("Z-Image: oficjalny układ węzłów", {"UNETLoader", "CLIPLoader", "ModelSamplingAuraFlow", "KSampler", "EmptySD3LatentImage",
                                             "VAEDecode", "SaveImage"} <= types, types)
    k = W.build("flux2_klein_4b", "a cat", 1280, 704, 5, refs=["r1.png", "r2.png"], prefix="vclipmk/u")
    n_ref = sum(1 for n in k.values() if n["class_type"] == "ReferenceLatent")
    check("Klein: 2 referencje → ReferenceLatent dla warunku pozytywnego i negatywnego", n_ref == 4, n_ref)
    check("Klein: obraz referencyjny skalowany (bez rozciągania) przed VAEEncode",
          sum(1 for n in k.values() if n["class_type"] == "ImageScaleToTotalPixels") == 2)
    k2 = W.build("flux2_klein_4b", "a dog", 1024, 576, 9, refs=["x.png", "y.png"], prefix="vclipmk/v")
    check("hash szablonu niezależny od promptu, seeda, rozmiaru i plików", W.template_hash(k) == W.template_hash(k2))
    check("hash grafu zależny od promptu", W.graph_hash(k) != W.graph_hash(k2))
    k3 = W.build("flux2_klein_4b_fp8", "a dog", 1024, 576, 9, refs=["x.png"], prefix="vclipmk/v")
    check("hash szablonu różny dla innej liczby referencji / modelu", W.template_hash(k3) != W.template_hash(k))
    info = {}
    for n in k.values():
        info[n["class_type"]] = {"input": {"required": {i: ["X", {"default": 1}] for i in n["inputs"] if i != "resolution_steps"},
                                           "optional": {}}}
    info["ImageScaleToTotalPixels"]["input"]["required"]["extra_required"] = ["INT", {"default": 3}]
    g2, notes = W.adapt(copy.deepcopy(k), info)
    sc = [n for n in g2.values() if n["class_type"] == "ImageScaleToTotalPixels"][0]["inputs"]
    check("adapt: uzupełnia brakujące wymagane wejścia i usuwa nieznane", sc.get("extra_required") == 3 and "resolution_steps" not in sc,
          (sc, notes))
    for gid, g0 in M.GENERATORS.items():
        files_ok = all(f in M.FILES for f in g0["files"].values())
        check(f"rejestr {gid}: pliki w FILES", files_ok)


# ------------------------------------------------------------------ runner queue rules (no server)
def t_runner():
    try:
        from src.imagegen import runner as R
    except Exception as e:  # noqa: BLE001
        check("runner import", False, e)
        return
    exp = synthetic_export()
    proj = WORK / "proj_runner"
    vd = proj / "director" / "versions" / "v001"
    vd.mkdir(parents=True, exist_ok=True)
    (vd / "visual_bible.json").write_text(json.dumps({"bible": exp["bible"]}), encoding="utf-8")
    (vd / "storyboard.json").write_text(json.dumps(exp["storyboard"]), encoding="utf-8")
    (vd / "generation_queue.json").write_text(json.dumps(exp["queue"]), encoding="utf-8")
    R.emit = lambda *a, **k: None
    r = R.Runner(proj, "v001", "manual", {"plan": {}})
    r.load_queue()
    todo = r.select()
    check("kolejka: wszystkie brakujące", len(todo) == len(r.q["jobs"]), (len(todo), len(r.q["jobs"])))
    # procedural clip generated without a server
    job = r.q["jobs"]["clip:CL3:start"]
    rec, _ = r.generate(job, 1)
    check("czarny ekran wygenerowany proceduralnie (bez ComfyUI)", rec["model"] == "procedural" and r.server is None
          and imgutil.size(r.store.abs(rec["path"])) == (job["width"], job["height"]))
    # manual mode: a keyframe waits for accepted references
    refs, why = r.refs_for(r.q["jobs"]["char:CHAR_A:three_quarter"])
    check("tryb ręczny: widok pochodny czeka na referencję nadrzędną", refs is None and ("brak referencji" in why or "Oczekuje na referencję" in why), why)  # 1.0.4 wording
    r.store.add_image("char:CHAR_A:master", src_path=png(WORK / "m.png", 64, 64))
    refs, why = r.refs_for(r.q["jobs"]["char:CHAR_A:three_quarter"])
    check("tryb ręczny: niezaakceptowana referencja blokuje", refs is None and ("akceptac" in why or "zaakceptowanie" in why), why)  # 1.0.4 wording
    r.store.set_locked("char:CHAR_A:master", True)
    refs, why = r.refs_for(r.q["jobs"]["char:CHAR_A:three_quarter"])
    check("referencja zablokowana = zaakceptowana → można generować", refs is not None and len(refs) == 1)
    todo = r.select()
    check("zablokowany obraz pomijany przy automatycznym generowaniu", "char:CHAR_A:master" not in todo)
    todo = r.select(slots=["char:CHAR_A:master"], force=True)
    check("blokada chroni nawet przy wymuszeniu", todo == [])
    todo = r.select(slots=["clip:CL1:start"])
    check("generowanie zaznaczonych dodaje brakujące zależności", "clip:CL1:start" in todo and "loc:LOC_1:master" in todo
          and todo.index("loc:LOC_1:master") < todo.index("clip:CL1:start"), todo)
    # newer director version with a changed prompt → stale (not for locked slots)
    rec5, _ = r.generate(r.q["jobs"]["clip:CL3:start"], 2)
    r.store.choose("clip:CL3:start", rec5["id"])
    q2 = json.loads((vd / "generation_queue.json").read_text(encoding="utf-8"))
    for c in q2["clips"]:
        if c["neutral"]["clip_id"] == "CL5":
            c["neutral"]["keyframe_prompt_en"] = "Empty platform at night, no people."
    vd2 = proj / "director" / "versions" / "v002"
    shutil.copytree(vd, vd2)
    (vd2 / "generation_queue.json").write_text(json.dumps(q2), encoding="utf-8")
    r.store.add_image("clip:CL5:start", src_path=png(WORK / "c5.png", 64, 64),
                      meta={"job_prompt_sha": R.prompt_sha(r.q["jobs"]["clip:CL5:start"]["prompt"])})
    r.store.add_image("char:CHAR_A:full_body", src_path=png(WORK / "fb.png", 64, 64),
                      meta={"job_prompt_sha": "0000000000000000"})
    r.store.set_locked("char:CHAR_A:full_body", True)
    r2 = R.Runner(proj, "v002", "manual", {"plan": {}})
    r2.load_queue()
    check("nowa wersja scenariusza: zmieniony prompt → obraz nieaktualny", r2.store.slot("clip:CL5:start")["status"] == "stale")
    check("nowa wersja scenariusza: niezmieniony klip bez zmian", r2.store.slot("clip:CL3:start")["status"] != "stale")
    check("nowa wersja scenariusza: zablokowany tylko oznaczony", r2.store.slot("char:CHAR_A:full_body")["status"] == "accepted"
          and "scenario_changed" in r2.store.slot("char:CHAR_A:full_body"))
    check("nieaktualny obraz trafia do kolejki", "clip:CL5:start" in r2.select())
    # a job that ends "blocked" restores the slot status (not left as "generating")
    r2.store.add_image("clip:CL2:start", src_path=png(WORK / "c2.png", 64, 64))
    j2 = r2.q["jobs"]["clip:CL2:start"]
    j2.setdefault("attempts", 0)
    pre, why = r2.refs_for(j2)
    res = r2._one(j2, 1) if pre is None else "not-blocked"
    check("zadanie zablokowane przywraca poprzedni status slotu", res == "blocked"
          and r2.store.slot("clip:CL2:start")["status"] == "generated", (res, why, r2.store.slot("clip:CL2:start")["status"]))
    s1 = R.seed_for("p", "clip:CL1:start", 1)
    check("seed deterministyczny i różny dla kolejnych prób", s1 == R.seed_for("p", "clip:CL1:start", 1)
          and s1 != R.seed_for("p", "clip:CL1:start", 2))


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    for t in (t_geometry, t_assets, t_plan, t_clipcheck, t_workflows, t_runner):
        try:
            t()
        except Exception as e:  # noqa: BLE001
            check(f"{t.__name__}: wyjątek {e!r}", False, traceback.format_exc()[-800:])
    ok = sum(r["ok"] for r in RESULTS)
    print(f"\n{ok}/{len(RESULTS)} PASS  (obrazy: {'Pillow' if imgutil.HAVE_PIL else 'Qt'})")
    if out:
        paths.ensure_inside(out.resolve(), "wynik testów").write_text(
            json.dumps({"pass": ok, "total": len(RESULTS), "results": RESULTS}, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.rmtree(WORK, ignore_errors=True)
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
