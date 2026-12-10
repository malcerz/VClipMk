"""ComfyUI process management (P4): start, health check, stop, VRAM release.

The server is a child process of VClipMk, bound to 127.0.0.1 only, with every
directory (models, input, output, temp, user, home) inside J:\\VClipMk and the
VClipMk write guard installed (comfy_boot.py). It is started on demand and
stopped (or asked to unload models) when a generation batch ends, so it never
holds VRAM together with the Qwen text model of the Director (P3).
"""
import atexit
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from src import paths

COMFY_DIR = paths.ROOT / "engines" / "ComfyUI"
COMFY_PY = paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe"
DATA = paths.CACHE / "comfyui"
HOME = DATA / "home"
PORT = 8189
HOST = "127.0.0.1"


def installed():
    return COMFY_PY.exists() and (COMFY_DIR / "main.py").exists()


def comfy_version():
    try:
        return (COMFY_DIR / "comfyui_version.py").read_text(encoding="utf-8").split("=")[-1].strip().strip("'\"")
    except OSError:
        return None


def extra_model_paths():
    p = DATA / "extra_model_paths.yaml"
    base = (paths.MODELS / "comfyui").as_posix()
    text = ("vclipmk:\n"
            f"  base_path: {base}\n"
            "  is_default: true\n"
            "  diffusion_models: |\n    diffusion_models\n    unet\n"
            "  text_encoders: |\n    text_encoders\n    clip\n"
            "  vae: vae\n  loras: loras\n  latent_upscale_models: latent_upscale_models\n"
            "  upscale_models: upscale_models\n  frame_interpolation: frame_interpolation\n")
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists() or p.read_text(encoding="utf-8") != text:
        p.write_text(text, encoding="utf-8")
    return p


def env():
    """Child environment: VClipMk redirects + a home/app-data inside J:."""
    for d in ("home", "home/AppData/Roaming", "home/AppData/Local", "input", "output", "temp", "user"):
        (DATA / d).mkdir(parents=True, exist_ok=True)
    home = str(HOME)
    e = paths.child_env({"USERPROFILE": home, "HOME": home, "APPDATA": str(HOME / "AppData" / "Roaming"),
                         "LOCALAPPDATA": str(HOME / "AppData" / "Local"), "PYTHONUNBUFFERED": "1",
                         "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"})
    return e


class ComfyServer:
    def __init__(self, port=PORT, extra_args=(), log_path=None):
        self.port = port
        self.base = f"http://{HOST}:{port}"
        self.proc = None
        self.extra_args = list(extra_args)
        self.log_path = paths.ensure_inside(log_path or (paths.LOGS / "comfyui_server.log"), "log ComfyUI")
        self._log = None
        self.started_at = None
        self.ready_seconds = None

    # ----------------------------------------------------------- lifecycle
    def args(self):
        return [str(COMFY_PY), "-m", "src.imagegen.comfy_boot", "--",
                "--listen", HOST, "--port", str(self.port),
                "--extra-model-paths-config", str(extra_model_paths()),
                "--output-directory", str(DATA / "output"), "--input-directory", str(DATA / "input"),
                "--temp-directory", str(DATA / "temp"), "--user-directory", str(DATA / "user"),
                "--disable-auto-launch", "--preview-method", "latent2rgb", "--log-stdout",
                "--database-url", "sqlite:///" + (DATA / "user" / "comfyui.db").as_posix()] + self.extra_args

    def alive(self):
        try:
            with urllib.request.urlopen(self.base + "/system_stats", timeout=2) as r:
                return r.status == 200
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def start(self, timeout=180, cancel=None):
        if not installed():
            raise RuntimeError("ComfyUI nie jest zainstalowany (scripts/setup_comfyui.ps1).")
        if self.alive():
            if self.proc is None:
                raise RuntimeError(f"Port {self.port} jest zajęty przez inny proces — VClipMk używa tylko własnego serwera ComfyUI.")
            return self
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = open(self.log_path, "a", encoding="utf-8", errors="replace")
        self._log.write(f"\n===== start {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(self.args())}\n")
        self._log.flush()
        from src.process_utils import silent_popen
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        self.started_at = time.perf_counter()
        self.proc = silent_popen(self.args(), cwd=str(paths.ROOT), env=env(), stdin=subprocess.DEVNULL, stdout=self._log, stderr=subprocess.STDOUT,
                                 creationflags=flags, log_module="comfyui", log_cmd=True, log_level="INFO")
        atexit.register(self.stop)
        while time.perf_counter() - self.started_at < timeout:
            if self.proc.poll() is not None:
                raise RuntimeError(f"ComfyUI zakończył się kodem {self.proc.returncode} — szczegóły: {self.log_path}")
            if cancel is not None and cancel():
                self.stop()
                raise InterruptedError("Anulowano start ComfyUI.")
            if self.alive():
                self.ready_seconds = round(time.perf_counter() - self.started_at, 2)
                return self
            time.sleep(0.5)
        self.stop()
        raise TimeoutError(f"ComfyUI nie odpowiedział w {timeout} s — {self.log_path}")

    def free(self, unload=True):
        """Ask the server to unload models and free VRAM (POST /free)."""
        data = json.dumps({"unload_models": unload, "free_memory": True}).encode()
        req = urllib.request.Request(self.base + "/free", data=data, headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10).read()
            return True
        except (urllib.error.URLError, OSError):
            return False

    def _kill_tree(self):
        """The venv launcher (Scripts/python.exe) starts the real interpreter as a
        child: terminate the whole tree, otherwise the child keeps the port/VRAM."""
        try:
            import psutil
            procs = [psutil.Process(self.proc.pid)]
            procs += procs[0].children(recursive=True)
        except Exception:  # noqa: BLE001 - psutil missing or process gone
            procs = []
        for p in reversed(procs):
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass
        if not procs:
            self.proc.kill()

    def stop(self, timeout=20):
        if self.proc is not None and self.proc.poll() is None:
            self.free()
            self._kill_tree()
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                pass
        if self.proc is not None:
            try:
                import psutil
                for c in psutil.Process(self.proc.pid).children(recursive=True):
                    c.kill()
            except Exception:  # noqa: BLE001
                pass
        code = None if self.proc is None else self.proc.returncode
        self.proc = None
        try:
            atexit.unregister(self.stop)
        except Exception:  # noqa: BLE001
            pass
        if self._log:
            self._log.write(f"===== stop {time.strftime('%Y-%m-%d %H:%M:%S')} code={code}\n")
            self._log.close()
            self._log = None
        return code

    @property
    def pid(self):
        return None if self.proc is None else self.proc.pid

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
