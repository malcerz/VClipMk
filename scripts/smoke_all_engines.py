"""Run one complete, real-model P1 analysis and export a verification report."""
import json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

def main():
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    from src.workers.analysis import AnalysisWorker
    from src.project.result import export

    audio = ROOT / "temp" / "technical_synthetic.wav"
    if not audio.exists():
        raise FileNotFoundError(f"Create the technical fixture first: {audio}")
    app = QApplication.instance() or QApplication([])
    engines = {"Librosa", "Beat This!", "SongFormer", "Music Flamingo"}
    worker = AnalysisWorker(audio, engines, "auto")
    loop = QEventLoop()
    state = {"result": None, "error": None, "progress": []}
    worker.progress.connect(lambda label, percent: state["progress"].append({"label": label, "percent": percent}))
    worker.finished_result.connect(lambda result: (state.update(result=result), loop.quit()))
    worker.failed.connect(lambda error: (state.update(error=error), loop.quit()))
    started = time.perf_counter()
    worker.start()
    QTimer.singleShot(900_000, loop.quit)
    loop.exec()
    worker.wait()
    if state["error"]:
        raise RuntimeError(state["error"])
    if state["result"] is None:
        raise TimeoutError("Full P1 analysis did not finish in 15 minutes")
    result = state["result"]
    out = ROOT / "temp" / "technical_full_engine_analysis"
    export(result, out)
    saved = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
    for engine in ("Beat This!", "SongFormer", "Music Flamingo 2601"):
        assert saved["model_metadata"][engine]["status"] == "success", (engine, saved["warnings"])
    assert saved["beats"]["items"] and saved["sections"]["items"]
    assert saved["genre"]["en"]["value"]
    report = {
        "status": "PASS",
        "fixture": "90-second synthetic click track; integration only, not real-music quality validation",
        "engines": {key: saved["model_metadata"][key] for key in saved["model_metadata"]},
        "benchmark": saved["benchmark"],
        "warnings": saved["warnings"],
        "beats": len(saved["beats"]["items"]),
        "sections": len(saved["sections"]["items"]),
        "genre_en": saved["genre"]["en"]["value"],
        "export_files": sorted(path.name for path in out.iterdir()),
        "end_to_end_seconds": round(time.perf_counter() - started, 3),
        "progress": state["progress"],
    }
    (ROOT / "reports" / "FULL_ENGINE_SMOKE.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
