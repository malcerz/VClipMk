"""Unit checks for P2 (no GPU): text import, matching, method post-processing,
combination, exports, production constraints. Uses only synthetic text."""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.lyrics import methods  # noqa: E402
from src.lyrics.export import export_all, to_lrc, to_srt  # noqa: E402
from src.lyrics.matching import match  # noqa: E402
from src.lyrics.text import detect_language, fold, parse  # noqa: E402
from src.project import production  # noqa: E402

RESULTS = []


def check(name, ok, **info):
    RESULTS.append({"name": name, "status": "PASS" if ok else "FAIL", **info})
    print(("PASS " if ok else "FAIL ") + name, info if info else "")


PL = """[Zwrotka 1]
Szary świt nad miastem, ciężki jak ołów,
idziemy przez żółte, zgaszone ulice.

[Refren]
Nie damy się, nie damy się dziś,
źródło gniewu płonie w nas.

[Solo]

[Zwrotka 2]
Ktoś woła z daleka (x2)

[Refren]

Ref.: Jeszcze raz, ostatni raz
"""

EN = """Grey morning over the town
we walk the empty road
and I don't know where you are
oh yeah, all the lights are gone"""


def doc_checks():
    d = parse(PL)
    check("polish_detected", d["language"] == "pl", scores=d["language_scores"])
    check("polish_chars_and_punctuation_kept", d["lines"][0]["text"] == "Szary świt nad miastem, ciężki jak ołów,")
    kinds = [s["kind"] for s in d["stanzas"]]
    check("stanza_kinds", kinds[:4] == ["verse", "chorus", "instrumental", "verse"], kinds=kinds)
    rep = [s for s in d["stanzas"] if s.get("repeat_of")]
    ch = d["stanzas"][1]
    check("empty_chorus_marker_repeats_with_new_ids", len(rep) == 1 and rep[0]["repeat_of"] == ch["id"]
          and len(rep[0]["line_ids"]) == len(ch["line_ids"]) and not set(rep[0]["line_ids"]) & set(ch["line_ids"]))
    rl = [ln for ln in d["lines"] if ln["text"] == "Ktoś woła z daleka"]
    check("line_x2_two_ids", len(rl) == 2 and rl[1]["repeat_of_line"] == rl[0]["id"] and rl[0]["id"] != rl[1]["id"])
    grp = [ln for ln in d["lines"] if ln["repeat_group"]]
    check("repeat_groups_each_occurrence", len({ln["id"] for ln in grp}) == len(grp) and max(ln["occurrence"] for ln in grp) >= 2)
    inline = [s for s in d["stanzas"] if s["label"] and s["label"].lower().startswith("ref") and s["explicit_marker"]]
    check("inline_ref_label", d["lines"][-1]["text"] == "Jeszcze raz, ostatni raz" and len(inline) >= 2)
    check("fold_polish", fold("Źródło Łódź") == "zrodlo lodz")
    e = parse(EN)
    check("english_detected", e["language"] == "en", scores=e["language_scores"])
    check("manual_language_override", parse(EN, language="de")["language"] == "de" and parse(EN, language="de")["language_source"] == "manual")
    empty = parse("")
    check("no_text", not empty["has_text"] and empty["lines"] == [])
    lrc = parse("[ar:x]\n[00:01.50]Line one here\n[00:04.00]Line two here\n[00:07.25]Line three\n")
    check("lrc_import", lrc["format"] == "lrc" and lrc["lines"][0]["source_start"] == 1.5 and len(lrc["lines"]) == 3)
    srt = parse("1\n00:00:01,000 --> 00:00:03,000\nFirst line\nSecond line\n\n2\n00:00:05,000 --> 00:00:06,500\nThird\n")
    check("srt_import", srt["format"] == "srt" and len(srt["lines"]) == 3 and srt["lines"][0]["source_start"] == 1.0)
    check("language_none_for_noise", detect_language("xq zz kkv")[0] is None)
    return d


def hyp_from(doc, line_ids, t0=10.0, step=0.4, drop=(), extra_at=None, extra=None):
    hyp, t = [], t0
    for ln in doc["lines"]:
        if ln["id"] not in line_ids:
            continue
        for k, w in enumerate(ln["words"]):
            if (ln["id"], k) in drop:
                t += step
                continue
            hyp.append({"text": w["text"], "fold": w["fold"], "start": round(t, 3), "end": round(t + step * 0.8, 3), "prob": 0.9})
            t += step
        t += 1.0
        if extra_at == ln["id"]:
            for x in extra:
                hyp.append({"text": x, "fold": fold(x), "start": round(t, 3), "end": round(t + 0.3, 3), "prob": 0.5})
                t += step
            t += 3.0
    return hyp


def matching_checks(d):
    ids = [ln["id"] for ln in d["lines"]]
    chorus = d["stanzas"][1]["line_ids"]
    chorus_words = [w["text"] for lid in chorus for w in next(x for x in d["lines"] if x["id"] == lid)["words"]]
    hyp = hyp_from(d, ids, drop={(ids[0], 1)}, extra_at=ids[1], extra=chorus_words)
    hyp.append({"text": "Dziękuję", "fold": fold("dziękuję"), "start": 500.0, "end": 500.5, "prob": 0.3})
    hyp.append({"text": "za", "fold": "za", "start": 500.5, "end": 500.7, "prob": 0.3})
    hyp.append({"text": "uwagę.", "fold": fold("uwagę"), "start": 500.7, "end": 501.0, "prob": 0.3})
    r = match(d, hyp)
    w01 = r["lines"][ids[0]]["words"][1]
    check("missing_word_untimed", w01["status"] == "missing" and w01["start"] is None)
    check("line_with_missing_word_still_aligned", r["lines"][ids[0]]["status"] == "aligned")
    kinds = [i["kind"] for i in r["insertions"]]
    check("unwritten_chorus_repeat_detected", "unwritten_repeat_candidate" in kinds, kinds=kinds)
    check("hallucination_phrase_detected", "hallucination_phrase" in kinds)
    # a verse that is not sung at all stays unmatched (no interpolation)
    hyp2 = hyp_from(d, [i for i in ids if i not in d["stanzas"][3]["line_ids"]])
    r2 = match(d, hyp2)
    v2 = [r2["lines"][i] for i in d["stanzas"][3]["line_ids"]]
    check("unsung_verse_unmatched_no_times", all(x["status"] == "unmatched" and x["start"] is None for x in v2))
    a = {"match": r2, "refined": {}}
    fa = methods.finalize_a(d, a)
    check("finalize_a_keeps_unmatched", all(fa["lines"][i]["status"] == "unmatched" for i in d["stanzas"][3]["line_ids"]))
    # method B: low-probability / zero-duration words are not timed
    b_words = []
    for k, w in enumerate(d["lines"][0]["words"]):
        b_words.append({"word": w["text"], "start": 10 + k * 0.4, "end": 10 + k * 0.4 + (0.0 if k == 2 else 0.3),
                        "probability": 0.05 if k == 3 else 0.9})
    b = {"results": [{"window": {}, "line_ids": [ids[0]], "words": b_words}]}
    fb = methods.finalize_b(d, b)
    ws = fb["lines"][ids[0]]["words"]
    check("b_zero_duration_rejected", ws[2]["start"] is None and ws[2]["rejected"] == "zero_duration")
    check("b_low_prob_rejected", ws[3]["start"] is None and ws[3]["rejected"] == "low_probability")
    check("b_other_lines_unmatched", fb["lines"][ids[1]]["status"] == "unmatched")
    # combination
    A = methods.finalize_a(d, {"match": r, "refined": {}})
    B = json.loads(json.dumps(A))
    for ln in B["lines"].values():
        ln["method"] = "B"
    B["lines"][ids[0]]["start"] += 1.2
    c = methods.combine(d, A, B)
    check("combine_disagreement_uncertain", c["lines"][ids[0]]["status"] == "uncertain" and "method_disagreement" in c["lines"][ids[0]]["flags"])
    check("combine_agreement_aligned", c["lines"][ids[1]]["status"] == "aligned" and c["lines"][ids[1]]["timing_source"] == "A+B")
    return c


def export_checks(d, c):
    lines = []
    for ln in d["lines"]:
        r = c["lines"][ln["id"]]
        lines.append({"id": ln["id"], "stanza_id": ln["stanza_id"], "text": ln["text"], **{k: v for k, v in r.items() if k != "line_id"}})
    res = {"audio": {"name": "synthetic.wav"}, "application_version": "0.2.0", "global_offset_seconds": 0.5, "lines": lines}
    first = next(x for x in lines if x["start"] is not None)
    lrc = to_lrc(res)
    m, s = divmod(first["start"] + 0.5, 60)
    check("lrc_offset", f"[{int(m):02d}:{s:05.2f}]{first['text']}" in lrc)
    srt = to_srt(res)
    check("srt_format", srt.startswith("1\n") and "-->" in srt)
    with tempfile.TemporaryDirectory() as tmp:
        files = export_all(res, tmp)
        check("export_all_four_files", all(Path(f).exists() for f in files) and len(files) == 4)
        js = json.loads(Path(files[0]).read_text(encoding="utf-8"))
        check("json_utf8_polish", js["lines"][0]["text"] == d["lines"][0]["text"])
    untimed = [x for x in lines if x["start"] is None]
    check("untimed_lines_not_in_lrc", all(x["text"] not in lrc for x in untimed) if untimed else True)


def production_checks():
    creative = {"track": {"shot_length_seconds": {"min": 0.3, "max": 0.6}, "lighting_pl": "Ostre błyski stroboskopu w refrenie",
                          "lighting_en": "Hard strobe flashes"}, "segments": {"S01": {"visual_pl": "Spokojny plan ogólny"}}}
    pc = production.build(creative, {"bpm_median_interval": 150}, [{"energy_mean_relative": 0.8}])
    issues = {f["issue"] for f in pc["qwen_conflicts"]}
    check("constraints_clip_vs_shot", pc["generated_clip_seconds"]["min"] == 4 and pc["editing_profiles"]["calm"]["shot_seconds"]["max"] == 8)
    check("constraints_flag_sub_second", "sub_second_base_shots" in issues)
    check("constraints_flag_strobe", "strobe_or_flash_mentioned" in issues and pc["strobe_policy"]["auto_recommend"] is False)
    check("constraints_keep_qwen_original", creative["track"]["shot_length_seconds"] == {"min": 0.3, "max": 0.6})
    check("constraints_profile_dynamic", pc["suggested_editing_profile"]["value"] == "dynamic")
    calm = production.build(None, {"bpm_median_interval": 72}, [{"energy_mean_relative": 0.3}])
    check("constraints_profile_calm", calm["suggested_editing_profile"]["value"] == "calm" and calm["qwen_conflicts"] == [])


def pipeline_guard_checks():
    from src.lyrics.pipeline import LyricsPipeline
    try:
        LyricsPipeline("x.mp3", parse("")).run()
        ok = False
    except ValueError:
        ok = True
    check("no_text_raises_clear_error", ok)


if __name__ == "__main__":
    d = doc_checks()
    c = matching_checks(d)
    export_checks(d, c)
    production_checks()
    pipeline_guard_checks()
    fails = [r for r in RESULTS if r["status"] != "PASS"]
    out = ROOT / "temp" / "p2" / "unit_checks.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(RESULTS) - len(fails)}/{len(RESULTS)} PASS")
    sys.exit(1 if fails else 0)
