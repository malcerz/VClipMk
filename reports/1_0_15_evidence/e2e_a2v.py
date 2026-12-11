"""1.0.15: A2V integration on a COPY of the test project, with the existing take B_LTX25_A2V.mp4 instead of a GPU
generation (ComfyUI is replaced by a stub that records the graphs and returns that file).

    environments\\comfyui\\Scripts\\python.exe reports/1_0_15_evidence/e2e_a2v.py queue <project_copy> CLIP_A,CLIP_B
    .venv310\\Scripts\\python.exe             reports/1_0_15_evidence/e2e_a2v.py all   <source_project>

``all`` copies the project to ``temp/e2e_1015``, recalculates CLIP_003 only, accepts it, exports 14.75–19.75 s and
writes ``e2e_result.json``. No model is loaded and no full video is generated.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402

from src import paths  # noqa: E402

COMFY_PY = paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe"
COMPARE = ROOT / "projects" / "lipsync_compare_CLIP_003"
WORK = paths.TEMP / "e2e_1015"
CALLS = WORK / "comfy_calls.json"
CLIP = "CLIP_003"


def queue(project: str, clips: list[str]) -> int:
    """The real P5 queue (plan, A2V preparation, registration, QC) with a stub ComfyUI."""
    from src.videogen import runner as R

    calls = {"server_starts": [], "graphs": [], "uploads": []}
    video = (COMPARE / "B_LTX25_A2V.mp4").read_bytes()

    class Server:
        def __init__(self, port=0, extra_args=()):
            self.flags, self.base, self.pid, self.ready_seconds = list(extra_args), "stub", None, 0.0

        def start(self, cancel=None):
            calls["server_starts"].append(self.flags)
            return self

        def alive(self):
            return True

        def stop(self):
            pass

    class Client:
        def __init__(self, base):
            pass

        def upload_image(self, path, name):
            calls["uploads"].append(name)
            return name

        def upload_audio(self, path, name):
            calls["uploads"].append(name)
            return name

        def missing_nodes(self, graph):
            return []

        def object_info(self):
            return {}

        def run(self, graph, **kw):
            calls["graphs"].append(graph)
            return "stub", {}, {"nodes": {}}

        def output_videos(self, hist, fetch_bytes=True):
            return [{"filename": "stub.mp4", "bytes": video}]

        def free(self, unload=True):
            pass

        def close(self):
            pass

    R.ComfyServer, R.ComfyClient, R.unload_ollama = Server, Client, lambda: None
    R.comfy_version = lambda: "stub"
    R.VW.adapt = lambda graph, info: (graph, [])
    rc = R.VideoRunner(project).run(clips=clips, force=True)
    CALLS.write_text(json.dumps(calls, ensure_ascii=False, indent=1), encoding="utf-8")
    return rc


def _graph_params(graph: dict) -> dict:
    """Model / sampler settings of a graph, without the per-clip values (text, seed, files, size)."""
    from src.videogen import workflows as VW
    return {"template_hash": VW.template_hash(graph), "nodes": len(graph),
            "frames": graph["8"]["inputs"]["length"], "half_size": [graph["8"]["inputs"]["width"],
                                                                    graph["8"]["inputs"]["height"]],
            "unet": graph["1"]["inputs"]["unet_name"], "fps": graph["72"]["inputs"]["fps"],
            "model_audio": "audio" in graph["72"]["inputs"]}


def run_all(source: str) -> int:
    from src.production.orchestrator import Orchestrator
    from src.videogen.assets import sha256

    shutil.rmtree(WORK, ignore_errors=True)
    pdir = WORK / "project_copy"
    shutil.copytree(source, pdir)
    prod = json.loads((pdir / "production" / "production.json").read_text(encoding="utf-8"))
    audio = prod["audio"]["path"] if isinstance(prod.get("audio"), dict) else prod["audio"]
    orch = Orchestrator(pdir, audio)
    out = {}

    def run_queue(clips):
        p = subprocess.run([str(COMFY_PY), str(Path(__file__)), "queue", str(pdir), ",".join(clips)],
                           env=paths.child_env(), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode:
            raise RuntimeError(p.stdout[-3000:] + p.stderr[-3000:])
        return json.loads(CALLS.read_text(encoding="utf-8"))

    def run_shots(clips=None, **kw):  # the orchestrator's P5 call, same queue code in-process stub
        out["calls_regen"] = run_queue(clips)

    orch.run_shots = run_shots
    before = {c: v.get("status") for c, v in orch.video_store().data["clips"].items()}
    versions_before = list(orch.video_store().clip(CLIP)["versions"])
    pending = orch.pending_a2v()
    res = orch.run_a2v(clips=[CLIP])
    vs = orch.video_store()
    rec = vs.chosen_video(CLIP)
    graph = out["calls_regen"]["graphs"][0]
    ref_graph = json.loads((COMPARE / "B_ltx25_a2v_graph.json").read_text(encoding="utf-8"))
    out["registration"] = {
        "pending_before": pending, "processed": res["processed"], "chosen": rec["version_id"],
        "accepted_after_generation": vs.clip(CLIP)["accepted"], "engine": rec["lipsync"]["engine"],
        "audio": [rec["lipsync"]["audio_start_s"], rec["lipsync"]["audio_end_s"]],
        "isolated_vocals": rec["lipsync"]["use_isolated_vocals"], "tier": rec["lipsync"]["resolution_tier"],
        "previous_versions_kept": [v for v in versions_before if vs.abs(vs.data["videos"][v]["path"]).is_file()],
        "other_clips_status_changed": sorted(c for c, v in vs.data["clips"].items()
                                             if c != CLIP and v.get("status") != before.get(c)),
        "pending_after": orch.pending_a2v(clips=[CLIP]),
    }
    out["graph"] = _graph_params(graph)
    out["reference_graph_B"] = _graph_params(ref_graph)
    out.pop("calls_regen")

    # queue: two singing shots and one plain LTX shot in ONE ComfyUI with the same flags
    plan = orch.state.director_dir() / "editing_plan.json"
    story = next(c["id"] for c in json.loads(plan.read_text(encoding="utf-8"))["clips"]
                 if not c.get("lipsync_required")
                 and (orch.video_store().clip(c["id"]) or {}).get("chosen"))
    other = next(c for c in orch.pending_a2v() if c != CLIP)
    calls = run_queue([story, other, CLIP])
    out["queue"] = {"clips": [story, other, CLIP], "server_starts": len(calls["server_starts"]),
                    "flags": calls["server_starts"][0], "graphs": len(calls["graphs"]),
                    "a2v_graphs": sum("32" in g for g in calls["graphs"]),
                    "wav_uploads": sum(n.endswith(".wav") for n in calls["uploads"])}

    # acceptance -> montage -> export of the synchronised range only
    vs = orch.video_store()
    vs.set_accepted(CLIP, True)
    item = next(i for i in orch.state.shot_items() if i["clip_id"] == CLIP)
    out["acceptance"] = {"status": item["status"], "lipsync_status": item["lipsync_status"],
                         "lipsync_engine": item["lipsync_engine"]}
    a0, a1 = 14.75, 19.75
    out["export_gate_missing"] = orch.check_pending_lipsync(range_seconds=(a0, a1))
    from src.production.orchestrator import default_edit_settings
    es = default_edit_settings("fast", orch=orch)
    exp = orch.run_edit(es, preview=False, range_seconds=(a0, a1))
    check = exp.get("lipsync_render_check") or {}
    from src.editing import store as STORE
    plan = STORE.EditingStore(pdir).load() or {}
    final = Path(exp.get("path") or exp.get("output_path") or "")
    out["export"] = {
        "file": final.name, "exists": final.is_file(), "mismatches": check.get("mismatches"),
        "lipsync_clips_rendered": check.get("lipsync_clips_rendered"),
        "lipsync_seconds_rendered": check.get("lipsync_seconds_rendered"),
        "per_clip": {c: {"version": e["chosen_version"], "match": e["match"], "seconds": e["seconds"]}
                     for c, e in (check.get("per_clip") or {}).items()},
        "speeds": sorted({float(s.get("speed") or 1.0) for s in plan.get("shots") or [] if s.get("clip_id") == CLIP}),
        "a2v_source_unchanged": sha256(vs.abs(vs.chosen_video(CLIP)["path"])) == sha256(COMPARE / "B_LTX25_A2V.mp4"),
    }
    if final.is_file():
        out["export"]["audio_matches_original"] = _audio_corr(final, audio, a0, a1)
    out["recalculate"] = _recalculate(orch, run_queue)
    (Path(__file__).parent / "e2e_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                                           encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def _recalculate(orch, run_queue) -> dict:
    """'Przelicz ujęcia Lip-Sync' on the copy. The Director's LLM stages are NOT re-run (stubbed), so the exported
    plan is the stored one; migration, selection of shots to regenerate and the P5 call are the real code."""
    done = []
    director = orch.get_director()
    director.run = lambda **kw: None
    director.stop_llm = lambda: None

    def run_shots(clips=None, **kw):
        done.extend(clips or [])
        run_queue(clips)

    def run_storyboard(slots=None, **kw):
        raise AssertionError(f"existing start images must be reused, not regenerated: {slots}")

    orch.run_shots, orch.run_storyboard = run_shots, run_storyboard
    orch.set_band(use_clip_bank=False)  # the stored plan generates every band shot (the LLM replan is stubbed)
    vs = orch.video_store()
    count = {c: len(v["versions"]) for c, v in vs.data["clips"].items()}
    ls = orch.pending_a2v()
    res = orch.recalculate_lipsync()
    vs = orch.video_store()
    return {"requested": ls, "generated": done, "processed": res["lipsync_result"]["processed"],
            "pending_after": orch.pending_a2v(),
            "versions_lost": sorted(c for c, n in count.items() if len(vs.data["clips"][c]["versions"]) < n),
            "other_clips_regenerated": sorted(c for c, n in count.items()
                                              if c not in ls and len(vs.data["clips"][c]["versions"]) != n)}


def _audio_corr(final: Path, song: str, a0: float, a1: float) -> float:
    """Correlation of the exported sound with the ORIGINAL song at the same position (1.0 = the original track)."""
    import numpy as np

    def pcm(path, start=None, dur=None):
        cmd = ["ffmpeg", "-v", "error"] + (["-ss", str(start)] if start is not None else []) + ["-i", str(path)]
        cmd += (["-t", str(dur)] if dur else []) + ["-ac", "1", "-ar", "8000", "-f", "f32le", "-"]
        return np.frombuffer(subprocess.run(cmd, capture_output=True, env=paths.child_env(), check=True).stdout,
                             dtype=np.float32)

    x, y = pcm(final), pcm(song, a0, a1 - a0)
    n = min(len(x), len(y)) - 800
    return round(max(float(np.corrcoef(x[max(0, k):n + max(0, k)], y[max(0, -k):n + max(0, -k)])[0, 1])
                     for k in range(-400, 401)), 4)


if __name__ == "__main__":
    if sys.argv[1] == "queue":
        raise SystemExit(queue(sys.argv[2], sys.argv[3].split(",")))
    raise SystemExit(run_all(sys.argv[2]))
