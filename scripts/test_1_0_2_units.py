"""VClipMk 1.0.2 unit checks (no GPU, no LLM): scenario without music segments, acceptance gate, clean start,
budget overrides. Run: PYTHONPATH=. .venv310/Scripts/python.exe -X utf8 scripts/test_1_0_2_units.py"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.director.context import fallback_segments  # noqa: E402

RES = []


def check(name, ok, info=""):
    RES.append({"name": name, "ok": bool(ok), "info": info})
    print(("PASS " if ok else "FAIL ") + name, info)


# ---------------------------------------------------------------- fallback segments (synthetic analysis)
def synth(duration=71.0, bar=2.4, with_beats=True):
    downs = [round(0.04 + i * bar, 3) for i in range(int(duration / bar))]
    beats = [round(0.04 + i * bar / 4, 3) for i in range(int(duration / (bar / 4)))]
    ts = [i * 0.05 for i in range(int(duration / 0.05))]
    rms = [0.2 + 0.6 * (t / duration) for t in ts]
    return {"downbeats": {"items": downs if with_beats else []}, "beats": {"items": beats if with_beats else []},
            "energy_curve": {"time_seconds": ts, "rms": rms}}


items, info = fallback_segments(synth(), 71.0)
check("fallback: segments cover the whole song without gaps",
      items[0]["start"] == 0.0 and items[-1]["end"] == 71.0 and all(a["end"] == b["start"] for a, b in zip(items, items[1:])),
      info)
check("fallback: about 8–16 s per segment (bar grid)", all(5.0 <= s["duration"] <= 20.0 for s in items),
      str([s["duration"] for s in items]))
check("fallback: explicitly marked, never SongFormer", all(s["id"].startswith("F") and s["type"] == "segment"
                                                           and "fallback" in s["type_source"] for s in items))
check("fallback: deterministic", fallback_segments(synth(), 71.0)[0] == items)
check("fallback: energy from the measured RMS (rising song -> rising energy)",
      items[0]["energy_mean_relative"] < items[-1]["energy_mean_relative"])
items2, info2 = fallback_segments(synth(with_beats=False), 71.0)
check("fallback without rhythm: fixed 10 s grid", "10 s" in info2 and items2[-1]["end"] == 71.0, info2)


# ---------------------------------------------------------------- real project data (the reported failure)
BUG = paths.PROJECTS / "12 czy świat umrze trochę_2026-06-12_01_14356695"
_bug_a = json.loads((BUG / "analysis.json").read_text(encoding="utf-8")) if (BUG / "analysis.json").exists() else None
# 1.0.4: only while the project is still in the reported state (quick analysis without SongFormer). The user has since
# re-analysed it and works on it; accept_scenario() on a complete scenario would rewrite the user's gate.
if _bug_a is not None and (_bug_a.get("sections") or {}).get("status") != "unavailable":
    print("SKIP reported project re-analysed since the 1.0.2 report (SongFormer sections present) — real project not touched")
elif _bug_a is not None:
    from src.director.context import load_inputs
    a = _bug_a
    audio = Path("X:/sob/12 czy świat umrze trochę_2026-06-12_01.mp3")
    check("reported project: P1 had no sections (SongFormer skipped)",
          (a.get("sections") or {}).get("status") == "unavailable"
          and a["model_metadata"]["SongFormer"]["status"] == "skipped")
    if audio.exists():
        ctx = load_inputs(audio, a, None, "a\nb\n")
        check("reported project: Director context now has segments (fallback)",
              len(ctx["segments"]) >= 4 and ctx["segments_source"] == "fallback",
              f"{len(ctx['segments'])} segm.; " + "; ".join(w for w in ctx["warnings"] if "zastępczy" in w))
        from src.production.orchestrator import Orchestrator
        import shutil  # 1.0.5: never the user's project — an isolated copy in temp/ (JSON files only)
        bug_copy = paths.ensure_inside(paths.TEMP / "1_0_2" / "bug_copy", "kopia testowa")
        shutil.rmtree(bug_copy, ignore_errors=True)
        shutil.copytree(BUG, bug_copy, ignore=shutil.ignore_patterns("videos", "images", "edit", "exports", "*.mp4",
                                                                    "*.png", "*.wav", "llm_cache"))
        paths.set_active_project(audio, bug_copy)
        o = Orchestrator(bug_copy, audio, on_event=lambda e: None)
        check("reported project: quick analysis detected as incomplete",
              set(o.analysis_missing_engines()) >= {"SongFormer"}, str(o.analysis_missing_engines()))
        chk = o.scenario_check()
        check("reported project: incomplete scenario cannot be accepted", not chk["ok"] and chk["errors"],
              "; ".join(chk["errors"][:2]))
        try:
            if chk["ok"]:  # never accept a real project's scenario from a test
                raise ValueError("pominięto: scenariusz kompletny")
            o.accept_scenario("manual")
            check("accept_scenario refuses an incomplete scenario", False)
        except ValueError as e:
            check("accept_scenario refuses an incomplete scenario", "niekompletny" in str(e) or "innego formatu" in str(e), str(e)[:90])
else:
    print("SKIP reported project not on this machine")


# ---------------------------------------------------------------- a complete project still passes the gate
GOOD = paths.PROJECTS / "Rxbyn_-_Bad_Side_instrumental_75s_8634a953"
if (GOOD / "production" / "production.json").exists():
    from src.production.orchestrator import Orchestrator
    st = json.loads((GOOD / "production" / "production.json").read_text(encoding="utf-8"))
    o = Orchestrator(GOOD, Path(st["audio"] if isinstance(st["audio"], str) else st["audio"]["path"]), on_event=lambda e: None)
    chk = o.scenario_check()
    check("complete project: scenario check OK (segments from P1, unchanged fingerprints)",
          chk["ok"] and chk["segments_source"] == "P1" and chk["clips"] > 0,
          f"sceny {chk['scenes']} ujęcia {chk['shots']} klipy {chk['clips']}")
    check("complete project: full analysis is not redone", o.analysis_missing_engines() == [])


# ---------------------------------------------------------------- clean start + window title (source checks)
app_src = (paths.ROOT / "src" / "gui" / "app.py").read_text(encoding="utf-8")
check("window title: Generator teledysków", "VClipMk — Generator teledysków" in app_src and "Music Analyzer {" not in app_src)
check("clean start: no automatic opening of the last project", "open_last()" not in app_src)
check("clean start: always simple mode", "st.get('mode')" not in app_src)

ok = sum(r["ok"] for r in RES)
print(f"\n{ok}/{len(RES)} PASS")
out = paths.ROOT / "reports" / "1_0_2_evidence" / "units.json"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps({"passed": ok, "total": len(RES), "results": RES}, ensure_ascii=False, indent=1), encoding="utf-8")
sys.exit(0 if ok == len(RES) else 1)
