"""Video generation worker & resilient queue runner (P5 §2, §11, §12, §13).

Runs inside ``environments/comfyui`` (Python 3.13 + ComfyUI + OpenCV/QC):

    environments\\comfyui\\Scripts\\python.exe -m src.videogen.runner --project <dir>
        [--version v002] [--profile standard] [--generator ltx25_nvfp4]
        [--clips CLIP_001,CLIP_002] [--only-accepted-frames] [--retry-failed]
        [--force] [--skip-qc] [--keep-server]

Features:
* Atomic queue persistence (``assets/video_queue.json``) & crash/reboot resume.
* Control via stdin pipe or ``assets/video_queue.control.json`` (pause/resume/cancel).
* Windows sleep prevention (``src.power.keep_awake``), restored on exit.
* Strict VRAM exclusivity: unloads the Director's Ollama model (shared server, 1.0.18) before starting ComfyUI,
  calls ``/free`` and terminates ComfyUI tree on exit.
* Detailed JSON progress events for GUI (step progress, current inference stage,
  latent preview JPG, GPU/VRAM/RAM/temp/power/energy, average clip time, ETA).
* 5-step OOM recovery (§13): unload → restart server → verified offload profile
  → log config change (never silently downgrading accepted/user-locked quality).
"""
import argparse
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401  (installs J:\VClipMk paths + write guard)
from src import paths  # noqa: E402
from src import power  # noqa: E402
from src.lipsync import a2v as A2V  # noqa: E402
from src.imagegen.client import ComfyClient, ComfyError, Interrupted  # noqa: E402
from src.imagegen.runner import Control, ServerStartError, unload_ollama  # noqa: E402
from src.imagegen.server import ComfyServer, comfy_version  # noqa: E402
from src.videogen import assets as VA  # noqa: E402
from src.videogen import models as VM  # noqa: E402
from src.videogen import plan as VP  # noqa: E402
from src.videogen import procedural as PROC  # noqa: E402
from src.videogen import profiles as PROF  # noqa: E402
from src.videogen import workflows as VW  # noqa: E402


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def emit(event, **data):
    sys.stdout.write(json.dumps({"event": event, "t": round(time.time(), 3), **data}, ensure_ascii=False, default=str) + "\n")
    sys.stdout.flush()


class VideoTelemetry:
    """GPU VRAM, utilization, temperature, power, energy (NVML) and system/server RAM."""

    def __init__(self, server_pid=None):
        self.pid = server_pid
        self.samples = []
        self._stop = threading.Event()
        self._t = None
        try:
            import pynvml
            pynvml.nvmlInit()
            self.nv = pynvml
            self.h = pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception:  # noqa: BLE001
            self.nv = None

    def energy_mj(self):
        try:
            return int(self.nv.nvmlDeviceGetTotalEnergyConsumption(self.h)) if self.nv else None
        except Exception:  # noqa: BLE001
            return None

    def sample(self):
        s = {"t": time.time()}
        if self.nv:
            try:
                mi = self.nv.nvmlDeviceGetMemoryInfo(self.h)
                s["vram_used"] = int(mi.used)
                s["vram_total"] = int(mi.total)
                s["power_w"] = round(self.nv.nvmlDeviceGetPowerUsage(self.h) / 1000.0, 1)
                s["temp_c"] = int(self.nv.nvmlDeviceGetTemperature(self.h, self.nv.NVML_TEMPERATURE_GPU))
                util = self.nv.nvmlDeviceGetUtilizationRates(self.h)
                s["gpu_util"] = int(util.gpu)
            except Exception:  # noqa: BLE001
                pass
        try:
            import psutil
            vm = psutil.virtual_memory()
            s["ram_used"] = int(vm.total - vm.available)
            s["ram_total"] = int(vm.total)
            if self.pid:
                p = psutil.Process(self.pid)
                s["server_rss"] = int(p.memory_info().rss) + sum(int(c.memory_info().rss) for c in p.children(recursive=True))
        except Exception:  # noqa: BLE001
            pass
        return s

    def start(self, period=0.35):
        def loop():
            while not self._stop.is_set():
                self.samples.append(self.sample())
                self._stop.wait(period)
        self._t = threading.Thread(target=loop, daemon=True)
        self._t.start()
        return self

    def stop(self):
        self._stop.set()
        if self._t:
            self._t.join(2)

    def window(self, t0, t1):
        xs = [s for s in self.samples if t0 <= s["t"] <= t1]
        pk = lambda k: max((s[k] for s in xs if k in s), default=None)
        pw = [s["power_w"] for s in xs if "power_w" in s]
        return {
            "vram_peak_bytes": pk("vram_used"),
            "ram_peak_bytes": pk("ram_used"),
            "server_rss_peak_bytes": pk("server_rss"),
            "gpu_temp_peak_c": pk("temp_c"),
            "gpu_util_peak_pct": pk("gpu_util"),
            "power_mean_w": round(sum(pw) / len(pw), 1) if pw else None,
            "power_peak_w": round(max(pw), 1) if pw else None,
        }


def is_oom_error(exc):
    msg = str(exc).lower()
    return any(k in msg for k in (
        "out of memory", "cuda error: out of memory", "oom", "alloc", "cublas_status_alloc_failed",
        "not enough memory", "vram",
    ))


class VideoRunner:
    def __init__(self, project_dir, version=None, profile="standard", overrides=None,
                 skip_qc=False, keep_server=False, port=8189):
        self.pdir = Path(project_dir)
        self.exp, self.img_store = VP.load_project_inputs(self.pdir, version=version)
        self.store = VA.VideoAssetStore(self.pdir)
        self.profile = profile
        self.overrides = dict(overrides or {})
        self.skip_qc = skip_qc
        self.keep_server = keep_server
        self.port = port
        self.qfile = self.store.assets_root / "video_queue.json"
        self.control = Control(self.store.assets_root / "video_queue.control.json")
        self.preview_path = self.store.root / "preview" / "current.jpg"
        self.server = self.client = self.tel = None
        self._server_flags = None
        self._qc = None
        self._energy_start_mj = None
        self.clip_durations = []
        self.force = False
        self.a2v_in_queue = False
        self._a2v_tier = None
        with self.store.transaction() as d:
            d["source"] = {
                "director_version": self.exp["version"],
                "director_dir": self.store.rel(self.exp["dir"]),
                "profile": profile,
            }

    # ----------------------------------------------------------- queue
    def load_queue(self):
        from src.clipbank.integrate import install_plan
        install_plan(self.pdir, self.exp["editing_plan"])
        self.store.reload()
        q = json.loads(self.qfile.read_text(encoding="utf-8")) if self.qfile.exists() else {"jobs": {}}
        jobs = VP.build_plan(self.exp, self.img_store, self.store, profile=self.profile, overrides=self.overrides)
        old = q.get("jobs") or {}
        q["jobs"] = {}
        for j in VP.order_jobs(jobs):
            cid = j["clip_id"]
            prev = old.get(cid) or {}
            j["priority"] = prev.get("priority", j.get("priority", 0))
            j["status"] = prev.get("status", "pending")
            if j["status"] == "running":  # crashed or rebooted mid-clip → resume cleanly
                j["status"] = "pending"
            j["attempts"] = prev.get("attempts", 0)
            j["last_error"] = prev.get("last_error")
            q["jobs"][cid] = j

            # 1.0.15: an existing take that is not A2V is never invalidated by the new A2V prompt (older projects are
            # changed only by the user: „Przelicz ujęcia Lip-Sync”)
            keep_old = bool(j.get("a2v")) and not A2V.is_a2v_take(self.store.chosen_video(cid))
            # 1.0.20: the camera move added to the A2V prompt does not invalidate a take made with the older prompt
            chosen_prompt_sha = (self.store.chosen_video(cid) or {}).get("prompt_sha256") or "-"
            if j.get("a2v") and (j["a2v"].get("legacy_prompt_sha256") or "") == chosen_prompt_sha:
                keep_old = True
            # Ensure clip record exists and check if source keyframe / prompt changed
            self.store.ensure_clip(
                cid, used_by_shots=j["used_by_shots"],
                requires_keyframe=j["requires_keyframe"],
                source_keyframe_accepted=j["start_frame_accepted"],
            )
            self.store.mark_if_source_changed(
                cid,
                start_frame_sha=j.get("start_frame_sha256"),
                end_frame_sha=j.get("end_frame_sha256"),
                prompt_sha=None if keep_old else VP.prompt_sha(j.get("prompt")),
                source_keyframe_accepted=j["start_frame_accepted"],
                aspect=("9:16" if int(j["actual"]["height"]) > int(j["actual"]["width"]) else "16:9")
                if (j.get("actual") or {}).get("width") else None,
            )
        q["format"] = "vclipmk.videos.queue"
        q["director_version"] = self.exp["version"]
        q["profile"] = self.profile
        self.q = q
        self.save_queue()
        return q

    def save_queue(self):
        self.q["updated_at"] = now()
        tmp = self.qfile.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self.q, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.qfile)

    def select(self, clips=None, retry_failed=False, only_accepted_frames=False, force=False):
        jobs = self.q["jobs"]
        want = []
        for cid, j in jobs.items():
            c = self.store.clip(cid)
            have = bool(c and c.get("chosen")) and c.get("status") not in ("needs_update", "rejected", "failed", "pending")
            if have and j.get("a2v"):  # a plain take never counts for a singing shot
                have = A2V.bound_to(self.store.chosen_video(cid), j["a2v"]["start_s"])
            if clips is not None:
                if cid in clips:
                    want.append(cid)
            elif retry_failed:
                if j["status"] == "failed" or (c and c.get("status") == "failed"):
                    want.append(cid)
            elif not have:
                want.append(cid)

        out = []
        for cid in want:
            j = jobs[cid]
            c = self.store.clip(cid)
            if c and c.get("locked"):
                emit("skip", clip_id=cid, reason_pl="klip zablokowany — nie nadpisuję")
                continue
            if c and c.get("accepted") and not force:
                emit("skip", clip_id=cid, reason_pl="klip zaakceptowany — użyj regeneracji aby dodać nową wersję")
                continue
            if only_accepted_frames and not j["procedural"] and j["requires_keyframe"] and not j["start_frame_accepted"]:
                emit("skip", clip_id=cid, reason_pl="klatka początkowa P4 nie jest zaakceptowana")
                continue
            out.append(cid)
        return out

    def _take_appended(self, todo, idx=0):
        """1.0.3: clips posted to ``video_queue.append.json`` by the GUI while this worker runs are generated by
        this worker (no second generator). The plan is rebuilt so a new seed / prompt override is used."""
        from src.production import regen as REGEN
        keys = REGEN.take(self.store.root, "clip")
        if not keys:
            return []
        self.store.reload()
        self.load_queue()
        new = []
        for cid in keys:
            c = self.store.clip(cid) or {}
            if cid not in self.q["jobs"] or cid in new or cid in todo[idx:]:
                continue  # unknown, or still waiting in this run anyway
            if c.get("locked") or c.get("accepted"):
                emit("skip", clip_id=cid, reason_pl="zaakceptowany lub zablokowany — nie regeneruję")
                continue
            new.append(cid)
        todo.extend(new)
        if new:
            emit("queue", total=len(todo), total_jobs=len(todo), appended=new,
                 message_pl=f"Dodano do kolejki: {', '.join(new)}")
        return new

    # ----------------------------------------------------------- server / VRAM
    def _build_server_flags(self, offload="default", attention="default"):
        return list(PROF.OFFLOAD_ARGS.get(offload, [])) + list(PROF.ATTENTION_ARGS.get(attention, []))

    def ensure_server(self, offload="default", attention="default"):
        flags = self._build_server_flags(offload, attention)
        if self.client is not None and self._server_flags == flags and self.server and self.server.alive():
            return
        if self.server is not None:
            self.stop_server()
        unloaded = unload_ollama()
        if unloaded:
            emit("log", message_pl=f"Zwolniono Qwen (Ollama) z VRAM przed startem wideo: {unloaded}")
        emit("stage", stage="server_start", message_pl="Uruchamianie ComfyUI (wideo)…", flags=flags)
        try:
            self.server = ComfyServer(port=self.port, extra_args=flags).start(cancel=lambda: self.control.poll() == "cancel")
            self.client = ComfyClient(self.server.base)
            self._server_flags = flags
            self.tel = VideoTelemetry(self.server.pid).start()
            if self._energy_start_mj is None:
                self._energy_start_mj = self.tel.energy_mj()
            emit("server_ready", seconds=self.server.ready_seconds, version=comfy_version(), flags=flags)
        except InterruptedError:
            raise Interrupted("Anulowano podczas uruchamiania ComfyUI")
        except Exception as e:  # noqa: BLE001
            raise ServerStartError(f"Nie udało się uruchomić ComfyUI: {e}") from e

    def stop_server(self):
        t0 = time.perf_counter()
        free_s = None
        if self.client is not None:
            try:
                self.client.free(unload=True)
                free_s = round(time.perf_counter() - t0, 3)
            except Exception:  # noqa: BLE001
                pass
            self.client.close()
            self.client = None
        if self.tel is not None:
            self.tel.stop()
            self.tel = None
        if self.server is not None:
            self.server.stop()
            self.server = None
        self._server_flags = None
        stop_s = round(time.perf_counter() - t0, 3)
        emit("vram_released", free_seconds=free_s, stop_seconds=stop_s)

    def _qc_engine(self):
        if self._qc is None:
            from src.videogen.qc import VideoQC
            self._qc = VideoQC()
        return self._qc

    # ----------------------------------------------------------- pause / cancel
    def _check_control(self):
        cmd = self.control.poll()
        if cmd == "cancel":
            raise Interrupted("Anulowano kolejkę wideo")
        if cmd == "pause":
            emit("paused", message_pl="Kolejka wideo wstrzymana")
            while True:
                time.sleep(0.25)
                c = self.control.poll()
                if c == "cancel":
                    raise Interrupted("Anulowano podczas pauzy")
                if c == "resume":
                    emit("resumed", message_pl="Wznowiono kolejkę wideo")
                    break

    # ----------------------------------------------------------- single job
    def _run_procedural(self, j):
        t0 = time.perf_counter()
        cid = j["clip_id"]
        act = j["actual"]
        tmp_mp4 = self.store.root / "procedural" / f"{cid}_render_{os.getpid()}.mp4"
        emit("progress", clip_id=cid, stage="encoding", step=0, max_steps=1, message_pl="Renderowanie proceduralne (FFmpeg)…")
        probe = PROC.render_procedural(
            tmp_mp4, j["procedural_spec"], width=act["width"], height=act["height"],
            fps=act["fps"], duration_seconds=act["duration_seconds"],
            source_image=j.get("start_frame"),
        )
        dt = round(time.perf_counter() - t0, 3)
        rec = self.store.add_video(
            cid, src_path=tmp_mp4, procedural=True, probe=probe,
            min_required_duration=j.get("min_required_duration"),
            meta={
                "start_frame_sha256": j.get("start_frame_sha256"),
                "model": "procedural_ffmpeg", "model_version": "ffmpeg", "precision": "yuv420p",
                "workflow": "procedural", "workflow_hash": "procedural", "template_hash": "procedural",
                "prompt": j.get("prompt"), "prompt_sha256": VP.prompt_sha(j.get("prompt")),
                "seed": j.get("seed"), "requested": j.get("requested"),
                "procedural_spec": j.get("procedural_spec"),
                "benchmark": {"total_seconds": dt, "stages": {"encoding": dt}},
            },
        )
        tmp_mp4.unlink(missing_ok=True)
        self._post_qc(rec, j)
        return rec

    def _song_audio(self):
        try:
            prod = json.loads((self.pdir / "production" / "production.json").read_text(encoding="utf-8"))
            a = prod.get("audio")
            a = a.get("path") if isinstance(a, dict) else a
            if a and Path(a).exists():
                return Path(a)
        except (OSError, ValueError):
            pass
        return None

    def _audio_excerpt(self, j, act):
        """1.0.3 experimental Audio-to-Video: the song (or the P2 Demucs vocals for the vocalist) at the shot's own
        position, cut to the clip length. Only conditioning — the model's audio is never kept (include_model_audio
        False) and the finished video always uses the original track. No lip-sync is claimed."""
        import subprocess
        sync = j["audio_sync"]
        song = self._song_audio()
        if song is None:
            emit("log", clip_id=j["clip_id"], message_pl="A2V: brak pliku utworu — klip powstaje bez dźwięku wejściowego")
            return None
        src_ = song
        source = "mix"
        if sync.get("source") == "vocals":
            from src.lyrics.pipeline import CACHE as LCACHE, file_sha256
            cands = sorted((LCACHE / file_sha256(song)).glob("sep-*/vocals.wav"))
            if cands:
                src_, source = cands[-1], "vocals"
        dur = round(int(act["num_frames"]) / float(act["fps"]), 3)
        start = max(0.0, float(sync.get("start_s") or 0.0))
        out = paths.ensure_inside(self.store.root / "audio_sync" / f"{j['clip_id']}_{source}_{start:.3f}_{dur:.3f}.wav", "fragment audio")
        out.parent.mkdir(parents=True, exist_ok=True)
        if not out.exists():
            tmp = out.with_suffix(".tmp.wav")
            from src.process_utils import silent_run
            silent_run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src_),
                        "-ac", "2", "-ar", "44100", str(tmp)], env=paths.child_env(), check=True, capture_output=True,
                       log_module="videogen")
            os.replace(tmp, out)
        j["audio_sync_used"] = {
            "source": source,
            "audio_sha256": sync.get("audio_sha256") or paths.sha256_file(song),
            "offset_s": float(sync.get("offset_s") or 0.0),
            "start_s": start,
            "end_s": round(start + dur, 3),
            "duration_s": dur,
            "file": self.store.rel(out),
            "lipsync_claimed": False,
        }
        emit("log", clip_id=j["clip_id"], message_pl=f"A2V (eksperymentalnie, bez gwarancji lip-sync): {source} {start:.2f}–{start + dur:.2f} s")
        return {"path": out, "source": source}

    def _run_ai_once(self, j, offload_override=None, tiled_override=None):
        cid = j["clip_id"]
        act = dict(j["actual"])
        if tiled_override is not None:
            act["tiled_vae"] = bool(tiled_override)
        offload = offload_override or act.get("offload") or "default"
        if not offload_override and self.a2v_in_queue and VM.GENERATORS[act["generator"]]["family"] == "ltx25":
            offload = A2V.OFFLOAD  # 1.0.15: same server flags for plain LTX and A2V — one ComfyUI per queue
        attention = act.get("attention") or "default"
        gid = act["generator"]
        ginfo = VM.GENERATORS[gid]

        if not VM.generator_status(gid)["installed"]:
            raise RuntimeError(f"Generator {gid} nie jest zainstalowany (brakuje plików wag w models/comfyui).")

        a2v_audio = None
        if j.get("a2v"):
            a2v_audio = self._prepare_a2v(j, act, offload, attention)
        self.ensure_server(offload=offload, attention=attention)

        start_path = j.get("a2v_start_frame") if a2v_audio else j.get("start_frame")
        start_up = self.client.upload_image(start_path, name=f"{cid}_start.png") if start_path else None
        end_up = self.client.upload_image(j["end_frame"], name=f"{cid}_end.png") if j.get("end_frame") else None

        a2v = a2v_audio or (self._audio_excerpt(j, act) if j.get("audio_sync") else None)
        audio_up = self.client.upload_audio(str(a2v["path"]), name=a2v["path"].name) if a2v else None
        graph = VW.build(
            gid, prompt=j["prompt"], width=act["width"], height=act["height"],
            num_frames=act["num_frames"], fps=act["fps"], seed=j["seed"],
            audio_input=audio_up, audio_start=0.0, include_model_audio=False,
            start_image=start_up, end_image=end_up, negative_prompt=j.get("negative_prompt"),
            steps=act.get("steps"), cfg=act.get("cfg"), sampler=act.get("sampler"),
            scheduler=act.get("scheduler"), stages=act.get("stages", "single"),
            tiled_vae=act.get("tiled_vae", True), prefix=f"vclipmk/{cid}",
        )
        miss = self.client.missing_nodes(graph)
        if miss:
            raise ComfyError(f"Brak wymaganych węzłów ComfyUI: {miss}")
        graph, adapt_notes = VW.adapt(graph, self.client.object_info())

        t_wall0 = time.time()
        t_perf0 = time.perf_counter()
        e0 = self.tel.energy_mj() if self.tel else None
        last_stat_t = 0.0

        def on_prog(ev):
            nonlocal last_stat_t
            ct = ev.get("class_type") or ""
            st = VW.node_stage(ct)
            payload = {"clip_id": cid, "stage": st, "node": ev.get("node"), "class_type": ct}
            if "value" in ev:
                payload["step"] = ev["value"]
                payload["max_steps"] = ev["max"]
            now_t = time.time()
            if self.tel and now_t - last_stat_t >= 0.8:
                last_stat_t = now_t
                s = self.tel.sample()
                payload["telemetry"] = s
            emit("progress", **payload)

        def on_prev(jpg_bytes):
            try:
                self.preview_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.preview_path.with_suffix(".tmp")
                tmp.write_bytes(jpg_bytes)
                os.replace(tmp, self.preview_path)
                emit("preview", clip_id=cid, path=str(self.preview_path))
            except Exception:  # noqa: BLE001
                pass

        _, hist, timings = self.client.run(
            graph, on_progress=on_prog, on_preview=on_prev,
            cancel=lambda: self.control.poll() == "cancel", timeout=3600,
        )
        t_perf1 = time.perf_counter()
        t_wall1 = time.time()
        e1 = self.tel.energy_mj() if self.tel else None
        vids = self.client.output_videos(hist, fetch_bytes=True)
        if not vids:
            raise ComfyError(f"{cid}: ComfyUI nie zwrócił pliku wideo w outputs")
        v0 = vids[0]
        ext = Path(v0["filename"]).suffix or ".mp4"
        stage_t = VW.bucket_timings(graph, timings.get("nodes"))
        tel_w = self.tel.window(t_wall0, t_wall1) if self.tel else {}
        energy_j = round((e1 - e0) / 1000.0, 1) if (e0 is not None and e1 is not None and e1 >= e0) else None
        total_s = round(t_perf1 - t_perf0, 3)

        bench = {
            "total_seconds": total_s,
            "stages": stage_t,
            "generation_fps": round(act["num_frames"] / max(0.01, total_s), 3),
            "sec_per_video_sec": round(total_s / max(0.01, act["duration_seconds"]), 3),
            "energy_joules": energy_j,
            "offload": offload,
            "attention": attention,
            "tiled_vae": act.get("tiled_vae", True),
            "adapt_notes": adapt_notes,
            **tel_w,
        }
        c_before = self.store.clip(cid) or {}
        rec = self.store.add_video(
            cid, video_bytes=v0["bytes"], ext=ext,
            choose=True if (a2v_audio and not c_before.get("locked")) else None,
            min_required_duration=j.get("min_required_duration"),
            meta={
                "start_frame_sha256": j.get("start_frame_sha256"),
                "end_frame_sha256": j.get("end_frame_sha256"),
                "model": gid, "model_version": ginfo["version"], "precision": ginfo["precision"],
                "workflow": ginfo["workflow"],
                "workflow_hash": VW.graph_hash(graph), "template_hash": VW.template_hash(graph),
                "prompt": j["prompt"], "negative_prompt": j.get("negative_prompt"),
                "prompt_sha256": VP.prompt_sha(j["prompt"]), "seed": j["seed"],
                "requested": j["requested"], "benchmark": bench,
            },
        )
        if j.get("audio_sync_used") or j.get("shot_kind", "narrative") != "narrative":
            self.store.update_video(
                rec["version_id"],
                shot_kind=j.get("shot_kind"),
                performance_venue=j.get("performance_venue"),
                vocal_mode=j.get("vocal_mode"),
                vocalist_mouth_visible=j.get("vocalist_mouth_visible"),
                audio_binding=j.get("audio_binding"),
                sync_confidence=j.get("sync_confidence"),
                audio_sync=j.get("audio_sync_used") or j.get("audio_sync"),
            )
            rec = self.store.data["videos"][rec["version_id"]]
        if a2v_audio:
            rec = self.store.mark_a2v(rec["version_id"], {
                "song_sha256": a2v_audio["song_sha256"], "audio_start_s": a2v_audio["start_s"],
                "audio_end_s": a2v_audio["end_s"], "offset_ms": a2v_audio["offset_ms"],
                "use_isolated_vocals": a2v_audio["source"] == "vocals",
                "vocal_fragment_wav": str(a2v_audio["path"]), "inference_seconds": total_s,
                "resolution_tier": self._a2v_tier,
            })
        self._post_qc(rec, j)
        return rec

    def _prepare_a2v(self, j, act, offload, attention):
        """Checks and inputs of one A2V shot: start image, GPU memory, cached vocals. ``act`` gets the final size."""
        cid = j["clip_id"]
        spec = j["a2v"]
        if not (j.get("start_frame") and Path(j["start_frame"]).is_file()):
            raise A2V.A2VError(f"{cid}: ujęcie śpiewane wymaga obrazu startowego — wygeneruj lub zaimportuj klatkę "
                               "w etapie „Storyboard”.")
        song = self._song_audio()
        if song is None:
            raise A2V.A2VError(f"{cid}: brak pliku utworu — nie można przygotować wokalu dla A2V.")
        if self._a2v_tier is None:  # decided once per queue, with the card free (before the model is loaded)
            unload_ollama()
            total = free = None
            s = VideoTelemetry().sample()
            if "vram_total" in s:
                total, free = s["vram_total"], s["vram_total"] - s["vram_used"]
            if self.server is not None:  # our own loaded models count as available
                free = total
            tier, note = A2V.choose_tier(spec.get("tier") or "480p", total, free)
            self._a2v_tier = tier
            if note:
                emit("log", clip_id=cid, message_pl=note)
        tier = "480p" if spec.get("tier") != "720p" else self._a2v_tier
        act["width"], act["height"] = A2V.size_for(act["width"], act["height"], tier)
        out_dir = paths.ensure_inside(self.store.root / "audio_sync", "fragment wokalu A2V")
        frag = A2V.vocal_fragment(self.pdir, song, out_dir, clip_id=cid, start_s=spec["start_s"],
                                  frames=act["num_frames"], offset_ms=spec.get("offset_ms") or 0.0,
                                  use_isolated=spec.get("use_isolated_vocals", True))
        from src.imagegen import imgutil
        fitted = out_dir / f"{cid}_start_{act['width']}x{act['height']}.png"
        imgutil.cover_crop(str(j["start_frame"]), str(fitted), act["width"], act["height"])
        j["a2v_start_frame"] = str(fitted)
        j["audio_sync_used"] = {
            "source": frag["source"], "audio_sha256": spec.get("audio_sha256") or frag["song_sha256"],
            "offset_s": frag["offset_ms"] / 1000.0, "start_s": frag["start_s"], "end_s": frag["end_s"],
            "duration_s": frag["duration_s"], "file": self.store.rel(frag["path"]), "lipsync_claimed": True,
        }
        emit("log", clip_id=cid, message_pl=f"LTX A2V Lip-Sync: {frag['source']} {frag['start_s']:.2f}–{frag['end_s']:.2f} s, "
                                            f"{act['width']}×{act['height']}, {act['num_frames']} kl.")
        return frag

    def _post_qc(self, rec, j):
        vid = rec["version_id"]
        vpath = self.store.abs(rec["path"])
        thumb = self.store.root / "thumbnails" / f"{vid}_thumb.jpg"
        strip = self.store.root / "thumbnails" / f"{vid}_strip.jpg"
        if self.skip_qc:
            try:
                from src.videogen.qc import extract_frames_cv2, make_contact_strip, save_first_thumbnail
                fr, _ = extract_frames_cv2(vpath)
                save_first_thumbnail(fr, thumb)
                make_contact_strip(fr, strip)
                self.store.update_video(vid, thumbnail=self.store.rel(thumb), contact_strip=self.store.rel(strip))
            except Exception:  # noqa: BLE001
                pass
            return
        emit("progress", clip_id=j["clip_id"], stage="qc", message_pl="Automatyczna kontrola jakości (CPU)…")
        qc_res = self._qc_engine().check(
            vpath, ref_start_image=j.get("start_frame"), prompt=j.get("prompt") or "",
            camera_movement=j.get("camera_movement") or "",
            expected_frames=(j.get("actual") or {}).get("num_frames"),
            procedural=j.get("procedural", False),
            strip_path=strip, thumb_path=thumb,
        )
        status = qc_res.get("suggested_status", "generated")
        if rec.get("duration_short_for_editing_plan") and status == "generated":
            status = "qc_warning"
            qc_res.setdefault("warnings_pl", []).append("Wygenerowany klip jest krótszy niż wymagany w editing_plan.json")
        self.store.update_video(
            vid, qc=qc_res, status=status,
            thumbnail=self.store.rel(thumb) if thumb.exists() else None,
            contact_strip=self.store.rel(strip) if strip.exists() else None,
        )

    def run_clip_with_oom_recovery(self, j):
        """Run one clip with the 5-step §13 OOM recovery ladder."""
        cid = j["clip_id"]
        if j["procedural"]:
            return self._run_procedural(j)
        try:
            return self._run_ai_once(j)
        except Exception as e:
            if isinstance(e, (Interrupted, A2V.A2VError)) or not is_oom_error(e):
                raise  # 1.0.15: an A2V pre-check already says exactly what is missing
            # Step 1–3: unload → restart server → verified offload (reserve_3gb, then lowvram + tiled VAE)
            for step_i, off_mode in ((1, "reserve_3gb"), (2, "lowvram")):
                emit("oom_recovery", clip_id=cid, step=step_i,
                     message_pl=f"Wykryto OOM VRAM: zwalniam modele, restartuję ComfyUI i stosuję odciążanie ({off_mode} + Tiled VAE).")
                self.stop_server()
                try:
                    rec = self._run_ai_once(j, offload_override=off_mode, tiled_override=True)
                    # Step 5: record config change
                    self.store.update_video(rec["version_id"], oom_recovery_applied={
                        "at": now(), "previous_error": str(e)[:300], "applied_offload": off_mode, "tiled_vae": True,
                        "resolution_changed": False,
                    })
                    return rec
                except Exception as e2:
                    if isinstance(e2, Interrupted) or not is_oom_error(e2):
                        raise
                    if off_mode == "lowvram" and j.get("a2v"):
                        raise A2V.A2VVramError(
                            f"{cid}: brak pamięci VRAM dla LTX-2.5 A2V także przy odciążaniu lowvram. Zamknij programy "
                            "korzystające z GPU albo wybierz rozdzielczość 480p i ponów ujęcie. Nie użyto zastępczo "
                            "MuseTalk ani zwykłego LTX.") from e2
                    if off_mode == "lowvram":
                        # Step 4: suggest lower resolution — NEVER silently downgrade quality!
                        emit("oom_suggestion", clip_id=cid,
                             message_pl="OOM mimo odciążania (lowvram + Tiled VAE). Zaproponowano obniżenie rozdzielczości (np. 480p) — brak automatycznego obniżenia jakości bez zgody użytkownika.")
                        raise

    # ----------------------------------------------------------- main loop
    def run(self, clips=None, retry_failed=False, only_accepted_frames=False, force=False):
        with power.keep_awake() as awake_ok:
            self.load_queue()
            self.force = force
            todo = self.select(clips=clips, retry_failed=retry_failed,
                               only_accepted_frames=only_accepted_frames, force=force)
            emit("start", total=len(todo), clips=todo, profile=self.profile, keep_awake=awake_ok)
            done, failed = 0, 0
            try:
                idx = 0
                while True:
                    self._take_appended(todo, idx)  # 1.0.3: clips rejected while this worker runs
                    if idx >= len(todo):
                        break
                    cid = todo[idx]
                    idx += 1
                    self._check_control()
                    j = self.q["jobs"][cid]
                    self.a2v_in_queue = any((self.q["jobs"].get(x) or {}).get("a2v") for x in todo)
                    prev_status = (self.store.clip(cid) or {}).get("status", "pending")
                    j["status"] = "running"
                    j["attempts"] = int(j.get("attempts", 0)) + 1
                    self.save_queue()
                    self.store.set_status(cid, "generating")
                    avg_s = round(sum(self.clip_durations) / len(self.clip_durations), 1) if self.clip_durations else None
                    eta_s = round(avg_s * (len(todo) - idx + 1), 1) if avg_s else None
                    emit("clip_start", index=idx, total=len(todo), clip_id=cid,
                         generator=j["generator"], procedural=j["procedural"],
                         avg_seconds=avg_s, eta_seconds=eta_s)
                    t0 = time.perf_counter()
                    try:
                        rec = self.run_clip_with_oom_recovery(j)
                        dt = round(time.perf_counter() - t0, 2)
                        if not j["procedural"]:
                            self.clip_durations.append(dt)
                        j["status"] = "done"
                        j["last_error"] = None
                        self.save_queue()
                        done += 1
                        avg_s = round(sum(self.clip_durations) / len(self.clip_durations), 1) if self.clip_durations else None
                        eta_s = round(avg_s * (len(todo) - idx), 1) if avg_s else None
                        emit("clip_done", index=idx, total=len(todo), clip_id=cid,
                             version_id=rec["version_id"], seconds=dt,
                             status=(self.store.clip(cid) or {}).get("status"),
                             avg_seconds=avg_s, eta_seconds=eta_s)
                    except Interrupted:
                        j["status"] = "pending"
                        self.save_queue()
                        self.store.set_status(cid, prev_status if prev_status != "generating" else "pending")
                        raise
                    except ServerStartError as e:
                        j["status"] = "failed"
                        j["last_error"] = str(e)[:500]
                        self.save_queue()
                        self.store.set_status(cid, "failed", last_error=str(e)[:500])
                        emit("fatal", message_pl=str(e))
                        failed += 1
                        break
                    except Exception as e:  # noqa: BLE001
                        j["status"] = "failed"
                        j["last_error"] = str(e)[:500]
                        self.save_queue()
                        self.store.set_status(cid, "failed", last_error=str(e)[:500])
                        failed += 1
                        emit("clip_error", clip_id=cid, a2v=bool(j.get("a2v")), error=str(e)[:500], trace=traceback.format_exc()[-1000:])
            except Interrupted as e:
                emit("cancelled", message_pl=str(e), done=done, failed=failed)
                return 2
            finally:
                if not self.keep_server:
                    self.stop_server()
            emit("finished", done=done, failed=failed, total=len(todo), summary=self.store.summary())
            return 0 if failed == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="VClipMk P5 video generation worker")
    ap.add_argument("--project", required=True)
    ap.add_argument("--version", default=None)
    ap.add_argument("--profile", default="standard")
    ap.add_argument("--generator", default=None)
    ap.add_argument("--clips", default=None)
    ap.add_argument("--only-accepted-frames", action="store_true")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--skip-qc", action="store_true")
    ap.add_argument("--keep-server", action="store_true")
    ap.add_argument("--port", type=int, default=8189)
    ap.add_argument("--custom-json", default=None)
    ap.add_argument("--parent-pipe", action="store_true")
    a = ap.parse_args(argv)
    if a.parent_pipe:
        Control.PARENT_PIPE = True
    ov = json.loads(a.custom_json) if a.custom_json else {}
    if a.generator:
        ov["generator"] = a.generator
    clips = [x.strip() for x in a.clips.split(",") if x.strip()] if a.clips else None
    r = VideoRunner(a.project, version=a.version, profile=a.profile, overrides=ov,
                    skip_qc=a.skip_qc, keep_server=a.keep_server, port=a.port)
    return r.run(clips=clips, retry_failed=a.retry_failed,
                 only_accepted_frames=a.only_accepted_frames, force=a.force)


if __name__ == "__main__":
    raise SystemExit(main())
