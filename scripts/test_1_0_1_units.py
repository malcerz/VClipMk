"""1.0.1 checks without GPU (a few seconds): ACE-Step import, format 16:9 / 9:16, 480p, staleness, interfaces.

    .venv310\\Scripts\\python.exe scripts\\test_1_0_1_units.py

Covers: export size table of both orientations, AI generation sizes (model pixel multiples, native vertical — no
horizontal clip cropped afterwards), P7 settings in the project format (480p without AI upscaling), safe-area
subtitles of vertical exports, ACE-Step auto-pairing / manual choice / audio-only import / drag & drop pairing and
field filtering, Director prompts with the vertical composition (16:9 prompts unchanged), and a format switch on a
hard-linked duplicate of a finished project: every stage 'wymaga aktualizacji', nothing deleted, P1 analysis untouched,
export-resolution change does not touch AI material, simple vs advanced interface read the same format.
Evidence: reports/1_0_1_evidence/units.json
"""
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.production import acestep as ACE  # noqa: E402
from src.production import formats as FMT  # noqa: E402

R = {"checks": []}
BASE = "Rxbyn_-_Bad_Side_instrumental_75s_8634a953"  # finished 16:9 project (CC instrumental, P7.1 e2e)


def check(name, ok, **info):
    R["checks"].append({"name": name, "pass": bool(ok), **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:260], flush=True)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def t_formats():
    exp = {"16:9": {"480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440), "2160p": (3840, 2160)},
           "9:16": {"480p": (480, 854), "720p": (720, 1280), "1080p": (1080, 1920), "1440p": (1440, 2560), "2160p": (2160, 3840)}}
    got = {a: {r: FMT.export_size(r, a) for r in FMT.EXPORT_RESOLUTIONS} for a in exp}
    check("export resolutions 16:9 and 9:16 (480p … 4K)", got == exp, got=got)
    from src.postprocess import profiles as PF
    s = PF.to_settings(PF.DEFAULTS["fast"], {"resolution": "480p"}, aspect="9:16")
    check("P7 profile -> 480x854 for 9:16", (s["width"], s["height"]) == (480, 854), settings=s)
    s = PF.to_settings(PF.DEFAULTS["standard"], {"resolution": "1080p"})
    check("P7 profile without aspect unchanged (1.0.0)", (s["width"], s["height"]) == (1920, 1080))
    check("Director budget per format", FMT.director_budget("9:16", {"width": 1280, "height": 720, "aspect": "16:9"})
          == {"aspect": "9:16", "custom_aspect": None, "width": 720, "height": 1280}
          and FMT.director_budget("16:9", {"width": 1280, "height": 720, "aspect": "16:9"})["width"] == 1280)


def t_generators():
    from src.videogen import models as M
    from src.videogen import profiles as VPF
    rows = {}
    ok = True
    for gid in ("ltx25_int8", "ltx25_int8_diffvae", "wan22_ti2v_5b_fp8", "wan22_ti2v_5b_fast"):
        g = M.GENERATORS[gid]
        for prof in ("fast", "standard"):
            for tier in FMT.GEN_RESOLUTIONS:
                for a in FMT.ASPECTS:
                    w, h = FMT.DIRECTOR_FRAME[a]
                    act = VPF.resolve_params(prof, gid, w, h, 5.0, 24, overrides={"resolution_tier": tier})["actual"]
                    mult = g.get("dims_multiple_two_stage", g["dims_multiple"]) if act["stages"] == "two_stage" else g["dims_multiple"]
                    good = (act["width"] % mult == 0 and act["height"] % mult == 0 and FMT.aspect_of(act["width"], act["height"]) == a
                            and abs(act["width"] / act["height"] - w / h) / (w / h) < 0.08
                            and (min(act["width"], act["height"]) <= 512) == (tier == "480p"))
                    ok &= good
                    rows[f"{gid}/{prof}/{tier}/{a}"] = [act["width"], act["height"], act["stages"]]
    check("AI generation sizes: model multiples, native orientation, 480p/720p tiers", ok, sizes=rows)
    # P5 job: vertical prompt suffix only for vertical clips
    from src.videogen import plan as VP
    n = {"keyframe_prompt_en": "A woman on a rooftop.", "motion_prompt_en": "She turns.", "width": 720, "height": 1280}
    v = VP.compose_video_prompt(n)
    h = VP.compose_video_prompt({**n, "width": 1280, "height": 720})
    check("P5 motion prompt: vertical composition only for 9:16", "Vertical 9:16" in v and "Vertical" not in h)


def t_subtitles():
    from src.editing import subtitles as SUB
    ev = [{"id": "L1", "kind": "lyric", "start": 0.0, "end": 2.0, "text": "Zażółć gęślą jaźń"}]
    out = {}
    for (w, h) in ((480, 854), (1080, 1920), (854, 480)):
        p = SUB.write_ass_file(ev, paths.TEMP / f"t101_{w}x{h}.ass", width=w, height=h)
        style = next(l for l in p.read_text(encoding="utf-8-sig").splitlines() if l.startswith("Style: Default"))
        f = style.split(",")
        out[f"{w}x{h}"] = {"font": int(f[2]), "margin_l": int(f[19]), "margin_r": int(f[20]), "margin_v": int(f[21])}
        p.unlink()
    v = out["480x854"]
    check("vertical subtitles: safe margins (bottom >= 20 %, right >= 15 %) and font scaled to width",
          v["margin_v"] >= 0.2 * 854 - 1 and v["margin_r"] >= 0.15 * 480 - 1 and v["font"] < 44
          and out["1080x1920"]["margin_v"] >= 0.2 * 1920 - 1, ass=out)
    check("16:9 subtitles unchanged (1.0.0 layout)", out["854x480"] == {"font": 44, "margin_l": 48, "margin_r": 48, "margin_v": 42})


def t_acestep():
    src_dir = ROOT / "datasets" / "acestep_postpunk"
    tdir = paths.ensure_inside(paths.TEMP / "t101_acestep", "test")
    shutil.rmtree(tdir, ignore_errors=True)
    tdir.mkdir(parents=True)
    # an MP3 + JSON pair with the same name, an MP3 alone, a JSON with another name
    import subprocess
    mp3 = tdir / "piosenka.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src_dir / "acestep_postpunk.flac"), "-t", "5", "-b:a", "128k", str(mp3)],
                   env=paths.child_env(), check=True)
    shutil.copy2(src_dir / "acestep_postpunk.json", tdir / "piosenka.json")
    shutil.copy2(mp3, tdir / "sam_dzwiek.mp3")
    shutil.copy2(src_dir / "acestep_postpunk.json", tdir / "inna_nazwa.json")
    (tdir / "sam_dzwiek.json").write_text(json.dumps({"title": "nie ACE-Step"}), encoding="utf-8")
    check("auto-pairing: song.mp3 -> song.json", ACE.find_json_for_audio(mp3) == tdir / "piosenka.json")
    check("audio only: no JSON (a non-ACE JSON with the same name is ignored)", ACE.find_json_for_audio(tdir / "sam_dzwiek.mp3") is None)
    a, j = ACE.pair_dropped([str(tdir / "piosenka.json"), str(mp3)])
    check("drag & drop MP3 + JSON together", (a, j) == (mp3, tdir / "piosenka.json"))
    a, j = ACE.pair_dropped([str(tdir / "sam_dzwiek.mp3"), str(tdir / "inna_nazwa.json")])
    check("drag & drop MP3 + JSON of another name (the only JSON)", (a, j) == (tdir / "sam_dzwiek.mp3", tdir / "inna_nazwa.json"))
    m = ACE.load(tdir / "piosenka.json")
    want = {"bpm": 210.0, "keyscale": "c minor", "timesignature": 4, "vocal_language": "pl", "duration_declared": 84.0}
    check("imported fields: lyrics, caption, bpm, keyscale, timesignature, vocal_language, duration, sections",
          all(m[k] == v for k, v in want.items()) and m["caption"] and m["lyrics_plain"].strip() and len(m["sections"]) >= 5,
          sections=[s["label"] for s in m["sections"]])
    check("audio_codes and technical generation parameters ignored",
          "audio_codes" in m["ignored_technical_fields"] and "seed" in m["ignored_technical_fields"]
          and not any(k in m for k in ("seed", "task_type", "audio_codes")) and "audio_code" not in ACE.director_hints(m),
          ignored=len(m["ignored_technical_fields"]))
    rec = ACE.reconcile(m, 5.0)
    check("measured audio wins over the JSON duration", rec["duration_used"] == 5.0 and rec["mismatch"], message=rec.get("message_pl"))
    an = {"tempo": {"bpm": {"value": 105.0}}, "musical_key": {"value": "C minor"}, "meter": {"value": {"value": 4}},
          "audio": {"duration_seconds": 5.0}}
    cmp_ = ACE.compare_with_analysis(m, an)["comparison"]
    hints = ACE.director_hints(m, an)
    check("ACE-Step vs measurement (half-time BPM accepted, duration from audio)",
          cmp_["bpm"]["agrees"] and cmp_["keyscale"]["agrees"] and cmp_["duration"]["agrees"] is False
          and "rzeczywisty 5.0 s" in hints and m["caption"][:30] in hints, comparison=cmp_)
    shutil.rmtree(tdir, ignore_errors=True)


def t_director_prompts():
    from src.director import stages as ST
    ctx = {"framing_pl": FMT.framing_pl("9:16")}
    scene = {"id": "SC01", "title_pl": "t", "action_pl": "a", "emotion_pl": "e", "location_id": None}
    plan = {"data": {"editing_character_pl": "x", "clips": []}}
    chunk = [{"id": "C001", "duration_seconds": 5.0}]
    v = ST._prompt_request(ctx, {"title_pl": "k"}, {}, scene, plan, chunk, {})
    h = ST._prompt_request({}, {"title_pl": "k"}, {}, scene, plan, chunk, {})
    check("Director prompts: vertical composition for 9:16, 16:9 prompt text unchanged",
          "FORMAT PIONOWY 9:16" in v and "PIONOWY" not in h and FMT.framing_pl("16:9") == "")


def t_project():
    from src.production import projects as PRJ
    from src.production.orchestrator import Orchestrator
    base = paths.PROJECTS / BASE
    if not base.exists():
        check("format switch on a finished project", False, reason=f"brak projektu {BASE}")
        return
    dst = paths.PROJECTS / f"{BASE}_t101units"
    shutil.rmtree(dst, ignore_errors=True)
    PRJ.duplicate(base, "t101units")
    orch = Orchestrator(dst, PRJ.audio_of(dst))
    st = orch.state
    before = st.summary()
    an_sha = sha(dst / "analysis.json")
    files_before = sorted(str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file())
    # export resolution only: AI material untouched
    fp_sb, fp_sh = st.fingerprint("storyboard"), st.fingerprint("shots")
    orch.set_inputs(export_resolution="480p")
    ps = orch.production_settings()
    check("export resolution only: no regeneration, 480p without AI upscaling",
          st.summary() == before and st.fingerprint("storyboard") == fp_sb and st.fingerprint("shots") == fp_sh
          and (ps["width"], ps["height"]) == (854, 480) and ps["upscaler"]["kind"] == "lanczos", settings=ps, status=st.summary())
    r = orch.set_format("9:16")
    st.reload()
    after = st.summary()
    files_after = sorted(str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file())
    check("format 16:9 -> 9:16: scenario, storyboard and shots 'wymaga aktualizacji'",
          r["changed"] and all(after[k] == "needs_update" for k in ("scenario", "storyboard", "shots")), before=before, after=after)
    check("format switch deletes nothing (versions kept)", set(files_before) <= set(files_after),
          missing=sorted(set(files_before) - set(files_after))[:5])
    check("format switch does not repeat the music analysis", sha(dst / "analysis.json") == an_sha
          and not (dst / "analysis.json.tmp").exists())
    from src.director.engine import Director
    d = Director(PRJ.audio_of(dst))
    stt = d.status() if d.load_context() else {}
    stale = [k for k, v in stt.items() if v.get("status") == "needs_update"]
    keep = [k for k in ("interpretation", "concepts") if stt.get(k, {}).get("status") == "done"]
    check("Director: bible → prompts need update, interpretation and concepts kept", "bible" in stale and "prompts" in stale
          and len(keep) == 2 and d.settings["budget"]["aspect"] == "9:16" and d.settings["budget"]["height"] > d.settings["budget"]["width"],
          stale=stale, kept=keep)
    check("simple and advanced interface read the same format",
          FMT.project_aspect(dst) == "9:16" == orch.aspect() == st.data["inputs"]["aspect"] == d.settings["budget"]["aspect"])
    ps = orch.production_settings()
    check("P7 settings follow the project format (480x854)", (ps["width"], ps["height"]) == (480, 854))
    try:
        orch.accept_shots("manual")
        acc = False
    except ValueError as e:
        acc = "innym formacie" in str(e)
    check("horizontal clips cannot be accepted in a 9:16 project", acc)
    orch.set_format("16:9")
    st.reload()
    check("back to 16:9: the original images and clips match the format again (no regeneration needed)",
          not st.format_mismatch("storyboard") and not st.format_mismatch("shots") and not st.format_mismatch("scenario"),
          status=st.summary())
    shutil.rmtree(dst, ignore_errors=True)


def main():
    for t in (t_formats, t_generators, t_subtitles, t_acestep, t_director_prompts, t_project):
        try:
            t()
        except Exception as e:  # noqa: BLE001
            import traceback
            check(t.__name__, False, error=repr(e), tb=traceback.format_exc()[-600:])
    ev = paths.ensure_inside(paths.REPORTS / "1_0_1_evidence" / "units.json", "raport")
    ev.parent.mkdir(parents=True, exist_ok=True)
    ev.write_text(json.dumps(R, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = [c["name"] for c in R["checks"] if not c["pass"]]
    print(f"\n{len(R['checks']) - len(bad)}/{len(R['checks'])} PASS" + (f" — FAIL: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
