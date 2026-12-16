"""Image generation worker (P4). Runs in environments/comfyui:

    environments\\comfyui\\Scripts\\python.exe -m src.imagegen.runner --project <dir> [--version v003]
        [--mode auto|manual] [--slots a,b] [--retry-failed] [--force] [--variants N] [--keep-server]

Prints one JSON event per line (progress for the GUI) and keeps its state in
``assets/image_queue.json``. Control (from the GUI): ``assets/image_queue.control.json``
with {"command": "pause" | "resume" | "cancel"} — or the same words on stdin.

Order: dependency stages (masters → views → keyframes → end frames), grouped
by generator inside each stage so models are not swapped between images.
Accepted / locked slots are never regenerated automatically; ``--force`` on
a locked slot is refused, on an accepted one adds a variant without changing
the choice.
"""
import argparse
import hashlib
import json
import os
import sys
import threading
import time
import uuid
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.imagegen import assets as A  # noqa: E402
from src.imagegen import models as M  # noqa: E402
from src.imagegen import plan as P  # noqa: E402
from src.imagegen import workflows as W  # noqa: E402
from src.production import formats as FMT  # noqa: E402
from src.imagegen.client import ComfyClient, ComfyError, Interrupted  # noqa: E402
from src.imagegen.server import ComfyServer, comfy_version  # noqa: E402

OLLAMA_VCLIPMK = "http://127.0.0.1:11435"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def emit(event, **data):
    sys.stdout.write(json.dumps({"event": event, "t": round(time.time(), 3), **data}, ensure_ascii=False, default=str) + "\n")
    sys.stdout.flush()


# ------------------------------------------------------------------ telemetry
class Telemetry:
    """VRAM / power / energy (NVML) and RAM (psutil), sampled in a thread."""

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
            return self.nv.nvmlDeviceGetTotalEnergyConsumption(self.h) if self.nv else None
        except Exception:  # noqa: BLE001
            return None

    def sample(self):
        s = {"t": time.time()}
        if self.nv:
            try:
                s["vram_used"] = int(self.nv.nvmlDeviceGetMemoryInfo(self.h).used)
                s["power_w"] = self.nv.nvmlDeviceGetPowerUsage(self.h) / 1000.0
            except Exception:  # noqa: BLE001
                pass
        try:
            import psutil
            vm = psutil.virtual_memory()
            s["ram_used"] = int(vm.total - vm.available)
            if self.pid:
                p = psutil.Process(self.pid)
                s["server_rss"] = int(p.memory_info().rss) + sum(int(c.memory_info().rss) for c in p.children(recursive=True))
        except Exception:  # noqa: BLE001
            pass
        return s

    def start(self, period=0.25):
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
        return {"vram_peak": pk("vram_used"), "ram_peak": pk("ram_used"), "server_rss_peak": pk("server_rss"),
                "power_mean_w": round(sum(pw) / len(pw), 1) if pw else None, "power_peak_w": round(max(pw), 1) if pw else None}


# ------------------------------------------------------------------ helpers
def unload_ollama():
    """Make sure the Director's Qwen (dedicated server, port 11435) is not in VRAM."""
    import urllib.request
    try:
        with urllib.request.urlopen(OLLAMA_VCLIPMK + "/api/ps", timeout=2) as r:
            models = [m["name"] for m in json.loads(r.read()).get("models") or []]
    except Exception:  # noqa: BLE001
        return []
    for m in models:
        req = urllib.request.Request(OLLAMA_VCLIPMK + "/api/generate", data=json.dumps({"model": m, "keep_alive": 0}).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=30).read()
        except Exception:  # noqa: BLE001
            pass
    return models


def prompt_sha(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def seed_for(project_id, slot, attempt):
    return int(hashlib.sha256(f"{project_id}:{slot}:{attempt}".encode()).hexdigest()[:8], 16) % 2_147_483_647


def _stdin_lines(poll=0.2):
    """Lines from stdin without a pending blocking read (Windows pipes); EOF when
    the writer closes the pipe. Non-pipe stdin (console, file, NUL): no commands."""
    if sys.stdin is None:
        return
    if os.name != "nt":
        yield from sys.stdin
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                  ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.GetFileType.argtypes = [wintypes.HANDLE]
    try:
        h = msvcrt.get_osfhandle(sys.stdin.fileno())
    except (OSError, ValueError, AttributeError):
        return
    if k32.GetFileType(h) != 3:  # FILE_TYPE_PIPE
        return
    buf = b""
    avail = wintypes.DWORD()
    while True:
        if not k32.PeekNamedPipe(h, None, 0, None, ctypes.byref(avail), None):
            break  # ERROR_BROKEN_PIPE: writer closed → EOF
        if avail.value:
            data = ctypes.create_string_buffer(avail.value)
            got = wintypes.DWORD()
            if not k32.ReadFile(h, data, avail.value, ctypes.byref(got), None):
                break
            buf += data.raw[:got.value]
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                yield line.decode("utf-8", "replace")
        else:
            time.sleep(poll)
    if buf:
        yield buf.decode("utf-8", "replace")


class ServerStartError(RuntimeError):
    """ComfyUI could not be started: the whole run stops (no per-image retries)."""


class Control:
    """Commands from stdin (GUI pipe) or a control file. With ``parent_pipe`` the
    end of stdin means the GUI is gone: cancel, so the ComfyUI server is stopped."""
    PARENT_PIPE = False

    def __init__(self, path):
        self.path = path
        self.cmd = None
        threading.Thread(target=self._stdin, daemon=True).start()

    def _stdin(self):
        """Never leaves a synchronous read pending on the stdin pipe: on Windows
        such a read blocks every other use of the handle (child process start,
        library imports that query stdin) — a deadlock seen in P4 tests. The pipe
        is polled with PeekNamedPipe and read only when bytes are waiting."""
        try:
            for line in _stdin_lines():
                w = line.strip().lower()
                if w in ("pause", "resume", "cancel"):
                    self.cmd = w
        except Exception:  # noqa: BLE001
            pass
        if self.PARENT_PIPE:
            self.cmd = "cancel"

    def poll(self):
        try:
            if self.path.exists():
                c = json.loads(self.path.read_text(encoding="utf-8")).get("command")
                self.path.unlink()
                if c in ("pause", "resume", "cancel"):
                    self.cmd = c
        except Exception:  # noqa: BLE001
            pass
        return self.cmd


# ------------------------------------------------------------------ runner
class Runner:
    def __init__(self, project_dir, version=None, mode="manual", options=None, keep_server=False, port=8189):
        self.pdir = Path(project_dir)
        self.store = A.AssetStore(self.pdir)
        self._prev = {}
        state = self._director_state()
        accepted = (state.get("accepted") or {}).get("version")
        vdir = P.latest_version(self.pdir, version or accepted)
        if vdir is None:
            raise FileNotFoundError("Brak eksportu Reżysera (director/versions/v###) — najpierw wyeksportuj scenariusz P3.")
        self.exp = P.load_export(vdir)
        self.budget = (self.exp["queue"].get("config") or {}).get("budget") or {}
        self.mode = mode
        self.opt = {"variants_master": 3 if mode == "manual" else 2, "max_retries": 2, **(options or {})}
        self.keep_server = keep_server
        self.port = port
        self.qfile = self.store.root / "image_queue.json"
        self.control = Control(self.store.root / "image_queue.control.json")
        self.server = self.client = self.tel = None
        self.durations = {}
        self.current_gen = None
        self.preview_path = self.store.root / ".preview" / "current.jpg"
        with self.store.transaction() as d:
            d["source"] = {"director_version": self.exp["version"], "director_dir": self.store.rel(vdir),
                           "budget_profile": self.budget.get("profile")}
            d["mode"] = mode

    def _director_state(self):
        p = self.pdir / "director" / "work" / "state.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    # ----------------------------------------------------------- queue
    def load_queue(self):
        from src.clipbank.integrate import install_plan
        ep = Path(self.exp["dir"]) / "editing_plan.json"
        if ep.exists():
            install_plan(self.pdir, json.loads(ep.read_text(encoding="utf-8")))
        q = json.loads(self.qfile.read_text(encoding="utf-8")) if self.qfile.exists() else {"jobs": {}}
        jobs = P.build_plan(self.exp, self.budget, self.opt.get("plan"))
        old = q.get("jobs") or {}
        self._replanned = bool(old) and q.get("planner") != P.PLAN_VERSION  # 1.0.4: prompts changed by the planner itself
        q["jobs"] = {}
        for j in P.order_jobs(jobs):
            external = j.get("external_reference")
            if external:
                key = j["slot"]
                sha = paths.sha256_file(external)
                with self.store.transaction():
                    current = self.store.chosen_image(key) or {}
                    if current.get("bank_ref_sha256") != sha:
                        self.store.add_image(key, src_path=external, meta={"model": "import", "bank_ref_sha256": sha,
                                                                         "prompt": "Referencja z banku klipów"}, choose=True)
                    self.store.set_accepted(key)
            prev = old.get(j["slot"]) or {}
            j["priority"] = prev.get("priority", 0)
            j["status"] = prev.get("status", "pending")
            if j["status"] == "running":  # previous worker crashed / was killed
                j["status"] = "pending"
            j["attempts"] = prev.get("attempts", 0)
            j["last_error"] = prev.get("last_error")
            q["jobs"][j["slot"]] = j
        q["format"] = "vclipmk.images.queue"
        q["director_version"] = self.exp["version"]
        q["planner"] = P.PLAN_VERSION  # 1.0.4: the GUI rebuilds a queue planned by older code before showing it
        self.q = q
        self.mark_scenario_changes()
        self.save_queue()
        return q

    def mark_scenario_changes(self):
        """A newer Director version may reuse a CLIP_ID / character id with a
        different prompt: such images become stale (accepted or locked ones are
        only flagged, never overwritten). References are compared via the plan
        prompt hash stored with every image."""
        changed = []
        with self.store.transaction():
            for k, j in self.q["jobs"].items():
                s0 = self.store.slot(k)
                if s0 and s0.get("stale_reason_pl") and s0.get("status") != "stale":
                    # 1.0.4: left over by older runs after a new version was generated (status "generated"): the slot
                    # showed as stale in the storyboard and "Akceptuj wszystkie poprawne" skipped it
                    s0.pop("stale_reason_pl", None)
                im = self.store.chosen_image(k)
                if not im:
                    continue
                # 1.0.1: a clip keyframe in the other orientation (16:9 <-> 9:16 change of the project format) is
                # unusable even when accepted: it becomes stale (kept as a version, only a locked one stays as is)
                wrong_fmt = (j.get("kind") == "clip" and FMT.aspect_of(j.get("width"), j.get("height"))
                             and FMT.aspect_of(im.get("width"), im.get("height"))
                             and FMT.aspect_of(j["width"], j["height"]) != FMT.aspect_of(im["width"], im["height"]))
                if not wrong_fmt and (not im.get("job_prompt_sha") or im.get("job_prompt_sha") == prompt_sha(j["prompt"])):
                    continue
                s = self.store.slot(k)
                info = {"at": now(), "director_version": self.exp["version"], "image": im["id"]}
                if s.get("locked") or (s.get("accepted") and not wrong_fmt):
                    s["scenario_changed"] = info
                elif s.get("status") != "stale":
                    s["status"] = "stale"
                    s["accepted"] = False
                    s["stale_reason_pl"] = (f"zmieniony format obrazu ({FMT.aspect_of(j['width'], j['height'])})" if wrong_fmt
                                            else "nowy plan kadrów 1.0.4 (różne plany i ujęcia, referencja = tylko wygląd)"
                                            if getattr(self, "_replanned", False)
                                            else f"zmieniony prompt w scenariuszu {self.exp['version']}")
                    changed.append(k)
        if changed:
            emit("log", message_pl=(f"Nowy plan kadrów 1.0.4 — obrazy do ponownego wygenerowania: {len(changed)}"
                                    if getattr(self, "_replanned", False) else
                                    f"Scenariusz zmieniony — nieaktualne obrazy: {len(changed)}"), slots=changed)
        return changed

    def save_queue(self):
        self.q["updated_at"] = now()
        tmp = self.qfile.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.q, ensure_ascii=False, indent=1), encoding="utf-8")
        # 1.0.4: the GUI reads the queue at every refresh (dependency graph); on Windows a reader holding the file makes
        # os.replace fail with PermissionError for a moment — that used to end the whole worker (exit 2) mid-run
        for k in range(60):
            try:
                os.replace(tmp, self.qfile)
                return
            except PermissionError:
                time.sleep(0.05 * (k + 1) if k < 20 else 1.0)
        os.replace(tmp, self.qfile)

    def select(self, slots=None, retry_failed=False, force=False):
        """Jobs to run now (dependencies of selected slots are added when missing)."""
        jobs = self.q["jobs"]
        want = []
        for k, j in jobs.items():
            if j.get("external_reference"):
                continue
            s = self.store.slot(k)
            have = bool(s and s.get("chosen")) and (s.get("status") != "stale")
            if slots is not None:
                if k in slots:
                    want.append(k)
            elif retry_failed:
                if j["status"] == "failed":
                    want.append(k)
            elif not have:
                want.append(k)
        if slots is not None:
            # every missing dependency, transitively (keyframe -> musician full body -> musician master portrait)
            add = []
            stack = list(want)
            while stack:
                k = stack.pop()
                for d in (jobs.get(k) or {}).get("depends_on") or []:
                    s = self.store.slot(d)
                    if not (s and s.get("chosen")) and d not in want and d not in add and d in jobs:
                        add.append(d)
                        stack.append(d)
            want = add + want
        out = []
        for k in want:
            s = self.store.slot(k)
            if s and s.get("locked"):
                emit("skip", slot=k, reason_pl="zablokowany — nie nadpisuję")
                continue
            if s and s.get("accepted") and (not force or (self.store.chosen_image(k) or {}).get("a2v_bank")):
                emit("skip", slot=k, reason_pl="zaakceptowany — nie nadpisuję")
                continue
            out.append(k)
        order = {j["slot"]: i for i, j in enumerate(P.order_jobs(list(jobs.values())))}
        return sorted(out, key=lambda k: order[k])

    # ----------------------------------------------------------- server
    def ensure_server(self):
        if self.client is not None:
            return
        unloaded = unload_ollama()
        if unloaded:
            emit("log", message_pl=f"Zwolniono Qwen z VRAM: {unloaded}")
        self.server = ComfyServer(port=self.port)
        t0 = time.perf_counter()
        emit("server", state="starting")
        try:
            self.server.start(cancel=lambda: self.control.poll() == "cancel")
        except InterruptedError:
            self.server = None
            raise Interrupted("Anulowano podczas startu ComfyUI")
        except (RuntimeError, TimeoutError, OSError) as e:
            self.server = None
            raise ServerStartError(str(e)) from e
        self.client = ComfyClient(self.server.base)
        self.tel = Telemetry(self.server.pid).start()
        emit("server", state="ready", seconds=round(time.perf_counter() - t0, 2), comfyui=comfy_version())

    def stop_server(self):
        if self.server is None:
            return None
        t0 = time.perf_counter()
        v0 = self.tel.sample().get("vram_used") if self.tel else None
        try:
            self.client.free()
        except Exception:  # noqa: BLE001
            pass
        if self.keep_server:
            time.sleep(1.0)
            v1 = self.tel.sample().get("vram_used") if self.tel else None
            res = {"mode": "free", "seconds": round(time.perf_counter() - t0, 2), "vram_before": v0, "vram_after": v1}
        else:
            self.client.close()
            self.server.stop()
            time.sleep(0.5)
            v1 = self.tel.sample().get("vram_used") if self.tel else None
            res = {"mode": "stop", "seconds": round(time.perf_counter() - t0, 2), "vram_before": v0, "vram_after": v1}
            self.server = self.client = None
        if self.tel and not self.keep_server:
            self.tel.stop()
        emit("vram_release", **res)
        return res

    # ----------------------------------------------------------- one image
    def graph(self):
        """1.0.4: the shared dependency graph (same rules as the simple interface)."""
        from src.production import sbgraph as G
        return G.Graph(self.q["jobs"], self.store.data["slots"], self.store.data["images"], mode=self.mode,
                       names=G.target_names(self.exp["bible"]))

    def refs_for(self, job):
        """References of ``job`` usable now. Manual mode: accepted / locked references, and derived views (full body,
        3/4, poses) of an accepted master as *provisional* references (sbgraph) — the user still accepts or rejects
        them; a rejected view is regenerated and the frames made with it become stale."""
        from src.production import sbgraph as G
        g = self.graph()
        out = []
        self._provisional = []
        for r in job["refs"]:
            im = self.store.chosen_image(r)
            if im is None:
                return None, f"Oczekuje na referencję {G.label(r, g.names)}"
            ok, prov, why = g.usable(r)
            if not ok:
                dep, dwhy = g.blocking(job["slot"])
                dep, why = (dep, dwhy) if dep else (r, why)
                return None, (f"Oczekuje na zaakceptowanie referencji {G.label(dep, g.names)}" if why == "acceptance"
                              else f"Oczekuje na referencję {G.label(dep, g.names)}")
            if prov:
                self._provisional.append(r)
            out.append((r, im))
        return out, None

    def generate(self, job, attempt):
        slot = job["slot"]
        s = self.store.ensure_slot(slot, label_pl=job.get("label_pl"))
        prompt = s.get("prompt_override") or job["prompt"]
        seed = seed_for(self.store.data["project_id"], slot, attempt)
        meta_common = {"prompt": prompt, "job_prompt_sha": prompt_sha(job["prompt"]), "seed": seed, "attempt": attempt, "clip_ids": [job["target"]] if job["kind"] == "clip" else [],
                       "used_by_clips": job.get("used_by") if job["kind"] != "clip" else None,
                       "char_ids": job.get("character_ids") or ([job["target"]] if job["kind"] == "char" else []),
                       "loc_ids": [job["location_id"]] if job.get("location_id") else ([job["target"]] if job["kind"] == "loc" else []),
                       "prop_ids": job.get("prop_ids") or ([job["target"]] if job["kind"] == "prop" else []),
                       "used_by_shots": job.get("used_by") if job["kind"] == "clip" else None,
                       "director_version": self.exp["version"],
                       **({"text_overlay": job["text_overlay"]} if job.get("text_overlay") else {})}
        video_size = tuple(job["video_size"]) if job.get("video_size") else None
        if job["generator"] == "procedural":
            from src.imagegen import imgutil
            t0 = time.perf_counter()
            tmp = paths.TEMP / f"proc_{slot.replace(':', '_')}.png"
            pr = job["procedural"]
            imgutil.solid(tmp, job["width"], job["height"], pr.get("color", "#000000"),
                          text=None if pr["kind"] != "title_card" else "")
            meta = {**meta_common, "model": "procedural", "model_version": "0.4.0", "workflow": f"procedural:{pr['kind']}",
                    "workflow_hash": None, "precision": None, "references": [], "generation_seconds": round(time.perf_counter() - t0, 3),
                    "resolution": [job["width"], job["height"]], "procedural": pr}
            rec = self.store.add_image(slot, src_path=tmp, meta=meta, video_size=video_size)
            tmp.unlink()
            return rec, {"total": meta["generation_seconds"]}
        refs, why = self.refs_for(job)
        if refs is None:
            raise BlockingIOError(why)
        self.ensure_server()
        gen = job["generator"]
        g = M.GENERATORS[gen]
        names = []
        for r, im in refs:
            up = self.client.upload_image(str(self.store.abs(im["path"])), name=f"{im['id']}.png")
            names.append(up)
        graph = W.build(gen, prompt, job["width"], job["height"], seed, refs=names,
                        prefix=f"vclipmk/{self.store.data['project_id']}/{slot.replace(':', '_')}_{uuid.uuid4().hex[:8]}")
        graph, notes = W.adapt(graph, self.client.object_info())
        missing = self.client.missing_nodes(graph)
        if missing:
            raise ComfyError(f"Brak węzłów ComfyUI: {missing}")
        swap = self.current_gen is not None and self.current_gen != gen
        self.current_gen = gen
        e0 = self.tel.energy_mj() if self.tel else None
        t0 = time.time()
        last = [0.0]

        def prog(p):
            if p.get("max"):
                emit("step", slot=slot, value=p["value"], max=p["max"])

        def prev(data):
            if time.time() - last[0] > 0.3:
                last[0] = time.time()
                self.preview_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.preview_path.with_suffix(".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, self.preview_path)
                emit("preview", slot=slot, path=str(self.preview_path))

        pid, hist, timings = self.client.run(graph, on_progress=prog, on_preview=prev,
                                             cancel=lambda: self.control.poll() == "cancel")
        t1 = time.time()
        e1 = self.tel.energy_mj() if self.tel else None
        imgs = self.client.output_images(hist)
        if not imgs:
            raise ComfyError("ComfyUI nie zwrócił obrazu")
        im0 = imgs[0]
        tw = self.tel.window(t0, t1) if self.tel else {}
        meta = {**meta_common, "model": g["label"], "model_version": {k: M.file_name(v) for k, v in g["files"].items()},
                "model_repo": g["model_repo"], "license": g["license"], "generator": gen,
                "workflow": g["workflow"], "official_template": g["official_template"],
                "workflow_hash": W.template_hash(graph), "graph_hash": W.graph_hash(graph), "workflow_adapt_notes": notes,
                "precision": g["precision"], "resolution": [job["width"], job["height"]],
                "references": [{"slot": r, "image": im["id"], "sha256": im["sha256"],
                                **({"provisional": True} if r in getattr(self, "_provisional", []) else {})} for r, im in refs],
                "generation_seconds": round(timings["total"], 3), "queue_wait_seconds": round(timings["queue_wait"], 3),
                "model_swap_before": swap, "comfyui_version": comfy_version(), "prompt_id": pid,
                "energy_j": round((e1 - e0) / 1000.0, 1) if (e0 is not None and e1 is not None) else None, "telemetry": tw}
        rec = self.store.add_image(slot, png_bytes=im0["bytes"], meta=meta, choose=False,
                                   video_size=video_size)
        try:  # ComfyUI's copy in cache/comfyui/output is redundant once stored in the project
            out = paths.CACHE / "comfyui" / "output" / im0.get("subfolder", "") / im0["filename"]
            if paths.is_inside(out) and out.exists():
                out.unlink()
        except OSError:
            pass
        return rec, timings

    # ----------------------------------------------------------- QC
    def qc(self, rec, job):
        if self.opt.get("qc") is False:
            return None
        if not hasattr(self, "_qc"):
            from src.imagegen.qc import QC
            self._qc = QC(use_embeddings=self.opt.get("qc_embeddings", True))
        refs = []
        for r in rec.get("references") or []:
            im = self.store.data["images"].get(r["image"])
            if im:
                refs.append((r["slot"], str(self.store.abs(im["path"]))))
        if job["kind"] == "clip" and not refs:  # t2i keyframe: compare with the masters of its world anyway
            for cid in job.get("character_ids") or []:
                p = self.store.chosen_path(f"char:{cid}:master")
                if p:
                    refs.append((f"char:{cid}:master", str(p)))
            if job.get("location_id"):
                p = self.store.chosen_path(f"loc:{job['location_id']}:master")
                if p:
                    refs.append((f"loc:{job['location_id']}:master", str(p)))
        t0 = time.perf_counter()
        try:
            q = self._qc.check(str(self.store.abs(rec["path"])), {**job, "prompt": rec.get("prompt")}, refs)
        except Exception as e:  # noqa: BLE001
            q = {"pass": True, "error": repr(e)[:300], "notes_pl": ["QC niedostępne"], "score": 0.5}
        q["seconds"] = round(time.perf_counter() - t0, 2)
        self.store.update_image(rec["id"], qc=q)
        return q

    # ----------------------------------------------------------- run
    def run(self, slots=None, retry_failed=False, force=False):
        self.load_queue()
        todo = self.select(slots, retry_failed, force)
        self.q["run"] = {"state": "running", "pid": os.getpid(), "started_at": now(), "mode": self.mode, "todo": todo}
        self.save_queue()
        emit("start", total=len(todo), mode=self.mode, director_version=self.exp["version"])
        done, failed, blocked = [], [], []
        t_run = time.perf_counter()
        remaining = list(todo)
        i = -1
        try:
            while True:
                remaining += self._appended(remaining, todo)  # 1.0.3: rejected images handed over while running
                if not remaining:
                    break
                remaining = self._sorted(remaining)
                slot = remaining.pop(0)
                i += 1
                c = self.control.poll()
                while c == "pause":
                    self.q["run"]["state"] = "paused"
                    self.save_queue()
                    emit("paused")
                    while self.control.poll() == "pause":
                        time.sleep(0.5)
                    c = self.control.cmd
                    if c == "resume":
                        self.control.cmd = None
                        self.q["run"]["state"] = "running"
                        self.save_queue()
                        emit("resumed")
                if c == "cancel":
                    raise Interrupted("Anulowano")
                job = self.q["jobs"][slot]
                n_var = self.opt["variants_master"] if (job["view"] == "master" and not slots) else 1
                if slots and self.opt.get("variants"):
                    n_var = int(self.opt["variants"])
                self._eta(i, len(todo), job)
                ok = self._one(job, n_var)
                (done if ok == "ok" else blocked if ok == "blocked" else failed).append(slot)
        except ServerStartError as e:
            self.q["run"]["state"] = "failed"
            self.q["run"]["error"] = str(e)
            emit("fatal", message=f"ComfyUI nie wystartował: {e}")
            for k in todo:
                if self.q["jobs"][k]["status"] == "running":
                    self.q["jobs"][k]["status"] = "pending"
                    self.store.set_status(k, self._prev_status(k))
        except Interrupted:
            self.q["run"]["state"] = "cancelled"
            emit("cancelled", done=len(done))
            for k in todo:
                if self.q["jobs"][k]["status"] == "running":
                    self.q["jobs"][k]["status"] = "pending"
                    self.store.set_status(k, self._prev_status(k))
        finally:
            res = self.stop_server()
            self.q["run"].update({"finished_at": now(), "seconds": round(time.perf_counter() - t_run, 1), "done": done,
                                  "failed": failed, "blocked": blocked, "vram_release": res})
            if self.q["run"]["state"] == "running":
                self.q["run"]["state"] = "finished"
            self.save_queue()
        emit("finished", done=len(done), failed=len(failed), blocked=len(blocked), seconds=self.q["run"]["seconds"])
        return self.q["run"]

    def _appended(self, remaining, todo):
        """1.0.3: slots posted to the inbox (``image_queue.append.json``) by the GUI while this worker runs —
        an image rejected during generation is regenerated by *this* worker, never by a second one."""
        from src.production import regen as REGEN
        new = []
        for k in REGEN.take(self.store.root, "image"):
            if k not in self.q["jobs"] or k in remaining or k in new:
                continue
            s = self.store.slot(k) or {}
            self.store.reload()
            s = self.store.slot(k) or s
            if s.get("locked") or s.get("accepted"):
                emit("skip", slot=k, reason_pl="zaakceptowany lub zablokowany — nie regeneruję")
                continue
            new.append(k)
        if new:
            todo.extend(new)
            emit("queue", total=len(todo), appended=new, label_pl=f"Dodano do kolejki: {', '.join(new)}")
        return new

    def _sorted(self, slots):
        """Dependency stage first, then the user's priority (image_queue.priorities.json,
        editable while running), then grouping by generator."""
        pf = self.store.root / "image_queue.priorities.json"
        try:
            pri = json.loads(pf.read_text(encoding="utf-8")) if pf.exists() else {}
        except ValueError:
            pri = {}
        for k in slots:
            self.q["jobs"][k]["priority"] = int(pri.get(k, self.q["jobs"][k].get("priority", 0)))
        order = {g: n for n, g in enumerate([M.DEFAULT_T2I, "procedural", M.DEFAULT_EDIT])}
        return sorted(slots, key=lambda k: (self.q["jobs"][k]["stage"], -self.q["jobs"][k]["priority"],
                                            0 if self.q["jobs"][k]["generator"] == self.current_gen else 1,
                                            order.get(self.q["jobs"][k]["generator"], 5), k))

    def _prev_status(self, slot):
        """Status to restore when a job stops without a new image (blocked, cancelled, server error)."""
        if not self.store.chosen_image(slot):
            return "missing"
        prev = getattr(self, "_prev", {}).get(slot)
        if prev:
            return prev
        s = self.store.slot(slot) or {}
        return "accepted" if s.get("accepted") else "generated"

    def _eta(self, i, n, job):
        all_d = [d for v in self.durations.values() for d in v]
        avg = sum(all_d) / len(all_d) if all_d else None
        emit("job", index=i, total=n, slot=job["slot"], generator=job["generator"], label_pl=job.get("label_pl"),
             average_seconds=round(avg, 2) if avg else None, eta_seconds=round(avg * (n - i), 1) if avg else None,
             telemetry=self.tel.sample() if self.tel else None)

    def _one(self, job, n_var):
        slot = job["slot"]
        job["status"] = "running"
        prev = (self.store.slot(slot) or {}).get("status")
        self._prev[slot] = prev if prev not in ("generating", "queued") else None
        self.store.set_status(slot, "generating")
        self.save_queue()
        recs = []
        tries = 0
        err = None
        while len(recs) < n_var and tries < n_var + self.opt["max_retries"]:
            tries += 1
            job["attempts"] += 1
            try:
                rec, tm = self.generate(job, job["attempts"])
            except BlockingIOError as e:
                job["status"], job["last_error"] = "blocked", str(e)
                self.store.set_status(slot, self._prev_status(slot), blocked_pl=str(e))
                self.save_queue()
                emit("blocked", slot=slot, reason_pl=str(e))
                return "blocked"
            except (Interrupted, ServerStartError):
                raise
            except Exception as e:  # noqa: BLE001
                err = f"{e}"[:500]
                emit("error", slot=slot, message=err, details=getattr(e, "details", None) and str(e.details)[:800],
                     trace=traceback.format_exc()[-1500:])
                if isinstance(e, (ConnectionError, OSError)) and self.server is not None and self.server.proc and \
                        self.server.proc.poll() is not None:
                    self.server = self.client = None  # crashed server: restart on next attempt
                continue
            self.durations.setdefault(job["generator"], []).append(tm["total"])
            q = self.qc(rec, job)
            emit("image", slot=slot, image=rec["id"], path=str(self.store.abs(rec["path"])), seconds=round(tm["total"], 2),
                 qc_pass=None if q is None else q["pass"], qc_score=None if q is None else q.get("score"),
                 qc_notes=None if q is None else q.get("notes_pl"), energy_j=rec.get("energy_j"))
            if q is None or q["pass"]:
                recs.append(rec)
            elif self.mode == "manual":
                recs.append(rec)  # the user decides; QC notes are shown
        if not recs:
            job["status"], job["last_error"] = "failed", err or "kontrola jakości odrzuciła wszystkie próby"
            self.store.set_status(slot, "failed", error=job["last_error"])
            self.save_queue()
            return "failed"
        s = self.store.slot(slot)
        if len(recs) > 1 and not s.get("accepted") and not s.get("locked"):
            best = max(recs, key=lambda r: ((self.store.data["images"][r["id"]].get("qc") or {}).get("score") or 0))
            self.store.choose(slot, best["id"], reason="automatycznie: najwyższy wynik QC" if self.mode == "auto"
                              else "wstępnie: najwyższy wynik QC (do akceptacji)")
        elif not s.get("accepted") and not s.get("locked"):
            self.store.choose(slot, recs[-1]["id"], reason="nowa wersja")
        if self.mode == "auto" and not s.get("locked"):
            self.store.set_status(slot, "generated")
        with self.store.transaction():  # 1.0.4: a block reason of an earlier run must not stay on a generated image
            sl = self.store.slot(slot)
            if sl:
                sl.pop("blocked_pl", None)
                if sl.get("status") != "stale":  # the new version was made from the current prompt and references
                    sl.pop("stale_reason_pl", None)
        job["status"] = "done"
        job["last_error"] = None
        self.save_queue()
        return "ok"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--version")
    ap.add_argument("--mode", default="manual", choices=["auto", "manual"])
    ap.add_argument("--slots")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--variants", type=int)
    ap.add_argument("--keep-server", action="store_true")
    ap.add_argument("--end-frames", action="store_true")
    ap.add_argument("--t2i", default=M.DEFAULT_T2I)
    ap.add_argument("--edit", default=M.DEFAULT_EDIT)
    ap.add_argument("--no-qc-embeddings", action="store_true")
    ap.add_argument("--port", type=int, default=8189)
    ap.add_argument("--parent-pipe", action="store_true", help="stdin closed = parent (GUI) gone → cancel")
    a = ap.parse_args(argv)
    Control.PARENT_PIPE = a.parent_pipe
    opts = {"plan": {"t2i": a.t2i, "edit": a.edit, "end_frames": a.end_frames}, "qc_embeddings": not a.no_qc_embeddings}
    if a.variants:
        opts["variants"] = a.variants
        opts["variants_master"] = a.variants
    try:
        r = Runner(paths.ensure_inside(Path(a.project).resolve(), "projekt"), a.version, a.mode, opts, a.keep_server, a.port)
        res = r.run(slots=a.slots.split(",") if a.slots else None, retry_failed=a.retry_failed, force=a.force)
    except Exception as e:  # noqa: BLE001
        emit("fatal", message=str(e)[:800], trace=traceback.format_exc()[-2000:])
        return 2
    if res.get("state") == "failed":
        return 2
    return 0 if not res.get("failed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
