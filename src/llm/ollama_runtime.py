"""Shared Ollama server for VClipMk (1.0.18).

Up to 1.0.17 VClipMk started its own ``ollama serve`` on port 11435 with
OLLAMA_MODELS on J:. Since 1.0.18 it uses the user's existing Ollama
installation and its server (default ``http://127.0.0.1:11434``):

* the server address is configurable (``config/ollama.json`` on J:, or the
  ``VCLIPMK_OLLAMA_HOST`` variable of the VClipMk process);
* installed models are listed through ``/api/tags``;
* VClipMk never starts, stops or reconfigures that server, never changes the
  global Ollama configuration and never pulls or deletes models;
* the real model store (the user's OLLAMA_MODELS, e.g. ``H:\\Dysk512\\Ollama\\Models``)
  is only detected and reported — it is read by the Ollama server, VClipMk
  itself does not write there (the user-approved exception for the shared
  store is documented in AGENTS.md and RAPORT_1_0_18_OLLAMA_SHARED.md).
"""
import json
import os
import re
import shutil
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from src import paths

ROOT = paths.ROOT
DEFAULT_HOST = "http://127.0.0.1:11434"
LEGACY_HOST = "http://127.0.0.1:11435"      # the private VClipMk server of versions <= 1.0.17 (no longer started)
DEFAULT_MODEL = "qwen3.5:9b-q4_K_M"         # P3 director default (Qwen3.5 9B Q4_K_M)
MODEL = DEFAULT_MODEL                       # backwards-compatible name
CONFIG = ROOT / "config" / "ollama.json"
USED_MODELS = ROOT / "cache" / "ollama_used_models.json"   # models VClipMk loaded (unloaded before image/video work)
QWEN4_35B_A3B = re.compile(r"qwen[-_. ]?4.*35b.*a3b", re.I)


# ------------------------------------------------------------------ configuration (on J:)
def load_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def normalize_host(host):
    host = (host or "").strip().rstrip("/")
    if not host:
        return DEFAULT_HOST
    if "://" not in host:
        host = "http://" + host
    u = urllib.parse.urlsplit(host)
    if not u.hostname:
        raise ValueError(f"Niepoprawny adres serwera Ollama: {host!r}")
    if u.port is None:
        host = f"{u.scheme}://{u.hostname}:11434{u.path}"
    return host.rstrip("/")


def server_url():
    """Address of the Ollama server VClipMk talks to: VCLIPMK_OLLAMA_HOST > config/ollama.json > 127.0.0.1:11434."""
    return normalize_host(os.environ.get("VCLIPMK_OLLAMA_HOST") or load_config().get("host") or DEFAULT_HOST)


def save_config(host=None):
    """Store the optional server address in config/ollama.json (J:). ``host`` empty -> default address."""
    cfg = load_config()
    if host and normalize_host(host) != DEFAULT_HOST:
        cfg["host"] = normalize_host(host)
    else:
        cfg.pop("host", None)
    paths.ensure_inside(CONFIG, "konfiguracja Ollama VClipMk")
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    return server_url()


# ------------------------------------------------------------------ HTTP helpers
def _get(base, path, timeout=5):
    with urllib.request.urlopen(base + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(base, path, payload, timeout=60):
    req = urllib.request.Request(base + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def server_version(base=None, timeout=2):
    try:
        return _get(base or server_url(), "/api/version", timeout=timeout).get("version")
    except Exception:  # noqa: BLE001
        return None


def list_models(base=None, timeout=5):
    """Installed models of the server (``/api/tags``), newest first; raises when the server does not answer."""
    out = []
    for m in _get(base or server_url(), "/api/tags", timeout=timeout).get("models") or []:
        d = m.get("details") or {}
        caps = m.get("capabilities")
        out.append({"name": m.get("name") or m.get("model"), "size": m.get("size") or 0, "family": d.get("family"),
                    "parameter_size": d.get("parameter_size"), "quantization": d.get("quantization_level"),
                    "capabilities": caps, "modified_at": m.get("modified_at"), "digest": m.get("digest"),
                    "chat": caps is None or "completion" in caps})
    return out


def loaded_models(base=None, timeout=3):
    try:
        return [m.get("name") or m.get("model") for m in _get(base or server_url(), "/api/ps", timeout=timeout).get("models") or []]
    except Exception:  # noqa: BLE001
        return []


def _same_tag(a, b):
    a, b = (a or "").lower(), (b or "").lower()
    return a == b or (":" not in a and b == a + ":latest") or (":" not in b and a == b + ":latest")


def is_installed(model, models):
    return any(_same_tag(model, m["name"]) for m in models or [])


def _gb(n):
    return f"{n / 1e9:.1f} GB" if n else "?"


def model_label(m):
    name = m["name"]
    if QWEN4_35B_A3B.search(name):
        head = "Qwen4 35B A3B"
    elif _same_tag(name, DEFAULT_MODEL):
        head = "Qwen3.5 9B"
    else:
        head = name
    bits = [b for b in (m.get("quantization"), _gb(m.get("size"))) if b]
    return f"{head} · {' · '.join(bits)}" + (f"  ({name})" if head != name else "")


def director_choices(models):
    """Rows (tag, label, installed) for the P3 director model list: the default Qwen3.5 9B first (also when it is
    missing on the server), then every Qwen4 35B A3B quantization (custom ones included), then other chat models."""
    rows = []
    default = next((m for m in models if _same_tag(m["name"], DEFAULT_MODEL)), None)
    rows.append((DEFAULT_MODEL, ("Qwen3.5 9B Q4_K_M — domyślny" + (f" · {_gb(default['size'])}" if default else
                                  " — BRAK na serwerze Ollama")), default is not None))
    qwen4 = [m for m in models if QWEN4_35B_A3B.search(m["name"] or "")]
    rest = [m for m in models if m not in qwen4 and m is not default and m.get("chat")]
    for m in qwen4 + sorted(rest, key=lambda m: m["name"]):
        rows.append((m["name"], model_label(m), True))
    return rows


# ------------------------------------------------------------------ installation / store detection (read-only)
def _volume_to_dos(path):
    """``\\\\?\\Volume{GUID}\\rest`` -> ``H:\\rest`` (first mount point), else the path unchanged."""
    m = re.match(r"^\\\\\?\\(Volume\{[0-9a-fA-F-]+\})\\?(.*)$", path or "")
    if not m or os.name != "nt":
        return path
    import ctypes
    from ctypes import wintypes
    buf = ctypes.create_unicode_buffer(1024)
    ret = wintypes.DWORD()
    ok = ctypes.windll.kernel32.GetVolumePathNamesForVolumeNameW(f"\\\\?\\{m.group(1)}\\", buf, len(buf), ctypes.byref(ret))
    if not ok or not buf.value:
        return path
    return str(Path(buf.value) / m.group(2))


def _registry_env(name):
    out = {}
    if os.name != "nt":
        return out
    import winreg
    for scope, hive, key in (("machine", winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                             ("user", winreg.HKEY_CURRENT_USER, "Environment")):
        try:
            with winreg.OpenKey(hive, key) as k:
                out[scope] = os.path.expandvars(winreg.QueryValueEx(k, name)[0])
        except OSError:
            pass
    return out


def find_ollama():
    for candidate in (os.environ.get("VCLIPMK_OLLAMA"), shutil.which("ollama"), r"H:\Ollama\ollama.exe",
                      str(Path.home() / "AppData/Local/Programs/Ollama/ollama.exe")):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def model_store():
    """The real OLLAMA_MODELS of the user's installation: user variable > machine variable > ~/.ollama/models."""
    reg = _registry_env("OLLAMA_MODELS")
    raw = reg.get("user") or reg.get("machine") or os.environ.get("OLLAMA_MODELS")
    source = "user" if reg.get("user") else "machine" if reg.get("machine") else "process" if raw else "default"
    if not raw:
        raw = str(Path(os.environ.get("USERPROFILE") or Path.home()) / ".ollama" / "models")
    dos = _volume_to_dos(raw)
    sysdrive = (os.environ.get("SystemDrive") or "C:").lower()
    return {"raw": raw, "path": dos, "source": source, "registry": reg, "exists": Path(dos).exists(),
            "on_system_drive": dos.lower().startswith(sysdrive), "inside_project": paths.is_inside(dos)}


def detect():
    """Report of the existing installation: exe, server process(es), configured address, model store, models."""
    base = server_url()
    rep = {"exe": find_ollama(), "host": base, "host_source": "env" if os.environ.get("VCLIPMK_OLLAMA_HOST") else
           ("config" if load_config().get("host") else "default"), "version": server_version(base), "store": model_store(),
           "host_env": _registry_env("OLLAMA_HOST"), "models": [], "error": None, "processes": []}
    try:
        import psutil
        for p in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
            if (p.info.get("name") or "").lower().startswith("ollama"):
                rep["processes"].append({"pid": p.info["pid"], "exe": p.info.get("exe"), "cmdline": " ".join(p.info.get("cmdline") or [])})
    except Exception:  # noqa: BLE001
        pass
    if rep["version"]:
        try:
            rep["models"] = list_models(base)
        except Exception as e:  # noqa: BLE001
            rep["error"] = str(e)
    else:
        rep["error"] = f"Serwer Ollama nie odpowiada pod {base}."
    rep["legacy_server_version"] = server_version(LEGACY_HOST, timeout=1) if base != LEGACY_HOST else None
    warn = []
    if rep["store"]["on_system_drive"]:
        warn.append(f"Magazyn modeli Ollama jest na dysku systemowym ({rep['store']['path']}) — VClipMk nie migruje ani nie "
                    "pobiera modeli; zgłoś to przed jakąkolwiek zmianą.")
    if rep["legacy_server_version"]:
        warn.append("Działa jeszcze dawny prywatny serwer VClipMk na porcie 11435 (wersja ≤ 1.0.17). VClipMk 1.0.18 go nie "
                    "używa ani nie zamyka — można go zakończyć ręcznie.")
    rep["warnings"] = warn
    return rep


# ------------------------------------------------------------------ models VClipMk loaded (for VRAM hand-over)
def _remember(model):
    try:
        used = set(json.loads(USED_MODELS.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        used = set()
    if model in used:
        return
    used.add(model)
    try:
        USED_MODELS.parent.mkdir(parents=True, exist_ok=True)
        USED_MODELS.write_text(json.dumps(sorted(used)), encoding="utf-8")
    except OSError:
        pass


def vclipmk_models():
    try:
        used = set(json.loads(USED_MODELS.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        used = set()
    return used | {DEFAULT_MODEL}


def unload_vclipmk_models():
    """Release from VRAM only the models VClipMk itself used on the shared server (and anything on the legacy 11435
    instance). Models other applications loaded stay loaded. Returns {"unloaded": [...], "foreign": [...]}."""
    ours = vclipmk_models()
    out = {"unloaded": [], "foreign": []}
    for base in dict.fromkeys((server_url(), LEGACY_HOST)):
        for name in loaded_models(base, timeout=2):
            legacy = base == LEGACY_HOST and base != server_url()
            if legacy or any(_same_tag(name, m) for m in ours):
                try:
                    _post(base, "/api/generate", {"model": name, "keep_alive": 0}, timeout=30)
                    out["unloaded"].append(name)
                except Exception:  # noqa: BLE001
                    pass
            else:
                out["foreign"].append(name)
    return out


# ------------------------------------------------------------------ runtime
class OllamaRuntime:
    """Client of the shared server. ``start()`` only checks it is reachable; ``stop()`` never terminates it."""

    def __init__(self, model=None, host=None, port=None):
        self.model = model or DEFAULT_MODEL
        self.base = normalize_host(host) if host else (normalize_host(f"127.0.0.1:{port}") if port else server_url())
        u = urllib.parse.urlsplit(self.base)
        self.port = u.port
        self.proc = None            # VClipMk no longer owns a server process
        self.started_here = False
        self.last_stopped = []

    def _req(self, path, payload=None, timeout=600):
        return _post(self.base, path, payload, timeout) if payload is not None else _get(self.base, path, timeout)

    def alive(self):
        return server_version(self.base)

    def start(self, timeout=None):
        v = self.alive()
        if not v:
            raise RuntimeError(f"Serwer Ollama nie odpowiada pod {self.base}. Uruchom aplikację Ollama "
                               "(VClipMk 1.0.18 korzysta ze wspólnego serwera i nie uruchamia własnej instancji) "
                               "albo popraw adres serwera w zakładce Reżyser.")
        return {"started_here": False, "shared": True, "version": v, "host": self.base}

    def models(self):
        return list_models(self.base)

    def show(self):
        try:
            return self._req("/api/show", {"model": self.model}, timeout=30)
        except urllib.error.HTTPError:
            return None

    def pull(self, progress=None):
        raise RuntimeError("VClipMk 1.0.18 nie pobiera modeli Ollama automatycznie. Pobierz model samodzielnie "
                           f"(np. ollama pull {self.model}) do wspólnego magazynu Ollama.")

    def _chat_once(self, payload, timeout, box):
        import http.client
        u = urllib.parse.urlsplit(self.base)
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = cls(u.hostname, u.port, timeout=timeout)
        box["conn"] = conn
        try:
            conn.request("POST", u.path + "/api/chat", body=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace")
            if resp.status != 200:
                try:
                    msg = json.loads(body).get("error") or body
                except ValueError:
                    msg = body
                raise RuntimeError(f"Ollama ({self.base}) HTTP {resp.status}: {msg[:300]}")
            return json.loads(body)
        finally:
            conn.close()

    def chat(self, messages, schema=None, temperature=0.3, num_ctx=8192, num_predict=2048, cancelled=None):
        payload = {"model": self.model, "messages": messages, "stream": False, "think": False,
                   "keep_alive": "10m", "options": {"temperature": temperature, "num_ctx": num_ctx,
                                                     "num_predict": num_predict, "seed": 7}}
        if schema:
            payload["format"] = schema
        _remember(self.model)
        t = time.perf_counter()
        if cancelled is None:
            r = self._chat_once(payload, 900, {})
        else:
            # The request runs in a thread; cancelling closes the connection, which makes the shared server abort
            # this generation only (the server itself keeps running).
            import threading
            box = {}

            def call():
                try:
                    box["r"] = self._chat_once(payload, 900, box)
                except Exception as e:  # noqa: BLE001
                    box["e"] = e
            th = threading.Thread(target=call, daemon=True)
            th.start()
            while th.is_alive():
                if cancelled():
                    conn = box.get("conn")
                    try:
                        if conn is not None and conn.sock is not None:
                            conn.sock.shutdown(socket.SHUT_RDWR)
                            conn.sock.close()
                    except OSError:
                        pass
                    th.join(timeout=10)
                    raise InterruptedError("Analiza anulowana (generowanie modelu przerwane, serwer Ollama działa dalej).")
                th.join(timeout=0.1)
            if "e" in box:
                raise box["e"]
            r = box["r"]
        r["_wall_seconds"] = time.perf_counter() - t
        return r

    def loaded(self):
        """Loaded instances of this runtime's model (other applications' models are ignored)."""
        try:
            return [m for m in self._req("/api/ps", timeout=5).get("models", []) if _same_tag(m.get("name"), self.model)]
        except Exception:  # noqa: BLE001
            return []

    def unload(self, timeout=30):
        try:
            self._req("/api/generate", {"model": self.model, "keep_alive": 0}, timeout=60)
        except Exception:  # noqa: BLE001
            pass
        t = time.perf_counter()
        while time.perf_counter() - t < timeout:
            if not self.loaded():
                return True
            time.sleep(0.25)
        return False

    def stop(self):
        """The shared server is never stopped by VClipMk (use ``unload`` to release VRAM)."""
        self.last_stopped = []
        return []

    def runner_pids(self):
        return []
