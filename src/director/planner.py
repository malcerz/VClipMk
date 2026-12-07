"""Deterministic editing planner (P3).

Exact shot times are computed here, never by the LLM. Qwen only proposes the
character of the edit per scene (pace, cut density, which scenes repeat
material). The planner:

* builds cut-point candidates from P1 (beats, downbeats, strong accents,
  segment boundaries, dynamic / character changes) and P2 (line starts of
  aligned/manual lines; uncertain lines only weakly). Beat-derived points
  inside ``rhythm_unreliable_regions`` are dropped (no invented beats);
  neutral points on a 0.5 s grid exist everywhere but carry a penalty, so
  they are used only where no reliable event fits;
* runs dynamic programming per scene (scene boundaries are mandatory cuts)
  minimising (log length / target)^2 − event strength, under the shot
  length limits of the scene profile (calm 3–8 s, standard 2–5 s,
  dynamic 1–3 s, user overrides first; never longer than one generated
  clip). Shots < 1 s are allowed only on strong accents and are capped;
* snaps every cut to the frame grid once (absolute times, so rounding never
  accumulates) and checks that shots cover the planned range without gaps
  or overlaps;
* assigns shots to generated CLIPs (one clip may serve several shots via
  different source ranges, repeated choruses may reuse clips), within the
  clip budget and the allowed reuse ratio, never beyond a clip's length.
"""
import math
from collections import Counter, defaultdict

PROFILES = {"calm": (3.0, 8.0), "standard": (2.0, 5.0), "dynamic": (1.0, 3.0)}
DENSITY_BIAS = {"low": 0.75, "medium": 0.5, "high": 0.25}  # position of the target between min and max
ACCENT_MIN_SECONDS = 0.5
ACCENT_MIN_STRENGTH = 0.85
SUB_SECOND_CAP = 0.03  # at most 3 % of shots shorter than 1 s (and at least one allowed)
NEUTRAL_STEP = 0.5
NEUTRAL_STRENGTH = -0.35  # a neutral cut costs a little: used only when no event fits
W_LEN = 1.0
W_STR = 0.6
BEAT_KINDS = {"beat", "downbeat"}
# shots that may share one generated clip before another clip is spent on variety (0.4.0)
SHOTS_PER_CLIP = {"auto": 2.0, "very_calm": 3.0, "calm": 2.5, "medium": 2.0, "dynamic": 1.6, "very_dynamic": 1.3}
KIND_STRENGTH = {"downbeat": 1.0, "segment_boundary": 1.0, "character_change": 0.9, "dynamic_change": 0.9,
                 "strong_accent": 0.8, "beat": 0.45, "lyric_line": 0.7, "lyric_line_approx": 0.25, "neutral": 0.0}


def _overlaps(t, regions):
    return any(r["start"] - 1e-6 <= t <= r["end"] + 1e-6 for r in regions)


def build_candidates(ctx, t0, t1, fps):
    """Cut candidates inside [t0, t1] merged on the frame grid."""
    unreliable = ctx.get("rhythm_unreliable_regions") or []
    raw = []
    dropped = 0
    for c in ctx.get("cut_candidates") or []:
        t = c["time"]
        if not (t0 < t < t1):
            continue
        kind = c["kind"]
        if kind in BEAT_KINDS and _overlaps(t, unreliable):
            dropped += 1  # beat detection unreliable here: not used as a musical cut point
            continue
        s = KIND_STRENGTH.get(kind, 0.5) * (0.5 + 0.5 * float(c.get("relative_strength") or 0.0))
        raw.append((t, s, kind))
    for ln in ctx.get("lines") or []:
        if ln.get("start") is None or not (t0 < ln["start"] < t1):
            continue
        if ln["tier"] == "anchor":
            raw.append((ln["start"], KIND_STRENGTH["lyric_line"], "lyric_line"))
        elif ln["tier"] == "approximate":
            raw.append((ln["start"], KIND_STRENGTH["lyric_line_approx"], "lyric_line_approx"))
    k = math.ceil(t0 / NEUTRAL_STEP)
    while k * NEUTRAL_STEP < t1:
        t = k * NEUTRAL_STEP
        if t > t0:
            raw.append((t, NEUTRAL_STRENGTH, "neutral"))
        k += 1
    merged = {}
    for t, s, kind in raw:
        f = round(t * fps)
        cur = merged.get(f)
        if cur is None:
            merged[f] = {"frame": f, "time": t, "strength": s, "kinds": {kind}}
        else:
            cur["kinds"].add(kind)
            if s > cur["strength"]:
                cur["strength"], cur["time"] = s, t
    out = sorted(merged.values(), key=lambda c: c["frame"])
    for c in out:
        if c["kinds"] != {"neutral"} and c["strength"] < 0:
            c["strength"] = 0.0
    return out, dropped


def scene_limits(scene, clip_seconds, user):
    pace = scene.get("pace") if scene.get("pace") in PROFILES else "standard"
    lo, hi = PROFILES[pace]
    # 0.4.0: editing intensity chosen by the user, independent of the music (scales the limits)
    from src.director.pacing import INTENSITY
    k = INTENSITY.get(user.get("edit_intensity") or "auto", 1.0)
    if k != 1.0:
        lo, hi = max(0.75, lo * k), max(1.0, hi * k)
    if user.get("min_shot_seconds"):
        lo = float(user["min_shot_seconds"])
    if user.get("max_shot_seconds"):
        hi = float(user["max_shot_seconds"])
    notes = []
    if hi > clip_seconds:
        notes.append(f"maks. długość ujęcia {hi:g} s > długość klipu {clip_seconds:g} s — ograniczono do długości klipu")
        hi = clip_seconds
    lo = min(lo, hi)
    bias = DENSITY_BIAS.get(scene.get("cut_density") or "medium", 0.5)
    target = float(user["target_shot_seconds"]) if user.get("target_shot_seconds") else lo + (hi - lo) * bias
    target = min(max(target, lo), hi)
    return lo, hi, target, notes


def _dp_scene(cands, s0, s1, lo, hi, target, fps, sub_penalty):
    """Best segmentation of [s0, s1] (frames) through candidate frames."""
    at = {c["frame"]: c for c in cands if c["frame"] in (s0, s1)}

    def boundary(f):
        c = at.get(f)
        return {"frame": f, "time": f / fps, "strength": c["strength"] if c else 0.0,
                "kinds": ({"scene_boundary"} | (c["kinds"] - {"neutral"})) if c else {"scene_boundary"}}
    pts = [boundary(s0)] + [c for c in cands if s0 < c["frame"] < s1] + [boundary(s1)]
    n = len(pts)
    INF = float("inf")
    best = [INF] * n
    prev = [-1] * n
    best[0] = 0.0
    lo_f, hi_f = lo * fps, hi * fps
    acc_f = ACCENT_MIN_SECONDS * fps
    for j in range(1, n):
        fj = pts[j]["frame"]
        bonus = 0.0 if j == n - 1 else W_STR * pts[j]["strength"]
        i = j - 1
        while i >= 0:
            L = fj - pts[i]["frame"]
            if L > hi_f + 1e-9:
                break
            if best[i] < INF and L > 0:
                pen = None
                if L >= lo_f - 1e-9:
                    pen = 0.0
                elif L >= acc_f and (j == n - 1 or pts[j]["strength"] >= ACCENT_MIN_STRENGTH * KIND_STRENGTH["strong_accent"]) \
                        and L < fps * 1.0 and lo >= 1.0:
                    pen = sub_penalty  # sub-second accent shot
                elif L < lo_f and L >= fps * 1.0:
                    pen = 0.8 + 2.0 * (lo_f - L) / lo_f  # shorter than profile minimum (but ≥ 1 s): discouraged
                if pen is not None:
                    c = best[i] + W_LEN * math.log(L / (target * fps)) ** 2 + pen - bonus
                    if c < best[j]:
                        best[j], prev[j] = c, i
            i -= 1
    if best[-1] == INF:
        return None
    path, j = [], n - 1
    while j >= 0:
        path.append(pts[j])
        j = prev[j]
    return list(reversed(path))


def _even_split(s0, s1, hi, fps):
    n = max(1, math.ceil((s1 - s0) / (hi * fps)))
    return [{"frame": round(s0 + (s1 - s0) * k / n), "strength": 0.0, "kinds": {"neutral"}} for k in range(n + 1)]


def plan_shots(ctx, scenes, fps, clip_seconds, user=None, t_range=None):
    user = user or {}
    t0, t1 = t_range or (0.0, ctx["duration"])
    f0, f1 = round(t0 * fps), round(t1 * fps)
    cands, dropped = build_candidates(ctx, t0, t1, fps)
    notes, shots = [], []
    sub_penalty = 1.2
    for attempt in range(4):
        shots, notes = [], []
        for sc in scenes:
            s0, s1 = sc["start_frame"], sc["end_frame"]
            lo, hi, target, n_ = scene_limits(sc, clip_seconds, user)
            notes += [f"{sc['id']}: {x}" for x in n_]
            if s1 - s0 <= hi * fps + 1e-9 and (s1 - s0) < lo * fps * 2:
                near = {c["frame"]: c for c in cands if c["frame"] == s0}
                path = [{"frame": s0, "strength": near[s0]["strength"] if s0 in near else 0,
                         "kinds": {"scene_boundary"} | ((near[s0]["kinds"] - {"neutral"}) if s0 in near else set())},
                        {"frame": s1, "strength": 0, "kinds": {"scene_boundary"}}]
            else:
                path = _dp_scene(cands, s0, s1, lo, hi, target, fps, sub_penalty)
                if path is None:
                    path = _even_split(s0, s1, hi, fps)
                    notes.append(f"{sc['id']}: brak wykonalnego podziału z kandydatów — równe odstępy (neutralne)")
            for a, b in zip(path, path[1:]):
                shots.append({"scene_id": sc["id"], "start_frame": a["frame"], "end_frame": b["frame"],
                              "cut_kinds": sorted(a["kinds"]), "cut_strength": round(float(a.get("strength") or 0), 3),
                              "pace": sc.get("pace") or "standard"})
        subs = sum(1 for s in shots if (s["end_frame"] - s["start_frame"]) < fps)
        if subs <= max(1, int(SUB_SECOND_CAP * len(shots))):
            break
        sub_penalty *= 2.5
    for k, s in enumerate(shots, 1):
        s["id"] = f"SHOT_{k:03d}"
        s["start"] = round(s["start_frame"] / fps, 4)
        s["end"] = round(s["end_frame"] / fps, 4)
        s["duration"] = round((s["end_frame"] - s["start_frame"]) / fps, 4)
        s["duration_frames"] = s["end_frame"] - s["start_frame"]
    return shots, {"candidates": len(cands), "beat_points_dropped_unreliable": dropped, "notes": sorted(set(notes)),
                   "range_frames": [f0, f1]}


def scene_frames(scenes, fps, t_range):
    """Mandatory scene boundaries on the frame grid; scenes cover the range contiguously."""
    t0, t1 = t_range
    out = []
    for sc in scenes:
        s = dict(sc)
        s["start_frame"] = round(max(t0, sc["start"]) * fps)
        s["end_frame"] = round(min(t1, sc["end"]) * fps)
        if s["end_frame"] > s["start_frame"]:
            out.append(s)
    if out:
        out[0]["start_frame"] = round(t0 * fps)
        out[-1]["end_frame"] = round(t1 * fps)
        for a, b in zip(out, out[1:]):
            b["start_frame"] = a["end_frame"]
        # a scene cut by the edge of the range (excerpt) to under a second would only
        # give a sub-second sliver shot: it joins its neighbour inside the range
        min_f = round(fps)
        while len(out) > 1 and out[-1]["end_frame"] - out[-1]["start_frame"] < min_f:
            last = out.pop()
            out[-1]["end_frame"] = last["end_frame"]
        while len(out) > 1 and out[0]["end_frame"] - out[0]["start_frame"] < min_f:
            first = out.pop(0)
            out[0]["start_frame"] = first["start_frame"]
    return [s for s in out if s["end_frame"] > s["start_frame"]]


# ------------------------------------------------------------------ clips
def allocate_clips(scenes, shots, fps, budget):
    """Assign every shot a CLIP and a source range inside it."""
    clip_s = float(budget["clip_seconds"])
    clip_f = round(clip_s * fps)
    max_clips = int(budget["max_clips"])
    allow_reuse = float(budget.get("max_reuse_ratio", 0.3))
    by_scene = defaultdict(list)
    for s in shots:
        by_scene[s["scene_id"]].append(s)
    order = [sc for sc in scenes if by_scene.get(sc["id"])]
    reuse_src = {}
    seen = {sc["id"] for sc in order}
    for sc in order:
        src = sc.get("reuse_clips_from_scene")
        if src and src in seen and src != sc["id"] and order.index(next(x for x in order if x["id"] == src)) < order.index(sc):
            reuse_src[sc["id"]] = src
    frames_of = lambda sid: sum(s["duration_frames"] for s in by_scene[sid])
    need_of = lambda sid: max(1, math.ceil(frames_of(sid) / clip_f))
    total_all = sum(s["duration_frames"] for s in shots) or 1
    converted = []
    # story-level reuse (repeated chorus) above the allowed ratio: give the largest
    # reuse scenes their own material while the clip budget allows it
    while reuse_src and sum(frames_of(k) for k in reuse_src) / total_all > allow_reuse + 1e-9:
        base = sum(need_of(sc["id"]) for sc in order if sc["id"] not in reuse_src)
        k = max(reuse_src, key=frames_of)
        if base + need_of(k) > max_clips:
            break
        reuse_src.pop(k)
        converted.append(k)
    own = [sc for sc in order if sc["id"] not in reuse_src]
    need = {sc["id"]: need_of(sc["id"]) for sc in own}
    # alternation: two clips per scene when it has at least two shots
    want = {k: max(v, min(2, len(by_scene[k]))) for k, v in need.items()}
    alloc = dict(want)
    conflicts = []
    if sum(alloc.values()) > max_clips:
        alloc = dict(need)
    if sum(alloc.values()) > max_clips:
        # shrink proportionally, at least one clip per scene; the rest is covered by reuse inside the scene
        total = sum(need.values())
        alloc = {k: max(1, math.floor(v * max_clips / total)) for k, v in need.items()}
        while sum(alloc.values()) > max_clips and any(v > 1 for v in alloc.values()):
            k = max(alloc, key=lambda x: alloc[x])
            alloc[k] -= 1
        if sum(alloc.values()) > max_clips:
            conflicts.append({"kind": "scenes_exceed_clip_budget", "scenes": len(own), "max_clips": max_clips,
                              "message_pl": f"Liczba scen z nowym materiałem ({len(own)}) przekracza budżet klipów ({max_clips})."})
    else:
        spare = max_clips - sum(alloc.values())
        # 0.4.0: max_clips is a limit, not a target. Extra clips (more variety) are added only
        # while a scene shows the same clip in more shots than the editing intensity calls for,
        # unless the user asked to use the whole budget.
        spc = SHOTS_PER_CLIP.get(budget.get("edit_intensity") or "auto", 2.0)
        fill = bool(budget.get("fill_clip_budget"))
        while spare > 0:
            k = max(alloc, key=lambda x: (len(by_scene[x]) / alloc[x], -alloc[x]))
            if len(by_scene[k]) <= alloc[k] or (not fill and len(by_scene[k]) / alloc[k] <= spc):
                break
            alloc[k] += 1
            spare -= 1
    clips = []
    scene_clips = {}
    for sc in own:
        ids = []
        for _ in range(alloc[sc["id"]]):
            cid = f"CLIP_{len(clips) + 1:03d}"
            clips.append({"id": cid, "scene_id": sc["id"], "duration_seconds": clip_s, "duration_frames": clip_f,
                          "fps": fps, "used_by_shots": [], "uses": []})
            ids.append(cid)
        scene_clips[sc["id"]] = ids
    by_id = {c["id"]: c for c in clips}

    def _root(sid):
        """Reuse chains (SC10 → SC06 → SC05) resolve to the scene that owns the material."""
        seen_ = set()
        while sid in reuse_src and sid not in seen_:
            seen_.add(sid)
            sid = reuse_src[sid]
        return sid
    reused_frames = 0
    for sc in order:
        ids = scene_clips.get(_root(sc["id"]), [])
        is_reuse_scene = sc["id"] in reuse_src
        cursor = {c: 0 for c in ids}
        prev = None
        for s in by_scene[sc["id"]]:
            d = s["duration_frames"]
            if d > clip_f:
                conflicts.append({"kind": "shot_longer_than_clip", "shot": s["id"],
                                  "message_pl": f"{s['id']} ({d / fps:.2f} s) dłuższe niż klip ({clip_s:g} s)."})
            free = [c for c in ids if clip_f - cursor[c] >= d and (c != prev or len(ids) == 1)]
            reuse = False
            if free:
                c = max(free, key=lambda x: (clip_f - cursor[x], x != prev))
                a = cursor[c]
            else:
                pool = [c for c in ids if c != prev] or ids
                c = min(pool, key=lambda x: (len(by_id[x]["used_by_shots"]), x))
                a = 0 if cursor[c] + d > clip_f else cursor[c]
                reuse = True
            b = min(a + d, clip_f)
            if b - a < d:
                a = max(0, clip_f - d)
                b = clip_f
            cursor[c] = max(cursor[c], b)
            reuse = reuse or is_reuse_scene
            if reuse:
                reused_frames += d
            by_id[c]["used_by_shots"].append(s["id"])
            by_id[c]["uses"].append({"shot": s["id"], "source_in_frame": a, "source_out_frame": b})
            s.update({"clip_id": c, "source_in_frame": a, "source_out_frame": b,
                      "source_in": round(a / fps, 4), "source_out": round(b / fps, 4), "reuses_material": reuse})
            prev = c
    total_frames = sum(s["duration_frames"] for s in shots) or 1
    reuse_ratio = reused_frames / total_frames
    if reuse_ratio > allow_reuse + 1e-9:
        # clips that would carry the excess reused material as new material (lower bound)
        excess = reused_frames - allow_reuse * total_frames
        needed = max(max_clips + 1, max_clips + math.ceil(excess / clip_f))
        sugg = [f"zwiększ maks. liczbę klipów do co najmniej {needed}"]
        longer = math.ceil((1 - allow_reuse) * total_frames / fps / max_clips * 2) / 2
        if longer > clip_s:
            sugg.append(f"albo wydłuż klip do {longer:g} s")
        sugg += [f"albo dopuść ponowne użycie do {math.ceil(reuse_ratio * 20) / 20:.0%}",
                 "albo oznacz powtarzane refreny jako ponowne użycie klipów"]
        conflicts.append({
            "kind": "reuse_above_limit", "reuse_ratio": round(reuse_ratio, 3), "allowed": allow_reuse,
            "message_pl": (f"Budżet {max_clips} klipów × {clip_s:g} s nie pokrywa osi czasu bez nadmiernego powtarzania materiału "
                           f"({reuse_ratio * 100:.1f}".replace(".", ",") + f"% > dozwolone {allow_reuse:.0%})."),
            "suggestions_pl": sugg})
    return clips, {"reuse_ratio": round(reuse_ratio, 4), "reused_seconds": round(reused_frames / fps, 3),
                   "clips_per_scene": {k: len(v) for k, v in scene_clips.items()}, "reuse_scenes": reuse_src,
                   "reuse_scenes_given_own_material": converted,
                   "minimum_clips_without_reuse": sum(need.values())}, conflicts


# ------------------------------------------------------------------ validation
def validate_timeline(shots, clips, fps, f0, f1):
    """Coverage, gaps, overlaps, clip source ranges. Returns a list of errors."""
    err = []
    if not shots:
        return ["brak ujęć"]
    if shots[0]["start_frame"] != f0:
        err.append(f"pierwsze ujęcie zaczyna się w klatce {shots[0]['start_frame']}, oczekiwano {f0}")
    if shots[-1]["end_frame"] != f1:
        err.append(f"ostatnie ujęcie kończy się w klatce {shots[-1]['end_frame']}, oczekiwano {f1}")
    for a, b in zip(shots, shots[1:]):
        if b["start_frame"] > a["end_frame"]:
            err.append(f"luka {a['id']}→{b['id']}: {a['end_frame']}–{b['start_frame']}")
        if b["start_frame"] < a["end_frame"]:
            err.append(f"nakładanie {a['id']}/{b['id']}")
    for s in shots:
        if s["end_frame"] <= s["start_frame"]:
            err.append(f"{s['id']}: długość ≤ 0")
    by_id = {c["id"]: c for c in clips}
    for s in shots:
        c = by_id.get(s.get("clip_id"))
        if c is None:
            err.append(f"{s['id']}: brak klipu {s.get('clip_id')}")
            continue
        if s["source_out_frame"] > c["duration_frames"] or s["source_in_frame"] < 0:
            err.append(f"{s['id']}: zakres źródła poza długością {c['id']}")
        if s["source_out_frame"] - s["source_in_frame"] != s["duration_frames"]:
            err.append(f"{s['id']}: zakres źródła ≠ długość ujęcia")
    return err


def cut_statistics(shots, fps):
    cuts = shots[1:]
    kinds = Counter()
    for s in cuts:
        ks = set(s["cut_kinds"]) - {"scene_boundary"}
        if ks & {"downbeat"}:
            kinds["downbeat"] += 1
        elif ks & {"beat"}:
            kinds["beat"] += 1
        elif ks & {"strong_accent", "dynamic_change", "character_change", "segment_boundary"}:
            kinds["accent_or_boundary"] += 1
        elif ks & {"lyric_line"}:
            kinds["lyric_line"] += 1  # aligned/manual line (anchor)
        elif ks & {"lyric_line_approx"}:
            kinds["lyric_line_approx"] += 1  # uncertain line: weak hint only
        elif "scene_boundary" in s["cut_kinds"] and not ks:
            kinds["scene_boundary_only"] += 1
        else:
            kinds["neutral"] += 1
    d = [s["duration"] for s in shots]
    n = len(cuts) or 1
    musical = kinds["downbeat"] + kinds["beat"] + kinds["accent_or_boundary"]
    return {"shots": len(shots), "cuts": len(cuts), "cut_kinds": dict(kinds),
            "musical_cut_ratio": round(musical / n, 3),
            "shot_seconds": {"min": round(min(d), 3), "max": round(max(d), 3), "mean": round(sum(d) / len(d), 3),
                             "median": round(sorted(d)[len(d) // 2], 3)} if d else None,
            "sub_second_shots": sum(1 for x in d if x < 1.0)}
