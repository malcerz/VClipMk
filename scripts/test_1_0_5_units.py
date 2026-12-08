"""1.0.5 unit checks: band defined independently of the story, band validation with targeted regeneration, repetition
of material, band shot variety, band-only repair of an existing scenario, safe production-state updates.

    .venv310\\Scripts\\python.exe scripts\\test_1_0_5_units.py

Everything that modifies a project runs on ISOLATED COPIES in temp/1_0_5/ (CC BY test song, synthetic data) — the
user's projects are only hashed before and after (must stay byte-identical). The LLM is a fake (no model is run).
Evidence: reports/1_0_5_evidence/units.json
"""
import hashlib
import json
import re
import shutil
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.director import bandcheck as BC  # noqa: E402
from src.director import budget as B  # noqa: E402
from src.director import performance as PERF  # noqa: E402
from src.director import engine as ENG  # noqa: E402
from src.director.engine import Director  # noqa: E402
from src.production import state as S  # noqa: E402
from test_1_0_3_units import BandFake  # noqa: E402

RESULTS = []
TMP = paths.TEMP / "1_0_5" / "units"
SRC_SONG = paths.ROOT / "projects" / "Lower_Loveday_-_Is_It_Right__84e34482_p71_e2e"  # CC BY (JamendoLyrics)
EVID = paths.REPORTS / "1_0_5_evidence"


def check(name, cond, detail=""):
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:600]})
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""), flush=True)


# ------------------------------------------------------------------ user projects must stay untouched
def user_project_hashes():
    out = {}
    for p in sorted((paths.ROOT / "projects").glob("12*")):
        for f in [p / "production" / "production.json", p / "assets" / "image_queue.json", p / "assets" / "image_assets.json"] + \
                sorted((p / "director" / "work").glob("*.json")):
            if f.exists():
                out[str(f.relative_to(paths.ROOT))] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


# ------------------------------------------------------------------ fake LLM: reproduces the 1.0.4 band errors
NARR_PROMPT = "Portrait of a slim woman with short black hair, red wool scarf, grey coat."


class Fake105(BandFake):
    """3b answers like the broken project: the vocalist copies the narrator, the guitarist is 'voice only', the concert
    stage is the story street and the studio an abstract hand. 3b-fix answers give valid single items."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.fix_calls = []

    def _answer(self, u):
        head = u.split("\n", 1)[0]
        if head.startswith("ETAP 3b — POPRAWA"):
            self.labels.append(head[:60])
            m = re.search(r"muzyka (CHAR_\d+) \(rola (\w+), instrument ([^)]*)\)", head)
            if m:
                self.fix_calls.append(m.group(1))
                role, instr = m.group(2), m.group(3)
                look = {"vocalist": "silver buzz cut", "guitarist": "red mohawk", "bassist": "long blue dreadlocks",
                        "drummer": "bald head with a tattoo", "keyboardist": "white bob haircut"}.get(role, "green beanie")
                play = "singing at a black microphone" if role == "vocalist" else f"playing the {instr}"
                return {"id": m.group(1), "role": role, "name_pl": role, "age_range": "30", "face_en": "sharp jaw",
                        "build_en": "athletic", "hair_en": look, "wardrobe_en": "black denim vest",
                        "distinctive_features_en": "ring on the thumb", "personality_pl": "energiczny",
                        "reference_prompt_en": f"Portrait of a musician with {look}, black denim vest, {play}.",
                        "invariant_traits_en": [look, "black denim vest", "ring on the thumb"]}
            kind = "concert" if "sceny koncertowej" in head else "studio"
            self.fix_calls.append(kind)
            if kind == "concert":
                return {"name_pl": "scena", "architecture_en": "club stage with a drum riser", "era_en": "now",
                        "time_of_day_en": "night", "weather_en": "indoor haze", "lighting_en": "coloured spotlights",
                        "key_elements_en": ["drum riser", "amplifier stacks", "lighting truss"],
                        "reference_prompt_en": "Empty concert stage of a club, amplifier stacks, drum riser, spotlights in haze."}
            return {"name_pl": "studio", "architecture_en": "recording studio live room", "era_en": "now",
                    "time_of_day_en": "evening", "weather_en": "indoor", "lighting_en": "warm lamps",
                    "key_elements_en": ["acoustic panels", "microphones", "mixing console"],
                    "reference_prompt_en": "Empty recording studio live room with acoustic panels, microphones on stands "
                                           "and a mixing console."}
        if head.startswith("ETAP 3b"):
            self.labels.append(head[:60])
            ids = re.findall(r"^(CHAR_\d+) role=(\w+)", u, re.M)
            self.band_prompt = u
            mem = []
            for k, (i, r) in enumerate(ids):
                if r == "vocalist":  # the narrator of the story as the singer
                    mem.append({"id": i, "role": r, "name_pl": "narratorka", "age_range": "30", "face_en": "narrow face",
                                "build_en": "slim", "hair_en": "short black hair", "wardrobe_en": "long grey coat, red wool scarf",
                                "distinctive_features_en": "scar on left cheek", "personality_pl": "cicha",
                                "reference_prompt_en": NARR_PROMPT, "invariant_traits_en": ["short black hair", "red wool scarf",
                                                                                            "long grey coat"]})
                elif r == "guitarist":  # "voice only"
                    mem.append({"id": i, "role": r, "name_pl": "gitara", "age_range": "30", "face_en": "-", "build_en": "-",
                                "hair_en": "-", "wardrobe_en": "-", "distinctive_features_en": "Not visible, voice only",
                                "personality_pl": "-", "reference_prompt_en": "Empty frame with fog and rain, sound of a "
                                                                              "guitar. Never appears visually.",
                                "invariant_traits_en": ["fog", "rain", "tree roots"]})
                else:
                    look = ["long blue dreadlocks", "bald head with a tattoo", "white bob haircut"][k % 3]
                    instr = {"bassist": "bass guitar", "drummer": "drum kit"}.get(r, "keyboard")
                    mem.append({"id": i, "role": r, "name_pl": r, "age_range": "30", "face_en": "round face", "build_en": "tall",
                                "hair_en": look, "wardrobe_en": "orange overalls", "distinctive_features_en": "freckles",
                                "personality_pl": "spokojny", "reference_prompt_en": f"Portrait of a musician with {look}, "
                                                                                     f"orange overalls, playing the {instr}.",
                                "invariant_traits_en": [look, "orange overalls", "freckles"]})
            street = {"name_pl": "ulica", "architecture_en": "brick tenements", "era_en": "1990s", "time_of_day_en": "night",
                      "weather_en": "light rain", "lighting_en": "sodium lamps", "key_elements_en": ["tram tracks"],
                      "reference_prompt_en": "Narrow street with brick tenements at night, wet cobblestones, an elderly man "
                                             "sitting alone."}
            hand = {"name_pl": "abstrakcja", "architecture_en": "dim space", "era_en": "now", "time_of_day_en": "night",
                    "weather_en": "indoor", "lighting_en": "dim", "key_elements_en": ["strings"],
                    "reference_prompt_en": "Abstract view of a hand plucking guitar strings in a dimly lit space."}
            return {"members": mem, "concert_stage": street, "studio": hand, "performance_lighting_en": "cold light",
                    "performance_style_en": "static", "band_link_pl": "brak"}
        return super()._answer(u)


def iso_director(name, band, fake=None, profile="economy"):
    """A Director on an isolated copy (analysis + lyrics of the CC BY song) in temp/1_0_5/units/<name>."""
    dst = paths.ensure_inside(TMP / name, "kopia testowa")
    shutil.rmtree(dst, ignore_errors=True)
    (dst / "lyrics").mkdir(parents=True)
    shutil.copy2(SRC_SONG / "analysis.json", dst / "analysis.json")
    for f in ("lyrics_alignment.json", "lyrics.txt"):
        shutil.copy2(SRC_SONG / "lyrics" / f, dst / "lyrics" / f)
    a = json.loads((dst / "analysis.json").read_text(encoding="utf-8"))
    audio = Path(a["audio"]["path"])
    paths.set_active_project(audio, dst)
    d = Director(audio, backend=fake or Fake105(), analysis_path=dst / "analysis.json",
                 alignment_path=dst / "lyrics" / "lyrics_alignment.json")
    assert d.pdir == dst, d.pdir
    b = B.make(profile)
    b.update(band)
    d.update_settings({"budget": b, "concept_mode": "auto", "chosen_concept": None})
    return d, dst, audio


def fhash(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest() if Path(p).exists() else None


# ------------------------------------------------------------------ 1. line-up
def test_lineup():
    prof = PERF.music_profile({"genre": {"en": {"value": "The primary genre is Melodic Death Metal / Thrash Metal"}}},
                              {"lyrics": {"has_text": True}})  # sung lyrics, no instrumentation text (the 1.0.4 case)
    inst = PERF.music_profile({"genre": {"en": {"value": "Thrash Metal"}}, "vocals": {"en": {"value": "no vocals, instrumental"}}})
    check("metal instrumentalny → gitara, bas, perkusja bez wokalisty",
          [m["role"] for m in PERF.lineup(inst)] == ["guitarist", "bassist", "drummer"])
    roles = [m["role"] for m in PERF.lineup(prof)]
    check("skład: metal bez opisu instrumentacji → wokal, gitara, bas, perkusja", roles == ["vocalist", "guitarist", "bassist", "drummer"],
          roles)
    old = {"genre_text": "Melodic Death Metal", "instruments": ["guitarist"], "has_vocals": True, "electronic": False,
           "solo_genre": False}
    check("zapisany profil 1.0.3/1.0.4 czytany regułą 1.0.5 (brak 'rock')",
          [m["role"] for m in PERF.lineup(PERF.complete_profile(old))] == ["vocalist", "guitarist", "bassist", "drummer"])
    el = PERF.music_profile({"genre": {"en": {"value": "progressive house, electronic"}},
                             "instrumentation": {"en": {"value": "synth bass, pads, drum machine"}},
                             "vocals": {"en": {"value": "male vocals"}}})
    check("muzyka elektroniczna bez zmian (bez rockowego składu)", [m["role"] for m in PERF.lineup(el)] == ["vocalist", "producer"])


# ------------------------------------------------------------------ 2. checks of the definitions / prompts
def broken_bible():
    story_c = {"id": "CHAR_01", "name_pl": "Narrator", "reference_prompt_en": "Elderly man sitting on a rock by a lake, dark "
               "worn wool coat, grey thinning hair, sorrowful wise expression", "invariant_traits_en": ["grey thinning hair",
               "dark worn wool coat", "sorrowful wise expression"], "face_en": "sorrowful wise face"}
    story_l = {"id": "LOC_01", "name_pl": "Brzeg", "reference_prompt_en": "Rocky lake shore at dusk, misty atmosphere, reeds, "
               "wet stones", "architecture_en": "rocky lake shore", "key_elements_en": ["reeds", "wet stones"]}
    voc = {"id": "CHAR_81", "performer": True, "band_role": "vocalist", "sings": True, "reference_prompt_en": "Close-up "
           "portrait of an elderly man with a sorrowful wise expression, grey thinning hair, dark worn wool coat",
           "invariant_traits_en": ["grey thinning hair", "dark worn wool coat", "sorrowful wise expression"]}
    gtr = {"id": "CHAR_82", "performer": True, "band_role": "guitarist", "instrument_en": "electric guitar",
           "reference_prompt_en": "Vertical 9:16 composition, full figure fits the tall frame. Empty frame focusing on fog, "
           "rain and tree roots with the sound of a guitar.", "distinctive_features_en": "Not visible / Voice only",
           "invariant_traits_en": ["fog", "rain", "roots"]}
    con = {"id": "LOC_81", "performance_venue": "concert", "reference_prompt_en": "Wide shot of an elderly man sitting alone "
           "on a wet stone edge by a lake, mossy textures, misty air", "architecture_en": "lake shore"}
    stu = {"id": "LOC_82", "performance_venue": "studio", "reference_prompt_en": "Abstract view focusing on a hand plucking "
           "guitar strings inside a dimly lit space", "architecture_en": "dim space"}
    return {"characters": [story_c, voc, gtr], "locations": [story_l, con, stu],
            "band": {"music_profile": {"genre_text": "Melodic Death Metal / Thrash Metal", "has_vocals": True,
                                       "instruments": ["guitarist"], "electronic": False, "solo_genre": False}}}


def test_checks():
    b = broken_bible()
    pr = BC.check_definitions(b)
    txt = json.dumps(pr, ensure_ascii=False)
    check("kontrola: wokalista = narrator → błąd", any("postać fabularną CHAR_01" in e for e in pr.get("CHAR_81", [])), pr.get("CHAR_81"))
    check("kontrola: widoczny gitarzysta opisany jako niewidoczny → błąd", any("niewidoczny" in e for e in pr.get("CHAR_82", [])),
          pr.get("CHAR_82"))
    check("kontrola: scena koncertowa = miejsce z fabuły → błąd", "LOC_81" in pr and "przestrzenią występu" in txt, pr.get("LOC_81"))
    check("kontrola: studio abstrakcyjne / z dłonią → błąd", "LOC_82" in pr and "abstrakcyjna" in txt, pr.get("LOC_82"))
    check("kontrola: brak instrumentów i niepełny skład metalowy → błąd składu",
          any("instrumentów" in e for e in pr.get("band", [])) and any("bassist" in e and "drummer" in e for e in pr.get("band", [])),
          pr.get("band"))
    # deterministic definitions are always valid and distinct from the story
    lu = PERF.lineup(PERF.complete_profile(b["band"]["music_profile"]))
    mem = [PERF.fallback_member(m, i, "") for i, m in enumerate(lu)]
    good = PERF.merge_band({"characters": b["characters"][:1], "locations": b["locations"][:1]}, mem, PERF.fallback_venues(""),
                           {"music_profile": b["band"]["music_profile"]})
    check("definicje deterministyczne: zespół poprawny, 6 niezależnych sekcji", not BC.check_definitions(good)
          and all(good["band"]["sections"][k] for k in ("story_characters", "musicians", "story_locations", "concert_stage", "studio",
                                                         "instruments")), BC.check_definitions(good))
    crowded = {**PERF.fallback_venues("")[0], "reference_prompt_en": "Wide shot of an outdoor stage with amplifiers and "
               "stage lights. Four musicians are visible on the stage.", "key_elements_en": ["drum riser", "speakers"]}
    check("kontrola: scena koncertowa z muzykami w opisie (referencja miejsca nie jest pusta) → błąd",
          any("zawiera wykonawców" in e for e in BC.check_venue(crowded, "concert")), BC.check_venue(crowded, "concert"))
    check("instrumenty: gitarzysta→gitara, basista→bas, perkusista→perkusja, wokalista→mikrofon",
          {i["role"]: i["name_pl"] for i in good["band"]["instruments"]} == {"vocalist": "Mikrofon", "guitarist": "Gitara elektryczna",
                                                                               "bassist": "Gitara basowa", "drummer": "Perkusja"})
    gid = next(m["id"] for m in mem if m["band_role"] == "guitarist")
    did = next(m["id"] for m in mem if m["band_role"] == "drummer")
    perf = {"clip_id": "CLIP_009", "character_ids": [gid, "CHAR_01"], "location_id": "LOC_01", "framing": "drums",
            "image_prompt_en": "Empty stage, no people, a musician with short black undercut hair"}
    e = BC.check_prompt(perf, good, "performance_concert")
    check("prompt zespołu: postać fabularna, zła lokalizacja, sprzeczność 'no people', plan perkusji bez perkusisty, "
          "gitarzysta bez gitary — wszystkie wykryte",
          all(any(k in x for x in e) for k in ("spoza zespołu", "zamiast LOC_81", "sprzeczność", "bez perkusisty", "bez swojego instrumentu")), e)
    narr = {"clip_id": "CLIP_001", "character_ids": ["CHAR_01", did], "location_id": "LOC_82", "image_prompt_en": "x"}
    e = BC.check_prompt(narr, good, "narrative")
    check("prompt fabularny z muzykiem i w studiu → błędy referencji", len(e) == 2, e)
    tp = PERF.template_prompt({"id": "CLIP_010", "shot_kind": "performance_concert", "framing": "full_band",
                               "member_ids": [m["id"] for m in mem], "camera_angle": "low angle from the stage floor"}, good)
    check("szablon ujęcia całego zespołu: każdy muzyk ze swoim instrumentem, bez błędów", not BC.check_prompt(tp, good, "performance_concert")
          and "low angle" in tp["image_prompt_en"], BC.check_prompt(tp, good, "performance_concert"))


# ------------------------------------------------------------------ 3. variety of the band shots
def synthetic_band(n_shots=24, venue="mixed", share=1.0):
    fps = 24
    shots = []
    for i in range(n_shots):
        a, b = i * 48, (i + 1) * 48
        shots.append({"id": f"SH{i + 1:03d}", "scene_id": "SC01", "start_frame": a, "end_frame": b, "start": a / fps,
                      "end": b / fps, "duration_frames": 48, "shot_kind": "narrative"})
    ctx = {"duration": n_shots * 2.0, "segments": [{"id": "S01", "type": "chorus", "start": 0, "end": n_shots * 2.0, "energy": 0.8}],
           "lines": [{"id": "L1", "start": 1.0, "tier": "anchor", "text": "x"}], "instrumental_regions": []}
    st = PERF.settings_of({"band_share": share, "band_venue": venue, "band_concert_ratio": 0.5})
    PERF.assign_kinds(shots, ctx, st)
    return shots, ctx, st, fps


def test_variety():
    lu = PERF.lineup({"instruments": ["guitarist", "bassist", "drummer"], "has_vocals": True, "rock": True})
    mem = [{**PERF.fallback_member(m, i, ""), "performer": True} for i, m in enumerate(lu)]
    shots, ctx, st, fps = synthetic_band()
    clips, info, _ = PERF.allocate_performance(shots, 7, 5.0, fps, ctx, mem, st)
    fr = [c["framing"] for c in clips]
    cov = info["coverage"]
    check("budżet zespołu 7 klipów: cały zespół na koncercie i w studiu", [c["shot_kind"] for c in clips if c["framing"] == "full_band"]
          and {c["shot_kind"] for c in clips if c["framing"] == "full_band"} == {"performance_concert", "performance_studio"}, fr)
    check("różnorodność: wokalista, gitarzysta, basista, perkusista w osobnych ujęciach",
          {"vocalist", "guitarist", "bassist", "drummer"} <= set(cov["roles"]), cov)
    check("różne kąty kamery (≥ 4), nie tylko kadrowanie tego samego obrazu", len(cov["angles"]) >= 4, cov["angles"])
    check("ten sam klip nie powtarza tego samego kąta przy tym samym planie",
          len({(c["framing"], c["camera_angle"]) for c in clips}) == len(clips), [(c["framing"], c["camera_angle"]) for c in clips])
    few, _, _ = PERF.allocate_performance(synthetic_band()[0], 2, 5.0, fps, ctx, mem, st)
    check("mały budżet (2 klipy na 24 ujęcia): klipy wielokrotne dostają ruchomą kamerę (orbit) → różne fragmenty = różne kąty",
          all(c.get("camera_move") == "orbit" for c in few if len(c["used_by_shots"]) >= 3), [(c["id"], len(c["used_by_shots"]),
                                                                                               c.get("camera_move")) for c in few])
    check("mały budżet (1 klip na miejsce): drugi klip pokazuje muzyka, nie drugi obraz całego zespołu",
          len({c["framing"] for c in few}) == len(few) and few[0]["framing"] == "full_band", [c["framing"] for c in few])
    tp = PERF.template_prompt({**few[0], "id": "CLIP_X"}, PERF.merge_band({}, mem, PERF.fallback_venues(""), {}))
    check("prompt klipu wielokrotnego opisuje okrążanie zespołu (camera_movement orbit)", tp["camera_movement"] == "orbit"
          and "arcs" in tp["video_prompt_en"], tp["video_prompt_en"])
    duo = [m for m in mem if m["band_role"] in ("vocalist", "guitarist")]
    c2, _, _ = PERF.allocate_performance(synthetic_band()[0], 6, 5.0, fps, ctx, duo, st)
    check("skład bez perkusisty i basisty: brak ujęć perkusji / basisty (zestaw dostosowany do składu)",
          "drums" not in {c["framing"] for c in c2} and all(set(c["member_ids"]) <= {m["id"] for m in duo} for c in c2),
          [c["framing"] for c in c2])
    solo = [mem[0]]
    c3, _, _ = PERF.allocate_performance(synthetic_band()[0], 3, 5.0, fps, ctx, solo, st)
    check("jeden wykonawca: bez planu „cały zespół”", "full_band" not in {c["framing"] for c in c3}, [c["framing"] for c in c3])


# ------------------------------------------------------------------ 4. repetition of material
def test_repetition():
    clips = [{"id": "CLIP_001", "shot_kind": "narrative"}, {"id": "CLIP_002", "shot_kind": "narrative"},
             {"id": "CLIP_003", "shot_kind": "performance_concert"}, {"id": "CLIP_004", "shot_kind": "performance_studio"}]
    shots = ([{"clip_id": "CLIP_001"}] * 3 + [{"clip_id": "CLIP_002"}] * 2 + [{"clip_id": "CLIP_003"}] * 10
             + [{"clip_id": "CLIP_004"}] * 4)
    r = BC.repetition(shots, clips, max_clips=4)
    c = r["by_kind"]["performance_concert"]
    check("powtarzalność: koncert 1 klip / 10 ujęć / maks. 10× / śr. 10", (c["unique_clips"], c["montage_shots"], c["max_uses"],
                                                                       c["avg_uses"]) == (1, 10, 10, 10.0), c)
    check("ostrzeżenie o małej różnorodności (klip koncertowy 10×)", r["low_variety"] and any("CLIP_003" in w and "10×" in w
                                                                                           for w in r["warnings_pl"]), r["warnings_pl"])
    check("rekomendowany budżet > obecny, ale budżet NIE zmieniony", r["recommended_budget"] > 4 and r["max_clips"] == 4
          and "nie jest zwiększany automatycznie" in (r["recommendation_pl"] or ""), r)
    r2 = BC.repetition([{"clip_id": "CLIP_001"}, {"clip_id": "CLIP_002"}], clips[:2], 2)
    check("bez powtórzeń: brak ostrzeżenia", not r2["low_variety"] and not r2["recommendation_pl"])


# ------------------------------------------------------------------ 5. Director: new scenario with a broken band answer
def test_director_new():
    d, dst, _ = iso_director("new50", {"band_share": 0.5, "band_venue": "mixed", "band_concert_ratio": 0.5})
    d.run()
    fake = d.backend
    bible = d.out("bible")["data"]
    val = d.out("bible").get("band_validation") or {}
    roles = [m["band_role"] for m in PERF.band_members(bible)]
    check("nowy scenariusz (rock, 50 %): skład wokal + gitara + bas + perkusja", roles == ["vocalist", "guitarist", "bassist", "drummer"],
          roles)
    check("prompt 3b nie zawiera postaci ani miejsc fabuły (tylko styl)", "Postacie:" not in fake.band_prompt
          and "red wool scarf" not in fake.band_prompt and "ZASADY ZESPOŁU" in fake.band_prompt)
    regen = sorted({x["id"] for x in val.get("regenerated") or []})
    check("regeneracja wyłącznie błędnych definicji (wokalista, gitarzysta, scena, studio — nie basista/perkusista)",
          regen == ["CHAR_81", "CHAR_82", "LOC_81", "LOC_82"], regen)
    check("po poprawie: definicje zespołu poprawne", not BC.check_definitions(bible), BC.check_definitions(bible))
    v = d.validate_all()
    check("cały scenariusz 50 % bez błędów (Visual Bible + prompty)", not v["errors"], v["errors"][:5])
    m = d.out("montage")
    pr = d.out("prompts")["clips"]
    mus = {c["id"] for c in PERF.band_members(bible)}
    used = {k: set() for k in ("performance_concert", "performance_studio")}
    narr_bad = []
    for c in m["clips"]:
        k = c.get("shot_kind") or "narrative"
        if k in used:
            used[k] |= set(pr[c["id"]].get("character_ids") or [])
        elif set(pr[c["id"]].get("character_ids") or []) & mus:
            narr_bad.append(c["id"])
    check("ci sami muzycy na koncercie i w studiu; ujęcia fabularne bez muzyków",
          used["performance_concert"] and used["performance_studio"] and (used["performance_concert"] | used["performance_studio"]) <= mus
          and not narr_bad, {k: sorted(v) for k, v in used.items()})
    loc = {c["id"]: pr[c["id"]]["location_id"] for c in m["clips"] if (c.get("shot_kind") or "narrative") != "narrative"}
    want = {"performance_concert": "LOC_81", "performance_studio": "LOC_82"}
    check("ujęcia koncertowe na scenie, studyjne w studiu", all(loc[c["id"]] == want[c["shot_kind"]] for c in m["clips"]
                                                             if c["id"] in loc), loc)
    return d, dst


# ------------------------------------------------------------------ 6. repair of an existing (1.0.4-like) scenario
def test_repair():
    from src.production.orchestrator import Orchestrator
    d, dst, audio = iso_director("repair50", {"band_share": 0.5, "band_venue": "mixed", "band_concert_ratio": 0.5})
    # the project as 1.0.4 left it: two musicians (no bass / drums), no instruments, broken definitions, no check
    real_lineup, real_fix = PERF.lineup, Director._fix_band
    PERF.lineup = lambda prof: real_lineup({**prof, "instruments": ["guitarist"], "rock": False})
    Director._fix_band = lambda self, data, lineup, style, nonce=None, rounds=2: (data, {})
    try:
        d.run()
    finally:
        PERF.lineup, Director._fix_band = real_lineup, real_fix
    r = d.out("bible")
    r["data"]["band"].pop("instruments", None)
    r["data"]["band"]["music_profile"].pop("rock", None)
    d._write("bible", r)
    d._mark_output_changed("bible", r, keep_downstream=True)
    d.save()
    before_probs = BC.check_definitions(d.out("bible")["data"])
    d.export(note="stan sprzed 1.0.5")
    d.accept_scenario()
    orch = Orchestrator(dst, audio)
    orch.director = d
    orch.set_band(band_share=0.5, band_venue="mixed", band_concert_ratio=0.5)
    orch.state.accept("scenario", "manual")
    keep = {k: fhash(d.work / f"{k}.json") for k in ("interpretation", "concepts", "story", "shot_plan")}
    keep.update({"analysis": fhash(dst / "analysis.json"), "alignment": fhash(dst / "lyrics" / "lyrics_alignment.json")})
    m0 = d.out("montage")
    narr0 = {c["id"]: c for c in m0["clips"] if (c.get("shot_kind") or "narrative") == "narrative"}
    p0 = d.out("prompts")["clips"]
    story_chars0 = [c for c in d.out("bible")["data"]["characters"] if not c.get("performer")]
    versions0 = sorted(p.name for p in (d.dir / "versions").iterdir())
    n_labels = len(d.backend.labels)
    check("projekt jak z 1.0.4: wykryte błędy zespołu przed naprawą", {"CHAR_81", "CHAR_82", "LOC_81", "LOC_82", "band"} <= set(before_probs),
          sorted(before_probs))
    rep = orch.repair_band()
    labels = d.backend.labels[n_labels:]
    after = d.out("bible")["data"]
    check("naprawa: tylko etapy zespołu wywołane w modelu (3b, 6b) — bez interpretacji, koncepcji, historii, planu ujęć",
          labels and all(x.startswith("ETAP 3b") or x.startswith("ETAP 6b") for x in labels), sorted(set(labels)))
    check("naprawa: interpretacja, koncepcje, historia, plan ujęć, analiza muzyki i tekst bez zmian (P1/P2 nie powtarzane)",
          all(fhash(d.work / f"{k}.json") == v for k, v in keep.items() if k in ("interpretation", "concepts", "story", "shot_plan"))
          and fhash(dst / "analysis.json") == keep["analysis"] and fhash(dst / "lyrics" / "lyrics_alignment.json") == keep["alignment"])
    m1 = d.out("montage")
    narr1 = {c["id"]: c for c in m1["clips"] if (c.get("shot_kind") or "narrative") == "narrative"}
    check("naprawa: klipy i ujęcia fabularne identyczne (te same ID, zakresy, prompty)", narr0 == narr1 and rep["story_clips_unchanged"]
          and all(d.out("prompts")["clips"][c] == p0[c] for c in narr0))
    check("naprawa: postacie fabularne bez zmian", [c for c in after["characters"] if not c.get("performer")] == story_chars0)
    check("naprawa: nowy skład (wokal, gitara, bas, perkusja) i poprawne definicje",
          rep["lineup_after"] == ["vocalist", "guitarist", "bassist", "drummer"] and not rep["check_after"], rep)
    check("naprawa: liczba klipów zespołu bez zmian (budżet nie zwiększony)",
          len([c for c in m1["clips"] if (c.get("shot_kind") or "narrative") != "narrative"]) ==
          len([c for c in m0["clips"] if (c.get("shot_kind") or "narrative") != "narrative"]) and len(m1["clips"]) == len(m0["clips"]))
    st = d.status()
    check("naprawa: wszystkie etapy reżysera aktualne (bez 'wymaga aktualizacji')", all(v["status"] == "done" for v in st.values()),
          {k: v["status"] for k, v in st.items()})
    v = d.validate_all()
    check("naprawa: scenariusz bez błędów (zespół + prompty)", not v["errors"], v["errors"][:5])
    versions1 = sorted(p.name for p in (d.dir / "versions").iterdir())
    check("naprawa: wcześniejsze wersje zachowane, nowa wersja wyeksportowana", set(versions0) < set(versions1), versions1)
    check("naprawa: scenariusz wymaga ponownej akceptacji (nic nie zaakceptowano za użytkownika)",
          not d.accepted and not orch.state.gate("scenario").get("accepted"))
    chk = orch.scenario_check()
    check("naprawa: scenariusz można teraz zaakceptować (kontrola OK)", chk["ok"], chk["errors"][:4])
    r2 = d.repair_band(only_invalid=True)
    check("tryb 'tylko błędne': poprawny zespół → brak zmian", r2.get("changed") is False, r2)
    return orch


# ------------------------------------------------------------------ 7. 100 % band
def test_full_band():
    d, dst, _ = iso_director("full100", {"band_share": 1.0, "band_venue": "mixed", "band_concert_ratio": 0.5})
    d.run()
    m = d.out("montage")
    bible = d.out("bible")["data"]
    kinds = {s.get("shot_kind") for s in m["shots"]}
    check("100 %: wszystkie ujęcia to występ (koncert + studio)", kinds <= {"performance_concert", "performance_studio"} and len(kinds) == 2,
          kinds)
    check("100 %: Visual Bible zespołu poprawna", not BC.check_definitions(bible), BC.check_definitions(bible))
    v = d.validate_all()
    check("100 %: prompty bez błędów", not v["errors"], v["errors"][:5])
    cov = (m.get("performance") or {}).get("allocation", {}).get("coverage") or {}
    check("100 %: ujęcia całego zespołu i poszczególnych muzyków", cov.get("full_band", 0) >= 1 and len(cov.get("roles") or {}) >= 3, cov)
    rep = BC.repetition(m["shots"], m["clips"], d.settings["budget"]["max_clips"])
    check("100 %: analiza powtarzalności dostępna (budżet bez zmian)", rep["by_kind"]["all"]["unique_clips"] == len(m["clips"])
          and rep["max_clips"] == d.settings["budget"]["max_clips"], rep["by_kind"]["all"])


# ------------------------------------------------------------------ 8. production state: concurrent reload + thread writes
class LegacyState(S.ProductionState):
    """The pre-1.0.5 behaviour (reload swaps the dict, save overwrites) — only to show the test sees the race."""

    def reload(self):
        self.data = self._load()
        return self

    def save(self):
        self.data["updated_at"] = S.now()
        S.atomic_write(self.file, self.data)


def race(cls, n=150):
    pdir = paths.ensure_inside(TMP / f"state_race_{cls.__name__}", "kopia testowa")
    shutil.rmtree(pdir, ignore_errors=True)
    (pdir / "production").mkdir(parents=True)
    st = cls(pdir)
    st.save()
    stop = threading.Event()

    def gui():  # refresh_status(): reload every few ms
        while not stop.is_set():
            st.reload()
            time.sleep(0.001)

    def worker():  # task thread: the patterns used by the orchestrator
        for i in range(n):
            if cls is LegacyState:
                st.data.setdefault("x_counter", []).append(i)
                st.save()
                inp = st.data["inputs"]
                inp["hints"] = f"h{i}"
                time.sleep(0.0005)
                st.save()
            else:
                st.update(lambda d: d.setdefault("x_counter", []).append(i))
                inp = st.data["inputs"]  # held across a reload: the in-place reload keeps it the live dict
                inp["hints"] = f"h{i}"
                time.sleep(0.0005)
                st.save()
            st.add_timing("P3", 1)

    other_done = []

    def other():  # a second instance (e.g. another window / orchestrator) adding tasks
        o = cls(pdir)
        for i in range(n // 3):
            o.enqueue("scenario", "x", {"i": i}, dedupe=False)
            other_done.append(i)

    th = [threading.Thread(target=gui), threading.Thread(target=worker), threading.Thread(target=other)]
    for t in th:
        t.start()
    th[1].join()
    th[2].join()
    stop.set()
    th[0].join()
    fin = S.ProductionState(pdir).data
    res = {"counter": len(fin.get("x_counter") or []), "timing": fin["timings"].get("P3"), "tasks": len(fin["queue"]),
           "hints": fin["inputs"].get("hints"), "expected": {"counter": n, "timing": n, "tasks": len(other_done), "hints": f"h{n - 1}"}}
    shutil.rmtree(pdir, ignore_errors=True)
    return res


def test_state():
    r = race(S.ProductionState)
    e = r["expected"]
    check("stan produkcji: równoczesne reload() (GUI) i zapisy wątku roboczego + druga instancja — żaden zapis nie zginął",
          r["counter"] == e["counter"] and r["timing"] == e["timing"] and r["tasks"] == e["tasks"] and r["hints"] == e["hints"], r)
    legacy = race(LegacyState)
    lost = (legacy["counter"] < legacy["expected"]["counter"] or (legacy["timing"] or 0) < legacy["expected"]["timing"]
            or legacy["tasks"] < legacy["expected"]["tasks"])
    RESULTS.append({"name": "info: stary mechanizm (1.0.4) w tym samym teście gubi zapisy", "ok": True, "detail": json.dumps(legacy),
                    "info_only": True, "legacy_lost_writes": lost})
    print("INFO stary mechanizm:", legacy, "— utracone zapisy:", lost)
    pdir = paths.ensure_inside(TMP / "state_merge", "kopia testowa")
    shutil.rmtree(pdir, ignore_errors=True)
    (pdir / "production").mkdir(parents=True)
    a, b = S.ProductionState(pdir), S.ProductionState(pdir)
    a.save()
    b.reload()
    a.data["inputs"]["style"] = "A"
    b.data["inputs"]["hints"] = "B"
    a.save()
    b.save()
    a.reload()
    check("dwie instancje zmieniają różne pola → obie zmiany zachowane (scalenie trójstronne)",
          a.data["inputs"]["style"] == "A" and a.data["inputs"]["hints"] == "B", a.data["inputs"])
    b.data["inputs"]["hints"] = "C"  # unsaved local change survives a reload
    b.reload()
    check("reload() nie gubi niezapisanej zmiany", b.data["inputs"]["hints"] == "C")
    b.save()
    shutil.rmtree(pdir, ignore_errors=True)


def main():
    EVID.mkdir(parents=True, exist_ok=True)
    before = user_project_hashes()
    t0 = time.time()
    test_lineup()
    test_checks()
    test_variety()
    test_repetition()
    test_state()
    test_director_new()
    test_repair()
    test_full_band()
    after = user_project_hashes()
    check("projekty użytkownika nietknięte (testy tylko na kopiach w temp/1_0_5)", before == after and before,
          sorted(k for k in after if before.get(k) != after.get(k)))
    paths._ACTIVE_PROJECT.clear()
    ok = [r for r in RESULTS if not r.get("info_only")]
    n_ok = sum(r["ok"] for r in ok)
    out = {"passed": n_ok, "total": len(ok), "seconds": round(time.time() - t0, 1), "results": RESULTS}
    (EVID / "units.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n{n_ok} PASS, {len(ok) - n_ok} FAIL")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if n_ok == len(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
