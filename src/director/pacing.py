"""Editing pace (0.4.0 P3 corrections).

Shot length is no longer driven by the scene pace word of the LLM alone (which
tends to follow the BPM). The pace of a scene is resolved from several
independent cues:

* the scene pace proposed by the LLM (story intent);
* energy of the scene's P1 segments (relative to the song);
* density of strong accents and of sung lines in the scene;
* the song profile: a calm song (mood words, low energy spread — tempo is
  only one weak cue) keeps a calm edit: no scene is cut faster than
  ``standard`` and ``standard`` scenes become ``calm`` unless they are loud;
* the user's editing intensity (independent of the music): scales the shot
  length limits of every scene.
"""
import re

PACES = ["calm", "standard", "dynamic"]
INTENSITY = {"auto": 1.0, "very_calm": 1.6, "calm": 1.3, "medium": 1.0, "dynamic": 0.8, "very_dynamic": 0.65}
INTENSITY_PL = {"auto": "Automatyczna (wg utworu)", "very_calm": "Bardzo spokojna", "calm": "Spokojna", "medium": "Średnia",
                "dynamic": "Dynamiczna", "very_dynamic": "Bardzo dynamiczna"}
CALM = re.compile(r"\b(calm|gentle|soft|mellow|tender|ballad|ambient|peaceful|serene|melanchol\w*|quiet|dreamy|lullaby|"
                  r"acoustic|intimate|meditative|relaxed|slow|wistful|delicate|lush|hushed|contemplative|nostalgic)\b", re.I)
ENERGETIC = re.compile(r"\b(aggressive|energetic|frantic|intense|fast|driving|furious|explosive|punk|hardcore|upbeat|"
                       r"danceable|powerful|raw|chaotic|heavy|anthemic|urgent|propulsive|thrashing)\b", re.I)


def song_profile(ctx):
    """Is the song calm? Several cues, BPM only one (weak) of them."""
    f = ctx.get("facts") or {}
    moods = " ".join([f.get("mood_en") or "", f.get("genre_en") or ""] + [s.get("mood_en") or "" for s in ctx.get("segments") or []])
    calm_w, en_w = len(CALM.findall(moods)), len(ENERGETIC.findall(moods))
    segs = [s for s in ctx.get("segments") or [] if not s.get("silent")]
    energies = [float(s["energy"]) for s in segs if s.get("energy") is not None]
    bpm = f.get("bpm")
    score, ev = 0.0, []
    if calm_w or en_w:
        score += 1.5 * (calm_w - en_w) / max(1, calm_w + en_w)
        ev.append(f"nastrój: {calm_w} słów spokojnych / {en_w} energicznych")
    if energies:
        spread = max(energies) - min(energies)
        if spread < 0.25:
            score += 0.3
        ev.append(f"rozpiętość energii segmentów {spread:.2f}")
    if bpm:
        if float(bpm) < 85:
            score += 0.3
        elif float(bpm) > 140:
            score -= 0.3
        ev.append(f"tempo {float(bpm):.0f} BPM (słaba wskazówka)")
    return {"calm": score >= 0.8, "score": round(score, 2), "evidence_pl": ev}


def _scene_features(scene, ctx):
    t0, t1 = scene["start_frame"] / scene["_fps"], scene["end_frame"] / scene["_fps"]
    dur = max(0.1, t1 - t0)
    segs = [s for s in ctx.get("segments") or [] if s["end"] > t0 and s["start"] < t1]
    en = [float(s["energy"]) for s in segs if s.get("energy") is not None]
    acc_all = [float(a["time"]) if isinstance(a, dict) else float(a) for a in ctx.get("strong_accents") or []]
    acc = sum(1 for t in acc_all if t0 <= t < t1)
    song_rate = len(acc_all) / max(1.0, float(ctx.get("duration") or 1.0))
    lines = sum(1 for ln in ctx.get("lines") or [] if ln.get("start") is not None and t0 <= ln["start"] < t1)
    # P1 keeps a fixed number of strongest accents per song: compare the scene with the song average
    return {"energy": sum(en) / len(en) if en else None, "accent_ratio": (acc / dur) / song_rate if song_rate else 1.0,
            "lines_per_10s": lines / dur * 10.0}


def resolve_pace(scene, ctx, song):
    """(pace, reasons) for one scene; BPM never decides alone."""
    llm = scene.get("pace") if scene.get("pace") in PACES else "standard"
    ft = _scene_features(scene, ctx)
    vote = 0
    if ft["energy"] is not None:
        vote += 1 if ft["energy"] >= 0.75 else -1 if ft["energy"] <= 0.4 else 0
    vote += 1 if ft["accent_ratio"] >= 1.5 else -1 if ft["accent_ratio"] <= 0.5 else 0
    vote += 1 if ft["lines_per_10s"] >= 4 else 0
    cue = "dynamic" if vote >= 2 else "calm" if vote <= -2 else "standard"
    li, ci = PACES.index(llm), PACES.index(cue)
    pace = PACES[(li + ci) // 2] if abs(li - ci) == 2 else llm
    reasons = [f"LLM: {llm}", f"cechy sceny: {cue} (energia {ft['energy'] if ft['energy'] is None else round(ft['energy'], 2)}, "
                              f"akcenty ×{ft['accent_ratio']:.1f} średniej, wersy {ft['lines_per_10s']:.1f}/10 s)"]
    if song.get("calm"):
        loud = ft["energy"] is not None and ft["energy"] >= 0.8
        if pace == "dynamic":
            pace = "standard"
        elif pace == "standard" and not loud:
            pace = "calm"
        reasons.append("utwór spokojny — profil spokojnego montażu")
    return pace, reasons


def apply(scenes, ctx, fps, intensity="auto"):
    """Resolve the pace of every scene in place; returns the song profile."""
    song = song_profile(ctx)
    for sc in scenes:
        sc["_fps"] = fps
        sc["pace_llm"] = sc.get("pace")
        sc["pace"], sc["pace_reasons_pl"] = resolve_pace(sc, ctx, song)
        sc.pop("_fps", None)
    song["intensity"] = intensity if intensity in INTENSITY else "auto"
    song["intensity_factor"] = INTENSITY.get(song["intensity"], 1.0)
    return song
