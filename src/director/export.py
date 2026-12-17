"""Versioned export of the director package (P3).

``projects/<stem>_<sha8>/director/versions/v###/`` with interpretation.json,
concepts.json, visual_bible.json, screenplay.json, storyboard.json,
generation_queue.json, editing_plan.json, screenplay.md and prompts.csv.
Every JSON carries a header with project id, version, input versions, model,
configuration and status. Older versions are never removed here.
"""
import csv
import io
import json

from src import __version__, paths
from src.director import adapters as A
from src.director.engine import STAGES, now

FILES = ["interpretation.json", "concepts.json", "visual_bible.json", "screenplay.json", "storyboard.json",
         "generation_queue.json", "editing_plan.json", "screenplay.md", "prompts.csv"]


def _next_version(root):
    root.mkdir(parents=True, exist_ok=True)
    nums = [int(p.name[1:]) for p in root.iterdir() if p.is_dir() and p.name[:1] == "v" and p.name[1:].isdigit()]
    return f"v{(max(nums) + 1) if nums else 1:03d}"


def header(d, kind, version, status_detail):
    ctx = d.ctx
    st = d.status()
    return {
        "format": f"vclipmk.director.{kind}", "format_version": 1,
        "project_id": d.pdir.name, "version": version, "created_at": now(), "application": "VClipMk",
        "application_version": __version__,
        "inputs": {"audio_sha256": ctx["audio"]["sha256"], "audio_name": ctx["audio"]["name"],
                   "duration_seconds": ctx["duration"], "p1": ctx["p1"], "p2": ctx["p2"],
                   "lyrics_text_sha256": ctx["lyrics"]["text_sha256"], "lyrics_tiers": ctx["lyrics"]["tiers"],
                   "inputs_fingerprint": ctx["inputs_fingerprint"]},
        "model": getattr(d.llm.backend, "info", None) or {"backend": d.llm.backend.name},
        "config": {k: v for k, v in d.settings.items()},
        "concept": d.concept_choice(),  # 1.0.17: the concept every exported file was built from
        "status": status_detail,
        "stages": {s: {"status": st[s]["status"], "finished_at": st[s].get("finished_at")} for s in STAGES},
        "warnings": ctx["warnings"], "needs_update_inputs": ctx["needs_update"],
    }


def export_version(d, note=None):
    root = paths.ensure_inside(d.dir / "versions", "wersje reżysera")
    version = _next_version(root)
    final = root / version
    # 1.0.17: written into a hidden folder and renamed at the end — the GUI never reads a half-written version
    # (a partial concepts.json made the stage view fall back to the previous / automatic concept)
    folder = root / f".{version}.part"
    if folder.exists():
        import shutil
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    val = d.validate_all()
    stale = [k for k, v in d.status().items() if v["status"] != "done"]
    flagged = [k for k, v in d.state["item_flags"].items() if v.get("status") == "needs_update"]
    overall = "has_errors" if val["errors"] else ("needs_update" if stale or flagged else "valid")
    status = {"overall": overall, "stale_stages": stale, "items_needing_update": flagged,
              "errors": val["errors"], "warnings": val["warnings"],
              "note": note, "locks": d.state["locks"], "approved": d.state["approved"], "item_flags": d.state["item_flags"]}
    H = lambda kind: header(d, kind, version, status)
    interp = d.out("interpretation")
    concepts = d.out("concepts")
    bible = d.out("bible")
    story = d.out("story")
    m = d.out("montage")
    plan = d.out("shot_plan")
    pr = d.out("prompts")
    cons = d.out("consistency")
    b = d.settings["budget"]
    scenes = {s["id"]: s for s in (story or {}).get("data", {}).get("scenes", [])}
    lines = {l["id"]: l for l in d.ctx["lines"]}

    def dump(name, obj):
        (folder / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")

    dump("interpretation.json", {**H("interpretation"), "interpretation": (interp or {}).get("data"),
                                 "validation": (interp or {}).get("validation")})
    dump("concepts.json", {**H("concepts"), "concepts": (concepts or {}).get("concepts"),
                           "chosen_concept": d.settings.get("chosen_concept"), "concept_mode": d.settings.get("concept_mode"),
                           "chosen_concept_id": d.concept_choice()["id"], "validation": (concepts or {}).get("validation")})
    dump("visual_bible.json", {**H("visual_bible"), "bible": (bible or {}).get("data"), "validation": (bible or {}).get("validation")})
    sp_scenes = []
    if m:
        for sc in m["scenes"]:
            s = scenes.get(sc["id"], {})
            sp_scenes.append({**s, "start": sc["start"], "end": sc["end"], "start_frame": sc["start_frame"],
                              "end_frame": sc["end_frame"], "timing_source": sc.get("timing_source"),
                              "flags": d.state["item_flags"].get(sc["id"])})
    dump("screenplay.json", {**H("screenplay"), "logline_pl": (story or {}).get("data", {}).get("logline_pl"),
                             "synopsis_pl": (story or {}).get("data", {}).get("synopsis_pl"), "scenes": sp_scenes,
                             "validation": (story or {}).get("validation")})
    board = []
    if m:
        clip_by_id = {c["id"]: c for c in m["clips"]}
        for s in m["shots"]:
            p = (pr or {}).get("clips", {}).get(s["clip_id"]) or {}
            source = clip_by_id[s["clip_id"]]
            board.append({"shot_id": s["id"], "scene_id": s["scene_id"], "clip_id": s["clip_id"], "start": s["start"], "end": s["end"],
                          "start_frame": s["start_frame"], "end_frame": s["end_frame"], "timecode_in": s.get("timecode_in"),
                          "timecode_out": s.get("timecode_out"), "source_in": s["source_in"], "source_out": s["source_out"],
                          "shot_type": p.get("shot_type"), "camera_movement": p.get("camera_movement"),
                          "description_pl": p.get("description_pl"), "line_ids": s.get("lines") or [],
                          "reference_images": [f"ref_{x}.png" for x in (p.get("character_ids") or [])] + ([f"ref_{p['location_id']}.png"] if p.get("location_id") else []),
                          "keyframe_placeholder": None if source.get("bank_clip_id") else f"keyframes/{s['clip_id']}.png",
                          **{k: source[k] for k in ("material", "bank_clip_id", "bank_band_id", "bank_origin") if k in source},
                          "locked": s["id"] in d.state["locks"]["shots"], "manual": bool(s.get("manual")),
                          "flags": d.state["item_flags"].get(s["clip_id"]),
                          **{k: s[k] for k in ("interpretation_type", "lyric_line_ids", "lyric_excerpt",
                                               "lyric_start", "lyric_end", "visual_description",
                                               "interpretation_reason") if s.get(k) is not None},
                          **({"shot_kind": s["shot_kind"], "audio_locked": bool(s.get("audio_locked"))} if s.get("shot_kind") else {})})
    dump("storyboard.json", {**H("storyboard"), "fps": (m or {}).get("fps"), "shots": board,
                             "shot_plan": (plan or {}).get("scenes"), "consistency": cons,
                             **({"literalism": (m or {}).get("literalism")} if (m or {}).get("literalism") else {})})
    queue = []
    if m and pr:
        for c in m["clips"]:
            p = pr["clips"].get(c["id"])
            if not p:
                continue
            n = A.neutral(c, p, b, d.pdir.name, (bible or {}).get("data"), scenes.get(c["scene_id"]))
            n["description_pl"] = p.get("description_pl")
            n["locked"] = c["id"] in d.state["locks"]["clips"]
            n["flags"] = d.state["item_flags"].get(c["id"])
            queue.append({"neutral": n, "adapters": {k: f(n) for k, f in A.ADAPTERS.items()}
                          if c.get("consumes_ai_budget", True) else {}})
    dump("generation_queue.json", {**H("generation_queue"), "generation_enabled": False,
                                   "note_pl": "P3 nie generuje obrazów ani wideo. Adaptery są nieweryfikowane.",
                                   "reference_images": _reference_list(bible), "clips": queue})
    dump("editing_plan.json", {**H("editing_plan"), "fps": (m or {}).get("fps"), "range_seconds": (m or {}).get("range_seconds"),
                               "range_frames": (m or {}).get("range_frames"), "scenes": (m or {}).get("scenes"),
                               "shots": (m or {}).get("shots"), "clips": (m or {}).get("clips"),
                               "editing_character": {k: {"editing_character_pl": v.get("editing_character_pl"),
                                                         "transition_in_pl": v.get("transition_in_pl"),
                                                         "emphasis_pl": v.get("emphasis_pl")} for k, v in ((plan or {}).get("scenes") or {}).items()},
                               "statistics": (m or {}).get("statistics"), "allocation": (m or {}).get("allocation"),
                               "conflicts": (m or {}).get("conflicts"), "timeline_errors": (m or {}).get("timeline_errors"),
                               "estimate": (m or {}).get("estimate"), "budget_warnings": (m or {}).get("budget_warnings"),
                               "planner": (m or {}).get("planner"), "notes": (m or {}).get("notes"),
                               **({"literalism": m["literalism"]} if (m or {}).get("literalism") else {}),
                               **({"performance": m["performance"]} if (m or {}).get("performance") else {})})
    (folder / "screenplay.md").write_text(_markdown(d, version, story, sp_scenes, bible, concepts, lines, m, pr), encoding="utf-8")
    (folder / "prompts.csv").write_text(_csv(m, pr), encoding="utf-8-sig")
    folder.replace(final)
    folder = final
    ch = d.concept_choice()
    rec = {"version": version, "at": now(), "status": status["overall"], "errors": len(val["errors"]), "note": note,
           "concept_index": ch["index"], "concept_id": ch["id"], "concept_mode": ch["mode"]}
    d.state["exports"].append(rec)
    d.save()
    return folder, rec


def _reference_list(bible):
    b = (bible or {}).get("data") or {}
    out = [{"file": f"ref_{c['id']}.png", "kind": "character", "id": c["id"], "prompt_en": c.get("reference_prompt_en")}
           for c in b.get("characters") or []]
    out += [{"file": f"ref_{l['id']}.png", "kind": "location", "id": l["id"], "prompt_en": l.get("reference_prompt_en")}
            for l in b.get("locations") or []]
    return out


def _csv(m, pr):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["clip_id", "scene_id", "duration_s", "shots", "shot_type", "camera_movement", "characters", "location",
                "description_pl", "image_prompt_en", "video_prompt_en", "negative_prompt_en"])
    for c in (m or {}).get("clips") or []:
        p = ((pr or {}).get("clips") or {}).get(c["id"]) or {}
        w.writerow([c["id"], c["scene_id"], c["duration_seconds"], " ".join(c["used_by_shots"]), p.get("shot_type"),
                    p.get("camera_movement"), " ".join(p.get("character_ids") or []), p.get("location_id"),
                    p.get("description_pl"), p.get("image_prompt_en"), p.get("video_prompt_en"), p.get("negative_prompt_en")])
    return buf.getvalue()


def _markdown(d, version, story, sp_scenes, bible, concepts, lines, m, pr):
    s = (story or {}).get("data") or {}
    c = d.concept() or {}
    b = (bible or {}).get("data") or {}
    out = [f"# Scenariusz — {d.ctx['audio']['name']} ({version})", "",
           f"Projekt `{d.pdir.name}` · VClipMk {__version__} · {now()}", "",
           f"**Koncepcja:** {c.get('title_pl')} — {c.get('video_type')}, {c.get('aesthetic')}", "",
           f"**Logline:** {s.get('logline_pl')}", "", s.get("synopsis_pl") or "", "", "## Postacie", ""]
    for ch in b.get("characters") or []:
        out.append(f"- **{ch['id']} {ch.get('name_pl')}** ({ch.get('age_range')}) — {ch.get('story_role_pl')}. "
                   f"Cechy stałe: {', '.join(ch.get('invariant_traits_en') or [])}")
    out += ["", "## Lokalizacje", ""]
    for l in b.get("locations") or []:
        out.append(f"- **{l['id']} {l.get('name_pl')}** — {l.get('era_en')}, {l.get('time_of_day_en')}, {l.get('lighting_en')}")
    out += ["", "## Sceny", "", "| ID | Start | Koniec | Segmenty | Wersy | Lokalizacja | Postacie | Tempo |", "|---|---|---|---|---|---|---|---|"]
    for sc in sp_scenes:
        out.append(f"| {sc['id']} | {sc['start']:.2f} | {sc['end']:.2f} | {','.join(sc.get('segment_ids') or [])} | "
                   f"{','.join(sc.get('line_ids') or [])} | {sc.get('location_id')} | {','.join(sc.get('character_ids') or [])} | {sc.get('pace')} |")
    for sc in sp_scenes:
        out += ["", f"### {sc['id']} — {sc.get('title_pl')} ({sc['start']:.2f}–{sc['end']:.2f} s)", "",
                f"**Akcja:** {sc.get('action_pl')}", "", f"**Cel:** {sc.get('narrative_goal_pl')} · **Emocja:** {sc.get('emotion_pl')}"]
        if sc.get("instrumental_role_pl"):
            out.append(f"\n**Partia instrumentalna:** {sc['instrumental_role_pl']}")
        if sc.get("reuse_clips_from_scene"):
            out.append(f"\n**Ponowne użycie materiału z:** {sc['reuse_clips_from_scene']}")
        if m:
            out += ["", "| Ujęcie | Timecode | Klip | Źródło [s] | Opis |", "|---|---|---|---|---|"]
            for sh in m["shots"]:
                if sh["scene_id"] != sc["id"]:
                    continue
                p = ((pr or {}).get("clips") or {}).get(sh["clip_id"]) or {}
                out.append(f"| {sh['id']} | {sh.get('timecode_in')}–{sh.get('timecode_out')} | {sh['clip_id']} | "
                           f"{sh['source_in']:.2f}–{sh['source_out']:.2f} | {(p.get('description_pl') or '').replace('|', '/')} |")
    if m:
        st = m.get("statistics") or {}
        out += ["", "## Montaż", "", f"Ujęć: {st.get('shots')}, cięć: {st.get('cuts')}, klipów: {len(m['clips'])}, "
                f"udział cięć muzycznych: {st.get('musical_cut_ratio')}", ""]
        for cf in m.get("conflicts") or []:
            out.append(f"- ⚠ {cf.get('message_pl')} " + "; ".join(cf.get("suggestions_pl") or []))
    return "\n".join(out) + "\n"
