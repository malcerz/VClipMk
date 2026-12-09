"""Which images a song needs and how to make them (P4).

Input: one exported Director version (``director/versions/v###``):
``visual_bible.json``, ``storyboard.json`` and ``generation_queue.json``.

* Only characters / locations / props that occur in at least one clip get
  references (``used_by``).
* A character gets a **master** reference first (front portrait, text-to-image),
  then the other views are made FROM the master with the reference-capable
  model (FLUX.2 Klein edit): 3/4 portrait, optional profile, full body,
  outfit. Locations: a wide master view + optional extra angles from it.
  Props: one product-style reference.
* Every unique CLIP_ID gets one start keyframe (a clip used by several shots
  still has one set of images); optional end keyframe from the start frame.
* Procedural clips (black screen / solid colour / title card) are rendered
  without an AI model.
"""
import json
import re
from pathlib import Path

from src.clipbank.integrate import is_bank_material
from src.director import clipcheck as CC
from src.imagegen import models as M
from src.imagegen import workflows as W
from src.production import formats as FMT

VIEWS = {
    "char": {
        "master": {"pl": "portret frontalny (referencja nadrzędna)", "size": (1024, 1024), "from": None},
        "three_quarter": {"pl": "portret 3/4", "size": (1024, 1024), "from": "master"},
        "profile": {"pl": "profil", "size": (1024, 1024), "from": "master", "optional": True},
        "full_body": {"pl": "pełna sylwetka", "size": (832, 1216), "from": "master"},
        "outfit": {"pl": "charakterystyczny ubiór", "size": (832, 1216), "from": "master", "optional": True},
    },
    "loc": {
        "master": {"pl": "widok ogólny", "size": None, "from": None},
        "angle_2": {"pl": "dodatkowy kąt", "size": None, "from": "master", "optional": True},
    },
    "prop": {"master": {"pl": "rekwizyt", "size": (1024, 1024), "from": None}},
}
VIEW_PROMPTS = {
    "master": "Front-facing head-and-shoulders portrait, looking straight at the camera, neutral background, soft even studio light, "
              "sharp focus on the face, photographic character reference sheet.",
    "three_quarter": "Same person as in image 1: identical face, hair, skin tone and clothes. Three-quarter view portrait, head and "
                     "shoulders turned about 45 degrees to the side, neutral background, soft studio light.",
    "profile": "Same person as in image 1: identical face, hair and clothes. Side profile portrait, head turned 90 degrees, "
               "neutral background, soft studio light.",
    "full_body": "Same person as in image 1: identical face, hair and clothes. Full body shot from head to shoes, standing "
                 "naturally, the whole figure visible, neutral studio background.",
    "outfit": "Same person as in image 1 wearing the same outfit. Full length view focused on the clothing and accessories, "
              "showing fabric, cut and colours clearly, neutral studio background.",
    "angle_2": "The same place as in image 1: same architecture, materials, light and time of day, seen from a different "
               "camera angle, reverse view, no people.",
}
PROFILE_VIEWS = {  # which optional views each budget profile generates
    "test": {"char": ["master", "three_quarter", "full_body"], "loc": ["master"], "prop": ["master"]},
    "economy": {"char": ["master", "three_quarter", "full_body"], "loc": ["master"], "prop": ["master"]},
    "standard": {"char": ["master", "three_quarter", "full_body", "outfit"], "loc": ["master", "angle_2"], "prop": ["master"]},
    "high": {"char": ["master", "three_quarter", "profile", "full_body", "outfit"], "loc": ["master", "angle_2"], "prop": ["master"]},
}
PROFILE_VIEWS["custom"] = PROFILE_VIEWS["standard"]
FACE_VIEW = {"close_up": "master", "extreme_close_up": "master", "medium_close": "master", "medium": "three_quarter",
             "over_shoulder": "three_quarter", "medium_wide": "full_body", "wide": "full_body", "extreme_wide": "full_body",
             "aerial": "full_body", "pov": "three_quarter", "insert": "outfit"}
# presences in which the character's look is visible and a reference helps;
# a character seen only as a shadow gets no reference images at all
REF_PRESENCE = ("physical", "silhouette", "photo", "drawing", "reflection")
MAX_REFS = 4  # FLUX.2 Klein: reference images per edit (time and VRAM grow with every one)


def load_export(version_dir):
    v = Path(version_dir)
    rd = lambda n: json.loads((v / n).read_text(encoding="utf-8"))
    return {"dir": str(v), "version": v.name, "bible": rd("visual_bible.json")["bible"], "storyboard": rd("storyboard.json"),
            "queue": rd("generation_queue.json")}


def latest_version(project_dir, accepted=None):
    vd = Path(project_dir) / "director" / "versions"
    if accepted and (vd / accepted).exists():
        return vd / accepted
    vs = sorted(p for p in vd.glob("v[0-9][0-9][0-9]") if (p / "generation_queue.json").exists())
    return vs[-1] if vs else None


def _clip_prompt(c):
    n = c["neutral"]
    return {"clip_id": n["clip_id"], "image_prompt_en": n.get("keyframe_prompt_en"), "video_prompt_en": n.get("motion_prompt_en"),
            "character_ids": n.get("character_ids") or [], "location_id": n.get("location_id"), "prop_ids": n.get("prop_ids") or [],
            "shot_type": n.get("shot_type"), "camera_movement": n.get("camera_movement"), "description_pl": n.get("description_pl"),
            "character_presence": n.get("character_presence"), "material": n.get("material"),
            "shot_kind": n.get("shot_kind") or "narrative", "framing": n.get("framing")}


# ------------------------------------------------------------------ 1.0.4 shot variety
PLAN_VERSION = "1.0.8"
# the composition sentence the 9:16 rules put into every Director prompt: "full figure" contradicts close-ups and makes
# every frame the same centred full-figure picture; the orientation is added once at the end (formats.framing_en)
_FORMAT_SENTENCE = re.compile(r"\s*Vertical 9:16 (?:portrait )?composition,[^.]*\.\s*", re.I)
# (shot class, shot_type used for the reference choice, framing text). Only framing / camera / posture change: the
# person, clothes, place, light and action of the scene stay as the Director wrote them.
NARRATIVE_VARIANTS = [
    ("wide", "wide", "Wide establishing shot: the whole place is visible and the person is small in the frame, seen from a distance."),
    ("medium", "medium", "Medium shot from the waist up, camera at a three-quarter angle from the side, slightly different posture."),
    ("close", "close_up", "Close-up of the face and shoulders, shallow depth of field, the background soft and blurred."),
    ("profile", "medium", "Side profile view at eye level, the person looks into the distance, head turned away from the camera."),
    ("back", "medium_wide", "Seen from behind and slightly from the side, looking at the surroundings, low camera angle."),
    ("detail", "insert", "Detail insert shot of the hands and the clothing, very close, the face out of frame."),
]
PERFORMANCE_VARIANTS = [
    ("wide", "wide", "Wide shot of the whole band from the audience / control-room side, all musicians visible."),
    ("medium", "medium", "Medium shot of one musician playing, camera at a three-quarter angle."),
    ("close", "close_up", "Close-up of the instrument and the hands playing, the musician's face partly visible."),
    ("profile", "medium", "Side view of the singer at the microphone, low camera angle from the stage floor."),
    ("back", "medium_wide", "View from behind the band towards the lights, silhouettes of the musicians."),
]
SHOT_CLASS = {"extreme_wide": "wide", "wide": "wide", "aerial": "wide", "medium_wide": "wide", "medium": "medium",
              "over_shoulder": "medium", "pov": "medium", "medium_close": "close", "close_up": "close", "extreme_close_up": "close",
              "insert": "detail"}


def _bag(text):
    return set(re.findall(r"[a-z]{4,}", _FORMAT_SENTENCE.sub(" ", text or "").lower()))


def diversify(exp, threshold=0.5):
    """{clip_id: variant} for clips that would repeat an earlier frame of the same people in the same place with the same
    framing (almost the same prompt). The first clip of such a group keeps the Director's framing; each similar later
    one gets a framing class not used in the group yet. Story and band shots are grouped separately."""
    out = {}
    groups = {}
    for c in exp["queue"]["clips"]:
        if is_bank_material(c["neutral"]):
            continue
        p = _clip_prompt(c)
        if CC.is_procedural(p):
            continue
        perf = (p.get("shot_kind") or "narrative") != "narrative"
        key = (perf, frozenset(p["character_ids"]), p["location_id"] if not perf else p.get("shot_kind"))
        g = groups.setdefault(key, [])
        bag = _bag(p["image_prompt_en"])
        cls = SHOT_CLASS.get(p["shot_type"] or "medium", "medium")
        similar = any(cls == o["cls"] and len(bag & o["bag"]) / max(1, len(bag | o["bag"])) >= threshold for o in g)
        if similar:
            used = {o["cls"] for o in g}
            for vcls, vtype, text in (PERFORMANCE_VARIANTS if perf else NARRATIVE_VARIANTS):
                if vcls not in used:
                    out[p["clip_id"]] = {"class": vcls, "shot_type": vtype, "framing_en": text, "original_shot_type": p["shot_type"]}
                    cls = vcls
                    break
        g.append({"cls": cls, "bag": bag})
    return out


def apply_variety(p, v):
    """Clip prompt with the variant framing first (the Director's own composition sentence removed)."""
    if not v:
        if SHOT_CLASS.get(p.get("shot_type") or "medium") in ("close", "detail") and _FORMAT_SENTENCE.search(p["image_prompt_en"] or ""):
            # "full figure fits the tall frame" contradicts a close-up (the orientation is added at the end anyway)
            return {**p, "image_prompt_en": _FORMAT_SENTENCE.sub(" ", p["image_prompt_en"]).strip()}
        return p
    body = _FORMAT_SENTENCE.sub(" ", p["image_prompt_en"] or "").strip()
    return {**p, "image_prompt_en": f"{v['framing_en']} {body}", "shot_type": v["shot_type"]}


def with_implied(p, bible):
    """Add characters the image prompt describes verbatim but character_ids omits (P3 slip)."""
    imp = CC.implied_characters(p, bible) or CC.implied_sole_character(p, bible)
    return {**p, "character_ids": list(p["character_ids"]) + imp, "implied_character_ids": imp} if imp else p


def usage(exp):
    """Which bible items appear in which clips (physically or otherwise)."""
    bible = exp["bible"]
    used = {"char": {}, "loc": {}, "prop": {}}
    for c in exp["queue"]["clips"]:
        if is_bank_material(c["neutral"]):
            continue
        p = _clip_prompt(c)
        if CC.is_procedural(p):
            continue
        p = with_implied(p, bible)
        for pr in CC.presence_of(p, bible):
            used["char"].setdefault(pr["character_id"], []).append({"clip": p["clip_id"], **pr})
        if p["location_id"]:
            used["loc"].setdefault(p["location_id"], []).append({"clip": p["clip_id"]})
        for pid in p["prop_ids"]:
            used["prop"].setdefault(pid, []).append({"clip": p["clip_id"]})
    return used


def reference_prompt(kind, item, view, bible):
    style = " ".join(x for x in [bible.get("lens_and_texture_en") or "", bible.get("cinematography_en") or ""] if x)[:400]
    if kind == "char":
        base = item.get("reference_prompt_en") or ""
        traits = ", ".join(item.get("invariant_traits_en") or [])
        desc = (f"{item.get('age_range') or ''} person. Face: {item.get('face_en') or ''} Hair: {item.get('hair_en') or ''} "
                f"Build: {item.get('build_en') or ''} Wardrobe: {item.get('wardrobe_en') or ''} "
                f"Distinctive: {item.get('distinctive_features_en') or ''} Invariant traits: {traits}.")
        if view == "master":
            return f"{VIEW_PROMPTS['master']} {desc} {base} Photorealistic, natural skin texture."
        return f"{VIEW_PROMPTS[view]} Character details: {desc}"
    if kind == "loc":
        if view == "master":
            return (f"{item.get('reference_prompt_en') or ''} Architecture: {item.get('architecture_en') or ''} Era: "
                    f"{item.get('era_en') or ''} Time of day: {item.get('time_of_day_en') or ''}. Weather: {item.get('weather_en') or ''}. "
                    f"Lighting: {item.get('lighting_en') or ''}. Key elements: {', '.join(item.get('key_elements_en') or [])}. "
                    f"Establishing wide shot, no people. {style}")
        return f"{VIEW_PROMPTS[view]} Location details: {item.get('architecture_en') or ''} {item.get('lighting_en') or ''}"
    return (f"Product reference photo of {item.get('description_en') or item.get('name_pl')}, centred, whole object visible, "
            f"neutral grey background, soft studio light, sharp detail. {style}")


def build_plan(exp, budget, options=None):
    """List of job dicts (slot, kind, generator, prompt, size, refs) in dependency order."""
    o = {"t2i": M.DEFAULT_T2I, "edit": M.DEFAULT_EDIT, "end_frames": False, "megapixels": 1.0,
         "no_character_backend": "t2i", **(options or {})}
    bible = exp["bible"]
    prof = budget.get("profile", "standard")
    views = PROFILE_VIEWS.get(prof, PROFILE_VIEWS["standard"])
    W0, H0 = int(budget.get("width", 1280)), int(budget.get("height", 720))
    kw, kh, aspect_err = W.work_size(W0, H0, o["megapixels"])
    used = usage(exp)
    jobs = []
    items = {"char": {c["id"]: c for c in bible.get("characters") or []},
             "loc": {l["id"]: l for l in bible.get("locations") or []},
             "prop": {p["id"]: p for p in bible.get("props") or []}}
    for kind in ("char", "loc", "prop"):
        for iid, item in items[kind].items():
            if iid not in used[kind]:
                continue  # never needed by any clip: no reference
            if kind == "char" and not any(u.get("presence") in REF_PRESENCE for u in used[kind][iid]):
                continue  # only a shadow in every clip: nothing to keep consistent
            bank_refs = item.get("bank_refs") or {}
            ref_views = {**bank_refs, "master": bank_refs.get("master") or next(iter(bank_refs.values()))} if bank_refs else {}
            for view in (v for v in views[kind] if not ref_views or v in ref_views):
                spec = VIEWS[kind][view]
                size = spec["size"] or (kw, kh)
                dep = f"{kind}:{iid}:{spec['from']}" if spec["from"] and not ref_views else None
                gen = o["t2i"] if dep is None else o["edit"]
                jobs.append({"slot": f"{kind}:{iid}:{view}", "kind": kind, "target": iid, "view": view, "label_pl": spec["pl"],
                             "generator": gen, "prompt": reference_prompt(kind, item, view, bible), "width": size[0],
                             "height": size[1], "refs": [dep] if dep else [], "depends_on": [dep] if dep else [],
                             "stage": 0 if dep is None else 1, "used_by": [u["clip"] for u in used[kind][iid]],
                             **({"external_reference": ref_views[view]} if ref_views else {})})
    have = {j["slot"] for j in jobs}
    variety = diversify(exp) if o.get("variety", True) else {}
    for c in exp["queue"]["clips"]:
        if is_bank_material(c["neutral"]):
            continue
        p = _clip_prompt(c)
        cid = p["clip_id"]
        var = variety.get(cid)
        kind, details = CC.material_of(p)
        base = {"kind": "clip", "target": cid, "used_by": c["neutral"].get("used_by_shots") or [], "width": kw, "height": kh,
                "video_size": [W0, H0], "shot_type": p["shot_type"], "aspect_error": aspect_err}
        if kind != "generated":
            jobs.append({**base, "slot": f"clip:{cid}:start", "view": "start", "label_pl": "klatka początkowa (proceduralna)",
                         "generator": "procedural", "procedural": {"kind": kind, **details}, "prompt": p["image_prompt_en"],
                         "refs": [], "depends_on": [], "stage": 2})
            continue
        p = with_implied(p, bible)
        p = apply_variety(p, var)  # before the presence check: a back view needs the full body, not the portrait
        pres = CC.presence_of(p, bible)
        refs = []
        notes = [f"{x}: opisany w prompcie, ale brak w character_ids — traktowany jako postać w kadrze (z referencją)"
                 for x in p.get("implied_character_ids") or []]
        if var:
            notes.append(f"różnorodność ujęć: kadr prawie taki sam jak wcześniejszy tej sceny — zmieniono plan "
                         f"({var['original_shot_type']} → {var['class']}); postać, miejsce i akcja bez zmian")
        clean, overlay = CC.without_requested_text(p["image_prompt_en"])
        if overlay:
            p = {**p, "image_prompt_en": clean}
            notes.append("napis z promptu usunięty z generowania (modele zniekształcają tekst) — "
                         "zapisany jako text_overlay do nałożenia proceduralnie w montażu")
        if CC.describes_unnamed_person(p, bible) and not p.get("implied_character_ids"):
            notes.append("prompt opisuje osobę bez character_ids, a Visual Bible ma kilka postaci — tożsamość niespójna; popraw w Reżyserze")
        for pr in pres:
            if pr["presence"] in REF_PRESENCE:
                view = FACE_VIEW.get(p["shot_type"] or "medium", "three_quarter") if pr.get("face_visible") else "full_body"
                for v in (view, "master"):
                    s = f"char:{pr['character_id']}:{v}"
                    if s in have:
                        refs.append(s)
                        break
            else:
                notes.append(f"{pr['character_id']}: {CC.PRESENCE_PL[pr['presence']]} — bez referencji twarzy")
        if p["location_id"] and f"loc:{p['location_id']}:master" in have:
            refs.append(f"loc:{p['location_id']}:master")
        for pid in p["prop_ids"]:
            if f"prop:{pid}:master" in have:
                refs.append(f"prop:{pid}:master")
        refs = list(dict.fromkeys(refs))[:min(MAX_REFS, M.GENERATORS.get(o["edit"], {}).get("max_refs") or MAX_REFS)]
        char_refs = [r for r in refs if r.startswith("char:")]
        if not char_refs and o["no_character_backend"] == "t2i":
            gen, use = o["t2i"], []
            notes.append("bez postaci w kadrze — generator tekst→obraz")
        else:
            gen, use = o["edit"], refs
        prompt = keyframe_prompt(p, use, bible, exp)
        if kh > kw:  # 1.0.1 social format: the keyframe is composed vertically (never cropped from a landscape image)
            prompt = prompt.rstrip() + " " + FMT.framing_en("9:16")
        jobs.append({**base, "slot": f"clip:{cid}:start", "view": "start", "label_pl": "klatka początkowa", "generator": gen,
                     "prompt": prompt, "refs": use, "depends_on": use, "stage": 2, "notes_pl": notes,
                     **({"variety": var} if var else {}),
                     "presence": pres, "character_ids": p["character_ids"], "location_id": p["location_id"], "prop_ids": p["prop_ids"],
                     **({"text_overlay": overlay} if overlay else {})})
        if o["end_frames"]:
            end_text = (c["neutral"].get("action_end_en") or "") or ""
            jobs.append({**base, "slot": f"clip:{cid}:end", "view": "end", "label_pl": "klatka końcowa", "generator": o["edit"],
                         "prompt": (f"The same shot as image 1, a few seconds later: {end_text or p['video_prompt_en']}. "
                                    "Keep the same person, clothes, place, light and camera framing."),
                         "refs": [f"clip:{cid}:start"], "depends_on": [f"clip:{cid}:start"], "stage": 3})
    return jobs


ROLE_TEXT = {"char": "the person", "loc": "the location", "prop": "the object"}


def keyframe_prompt(p, refs, bible, exp):
    """Image prompt of the clip + explicit roles of the reference images
    (FLUX.2 Klein addresses them as 'image 1', 'image 2', …)."""
    base = p["image_prompt_en"] or ""
    if not refs:
        return base
    chars = {c["id"]: c for c in bible.get("characters") or []}
    parts = []
    for i, r in enumerate(refs, 1):
        kind, target, _ = r.split(":", 2)
        if kind == "char":
            ch = chars.get(target, {})
            # 1.0.4: the reference carries identity only — copying its pose, framing and background made every frame of a
            # character the same picture
            parts.append(f"The person from image {i} ({ch.get('hair_en') or ''} {ch.get('wardrobe_en') or ''}".strip() +
                         ") has the same face, hairstyle and clothes; take only the identity from image "
                         f"{i}, not its pose, framing or background.")
        elif kind == "loc":
            parts.append(f"The setting is the place shown in image {i} (same architecture, materials and light), seen from the "
                         "camera position described above, not from the viewpoint of that image.")
        else:
            parts.append(f"The object from image {i} looks exactly the same.")
    return (base + " " + " ".join(parts) + " Pose, framing and camera angle follow this description; do not copy the "
            "composition or backgrounds of the reference images.")


def order_jobs(jobs, group_by_backend=True):
    """Dependency order, grouped by generator inside each stage so the model is
    not swapped between consecutive images."""
    idx = {g: i for i, g in enumerate([M.DEFAULT_T2I, "procedural", M.DEFAULT_EDIT])}
    key = (lambda j: (j["stage"], idx.get(j["generator"], 9) if group_by_backend else 0, j.get("priority", 0) * -1, j["slot"]))
    return sorted(jobs, key=key)
