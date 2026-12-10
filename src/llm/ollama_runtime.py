"""Dedicated Ollama server for VClipMk.

VClipMk starts its own ``ollama serve`` on a private port with
OLLAMA_MODELS on J:, so model files stay on J: and the user's global Ollama
configuration is not touched. The server is stopped after use, which also
releases the GPU memory held by its runner process.
"""
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import psutil

from src import paths

ROOT = paths.ROOT
MODEL = "qwen3.5:9b-q4_K_M"
PORT = int(os.environ.get("VCLIPMK_OLLAMA_PORT", "11435"))
MODELS_DIR = paths.OLLAMA_MODELS
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_ollama():
    for candidate in (os.environ.get("VCLIPMK_OLLAMA"), shutil.which("ollama"),
                      r"H:\Ollama\ollama.exe", str(Path.home() / "AppData/Local/Programs/Ollama/ollama.exe")):
        if candidate and Path(candidate).exists():
            return candidate
    return None


class OllamaRuntime:
    def __init__(self, port=PORT, model=MODEL):
        self.port = port
        self.model = model
        self.base = f"http://127.0.0.1:{port}"
        self.proc = None
        self.started_here = False

    def _req(self, path, payload=None, timeout=600):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     headers={"Content-Type": "application/json"} if data else {})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def alive(self):
        try:
            return self._req("/api/version", timeout=2).get("version")
        except Exception:
            return None

    def start(self, timeout=60):
        if self.alive():
            return {"started_here": False, "version": self.alive()}
        exe = find_ollama()
        if not exe:
            raise RuntimeError("Nie znaleziono ollama.exe (ustaw VCLIPMK_OLLAMA albo dodaj Ollama do PATH).")
        paths.ensure_inside(MODELS_DIR, "modele Ollama")
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        # P3.0: models, keys and the server's ~/.ollama cache on J: (USERPROFILE/HOME of this process only)
        env = paths.ollama_env(f"127.0.0.1:{self.port}")
        from src.process_utils import silent_popen
        log = open(ROOT / "logs" / "ollama_server.log", "a", encoding="utf-8", errors="replace")
        self.proc = silent_popen([exe, "serve"], env=env, stdout=log, stderr=log, log_module="ollama", log_cmd=True, log_level="INFO")
        self.started_here = True
        t = time.perf_counter()
        while time.perf_counter() - t < timeout:
            v = self.alive()
            if v:
                return {"started_here": True, "version": v, "pid": self.proc.pid, "models_dir": str(MODELS_DIR)}
            time.sleep(0.3)
        raise RuntimeError("Serwer Ollama nie odpowiedział w czasie 60 s.")

    def show(self):
        try:
            return self._req("/api/show", {"model": self.model}, timeout=30)
        except urllib.error.HTTPError:
            return None

    def pull(self, progress=None):
        # P3.0: pull only through the server VClipMk started with OLLAMA_MODELS on J:
        if not self.started_here:
            raise paths.ProjectWriteViolation(
                f"Pobieranie modelu przez serwer Ollama, którego VClipMk nie uruchomił (port {self.port}), jest zablokowane: "
                "nie można potwierdzić, że zapisze model na J:.")
        paths.ensure_inside(MODELS_DIR, "pobieranie modelu Ollama")
        req = urllib.request.Request(self.base + "/api/pull", data=json.dumps({"model": self.model, "stream": True}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3600) as r:
            for line in r:
                ev = json.loads(line.decode("utf-8"))
                if progress:
                    progress(ev)
                if ev.get("error"):
                    raise RuntimeError(ev["error"])

    def chat(self, messages, schema=None, temperature=0.3, num_ctx=8192, num_predict=2048, cancelled=None):
        payload = {"model": self.model, "messages": messages, "stream": False, "think": False,
                   "keep_alive": "10m", "options": {"temperature": temperature, "num_ctx": num_ctx,
                                                     "num_predict": num_predict, "seed": 7}}
        if schema:
            payload["format"] = schema
        t = time.perf_counter()
        if cancelled is None:
            r = self._req("/api/chat", payload, timeout=900)
        else:
            # Run the blocking request in a thread so an in-flight generation
            # can be aborted: stopping the server kills the runner process.
            import threading
            box = {}

            def call():
                try:
                    box["r"] = self._req("/api/chat", payload, timeout=900)
                except Exception as e:  # noqa: BLE001
                    box["e"] = e
            th = threading.Thread(target=call, daemon=True)
            th.start()
            while th.is_alive():
                if cancelled():
                    self.stop()
                    th.join(timeout=10)
                    raise InterruptedError("Analiza anulowana (Qwen przerwany w trakcie generowania).")
                th.join(timeout=0.1)
            if "e" in box:
                raise box["e"]
            r = box["r"]
        r["_wall_seconds"] = time.perf_counter() - t
        return r

    def loaded(self):
        try:
            return self._req("/api/ps", timeout=5).get("models", [])
        except Exception:
            return []

    def unload(self, timeout=30):
        try:
            self._req("/api/generate", {"model": self.model, "keep_alive": 0}, timeout=60)
        except Exception:
            pass
        t = time.perf_counter()
        while time.perf_counter() - t < timeout:
            if not self.loaded():
                return True
            time.sleep(0.25)
        return False

    def stop(self):
        """Stop the server if VClipMk started it (kills runner children too)."""
        if not (self.started_here and self.proc):
            return []
        pids = []
        try:
            parent = psutil.Process(self.proc.pid)
            procs = parent.children(recursive=True) + [parent]
            pids = [p.pid for p in procs]
            for p in procs:
                try:
                    p.kill()
                except psutil.NoSuchProcess:
                    pass
            psutil.wait_procs(procs, timeout=10)
        except psutil.NoSuchProcess:
            pass
        self.proc = None
        self.last_stopped = pids
        return pids

    def runner_pids(self):
        if not (self.proc and self.started_here):
            return []
        try:
            return [p.pid for p in psutil.Process(self.proc.pid).children(recursive=True)]
        except psutil.NoSuchProcess:
            return []
