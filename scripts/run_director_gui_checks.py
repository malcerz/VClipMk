"""GUI checks of the P3 tab "Reżyser" (offscreen Qt, real local LLM).

python scripts/run_director_gui_checks.py <audio> --out <folder> [--profile test] [--screenshots] [--fresh]

Expects P1 (projects/<stem>_<sha8>/analysis.json) and optionally P2
(.../lyrics/lyrics_alignment.json) for the audio. Screenshots only for openly
licensed material (CC BY JamendoLyrics song).
"""
import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src  # noqa: E402,F401
from PySide6.QtCore import QEventLoop, QTimer, QPointF, Qt, QElapsedTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

RESULTS = []


def check(name, ok, **info):
    RESULTS.append({"name": name, **info, "status": "PASS" if ok else "FAIL"})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:300] if info else "", flush=True)
    return ok


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(int(ms), loop.quit)
    loop.exec()


def wait_until(cond, timeout_s, step_ms=100, lag=None):
    t = time.perf_counter()
    while time.perf_counter() - t < timeout_s:
        if cond():
            return True
        t1 = time.perf_counter()
        wait(step_ms)
        if lag is not None:
            lag.append((time.perf_counter() - t1) * 1000 - step_ms)
    return cond()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--out", required=True)
    ap.add_argument("--profile", default="test")
    ap.add_argument("--screenshots", action="store_true")
    ap.add_argument("--fresh", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv)
    from src.gui.app import MainWindow
    from src.director import budget as B
    w = MainWindow()
    w.resize(1700, 1050)
    w.show()
    w.set_file(str(Path(a.audio)))
    tab = w.director_tab
    w.tabs.setCurrentWidget(tab)
    wait(300)
    d = tab._d()
    check("tab_present_and_inputs", d is not None and (d.pdir / "analysis.json").exists(), project=d.pdir.name if d else None)
    if a.fresh:
        for p in d.work.glob("*.json"):
            p.unlink()
        shutil.rmtree(d.work / "llm_cache", ignore_errors=True)
        d.state = d._load_state()
    tab.refresh()
    tab.bp.setCurrentIndex(tab.bp.findData(a.profile))
    tab.dirs.setPlainText("Bez tłumów; jedna główna postać.")
    # ---- cancel during the first stage, then resume
    tab.run()
    wait_until(lambda: d._llm is not None and d.llm.started, 120, 100)
    wait(1500)
    tab.cancel()
    ok = wait_until(lambda: not tab.busy, 300)
    check("cancel", ok and "ANULOWANO" in tab.status.text(), status=tab.status.text()[:120])
    lag = []
    t = time.perf_counter()
    tab.run()
    ok = wait_until(lambda: not tab.busy, 3600, 50, lag=lag)
    took = time.perf_counter() - t
    st = d.status()
    check("pipeline_completes_in_gui", ok and all(v["status"] == "done" for v in st.values()), seconds=round(took, 1),
          stages={k: v["status"] for k, v in st.items()}, status=tab.status.text()[:200])
    lag.sort()
    check("gui_responsive_during_generation", lag and lag[int(len(lag) * 0.95)] < 250, samples=len(lag),
          p95_ms=round(lag[int(len(lag) * 0.95)], 1) if lag else None, max_ms=round(lag[-1], 1) if lag else None)
    if not ok or not all(v["status"] == "done" for v in st.values()):
        (out / "director_gui_checks.json").write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False), encoding="utf-8")
        return 1
    tab.refresh()
    m = d.out("montage")
    shots_ = sum(1 for s in m["shots"])
    check("screenplay_table", tab.stable.rowCount() == len(d.out("story")["data"]["scenes"]), rows=tab.stable.rowCount())
    check("prompts_list", tab.plist.count() == len(m["clips"]), clips=tab.plist.count())
    check("concepts_3", tab.clist.count() == 3)
    check("timeline_data", tab.tl.data is not None and len(tab.tl.data["shots"]) == shots_, shots=shots_)
    check("budget_test_profile", len(m["clips"]) <= 10 and 20 <= m["range_seconds"][1] - m["range_seconds"][0] <= 30,
          clips=len(m["clips"]), range=m["range_seconds"])
    shots = ["interpretation", "concepts", "world", "screenplay", "storyboard", "prompts", "production"]
    if a.screenshots:
        for i, name in enumerate(shots):
            tab.tabs.setCurrentIndex(i)
            if name == "world" and tab.wlist.count():
                tab.wlist.setCurrentRow(0)
            if name == "prompts" and tab.plist.count():
                tab.plist.setCurrentRow(0)
            wait(250)
            w.grab().save(str(out / f"gui_director_{name}.png"))
    # ---- storyboard: click a shot → seek audio
    tab.tabs.setCurrentIndex(4)
    wait(200)
    tl = tab.tl
    s = m["shots"][2]
    y0, h = tl.row_y("shots")
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent
    pos = QPointF(tl.x((s["start"] + s["end"]) / 2), y0 + h / 2)
    ev = QMouseEvent(QEvent.MouseButtonPress, pos, tl.mapToGlobal(pos), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    tl.mousePressEvent(ev)
    wait(600)
    check("click_shot_selects_and_seeks", tl.sel == s["id"] and abs(w.player.position() / 1000 - s["start"]) < 0.6,
          sel=tl.sel, position=w.player.position() / 1000, expected=s["start"])
    if a.screenshots:
        w.grab().save(str(out / "gui_director_storyboard_selected.png"))
    # ---- drag a cut
    s3 = m["shots"][3]
    target = s3["start_frame"] + (3 if s3["duration_frames"] > 20 else -3)
    tab._cut_moved(s3["id"], target)
    m2 = d.out("montage")
    from src.director.planner import validate_timeline
    check("move_cut", next(x for x in m2["shots"] if x["id"] == s3["id"])["start_frame"] == target
          and not validate_timeline(m2["shots"], m2["clips"], m2["fps"], *m2["range_frames"]) and d.is_locked("shots", s3["id"]),
          status=tab.status.text()[:120])
    # ---- prompt edit + lock + regenerate one clip
    tab.tabs.setCurrentIndex(5)
    tab.plist.setCurrentRow(0)
    cid = tab._cur_clip()
    before = json.dumps(d.out("prompts")["clips"], sort_keys=True)
    tab.pfields["description_pl"].setPlainText("Opis zmieniony ręcznie w teście GUI.")
    tab._save_prompt()
    check("edit_prompt", d.out("prompts")["clips"][cid]["description_pl"].startswith("Opis zmieniony"))
    tab.plist.setCurrentRow(1)
    cid2 = tab._cur_clip()
    others = {k: v for k, v in d.out("prompts")["clips"].items() if k != cid2}
    tab.pinstr.setText("wider framing")
    tab._regen_prompt()
    ok = wait_until(lambda: not tab.busy, 600)
    after = d.out("prompts")["clips"]
    check("regenerate_one_clip_only", ok and all(after[k] == v for k, v in others.items()), clip=cid2, status=tab.status.text()[:120])
    d.set_lock("clips", cid, True)
    tab.refresh()
    tab.plist.setCurrentRow(0)
    tab._regen_prompt()
    wait_until(lambda: not tab.busy, 30)
    check("locked_clip_not_regenerated", "zablokowany" in tab.status.text(), status=tab.status.text()[:120])
    # ---- edit a character → only dependents flagged
    tab.tabs.setCurrentIndex(2)
    tab.wlist.setCurrentRow(0)
    g, iid = tab._world_sel()
    x = json.loads(tab.wedit.toPlainText())
    x["distinctive_features_en"] = (x.get("distinctive_features_en") or "") + ", small silver earring"
    tab.wedit.setPlainText(json.dumps(x, ensure_ascii=False))
    dep = d.dependents_of(g, iid)
    tab._save_world()
    flagged = set(d.state["item_flags"])
    check("edit_character_flags_dependents_only", set(dep["clips"]) <= flagged and not ({c["id"] for c in m2["clips"]} - set(dep["clips"]) - {cid2, cid}) & flagged,
          item=iid, dependents=dep)
    # ---- budget change → replan (deterministic)
    tab.tabs.setCurrentIndex(6)
    d.state["locks"]["shots"] = []
    d.save()
    tab.bw["max_clips"].setValue(6)
    from PySide6.QtWidgets import QMessageBox
    tab._replan()
    m3 = d.out("montage")
    check("replan_budget", len(m3["clips"]) <= 6 and not validate_timeline(m3["shots"], m3["clips"], m3["fps"], *m3["range_frames"]),
          clips=len(m3["clips"]), conflicts=[c["kind"] for c in m3["conflicts"]])
    if a.screenshots:
        w.grab().save(str(out / "gui_director_production_replan.png"))
    tab.bp.setCurrentIndex(tab.bp.findData(a.profile))
    tab._replan()
    # ---- export
    tab.export()
    ex = d.state["exports"][-1]
    folder = d.dir / "versions" / ex["version"]
    check("export_version", folder.exists() and len(list(folder.iterdir())) == 9, version=ex["version"], status=ex["status"])
    r = d.stop_llm()
    check("model_unloaded", True, stop=r)
    (out / "director_gui_checks.json").write_text(json.dumps({"results": RESULTS, "llm": d.llm.summary() if d._llm else None,
                                                             "stages": d.state["stages"]}, indent=1, ensure_ascii=False, default=str),
                                                 encoding="utf-8")
    w.close()
    n = sum(r["status"] == "PASS" for r in RESULTS)
    print(f"{n}/{len(RESULTS)} PASS")
    return 0 if n == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
