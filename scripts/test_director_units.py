"""Unit and pipeline tests of the P3 director with a deterministic fake LLM.

Usage: python scripts/test_director_units.py <audio> <analysis.json> <lyrics_alignment.json> [out.json]
(the private test songs are not part of the repository). Synthetic checks
run without any file. No network, no GPU, no model.
"""
import copy
import json
import re
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src  # noqa: E402,F401  (bootstrap: env + write guard)
from src import paths  # noqa: E402
from src.director import budget as B  # noqa: E402
from src.director import planner as P  # noqa: E402
from src.director import validate as V  # noqa: E402
from src.director.context import load_inputs  # noqa: E402
from src.director.engine import Director, scene_times  # noqa: E402
from src.director.llm import LLMBackend  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""))


# ------------------------------------------------------------------ fake LLM
class Fake(LLMBackend):
    name = "fake"

    def __init__(self, bad_clip_once=None, truncate_chunk_with=None, truncate_times=2):
        self.n = 0
        self.truncate_chunk_with = truncate_chunk_with
        self.truncate_left = truncate_times
        self.labels = []
        self.bad_clip_once = bad_clip_once
        self.info = {"backend": "fake (testy)", "model": "fake"}

    def chat(self, messages, schema, **kw):
        self.n += 1
        u = messages[-1]["content"]
        out = self._answer(u)
        txt = json.dumps(out, ensure_ascii=False)
        m = re.search(r"Zwróć klipy: ([^.]+)\.", u) if u.startswith("ETAP 6") else None
        if m and "," in m.group(1) and self.truncate_chunk_with in m.group(1).split(", ") and self.truncate_left > 0:
            self.truncate_left -= 1
            return txt[: len(txt) // 2], {"output_tokens": 3600, "tokens_per_second": 1000.0, "prompt_tokens": 10,
                                          "wall_seconds": 0.0, "done_reason": "length"}
        return txt, {"output_tokens": 100, "tokens_per_second": 1000.0, "prompt_tokens": 10,
                                                     "wall_seconds": 0.0}

    def _answer(self, u):
        head = u.split("\n", 1)[0]
        self.labels.append(head[:60])
        lines = re.findall(r"^(L\d+) \[(\w+), ([^,]+), segm ([^\]]+)\]", u, re.M)
        if head.startswith("ETAP 1"):
            stz = re.findall(r"(T\d+): ", u.split("Zwrotki (stanza_id):")[-1]) if "Zwrotki" in u else []
            lids = [l[0] for l in lines]
            return {"main_theme_pl": "samotność w mieście", "message_pl": "trzeba się odezwać", "literal_meaning_pl": "spacer nocą",
                    "metaphorical_meaning_pl": "szukanie bliskości", "narrator_pl": "pierwsza osoba", "characters": [],
                    "conflict_pl": "strach przed odrzuceniem", "emotions": [{"emotion_pl": "tęsknota", "evidence_line_ids": lids[:1]}],
                    "narrative_development_pl": "od ciszy do krzyku", "symbols": [], "recurring_motifs": [],
                    "ending_interpretations_pl": ["otwarte"], "text_facts": [{"statement_pl": "narrator idzie", "line_ids": lids[:2]}] if lids else [],
                    "model_interpretations": [], "fragments": [{"stanza_id": s, "interpretation_pl": "x"} for s in stz],
                    "genre_note_pl": "treść, nie gatunek"}
        if head.startswith("ETAP 2 — TRZY"):
            return {"concepts": [_concept(i) for i in range(3)]}
        if head.startswith("ETAP 2 — JEDNA"):
            return {"concept": _concept(7)}
        if head.startswith("ETAP 3 — VISUAL"):
            return {"characters": [_char("CHAR_01", "red wool scarf"), _char("CHAR_02", "yellow raincoat")],
                    "locations": [_loc("LOC_01", "night"), _loc("LOC_02", "dawn")],
                    "props": [{"id": "PROP_01", "name_pl": "latarka", "description_en": "old torch", "story_role_pl": "światło"}],
                    "color_palette": [{"hex": h, "name_pl": "k", "usage_pl": "u"} for h in ("#112233", "#445566", "#AA0000", "#EEDDCC")],
                    "cinematography_en": "handheld intimate", "lens_and_texture_en": "35mm grain", "recurring_symbols": [],
                    "continuity_rules_en": ["scarf always visible"]}
        if head.startswith("ETAP 3 — JEDEN"):
            iid = re.search(r"VISUAL BIBLE: (\w+)", head).group(1)
            return {"character": _char(iid, "green felt hat")} if iid.startswith("CHAR") else {"location": _loc(iid, "noon")}
        if head.startswith("ETAP 4 — HISTORIA"):
            segs = re.findall(r"^(S\d+) ", u, re.M)
            scenes = []
            for k in range(0, len(segs), 2):
                group = segs[k:k + 2]
                lid = [l[0] for l in lines if set(l[3].split(",")) & set(group)]
                scenes.append({"id": f"SC{len(scenes) + 1:02d}", "segment_ids": group, "start_line_id": None, "title_pl": f"scena {k}",
                               "action_pl": "idzie", "narrative_goal_pl": "cel", "emotion_pl": "tęsknota",
                               "character_ids": ["CHAR_01"], "location_id": "LOC_01" if k % 4 == 0 else "LOC_02",
                               "prop_ids": [], "line_ids": lid, "pace": ["calm", "standard", "dynamic"][k // 2 % 3],
                               "cut_density": "medium", "reuse_clips_from_scene": "SC02" if len(scenes) == 3 else None,
                               "instrumental_role_pl": None})
            return {"logline_pl": "l", "synopsis_pl": "s", "scenes": scenes}
        if head.startswith("ETAP 4 — JEDNA"):
            sid = re.search(r"SCENA (SC\d+)", head).group(1)
            cur = json.loads(u.split("Obecna wersja:\n", 1)[1].split("\n\nScena musi", 1)[0])
            cur["action_pl"] = "nowa akcja"
            return {"scene": cur}
        if head.startswith("ETAP 5"):
            ids = re.search(r"Zwróć dokładnie klipy: ([^.]+)\.", u).group(1).split(", ")
            return {"scene_id": "x", "editing_character_pl": "spokojny", "transition_in_pl": "cięcie", "emphasis_pl": "refren",
                    "clips": [{"clip_id": c, "moment_pl": "moment", "shot_type": "medium", "camera_movement": "dolly_in",
                               "character_ids": ["CHAR_01"], "prop_ids": []} for c in ids]}
        if head.startswith("ETAP 6"):
            ids = re.search(r"Zwróć klipy: ([^.]+)\.", u).group(1).split(", ")
            bible = json.loads(u.split("Visual Bible (dosłowne cechy):\n", 1)[1].split("\n\nKlipy (plan ujęć)", 1)[0])
            loc = (bible.get("location") or {}).get("id")
            traits = " ".join(t for c in bible["characters"] for t in c["invariant_traits_en"])
            out = []
            for cid in ids:
                vp = "The woman walks slowly toward the camera as the light flickers."
                if cid == self.bad_clip_once and "Błędy do usunięcia" not in u:
                    vp = "The woman walks, then cut to a rooftop."
                out.append({"clip_id": cid, "description_pl": "kobieta idzie", "image_prompt_en": f"Medium shot of a woman, {traits}, in a dark street.",
                            "video_prompt_en": vp, "negative_prompt_en": "extra fingers, text, watermark",
                            "character_ids": ["CHAR_01"], "location_id": loc, "prop_ids": [], "shot_type": "medium",
                            "camera_position_en": "eye level", "camera_movement": "dolly_in", "character_motion_en": "walks forward",
                            "lighting_en": "sodium street lamps", "color_en": "amber and blue", "action_start_en": "standing still",
                            "action_end_en": "two steps closer", "continuity_en": ["scarf visible"]})
            return {"clips": out}
        if head.startswith("ETAP 7"):
            return {"issues": []}
        raise AssertionError("nieznany etap: " + head)


def _concept(i):
    words = [("opuszczona latarnia morska nad zimnym oceanem, rybak szuka syna", "lighthouse"),
             ("dziecięcy pokój pełen papierowych ptaków, animacja wycinanki", "paper"),
             ("koncert w małym klubie, zbliżenia na dłonie muzyków i publiczność", "club")][i % 3]
    return {"id": f"C{i + 1}", "title_pl": f"koncepcja {words[1]} {i}", "video_type": ["narrative", "animated", "performance"][i % 3],
            "aesthetic": ["cinematic", "animation_2d", "black_and_white"][i % 3], "description_pl": words[0] + f" wariant {i}",
            "message_pl": f"przesłanie numer {i} o bliskości ludzi", "lyrics_presentation_pl": f"tekst pokazany przez gesty {words[1]}",
            "aesthetic_pl": f"styl {words[1]} pełen kontrastów", "ending_pl": f"zakończenie {words[1]} otwarte i ciche", "era_pl": "współczesność",
            "main_characters_pl": ["kobieta"], "key_locations_pl": [words[1]], "generation_difficulty": ["medium", "low", "high"][i % 3],
            "difficulty_reason_pl": "x"}


def _char(cid, trait):
    return {"id": cid, "name_pl": cid, "age_range": "30-35", "face_en": "narrow face", "build_en": "slim", "hair_en": "short black hair",
            "wardrobe_en": f"long grey coat, {trait}", "distinctive_features_en": "scar on left cheek", "personality_pl": "cicha",
            "story_role_pl": "narratorka", "reference_prompt_en": f"Portrait of a slim woman with short black hair, {trait}, grey coat.",
            "invariant_traits_en": ["short black hair", trait, "long grey coat"]}


def _loc(lid, tod):
    return {"id": lid, "name_pl": lid, "architecture_en": "brick tenements", "era_en": "1990s", "time_of_day_en": tod,
            "weather_en": "light rain", "lighting_en": "sodium lamps", "key_elements_en": ["tram tracks"],
            "reference_prompt_en": f"Narrow street with brick tenements at {tod}, wet cobblestones."}


# ------------------------------------------------------------------ synthetic
def synthetic():
    fps = 24
    ctx = {"duration": 60.0, "beats": [{"time": i * 0.5} for i in range(120)], "downbeats": [{"time": i * 2.0} for i in range(30)],
           "strong_accents": [{"time": 10.02, "strength": 0.95}],
           "cut_candidates": [{"time": i * 0.5, "kind": "downbeat" if i % 4 == 0 else "beat", "relative_strength": 0.8} for i in range(1, 120)]
           + [{"time": 10.02, "kind": "strong_accent", "relative_strength": 0.95}], "segments": [
               {"id": "S01", "type": "intro", "start": 0.0, "end": 20.0, "energy": 0.3, "trend": "flat"},
               {"id": "S02", "type": "verse", "start": 20.0, "end": 40.0, "energy": 0.6, "trend": "rising"},
               {"id": "S03", "type": "chorus", "start": 40.0, "end": 60.0, "energy": 0.9, "trend": "flat"}],
           "rhythm_unreliable_regions": [{"start": 44.0, "end": 50.0}], "energy_windows": [], "instrumental_regions": [],
           "lines": [{"id": "L001", "tier": "approximate", "start": 25.3, "end": 27.0, "segment_ids": ["S02"]},
                     {"id": "L002", "tier": "anchor", "start": 31.7, "end": 33.0, "segment_ids": ["S02"]}],
           "production_constraints": {}}
    scenes = [{"id": "SC01", "segment_ids": ["S01"], "start_line_id": None, "pace": "calm", "cut_density": "low"},
              {"id": "SC02", "segment_ids": ["S02"], "start_line_id": "L001", "pace": "standard", "cut_density": "medium"},
              {"id": "SC03", "segment_ids": ["S02", "S03"], "start_line_id": "L002", "pace": "dynamic", "cut_density": "high",
               "reuse_clips_from_scene": "SC02"}]
    timed, notes = scene_times(scenes, ctx, (0.0, 60.0))
    check("scene_times: wers uncertain nie jest kotwicą czasu", abs(timed[1]["start"] - 20.0) < 1e-9, timed[1]["start"])
    from src.director import stages as ST
    sa_ctx = {"lines": [{"id": "L001", "tier": "approximate"}, {"id": "L002", "tier": "anchor"}]}
    sa1, sa2, sa_w = {"id": "SC02", "start_line_id": "L001"}, {"id": "SC03", "start_line_id": "L002"}, []
    ST._soft_anchor(sa1, sa_ctx, sa_w)
    ST._soft_anchor(sa2, sa_ctx, sa_w)
    fl_ctx = {"lines": [{"id": "L001", "tier": "anchor", "segment_ids": ["S01"]}, {"id": "L002", "tier": "anchor", "segment_ids": ["S02"]},
                        {"id": "L003", "tier": "meaning_only", "segment_ids": []}]}
    fl = [{"id": "SC01", "segment_ids": ["S01"], "line_ids": ["L001", "L002", "L003"]}, {"id": "SC02", "segment_ids": ["S02"], "line_ids": []}]
    fl_w = []
    ST._fix_line_scenes(fl, fl_ctx, set(), fl_w)
    check("scenariusz: wers spoza segmentów sceny przeniesiony do sceny swojego segmentu (znaczeniowy zostaje)",
          fl[0]["line_ids"] == ["L001", "L003"] and fl[1]["line_ids"] == ["L002"] and len(fl_w) == 1, (fl, fl_w))
    check("scenariusz: niepewny start_line_id usunięty deterministycznie z ostrzeżeniem, kotwica zachowana",
          sa1["start_line_id"] is None and sa2["start_line_id"] == "L002" and len(sa_w) == 1, (sa1, sa2, sa_w))
    check("scene_times: wers aligned jest kotwicą", abs(timed[2]["start"] - 31.7) < 1e-9, timed[2]["start"])
    sf = P.scene_frames(timed, fps, (0.0, 60.0))
    b = B.make("standard")
    shots, info = P.plan_shots(ctx, sf, fps, b["clip_seconds"], user=b, t_range=(0.0, 60.0))
    clips, cinfo, conf = P.allocate_clips(sf, shots, fps, b)
    errs = P.validate_timeline(shots, clips, fps, 0, 60 * fps)
    check("planner: pełne pokrycie bez luk i nakładania", not errs, errs)
    check("planner: suma klatek = zakres (bez kumulacji zaokrągleń)", sum(s["duration_frames"] for s in shots) == 60 * fps)
    check("planner: każde ujęcie ≤ długość klipu", all(s["duration"] <= b["clip_seconds"] + 1e-9 for s in shots))
    calm = [s["duration"] for s in shots if s["scene_id"] == "SC01"]
    dyn = [s["duration"] for s in shots if s["scene_id"] == "SC03"]
    check("planner: sceny spokojne mają dłuższe ujęcia niż dynamiczne", sum(calm) / len(calm) > sum(dyn) / len(dyn), (calm, dyn))
    beat_cuts = [s for s in shots if 44.0 < s["start"] < 50.0 and set(s["cut_kinds"]) & {"beat", "downbeat"}]
    check("planner: brak cięć na beatach w rhythm_unreliable_regions", not beat_cuts and info["beat_points_dropped_unreliable"] > 0,
          [s["start"] for s in beat_cuts])
    check("planner: ujęcia < 1 s rzadkie", sum(1 for s in shots if s["duration"] < 1) <= max(1, int(0.03 * len(shots))))
    check("klipy: zakresy źródła w granicach klipu", all(0 <= s["source_in_frame"] < s["source_out_frame"] <= round(b["clip_seconds"] * fps) for s in shots))
    check("klipy: powtórzenie ponad limit dostaje własny materiał, gdy budżet pozwala", "SC03" in cinfo["reuse_scenes_given_own_material"]
          and cinfo["reuse_ratio"] <= b["max_reuse_ratio"], cinfo)
    loose = B.make("standard", max_reuse_ratio=0.6)
    sh_l = copy.deepcopy(shots)
    clips_l, _, _ = P.allocate_clips(sf, sh_l, fps, loose)
    check("klipy: scena refrenu używa klipów sceny źródłowej (w limicie powtórzeń)", all(next(c for c in clips_l if c["id"] == s["clip_id"])["scene_id"] == "SC02"
                                                                  for s in sh_l if s["scene_id"] == "SC03"))
    chain = [dict(x) for x in sf] + []
    chain_sc = [dict(sf[0]), dict(sf[1], reuse_clips_from_scene=None), dict(sf[2], reuse_clips_from_scene="SC02")]
    sh_c = copy.deepcopy(shots)
    chain_sc.append(dict(chain_sc[2], id="SC04", start_frame=chain_sc[2]["end_frame"], end_frame=chain_sc[2]["end_frame"] + 48,
                         reuse_clips_from_scene="SC03"))
    sh_c.append(dict(sh_c[-1], id="SHOT_X", scene_id="SC04", start_frame=chain_sc[3]["start_frame"], end_frame=chain_sc[3]["end_frame"],
                     duration_frames=48, duration=2.0))
    try:
        cl_c, ci_c, _ = P.allocate_clips(chain_sc, sh_c, fps, B.make("standard", max_reuse_ratio=0.9))
        own_scene = next(c for c in cl_c if c["id"] == sh_c[-1]["clip_id"])["scene_id"]
        check("klipy: łańcuch powtórzeń SC04→SC03→SC02 rozwiązany do SC02", own_scene == "SC02", own_scene)
    except Exception as e:  # noqa: BLE001
        check("klipy: łańcuch powtórzeń SC04→SC03→SC02 rozwiązany do SC02", False, repr(e))
    tight = B.make("custom", max_clips=4, max_reuse_ratio=0.1)
    _, _, conf2 = P.allocate_clips(sf, copy.deepcopy(shots), fps, tight)
    check("budżet: konflikt z sugestiami przy zbyt małym budżecie", any(c["kind"] in ("reuse_above_limit", "scenes_exceed_clip_budget") for c in conf2)
          and any(c.get("suggestions_pl") for c in conf2), conf2)
    ra = next((c for c in conf2 if c["kind"] == "reuse_above_limit"), None)
    check("budżet: sugestie konfliktu sensowne (więcej klipów niż budżet, dłuższy klip tylko > obecnego)",
          ra is not None and int(re.search(r"co najmniej (\d+)", ra["suggestions_pl"][0]).group(1)) > tight["max_clips"]
          and all(float(re.search(r"do ([\d.]+) s", x).group(1)) > tight["clip_seconds"] for x in ra["suggestions_pl"] if "wydłuż" in x),
          ra)
    # 30 fps / 23.976-like rounding: absolute snapping
    sf30 = P.scene_frames(timed, 30, (0.0, 60.0))
    sh30, _ = P.plan_shots(ctx, sf30, 30, 5.0, user=b, t_range=(0.0, 60.0))
    check("planner: 30 fps — ciągłość klatek", all(a["end_frame"] == c["start_frame"] for a, c in zip(sh30, sh30[1:])) and sh30[-1]["end_frame"] == 1800)
    # validators
    bible = {"characters": [_char("CHAR_01", "red wool scarf")], "locations": [_loc("LOC_01", "night")], "props": []}
    good = {"clip_id": "CLIP_001", "image_prompt_en": "Woman with short black hair, red wool scarf, long grey coat, street.",
            "video_prompt_en": "She walks slowly forward.", "negative_prompt_en": "text", "camera_position_en": "eye level",
            "character_motion_en": "walks", "lighting_en": "lamps", "action_start_en": "still", "action_end_en": "closer",
            "character_ids": ["CHAR_01"], "location_id": "LOC_01"}
    check("walidacja: poprawny prompt przechodzi", not V.clip_prompt(good, {"location_id": "LOC_01"}, bible)[0], V.clip_prompt(good, None, bible))
    bad = dict(good, image_prompt_en=good["image_prompt_en"] + " Camera pans left, then she starts to run.")
    check("walidacja: ruch w prompcie obrazu odrzucony", any("image_prompt_en" in e for e in V.clip_prompt(bad, None, bible)[0]))
    bad = dict(good, video_prompt_en="She walks, then cut to a beach.")
    check("walidacja: cięcie wewnątrz klipu odrzucone", any("bez cięć" in e for e in V.clip_prompt(bad, None, bible)[0]))
    bad = dict(good, image_prompt_en="Kobieta w czerwonym szaliku idzie ulicą, ciemność.")
    check("walidacja: polski tekst w polu _en odrzucony", any("angielsku" in e for e in V.clip_prompt(bad, None, bible)[0]))
    bad = dict(good, image_prompt_en="A woman in a street at night.")
    check("walidacja: brak niezmiennych cech postaci odrzucony", any("niezmiennych" in e for e in V.clip_prompt(bad, None, bible)[0]))
    check("walidacja: zakres 'L001-L003' rozwinięty do istniejących ID, nieznane zostają do zgłoszenia",
          V.expand_line_ranges(["L001-L003", "L009-L099", "L002"], {"L001", "L002", "L003", "L009"}) == ["L001", "L002", "L003", "L009-L099"])
    ie, iw = V.interpretation({"main_theme_pl": "puls", "message_pl": "ruch", "narrator_pl": "", "conflict_pl": ""},
                              {"lines": [], "lyrics": {"has_text": False}, "stanzas": []})
    check("walidacja: utwór bez tekstu — pusty narrator/konflikt to ostrzeżenie, nie błąd", not ie and len(iw) == 2, (ie, iw))
    em = dict(good, character_ids=[], character_motion_en="", image_prompt_en="Wide shot of an empty street at night, wet asphalt.")
    check("walidacja: pusty ruch postaci bez postaci w klipie dozwolony, z postacią — błąd",
          not any("character_motion_en" in e for e in V.clip_prompt(em, None, bible)[0])
          and any("character_motion_en" in e for e in V.clip_prompt(dict(good, character_motion_en=""), None, bible)[0]))
    edge = P.scene_frames([{"id": "A", "start": 0.0, "end": 29.6}, {"id": "B", "start": 29.6, "end": 60.0}], 24, (0.0, 30.0))
    check("fragment: scena ucięta krawędzią zakresu do < 1 s dołączona do sąsiedniej (bez ujęcia-okruchu)",
          [x["id"] for x in edge] == ["A"] and edge[0]["end_frame"] == 720, edge)
    tx = dict(good, image_prompt_en=good["image_prompt_en"] + " A neon sign reading 'NIGHT' above her.")
    check("walidacja: cytowany napis w kadrze odrzucony, 'no text' i dzierżawcze 's nie",
          any("napis" in e for e in V.clip_prompt(tx, None, bible)[0])
          and not any("napis" in e for e in V.clip_prompt(dict(good, image_prompt_en=good["image_prompt_en"] + " The sign of the man's coat."), None, bible)[0]))
    # cancel during generation stops the server; resume must start it again
    from src.director.llm import CachedLLM

    class Dying(LLMBackend):
        def __init__(self):
            self.up, self.starts, self.n = False, 0, 0

        def start(self):
            self.up, self.starts = True, self.starts + 1

        def alive(self):
            return self.up

        def chat(self, messages, schema, **kw):
            self.n += 1
            if self.n == 1:
                self.up = False
                raise InterruptedError("anulowano")
            return json.dumps({"ok": True}), {"output_tokens": 1}
    import shutil as _sh
    cdir = paths.ROOT / "temp" / "p3_unit_llm_cache"
    _sh.rmtree(cdir, ignore_errors=True)
    cdir.mkdir(parents=True)
    dy = Dying()
    cl = CachedLLM(dy, cdir)
    try:
        cl.json("t", [{"role": "user", "content": "x"}], {})
    except InterruptedError:
        pass
    res = cl.json("t", [{"role": "user", "content": "x"}], {})
    check("wznowienie po anulowaniu w trakcie generowania uruchamia serwer ponownie", res == {"ok": True} and dy.starts == 2, dy.starts)
    class Ctx(LLMBackend):
        def __init__(self):
            self.ctx = []

        def start(self):
            pass

        def chat(self, messages, schema, num_ctx=8192, **kw):
            self.ctx.append(num_ctx)
            return json.dumps({"ok": True}), {"output_tokens": 1}
    cb = Ctx()
    cl2 = CachedLLM(cb, cdir)
    cl2.json("t", [{"role": "user", "content": "x" * 100}], {}, num_predict=2000)
    cl2.json("t", [{"role": "user", "content": "ż" * 12000}], {}, num_predict=6000)
    check("kontekst rośnie, gdy prompt + odpowiedź nie mieszczą się w 8192 (bez ucinania JSON)",
          cb.ctx[0] == 8192 and cb.ctx[1] >= 12000 / 2.5 + 6000, cb.ctx)
    _sh.rmtree(cdir, ignore_errors=True)
    det = dict(good, shot_type="close_up", image_prompt_en="Close-up of a hand pulling a red wool scarf tighter, night street.")
    check("walidacja: zbliżenie detalu wymaga 1 cechy, plan średni 2",
          not any("niezmiennych" in e for e in V.clip_prompt(det, None, bible)[0])
          and any("niezmiennych" in e for e in V.clip_prompt(dict(det, shot_type="medium"), None, bible)[0]))
    bad = dict(good, lighting_en="bright midday sun", image_prompt_en=good["image_prompt_en"] + " Broad daylight.")
    check("walidacja: sprzeczna pora dnia ostrzega", V.clip_prompt(bad, None, bible)[1])
    ind = [_concept(i) for i in range(3)]
    ind[0]["description_pl"] += " w opuszczonej fabryce pełnej rdzy"
    ind[1]["aesthetic_pl"] += " industrialna hala"
    e, _, _ = V.concepts(ind, {"original_text": "o miłości i morzu"}, {"directions": ""})
    check("walidacja: klisza industrialna bez uzasadnienia w tekście odrzucona", any("industrial" in x for x in e), e)
    e, _, _ = V.concepts([_concept(0), _concept(0), _concept(1)], {"original_text": ""}, {})
    lk_c = [_concept(0), _concept(1), dict(_concept(2), key_locations_pl=["mały klub", "difficulty_pl", "MEDIUM - wymaga"])]
    check("walidacja: nazwy/wartości innych pól w liście koncepcji odrzucone",
          any("innych pól" in x for x in V.concepts(lk_c, {"original_text": ""}, {})[0])
          and not any("innych pól" in x for x in V.concepts(lk_c[:2] + [_concept(2)], {"original_text": ""}, {})[0]))
    check("walidacja: zbyt podobne koncepcje odrzucone", any("podobna" in x for x in e), e)


# ------------------------------------------------------------------ inputs
def inputs(audio, analysis, alignment):
    a = json.loads(Path(analysis).read_text(encoding="utf-8"))
    al = json.loads(Path(alignment).read_text(encoding="utf-8"))
    raw = {l["id"]: l["start"] for l in al["lines"] if l.get("start") is not None}
    al2 = copy.deepcopy(al)
    al2["global_offset_seconds"] = 1.5
    ctx = load_inputs(audio, a, al2)
    moved = [l for l in ctx["lines"] if l["start"] is not None]
    check("offset P2 zastosowany dokładnie raz", moved and all(abs(l["start"] - round(max(0.0, raw[l["id"]] + 1.5), 3)) < 1e-6 for l in moved))
    ctx = load_inputs(audio, a, al)
    st = {l["status"]: l["tier"] for l in ctx["lines"]}
    check("poziomy: aligned/manual → anchor, uncertain → approximate, unmatched → meaning_only",
          all(st.get(k, v) == v for k, v in {"aligned": "anchor", "uncertain": "approximate", "unmatched": "meaning_only"}.items()), st)
    check("unmatched bez wymyślonego czasu", all(l["start"] is None for l in ctx["lines"] if l["status"] == "unmatched"))
    bad = copy.deepcopy(a)
    bad["audio"]["sha256"] = "0" * 64
    try:
        load_inputs(audio, bad, al)
        check("SHA-256 P1 niezgodny → błąd", False)
    except ValueError:
        check("SHA-256 P1 niezgodny → błąd", True)
    ctx = load_inputs(audio, a, al, lyrics_text=al["lyrics"]["original_text"] + "\nnowy wers")
    check("zmieniony tekst → wersy tylko znaczeniowe i needs_update", all(l["tier"] == "meaning_only" for l in ctx["lines"])
          and "lyrics_alignment" in ctx["needs_update"])
    ctx = load_inputs(audio, a, None, lyrics_text=al["lyrics"]["original_text"])
    check("bez P2: P1 + znaczenie tekstu, bez czasów wersów", ctx["lines"] and all(l["start"] is None for l in ctx["lines"]))
    ctx = load_inputs(audio, a, None, None)
    check("bez tekstu: kontekst instrumentalny", not ctx["lyrics"]["has_text"] and not ctx["lines"])


# ------------------------------------------------------------------ pipeline
def pipeline(audio, analysis, alignment):
    tmp_audio = Path(audio)
    d = Director(tmp_audio, backend=Fake(bad_clip_once="CLIP_002", truncate_chunk_with="CLIP_005"), analysis_path=analysis, alignment_path=alignment,
                 settings={"budget": B.make("economy"), "concept_mode": "auto"}, subdir="director_unittest")
    # fresh work folder for the test
    wk = d.work
    for p in list(wk.glob("*.json")):
        p.unlink()
    import shutil
    if (wk / "llm_cache").exists():
        shutil.rmtree(wk / "llm_cache")
    (wk / "llm_cache").mkdir()
    d.state = d._load_state()
    d.update_settings({"budget": B.make("economy"), "concept_mode": "auto", "chosen_concept": None})
    # cancel after concepts, then resume
    stop = {"v": False}
    d.cancelled = lambda: stop["v"]
    d.llm.cancelled = d.cancelled

    def prog(st, frac, msg):
        if st == "bible" and frac == 0.0:
            stop["v"] = True
    d.on_progress = prog
    try:
        d.run()
        check("anulowanie przerywa przebieg", False)
    except InterruptedError:
        check("anulowanie przerywa przebieg", d.status()["concepts"]["status"] == "done" and d.status()["bible"]["status"] != "done")
    stop["v"] = False
    d.on_progress = lambda *a: None
    n_before = d.backend.n
    d.run()
    st = d.status()
    check("wznowienie od ostatniego etapu kończy wszystkie etapy", all(v["status"] == "done" for v in st.values()), {k: v["status"] for k, v in st.items()})
    labels = [l for l in d.backend.labels]
    check("wznowienie nie powtarza etapów 1–2", not any(l.startswith(("ETAP 1", "ETAP 2")) for l in labels[n_before:]))
    p6 = [c for c in d.llm.calls if c["stage"] == "6_prompts" and not c.get("cache_hit")]
    check("ponowienie tylko niepoprawnego klipu (CLIP_002)", [c["label"] for c in p6 if "," not in (c["label"] or "") and c["label"] == "CLIP_002"]
          and not any(c["label"] in ("CLIP_001", "CLIP_003") for c in p6), [c["label"] for c in p6][:12])
    trunc = [c["label"] for c in p6 if "ponowienie JSON" in (c["label"] or "")]
    check("ucięty JSON: jedno ponowienie fragmentu z inną treścią, potem poprawki per klip (bez przerwania przebiegu)",
          len(trunc) == 1 and "CLIP_005" in trunc[0] and any(c["label"] == "CLIP_005" for c in p6), [c["label"] for c in p6][:16])
    val = d.validate_all()
    check("walidacja całego pakietu bez błędów", not val["errors"], val["errors"][:5])
    m = d.out("montage")
    check("budżet ekonomiczny: liczba klipów ≤ 30", len(m["clips"]) <= 30, len(m["clips"]))
    check("oś czasu montażu bez błędów", not P.validate_timeline(m["shots"], m["clips"], m["fps"], *m["range_frames"]))
    # export
    folder, rec = d.export(note="test jednostkowy")
    files = sorted(p.name for p in folder.iterdir())
    from src.director.export import FILES
    check("eksport: 9 plików wersji", sorted(FILES) == files, files)
    hdr = json.loads((folder / "storyboard.json").read_text(encoding="utf-8"))
    check("eksport: nagłówek z wersjami wejść, modelem, konfiguracją, statusem i ID projektu",
          all(k in hdr for k in ("project_id", "version", "inputs", "model", "config", "status")) and hdr["inputs"]["p1"]["analysis_id"])
    q = json.loads((folder / "generation_queue.json").read_text(encoding="utf-8"))
    check("kolejka: adaptery oznaczone jako nieweryfikowane", q["clips"] and all(not a["verified"] for c in q["clips"] for a in c["adapters"].values()))
    # locks: regenerate CHAR_02 keeps CHAR_01
    b0 = copy.deepcopy(d.out("bible")["data"])
    d.set_lock("characters", "CHAR_01")
    dep = d.regenerate_bible_item("characters", "CHAR_02")
    b1 = d.out("bible")["data"]
    c1 = lambda b, i: next(c for c in b["characters"] if c["id"] == i)
    check("zmiana jednej postaci nie zmienia innych", c1(b0, "CHAR_01") == c1(b1, "CHAR_01") and c1(b0, "CHAR_02") != c1(b1, "CHAR_02"))
    try:
        d.regenerate_bible_item("characters", "CHAR_01")
        check("zablokowana postać nie jest regenerowana", False)
    except PermissionError:
        check("zablokowana postać nie jest regenerowana", True)
    ch = c1(b1, "CHAR_01")
    ch = dict(ch, wardrobe_en=ch["wardrobe_en"] + ", silver ring")
    dep = d.edit_bible_item("characters", ch)
    check("edycja postaci oznacza tylko zależne sceny/klipy", dep["clips"] and all(d.state["item_flags"][c]["status"] == "needs_update" for c in dep["clips"])
          and d.status()["prompts"]["status"] == "done", dep)
    _, rec_s = d.export(note="unittest stale")
    check("eksport po zmianie zależności ma status needs_update (nie valid)", rec_s["status"] == "needs_update", rec_s)
    # storyboard edits
    s2 = m["shots"][1]
    newf = s2["start_frame"] + 2 if s2["duration_frames"] > 30 else s2["start_frame"] - 2
    try:
        a, b = d.move_cut(s2["id"], newf)
        mm = d.out("montage")
        check("edycja granicy ujęcia zachowuje ciągłość", not P.validate_timeline(mm["shots"], mm["clips"], mm["fps"], *mm["range_frames"]))
    except ValueError as e:
        check("edycja granicy ujęcia zachowuje ciągłość", False, e)
    mm = d.out("montage")
    other = next(c["id"] for c in mm["clips"] if c["id"] != mm["shots"][3]["clip_id"])
    try:
        s = d.reassign_clip(mm["shots"][3]["id"], other)
        mm = d.out("montage")
        check("zmiana przypisania klipu w granicach materiału", s["source_out_frame"] <= round(d.settings["budget"]["clip_seconds"] * mm["fps"])
              and not P.validate_timeline(mm["shots"], mm["clips"], mm["fps"], *mm["range_frames"]))
    except ValueError as e:
        check("zmiana przypisania klipu w granicach materiału", "dłuższe" in str(e), e)
    # 3 budgets
    counts = {}
    for prof in ("test", "economy", "high"):
        d.update_settings({"budget": B.make(prof)})
        r = d.compute_montage()
        counts[prof] = {"clips": len(r["clips"]), "shots": len(r["shots"]), "range": r["range_seconds"], "conflicts": [c["kind"] for c in r["conflicts"]],
                        "timeline_errors": r["timeline_errors"], "reuse": r["allocation"]["reuse_ratio"]}
    check("3 budżety: testowy ≤ 10, ekonomiczny ≤ 30, wysoki ≤ 80, bez błędów osi",
          counts["test"]["clips"] <= 10 and counts["economy"]["clips"] <= 30 and counts["high"]["clips"] <= 80
          and not any(v["timeline_errors"] for v in counts.values()), counts)
    check("profil testowy: fragment 20–30 s", 20 <= counts["test"]["range"][1] - counts["test"]["range"][0] <= 30, counts["test"]["range"])
    d.update_settings({"budget": B.make("economy")})
    return {"budgets": counts, "export": str(folder), "llm_summary": d.llm.summary()}


def main(argv):
    out = {}
    try:
        synthetic()
    except Exception:
        check("synthetic: wyjątek", False, traceback.format_exc())
    if len(argv) >= 3:
        try:
            inputs(*argv[:3])
            out = pipeline(*argv[:3])
        except Exception:
            check("pipeline: wyjątek", False, traceback.format_exc())
    n_ok = sum(r["ok"] for r in RESULTS)
    print(f"\n{n_ok}/{len(RESULTS)} PASS")
    if len(argv) >= 4:
        p = paths.ensure_inside(argv[3], "wynik testów")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"results": RESULTS, **out}, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
