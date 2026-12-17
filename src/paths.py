"""Central path configuration and write guard for VClipMk (P3.0).

Every piece of VClipMk data — models, caches, environments, temporary files,
logs, reports, datasets and project results — lives under ``ROOT``
(``J:\\VClipMk``). Nothing may be written to C: or to the user's profile.

``bootstrap()`` runs on ``import src`` (see ``src/__init__.py``), so the GUI,
every worker process and every script get:

* the cache / temp / model environment variables below, pointing into ROOT
  (child processes inherit them; WSL2 gets the Linux equivalents);
* a root check — VClipMk refuses to run from any other location;
* a Python audit hook that aborts any write (open for writing, mkdir,
  rename, replace, remove, copy, rmtree …) outside ROOT with
  ``ProjectWriteViolation`` and records it in ``logs/write_guard.log``.

The audit hook sees Python-level file operations. Native code (CUDA driver,
Qt, WSL) is redirected through the environment variables and is verified
separately (scripts/monitor_c_writes.py).

1.0.18: the LLM runs on the user's shared Ollama server; its model store
(OLLAMA_MODELS, e.g. H:\\Dysk512\\Ollama\\Models) is a user-approved exception
written only by the Ollama server. VClipMk itself may write there only inside
``shared_store_writes`` (explicit, confirmed model copy).
"""
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = r"J:\VClipMk"
INSTALL_ROOT_FILE = ROOT / "config" / "install_root.txt"  # written by scripts\install_vclipmk.ps1 (P7 §17)


def _expected_root():
    if os.environ.get("VCLIPMK_EXPECTED_ROOT"):
        return Path(os.environ["VCLIPMK_EXPECTED_ROOT"])
    try:
        txt = INSTALL_ROOT_FILE.read_text(encoding="utf-8-sig").strip()
        if txt:
            return Path(txt)
    except OSError:
        pass
    return Path(DEFAULT_ROOT)


EXPECTED_ROOT = _expected_root()

CACHE = ROOT / "cache"
MODELS = ROOT / "models"
ENVIRONMENTS = ROOT / "environments"
TEMP = ROOT / "temp"
LOGS = ROOT / "logs"
REPORTS = ROOT / "reports"
DATASETS = ROOT / "datasets"
PROJECTS = ROOT / "projects"
CLIP_BANK = ROOT / "ClipBank"
CLIP_BANK_INCOMING = CLIP_BANK / "Incoming"
# 1.0.18: Ollama runs as the user's shared installation (server 127.0.0.1:11434, its own OLLAMA_MODELS, e.g. H:);
# VClipMk no longer forces OLLAMA_MODELS. The private store of <= 1.0.17 stays read-only on J: until the user decides.
OLLAMA_MODELS_LEGACY = MODELS / "ollama"
OLLAMA_HOME = CACHE / "ollama_home"  # USERPROFILE/HOME of the former dedicated ollama serve (<= 1.0.17)
WSL_ROOT = "/mnt/" + ROOT.drive[:1].lower() + ROOT.as_posix()[2:] if ROOT.drive else ROOT.as_posix()


def _env_map(root, sep):
    def j(*p):
        return sep.join((root,) + p)
    return {
        "HF_HOME": j("cache", "huggingface"),
        "HF_HUB_CACHE": j("cache", "huggingface", "hub"),
        "HUGGINGFACE_HUB_CACHE": j("cache", "huggingface", "hub"),
        "TRANSFORMERS_CACHE": j("cache", "huggingface", "transformers"),
        "HF_MODULES_CACHE": j("cache", "huggingface", "modules"),
        "HF_XET_CACHE": j("cache", "huggingface", "xet"),
        "HF_DATASETS_CACHE": j("cache", "datasets"),
        "TORCH_HOME": j("cache", "torch"),
        "PYTORCH_KERNEL_CACHE_PATH": j("cache", "torch", "kernels"),
        "PIP_CACHE_DIR": j("cache", "pip"),
        "CONDA_PKGS_DIRS": j("cache", "conda"),
        "CONDA_ENVS_PATH": j("environments"),
        "TEMP": j("temp"),
        "TMP": j("temp"),
        "TMPDIR": j("temp"),
        "XDG_CACHE_HOME": j("cache"),
        "CUDA_CACHE_PATH": j("cache", "cuda"),
        "TRITON_CACHE_DIR": j("cache", "triton"),
        "TORCHINDUCTOR_CACHE_DIR": j("cache", "torchinductor"),
        "TORCH_EXTENSIONS_DIR": j("cache", "torch_extensions"),
        "PYTHONPYCACHEPREFIX": j("cache", "pycache"),
        "MPLCONFIGDIR": j("cache", "matplotlib"),
        "NUMBA_CACHE_DIR": j("cache", "numba"),
        "NLTK_DATA": j("cache", "nltk_data"),
        "LIBROSA_DATA_DIR": j("cache", "librosa_data"),
        "PYANNOTE_CACHE": j("cache", "pyannote"),
    }


# Windows processes (GUI, workers, setup scripts).
ENV = _env_map(str(ROOT), os.sep)
_FLAG_VARS = {
    "PIP_REQUIRE_VIRTUALENV": "1",
    "PIP_NO_INPUT": "1",
    # Qt preview must not initialize hardware backends that write native caches on C:.
    "QT_FFMPEG_DECODING_HW_DEVICE_TYPES": ",",
    "QT_FFMPEG_ENCODING_HW_DEVICE_TYPES": ",",
    "QT_DISABLE_HW_TEXTURES_CONVERSION": "1",
}
ENV.update(_FLAG_VARS)
# WSL2 processes (SongFormer): Linux paths; OS-specific caches live under cache/wsl.
WSL_ENV = _env_map(WSL_ROOT, "/")
WSL_ENV.update({
    "VCLIPMK_WSL_ROOT": WSL_ROOT,
    "XDG_CACHE_HOME": f"{WSL_ROOT}/cache/wsl/xdg",
    "XDG_CONFIG_HOME": f"{WSL_ROOT}/cache/wsl/config",
    "CUDA_CACHE_PATH": f"{WSL_ROOT}/cache/wsl/cuda",
    "PYTORCH_KERNEL_CACHE_PATH": f"{WSL_ROOT}/cache/wsl/torch_kernels",
    "PIP_CACHE_DIR": f"{WSL_ROOT}/cache/wsl/pip",
    "PYTHONPYCACHEPREFIX": f"{WSL_ROOT}/cache/wsl/pycache",
    "MPLCONFIGDIR": f"{WSL_ROOT}/cache/wsl/matplotlib",
    "NUMBA_CACHE_DIR": f"{WSL_ROOT}/cache/wsl/numba",
    "TRITON_CACHE_DIR": f"{WSL_ROOT}/cache/wsl/triton",
    "TORCHINDUCTOR_CACHE_DIR": f"{WSL_ROOT}/cache/wsl/torchinductor",
    "TORCH_EXTENSIONS_DIR": f"{WSL_ROOT}/cache/wsl/torch_extensions",
    "PIP_REQUIRE_VIRTUALENV": "1",
})
_WSL_DIRS = sorted({v for v in WSL_ENV.values() if v.startswith(WSL_ROOT)})


class ProjectWriteViolation(PermissionError):
    """A VClipMk process tried to write project data outside ROOT."""


def _norm(p):
    return os.path.normcase(os.path.abspath(os.fsdecode(os.fspath(p))))


_ALLOWED_DEVICES = ("\\\\.\\", "\\\\?\\pipe\\", "/dev/")


def is_inside(path, root=ROOT):
    p = _norm(path)
    r = _norm(root).rstrip("\\/")
    return p == r or p.startswith(r + os.sep)


def ensure_inside(path, what="zapis"):
    """Raise ProjectWriteViolation unless ``path`` is inside ROOT. Returns Path."""
    if not is_inside(path):
        _record("ensure_inside", path, what)
        raise ProjectWriteViolation(
            f"VClipMk: {what} poza {ROOT} jest zablokowany: {path}. Wszystkie dane projektu muszą być na {ROOT}.")
    return Path(path)


def check_root():
    if os.environ.get("VCLIPMK_ALLOW_OTHER_ROOT") != "1" and _norm(ROOT) != _norm(EXPECTED_ROOT):
        raise ProjectWriteViolation(f"VClipMk musi działać z {EXPECTED_ROOT}, a uruchomiono go z {ROOT}.")
    sysdrive = os.environ.get("SystemDrive", "C:").lower()
    if os.name == "nt" and str(ROOT).lower().startswith(sysdrive):
        raise ProjectWriteViolation(f"VClipMk nie może działać z dysku systemowego ({ROOT}).")


def verify_env(env=None):
    """Return a list of problems: redirect variables missing or pointing outside ROOT."""
    env = os.environ if env is None else env
    bad = []
    for k, want in ENV.items():
        v = env.get(k)
        if k in _FLAG_VARS:
            if v != want:
                bad.append(f"{k}={v!r} (wymagane {want})")
        elif not v or not is_inside(v):
            bad.append(f"{k}={v!r}")
    return bad


def require_env(env=None, context="proces"):
    bad = verify_env(env)
    if bad:
        _record("require_env", context, "; ".join(bad))
        raise ProjectWriteViolation(f"VClipMk: {context} — zmienne zapisu poza {ROOT}: " + ", ".join(bad))


def child_env(extra=None):
    """Environment for a VClipMk child process (verified before launch)."""
    env = {**os.environ, **ENV, "PYTHONIOENCODING": "utf-8", "VCLIPMK_WRITE_GUARD": guard_mode()}
    if extra:
        env.update(extra)
        for k in ("USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA"):
            if k in extra:
                ensure_inside(extra[k], f"katalog {k} procesu potomnego")
    require_env(env, "proces potomny")
    return env




def wsl_exports():
    """``export …; mkdir -p …;`` prefix for bash commands run in WSL2 for VClipMk."""
    import shlex
    dirs = " ".join(shlex.quote(d) for d in _WSL_DIRS)
    exports = " ".join(f"{k}={shlex.quote(v)}" for k, v in WSL_ENV.items())
    return f"export {exports}; mkdir -p {dirs}; "


_ACTIVE_PROJECT = {}  # P7: audio path -> explicitly opened project folder (duplicates, renamed projects)


def set_active_project(audio_path, folder):
    """Make every engine of this process use ``folder`` for ``audio_path`` (P7 project manager)."""
    f = ensure_inside(Path(folder), "folder projektu")
    _ACTIVE_PROJECT.clear()
    _ACTIVE_PROJECT[_norm(audio_path)] = f
    return f


def project_dir(audio_path, sha256=None, active=True):
    """Result folder of one audio file: projects/<stem>_<sha8> (inside ROOT); the active project of that audio
    (a duplicate / a second project of the same song) when one is set, unless ``active=False``."""
    if active and _ACTIVE_PROJECT and _norm(audio_path) in _ACTIVE_PROJECT:
        return _ACTIVE_PROJECT[_norm(audio_path)]
    if sha256 is None:
        sha256 = sha256_file(audio_path)
    stem = "".join(c if c.isalnum() or c in "-_ ." else "_" for c in Path(audio_path).stem).strip(" .") or "audio"
    return PROJECTS / f"{stem[:60]}_{sha256[:8]}"


_SHA = {}


def sha256_file(path):
    import hashlib
    st = os.stat(path)
    key = (_norm(path), st.st_size, st.st_mtime_ns)
    if key not in _SHA:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        _SHA[key] = h.hexdigest()
    return _SHA[key]


def legacy_analysis_dir(audio_path):
    """Location used up to 0.2.0, next to the audio file (read-only fallback)."""
    p = Path(audio_path)
    return p.parent / (p.stem + "_analysis")


# ------------------------------------------------------------------ write guard
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_PATH_EVENTS = {
    "os.mkdir": (0,), "os.remove": (0,), "os.rmdir": (0,), "os.truncate": (0,), "shutil.rmtree": (0,),
    "os.rename": (0, 1), "os.replace": (0, 1), "shutil.move": (0, 1),
    "shutil.copyfile": (1,), "shutil.copytree": (1,), "os.symlink": (1,), "os.link": (1,),
}
_state = threading.local()
_installed = False
_shared = threading.local()  # 1.0.18: scoped write exception for the shared Ollama store (see shared_store_writes)
_MODE = "enforce"


def guard_mode():
    return _MODE


def _allowed(path):
    if path is None or isinstance(path, int):
        return True
    try:
        s = os.fsdecode(os.fspath(path))
    except TypeError:
        return True
    low = s.lower()
    if low in ("nul", "con", "/dev/null") or low.startswith(_ALLOWED_DEVICES):
        return True
    if is_inside(s):
        return True
    for root in getattr(_shared, "roots", ()):
        if is_inside(s, root):
            _record("shared_store_exception", s, "zapis dozwolony: wspólny magazyn Ollama (wyjątek 1.0.18)")
            return True
    return False


class shared_store_writes:
    """1.0.18: allow writes into the user-approved shared Ollama model store (OLLAMA_MODELS, e.g.
    ``H:\\Dysk512\\Ollama\\Models``) for the current thread only, inside this ``with`` block.

    It is not a global relaxation: other threads, other paths and code outside the block stay guarded. Used only by
    the explicit, confirmed model copy of ``scripts/ollama_shared_store.py --execute``; never by the GUI or the
    production pipeline. The store must exist, must not be a drive root and must not be on the system drive.
    Every allowed write is logged in logs/write_guard.log as ``shared_store_exception``."""

    def __init__(self, root):
        r = Path(os.fsdecode(os.fspath(root)))
        sysdrive = (os.environ.get("SystemDrive") or "C:").lower()
        if not r.is_absolute() or r.parent == r or str(r).lower().startswith(sysdrive) or not r.is_dir():
            raise ProjectWriteViolation(f"VClipMk: wyjątek zapisu dla magazynu Ollama odrzucony: {root}")
        self.root = str(r)

    def __enter__(self):
        _shared.roots = tuple(getattr(_shared, "roots", ())) + (self.root,)
        _record("shared_store_exception", self.root, "początek")
        return self

    def __exit__(self, *exc):
        roots = list(getattr(_shared, "roots", ()))
        if self.root in roots:
            roots.remove(self.root)
        _shared.roots = tuple(roots)
        _record("shared_store_exception", self.root, "koniec")
        return False


def _record(event, path, detail=""):
    if getattr(_state, "busy", False):
        return
    _state.busy = True
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with open(LOGS / "write_guard.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\tpid={os.getpid()}\t{_MODE}\t{event}\t{path}\t{detail}\t{sys.argv[:2]}\n")
    except Exception:
        pass
    finally:
        _state.busy = False


def _hook(event, args):
    if getattr(_state, "busy", False):
        return
    if event == "open":
        path, mode, flags = (tuple(args) + (None, None, None))[:3]
        writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or \
                  (mode is None and isinstance(flags, int) and bool(flags & _WRITE_FLAGS))
        if not writing:
            return
        targets = (path,)
    elif event in _PATH_EVENTS:
        targets = tuple(args[i] for i in _PATH_EVENTS[event] if i < len(args))
    else:
        return
    for t in targets:
        if not _allowed(t):
            _record(event, t)
            if _MODE == "enforce":
                raise ProjectWriteViolation(
                    f"VClipMk: zapis poza {ROOT} zablokowany ({event}: {t}). Dane projektu muszą być na {ROOT}.")


def install_guard(mode=None):
    """Install the audit hook once per process (audit hooks cannot be removed)."""
    global _installed, _MODE
    _MODE = mode or os.environ.get("VCLIPMK_WRITE_GUARD", "enforce")
    if _MODE not in ("enforce", "audit"):
        _MODE = "enforce"
    if not _installed:
        sys.addaudithook(_hook)
        _installed = True


def apply_env():
    for key, value in ENV.items():
        os.environ[key] = value
        if key not in _FLAG_VARS:
            Path(value).mkdir(parents=True, exist_ok=True)
    for d in (TEMP, LOGS, PROJECTS):
        d.mkdir(parents=True, exist_ok=True)
    import tempfile
    tempfile.tempdir = str(TEMP)
    sys.pycache_prefix = ENV["PYTHONPYCACHEPREFIX"]


def bootstrap():
    check_root()
    apply_env()
    install_guard()


def main(argv=None):
    """python -m src.paths --check | --print-env | --print-wsl-env
    (used by VClipMk.bat and the setup scripts: one source of truth for paths)."""
    argv = sys.argv[1:] if argv is None else argv
    if "--print-env" in argv:
        for k, v in ENV.items():
            print(f"{k}={v}")
        return 0
    if "--print-wsl-env" in argv:
        print(wsl_exports())
        return 0
    try:
        check_root()
        bad = verify_env()
    except ProjectWriteViolation as e:
        print(e)
        return 2
    if bad:
        print("BŁĄD: zmienne zapisu poza projektem: " + ", ".join(bad))
        return 3
    print(f"OK: {ROOT}; {len(ENV)} zmiennych wskazuje na projekt; strażnik zapisu: {guard_mode()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
