"""VClipMk 1.0.14: Song-literalism levels (100% / 50% / 20%) and per-shot verification.

Rules:
- Only applies explicit 100/50/20% literalism targets when the track has lyrics (`ctx['lyrics']['has_text']`).
  Instrumental / textless songs retain the classic three artistic concepts.
- Never affects band screen-time, concert/studio ratio, ClipBank selection, or Lip-Sync scheduling (§6).
- Percentages are measured over narrative shots (count) AND reported additionally by duration (time share).
- Never fakes statistics: abstract/unfilmable lines or loose mood associations cannot be counted as ``literal``.
"""
from __future__ import annotations

import re
from typing import Any

from src import logging_hub as LH

MODES = ("literal", "mixed", "artistic")
TARGET_PCT = {"literal": 100, "mixed": 50, "artistic": 20}
LABELS_PL = {
    "literal": "1. Dosłowny — 100%",
    "mixed": "2. Mieszany — 50%",
    "artistic": "3. Artystyczny — 20%",
}
SHORT_LABELS_PL = {
    "literal": "Dosłowny — 100%",
    "mixed": "Mieszany — 50%",
    "artistic": "Artystyczny — 20%",
}

CONCEPT_GUIDANCE_PL = (
    "ZASADY TRZECH KONCEPCJI WG DOSŁOWNOŚCI WZGLĘDEM TEKSTU (OBOWIĄZKOWE):\n"
    "1. Koncepcja C1 (id='C1', literalism_mode='literal', target_literal_pct=100) — DOSŁOWNY (100%):\n"
    "   - Maksymalnie wierne przedstawienie tekstu piosenki w kolejności chronologicznej.\n"
    "   - Konkretne czynności, osoby, przedmioty i miejsca przedstawiaj bezpośrednio i synchronizuj z aktualnym fragmentem.\n"
    "   - Ogranicz interpretację do minimum koniecznego do pokazania obrazu; NIE wymyślaj dodatkowej fabuły, postaci ani symboliki bez podstawy w tekście.\n"
    "   - Emocje abstrakcyjne pokazuj naturalnym zachowaniem bohatera (nie zamieniaj automatycznie idiomów i metafor w absurdalne dosłowne obrazy).\n"
    "2. Koncepcja C2 (id='C2', literalism_mode='mixed', target_literal_pct=50) — MIESZANY (50%):\n"
    "   - Około 50% ujęć fabularnych przedstawia tekst bezpośrednio, a ok. 50% to emocjonalna interpretacja, rozwinięcie historii, wspomnienia, symbolika lub obrazy z klimatu muzyki.\n"
    "   - Zachowaj najważniejsze konkretne wydarzenia opisane w piosence.\n"
    "3. Koncepcja C3 (id='C3', literalism_mode='artistic', target_literal_pct=20) — ARTYSTYCZNY (20%):\n"
    "   - Około 20% ujęć fabularnych przedstawia tekst bezpośrednio — wybieraj wyłącznie te dosłowne obrazy, które ewidentnie pasują do tekstu, są charakterystyczne i mają największą siłę wizualną.\n"
    "   - Pozostałe ~80% stanowi swobodna interpretacja artystyczna, metafory, symbolika i alternatywna narracja spójna z ogólnym przesłaniem i muzyką (nie sprzeczna z tekstem)."
)

# Polish stems / markers admitting interpretive / symbolic rationale rather than concrete textual depiction
_NEGATED_CUES = re.compile(
    r"\b(bez|brak|nie\s+(?:ma|jest|są|zawiera|używa))\s+(?:\w+\s+){0,2}"
    r"(symbol\w*|metafor\w*|alegori\w*|abstrakc\w*|luźn\w*|interpretac\w*)",
    re.I,
)
_INTERPRETIVE_CUES = re.compile(
    r"\b(symboliz\w*|metafor\w*|alegori\w*|wspomnien\w*|klimat\w*|abstrakcyjn\w*|skojarzeni\w*|luźn\w*|"
    r"interpretacj\w*|poetyck\w*|nastrój|klimatu muzyki|alternatywn\w*)\b",
    re.I,
)
_GENERIC_STOP = {
    "oraz", "albo", "który", "która", "które", "jest", "jako", "przez", "przy", "obok", "tego",
    "sobie", "siebie", "mnie", "tobie", "czasem", "potem", "wtedy", "tylko", "bardzo", "cały",
    "cała", "całe", "widać", "pokazuje", "przedstawia", "obraz", "kadr", "ujęcie", "scena",
    "bohater", "postać", "osoba", "widok", "wnętrze", "światło", "cisza", "chwila",
}


def concept_spec(concept: dict | None, ctx: dict | None = None, index: int | None = None) -> dict[str, Any]:
    """Resolve literalism mode and target percentage for a concept (backward compatible)."""
    has_text = bool(((ctx or {}).get("lyrics") or {}).get("has_text", True))
    if not has_text:
        return {"enabled": False, "mode": "artistic", "target_pct": None, "label_pl": "Utwór instrumentalny"}

    c = concept or {}
    mode = str(c.get("literalism_mode") or "").lower().strip()
    if mode not in MODES:
        cid = str(c.get("id") or "").upper()
        title = str(c.get("title_pl") or "").lower()
        if cid == "C1" or index == 0 or "dosłow" in title:
            mode = "literal"
        elif cid == "C2" or index == 1 or "mieszan" in title:
            mode = "mixed"
        elif cid == "C3" or index == 2 or "artystycz" in title:
            mode = "artistic"
        else:
            mode = "mixed"
    pct = TARGET_PCT[mode]
    return {
        "enabled": True,
        "mode": mode,
        "target_pct": pct,
        "label_pl": SHORT_LABELS_PL[mode],
        "numbered_label_pl": LABELS_PL[mode],
    }


def stage_guidance_pl(spec: dict[str, Any], stage: str) -> str:
    """Return concrete literalism instructions injected into Bible / Story / ShotPlan / Prompts."""
    if not spec.get("enabled"):
        return ""
    mode = spec["mode"]
    pct = spec["target_pct"]
    if mode == "literal":
        rules = {
            "bible": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']}. Visual Bible ma zawierać wyłącznie konkretne osoby, "
                "przedmioty (rekwizyty) i miejsca wynikające z tekstu piosenki oraz minimum koniecznego otoczenia. "
                "NIE dodawaj nadprogramowych symboli ani wymyślonych postaci bez podstawy w tekście."
            ),
            "story": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']}. Podziel historię tak, aby każda scena w porządku "
                "chronologicznym realizowała wprost czynności i obrazy WYŁĄCZNIE z przypisanych jej wersów (line_ids) — "
                "NIE przenoś rekwizytów ani wydarzeń z późniejszych zwrotek do wcześniejszych scen "
                "(np. jeśli list i piec występują dopiero w dalszej zwrotce, NIE pokazuj pisania listu ani pieca w scenach wcześniejszych, "
                "gdy tekst mówi o czymś innym!). Nie wymyślaj dodatkowej fabuły ani symboliki."
            ),
            "shot_plan": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']} (cel: {pct}% dosłownych ujęć fabularnych). "
                "Dla KAŻDEGO klipu wskaż interpretation_type ('literal' gdy przedstawia konkretną czynność/przedmiot/miejsce z wersu "
                "w tym oknie czasu, albo 'interpretive' tylko gdy wers jest czysto abstrakcyjny/instrumentalny), "
                "dokładne lyric_line_ids z podanego okna czasowego, visual_description i interpretation_reason. "
                "Ujęcie dosłowne musi pojawić się w czasie odpowiadającego mu wersu (lub minimalnie wcześniej, jeśli wymaga tego ciągłość czynności). "
                "Nie oznaczaj jako 'literal' obrazów luźno skojarzonych z tekstem."
            ),
            "prompts": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']}. Dla ujęć oznaczonych jako 'literal' przenieś do "
                "image_prompt_en i video_prompt_en dokładną, dosłowną czynność, postać i rekwizyt z przypisanego wersu "
                "— bez zamiany konkretnej sceny na abstrakcję lub przypadkową metaforę."
            ),
        }
    elif mode == "mixed":
        rules = {
            "bible": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']}. Uwzględnij w Visual Bible wszystkie najważniejsze "
                "konkretne przedmioty, miejsca i postacie z tekstu piosenki oraz elementy wspierające emocjonalną interpretację."
            ),
            "story": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']}. Zachowaj najważniejsze konkretne wydarzenia z piosenki "
                "w ich właściwych zwrotkach i kolejności, przeplatając je ujęciami interpretacji emocjonalnej, wspomnień i klimatu muzyki (ok. 50/50)."
            ),
            "shot_plan": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']} (cel: ok. {pct}% dosłownych ujęć fabularnych). "
                "Połowę ujęć oprzyj bezpośrednio na konkretnych wersach w ich oknie czasu (interpretation_type='literal' z dokładnym lyric_line_ids), "
                "a pozostałą połowę przeznacz na interpretację emocjonalną, wspomnienia lub symbolikę (interpretation_type='interpretive'). "
                "Ujęcie 'literal' musi odpowiadać wersom z jego własnego okna czasu (nie pokazuj np. palenia listu przed wersem o piecu). "
                "Podaj rzetelnie interpretation_type, lyric_line_ids, visual_description i interpretation_reason."
            ),
            "prompts": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']}. W ujęciach 'literal' wiernie oddaj konkretną czynność/obiekt z wersu, "
                "a w ujęciach 'interpretive' podkreśl emocje, wspomnienia lub nastrój sceny."
            ),
        }
    else:
        rules = {
            "bible": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']}. Zachowaj w Visual Bible 1–3 najbardziej ikoniczne, konkretne motywy tekstu "
                "o największej sile wizualnej, a świat wizualny rozwiń pod kątem autorskiej interpretacji i metafory spójnej z przesłaniem."
            ),
            "story": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']}. Zaplanuj ok. 20% wyrazistych scen dosłownych w miejscach najbardziej "
                "charakterystycznych wersów, a ok. 80% jako spójną z muzyką i przesłaniem interpretację artystyczną/metaforyczną (nie sprzeczną z tekstem)."
            ),
            "shot_plan": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']} (cel: ok. {pct}% dosłownych ujęć fabularnych). "
                "Jako 'literal' oznacz wyłącznie te ~20% ujęć, które bezpośrednio i wyraziście obrazują konkretny wers w tym samym oknie czasu "
                "(nie wyprzedzaj przyszłych wersów, np. palenia listu przed wersem o piecu); "
                "pozostałe ~80% oznacz jako 'interpretive' z jasnym interpretation_reason. Nie zawyżaj sztucznie liczby ujęć dosłownych."
            ),
            "prompts": (
                f"\n\nTRYB DOSŁOWNOŚCI: {spec['numbered_label_pl']}. W nielicznych ujęciach 'literal' zachowaj ikoniczny obraz z tekstu, "
                "a w ujęciach 'interpretive' realizuj wizualną metaforę i nastrój koncepcji."
            ),
        }
    return rules.get(stage, "")


def _content_stems(text: str) -> set[str]:
    words = re.findall(r"[a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ]{4,}", (text or "").lower())
    return {w[:5] for w in words if w not in _GENERIC_STOP}


def lines_in_window(
    ctx: dict,
    t0: float,
    t1: float,
    *,
    scene: dict | None = None,
    lookahead_s: float = 1.6,
    lookbehind_s: float = 0.2,
) -> list[dict]:
    """Return P2 aligned lines relevant to ``[t0, t1]`` (with small natural anticipation lookahead)."""
    all_lines = (ctx or {}).get("lines") or []
    exact = []
    near = []
    for ln in all_lines:
        ls = ln.get("start")
        le = ln.get("end")
        if ls is None:
            continue
        ls_f = float(ls)
        le_f = float(le) if le is not None else ls_f + 2.5
        if min(le_f, t1) - max(ls_f, t0) > 0.05 or (t0 - 0.15 <= ls_f < t1 + 0.05):
            exact.append(ln)
        elif (t0 - lookbehind_s) <= ls_f <= (t1 + lookahead_s):
            near.append(ln)
    if exact:
        return exact
    if near:
        return near
    # Only if scene carries meaning_only lines (no timestamps) fall back cleanly
    sc_lids = set((scene or {}).get("line_ids") or [])
    if sc_lids:
        mo = [ln for ln in all_lines if ln["id"] in sc_lids and ln.get("start") is None]
        if mo:
            return mo[:2]
    return []


def shot_lyric_prompt_hint(ctx: dict, scene: dict, uses: list[dict]) -> str:
    """Format exact P2 lines occurring in a clip's shots for Stage 5 (5_shot_plan)."""
    parts = []
    seen = set()
    for sh in uses:
        lns = lines_in_window(ctx, float(sh["start"]), float(sh["end"]), scene=scene)
        for ln in lns:
            if ln["id"] in seen:
                continue
            seen.add(ln["id"])
            if ln.get("start") is not None:
                le_s = f"–{float(ln['end']):.1f}s" if ln.get("end") is not None else ""
                parts.append(f"{ln['id']} [{float(ln['start']):.1f}{le_s}]: „{ln['text']}”")
            else:
                parts.append(f"{ln['id']} [meaning_only]: „{ln['text']}”")
    return " | ".join(parts[:6]) if parts else "brak bezpośredniego wersu (pauza/fragment instrumentalny)"


def enrich_and_audit(
    ctx: dict,
    concept: dict | None,
    story_data: dict | None,
    montage: dict | None,
    shot_plan_data: dict | None,
    prompts_data: dict | None = None,
) -> tuple[dict, list[dict]]:
    """Populate strict literalism metadata on every narrative shot & clip and compute honest statistics.

    Never mutates band/Lip-Sync shots and never counts them toward narrative literalism ratios.
    """
    spec = concept_spec(concept, ctx)
    shots = (montage or {}).get("shots") or []
    clips = (montage or {}).get("clips") or []
    scenes_by_id = {s["id"]: s for s in ((story_data or {}).get("scenes") or []) if s.get("id")}
    lines_by_id = {ln["id"]: ln for ln in (ctx or {}).get("lines") or []}
    plan_scenes = (shot_plan_data or {}).get("scenes") or {}
    brief_by_clip: dict[str, dict] = {}
    for sc_plan in plan_scenes.values():
        for cb in (sc_plan or {}).get("clips") or []:
            if cb.get("clip_id"):
                brief_by_clip[cb["clip_id"]] = cb
    pr_by_clip = (prompts_data or {}).get("clips") or {}

    narr_shots_total = 0
    literal_shots = 0
    interpretive_shots = 0
    narr_seconds = 0.0
    literal_seconds = 0.0
    interpretive_seconds = 0.0
    adjusted_from_literal = 0
    chronology_warnings: list[dict] = []
    examples: list[dict] = []

    clip_meta_acc: dict[str, list[dict]] = {}

    for sh in shots:
        if (sh.get("shot_kind") or "narrative") != "narrative":
            sh.pop("literalism", None)
            continue
        narr_shots_total += 1
        t0 = float(sh.get("start") or 0.0)
        t1 = float(sh.get("end") or t0)
        dur = max(0.0, t1 - t0)
        narr_seconds += dur

        cid = sh.get("clip_id")
        sc = scenes_by_id.get(sh.get("scene_id") or "")
        brief = brief_by_clip.get(cid or "") or {}
        pr = pr_by_clip.get(cid or "") or {}

        # Resolve window-local P2 lines (honest temporal anchor)
        win_lines = lines_in_window(ctx, t0, t1, scene=sc)
        win_ids = [ln["id"] for ln in win_lines]

        # Candidate line IDs from LLM brief, filtered against window/chronology
        raw_lids = list(brief.get("lyric_line_ids") or [])
        valid_raw = [lid for lid in raw_lids if lid in lines_by_id]
        synced_lids: list[str] = []
        chron_bad: list[str] = []
        for lid in valid_raw:
            ln = lines_by_id[lid]
            ls = ln.get("start")
            if ls is None:
                # Meaning-only allowed only if in same scene
                if lid in set((sc or {}).get("line_ids") or []):
                    synced_lids.append(lid)
                continue
            ls_f = float(ls)
            le_f = float(ln.get("end")) if ln.get("end") is not None else ls_f + 2.5
            # Aligned literal line must be inside [t0 - 1.5, t1 + 2.5] (small natural anticipation lookahead allowed)
            if (t0 - 1.5) <= le_f and ls_f <= (t1 + 2.5):
                synced_lids.append(lid)
            else:
                chron_bad.append(f"{lid}@{ls_f:.1f}s")

        if chron_bad and str(brief.get("interpretation_type") or "").lower() == "literal":
            chronology_warnings.append({
                "shot_id": sh.get("id"),
                "clip_id": cid,
                "shot_window": [round(t0, 2), round(t1, 2)],
                "mismatched_lines": chron_bad,
                "message_pl": (
                    f"Ujęcie {sh.get('id')} ({t0:.1f}–{t1:.1f}s) odwołuje się do wersów spoza okna czasu ({', '.join(chron_bad)})."
                ),
            })

        chosen_lids = synced_lids or win_ids
        chosen_lines = [lines_by_id[lid] for lid in chosen_lids if lid in lines_by_id]
        lyric_excerpt = " / ".join(ln["text"] for ln in chosen_lines if ln.get("text"))
        timed_starts = [float(ln["start"]) for ln in chosen_lines if ln.get("start") is not None]
        timed_ends = [
            float(ln["end"]) if ln.get("end") is not None else float(ln["start"]) + 2.5
            for ln in chosen_lines
            if ln.get("start") is not None
        ]
        lyric_start = round(min(timed_starts), 3) if timed_starts else None
        lyric_end = round(max(timed_ends), 3) if timed_ends else None

        vis_desc = (
            (brief.get("visual_description") or "").strip()
            or (pr.get("description_pl") or "").strip()
            or (brief.get("moment_pl") or "").strip()
            or (sc or {}).get("action_pl", "").strip()
        )
        reason = (brief.get("interpretation_reason") or "").strip()

        raw_type = str(brief.get("interpretation_type") or "").lower().strip()
        if raw_type not in ("literal", "interpretive"):
            if re.match(r"^\s*(literal|dosłow)\b", reason, re.I):
                raw_type = "literal"
            elif re.match(r"^\s*(interpretive|interpretac|symbol)\b", reason, re.I):
                raw_type = "interpretive"
            else:
                raw_type = "literal" if (spec["mode"] == "literal" and chosen_lines) else "interpretive"

        # Honest anti-inflation audit (§3): never count loose/ungrounded/instrumental shots as 'literal'
        eff_type = raw_type
        if not spec["enabled"]:
            eff_type = "interpretive"
            if not reason:
                reason = "Utwór instrumentalny bez tekstu — interpretacja muzyczno-wizualna."
        elif eff_type == "literal":
            if not chosen_lines or not lyric_excerpt.strip():
                eff_type = "interpretive"
                adjusted_from_literal += 1
                reason = "Brak bezpośredniego wersu w tym oknie czasu (przerwa/fragment instrumentalny — skorygowano na interpretive)."
            elif chron_bad and not synced_lids:
                eff_type = "interpretive"
                adjusted_from_literal += 1
                reason = f"Powiązane wersy ({', '.join(chron_bad)}) wypadają poza aktualnym fragmentem utworu (skorygowano na interpretive)."
            elif _INTERPRETIVE_CUES.search(_NEGATED_CUES.sub(" ", reason)) and not (_content_stems(lyric_excerpt) & _content_stems(vis_desc)):
                eff_type = "interpretive"
                adjusted_from_literal += 1
                reason = f"Opis ma charakter symboliczny/luźnego skojarzenia ({reason}) — nie zaliczono jako literal."

        if not reason:
            if eff_type == "literal":
                reason = f"Bezpośrednia wizualizacja wersu {', '.join(chosen_lids)} w momencie jego wykonania."
            else:
                reason = "Interpretacja emocjonalna / rozwinięcie narracji zgodne z przesłaniem i nastrojem sceny."

        if eff_type == "literal":
            literal_shots += 1
            literal_seconds += dur
        else:
            interpretive_shots += 1
            interpretive_seconds += dur

        meta = {
            "interpretation_type": eff_type,
            "lyric_line_ids": chosen_lids,
            "lyric_excerpt": lyric_excerpt,
            "lyric_start": lyric_start,
            "lyric_end": lyric_end,
            "visual_description": vis_desc,
            "interpretation_reason": reason,
        }
        sh.update(meta)
        sh["literalism"] = dict(meta)
        if cid:
            clip_meta_acc.setdefault(cid, []).append(meta)
        if len(examples) < 8 and (lyric_excerpt or vis_desc):
            examples.append({"shot_id": sh.get("id"), "start": round(t0, 2), "end": round(t1, 2), **meta})

    # Annotate unique narrative clips for Stage 6 & generation_queue.json propagation
    for c in clips:
        if (c.get("shot_kind") or "narrative") != "narrative":
            continue
        cid = c.get("id")
        entries = clip_meta_acc.get(cid or "") or []
        if entries:
            lit_n = sum(1 for e in entries if e["interpretation_type"] == "literal")
            first = next((e for e in entries if e["interpretation_type"] == "literal"), entries[0])
            merged_lids: list[str] = []
            merged_excerpts: list[str] = []
            for e in entries:
                for lid in e["lyric_line_ids"]:
                    if lid not in merged_lids:
                        merged_lids.append(lid)
                if e["lyric_excerpt"] and e["lyric_excerpt"] not in merged_excerpts:
                    merged_excerpts.append(e["lyric_excerpt"])
            starts = [e["lyric_start"] for e in entries if e["lyric_start"] is not None]
            ends = [e["lyric_end"] for e in entries if e["lyric_end"] is not None]
            c.update({
                "interpretation_type": "literal" if lit_n >= (len(entries) / 2.0) else "interpretive",
                "lyric_line_ids": merged_lids,
                "lyric_excerpt": " / ".join(merged_excerpts)[:500],
                "lyric_start": min(starts) if starts else None,
                "lyric_end": max(ends) if ends else None,
                "visual_description": first["visual_description"],
                "interpretation_reason": first["interpretation_reason"],
                "literalism_mode": spec["mode"],
            })

    achieved_pct = round(100.0 * literal_shots / narr_shots_total, 1) if narr_shots_total > 0 else 0.0
    achieved_time_pct = round(100.0 * literal_seconds / narr_seconds, 1) if narr_seconds > 0 else 0.0

    # Prioritise showing balanced literal & interpretive examples in GUI
    lit_ex = [e for e in examples if e["interpretation_type"] == "literal"][:3]
    int_ex = [e for e in examples if e["interpretation_type"] == "interpretive"][:2]
    examples_balanced = lit_ex + int_ex
    if not examples_balanced:
        examples_balanced = examples[:4]

    report = {
        "enabled": spec["enabled"],
        "mode": spec["mode"],
        "label_pl": spec["label_pl"],
        "target_literal_pct": spec["target_pct"],
        "narrative_shots_total": narr_shots_total,
        "literal_shots": literal_shots,
        "interpretive_shots": interpretive_shots,
        "achieved_literal_pct": achieved_pct,
        "narrative_seconds_total": round(narr_seconds, 2),
        "literal_seconds": round(literal_seconds, 2),
        "interpretive_seconds": round(interpretive_seconds, 2),
        "achieved_time_share_pct": achieved_time_pct,
        "adjusted_from_literal": adjusted_from_literal,
        "chronology_warnings": chronology_warnings,
        "examples": examples_balanced,
    }
    if isinstance(montage, dict):
        montage["literalism"] = report
    LH.log(
        "director.literalism",
        "INFO",
        f"Dosłowność ({spec['label_pl']}): ujęcia_fabularne={narr_shots_total}, dosłowne={literal_shots}, "
        f"interpretacyjne={interpretive_shots}, osiągnięto={achieved_pct:.1f}% (czasowo={achieved_time_pct:.1f}%, "
        f"skorygowane={adjusted_from_literal}, ostrzeżenia_chronologii={len(chronology_warnings)})",
    )
    return report, chronology_warnings
