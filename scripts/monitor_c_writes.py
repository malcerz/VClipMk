"""P3.0 verification: record every file-system change on C: while a VClipMk
command runs (or during an idle baseline window).

Process Monitor needs administrator rights (kernel driver) and so does ETW
kernel file tracing; this equivalent uses ReadDirectoryChangesW on C:\\
(recursive, whole volume, no admin) and records every create / modify /
rename / delete with a timestamp. Changes have no process attribution, so
each run is compared with an idle baseline of the same machine (background
noise of browsers, Claude, OneDrive, Windows …) and with the Python write
guard log (logs/write_guard.log), which is per process.

  python scripts/monitor_c_writes.py idle --seconds 120 --label baseline --out temp/p3_0/monitor
  python scripts/monitor_c_writes.py run --label p1_full --out temp/p3_0/monitor -- <command ...>
"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401  (write guard: this monitor itself only writes into J:\VClipMk)
from src import paths  # noqa: E402

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                            wintypes.DWORD, wintypes.HANDLE]
k32.ReadDirectoryChangesW.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID, wintypes.LPVOID]
k32.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
FILE_LIST_DIRECTORY = 0x0001
SHARE_ALL = 0x7
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
NOTIFY = 0x1 | 0x2 | 0x8 | 0x10 | 0x40  # file name, dir name, size, last write, creation
ACTIONS = {1: "added", 2: "removed", 3: "modified", 4: "renamed_from", 5: "renamed_to"}
BUF = 1 << 20

# Writers that are not VClipMk (seen in the idle baseline or owned by other apps).
NOISE = [
    r"c:\users\{u}\appdata\roaming\claude", r"c:\users\{u}\appdata\local\claude", r"c:\users\{u}\appdata\local\anthropicclaude",
    r"c:\users\{u}\.claude", r"c:\users\{u}\.codex", r"c:\users\{u}\.cache\codex-runtimes", r"c:\users\{u}\appdata\local\packages\openai.codex",
    r"c:\users\{u}\appdata\local\google", r"c:\users\{u}\appdata\local\microsoft\edge", r"c:\users\{u}\appdata\roaming\opera software",
    r"c:\users\{u}\appdata\local\microsoft\onedrive", r"c:\users\{u}\appdata\local\packages\msteams", r"c:\users\{u}\appdata\local\teamviewer",
    r"c:\users\{u}\appdata\local\nvidia corporation", r"c:\programdata\nvidia corporation", r"c:\users\{u}\ntuser.dat",
    "c:\\windows\\", r"c:\programdata\microsoft", r"c:\$", r"c:\system volume information", r"c:\users\{u}\appdata\local\microsoft\windows",
    r"c:\users\{u}\appdata\roaming\microsoft", r"c:\users\{u}\appdata\local\connecteddevicesplatform", r"c:\users\{u}\appdata\local\comms",
    r"c:\programdata\usoprivate", r"c:\programdata\usoshared", r"c:\users\{u}\appdata\local\packages\microsoftwindows.client.cbs",
    r"c:\users\{u}\appdata\local\perplexity", r"c:\users\{u}\appdata\roaming\readyfor", r"c:\users\{u}\appdata\roaming\antigravity",
    r"c:\users\{u}\appdata\roaming\rustdesk", r"c:\users\{u}\appdata\local\ollama",  # global Ollama app (not the VClipMk server)
    r"c:\users\{u}\.telem_map_tiles", r"c:\users\{u}\appdata\local\temp\adobe", r"c:\users\{u}\appdata\locallow\adobe",
    r"c:\users\{u}\appdata\locallow\com.adobe", r"c:\programdata\packages", r"c:\users\{u}\appdata\local\packages\microsoft.windows",
    r"c:\users\{u}\appdata\local\microsoft", r"c:\users\{u}\appdata\local\packages", r"c:\users\{u}\appdata\locallow\microsoft",
]
# Locations VClipMk components would use by default if a redirect failed.
SUSPECT = [".cache", "nltk_data", "\\.ollama", "\\nvidia\\computecache", "\\.nv\\", "torch", "huggingface", "matplotlib",
           "numba", "triton", "pip", "\\temp\\", "whisper", "pycache", "conda", "python", "vclip", "\\nvidia\\dxcache",
           "d3dscache", "\\locallow\\nvidia", "\\.ollama"]


class Watcher:
    def __init__(self, root="C:\\"):
        self.root = root
        self.events = []
        self.overflows = 0
        self.stop_flag = False
        self.h = k32.CreateFileW(root, FILE_LIST_DIRECTORY, SHARE_ALL, None, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None)
        if self.h in (None, wintypes.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), "CreateFileW C:\\")
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        buf = ctypes.create_string_buffer(BUF)
        got = wintypes.DWORD()
        while not self.stop_flag:
            ok = k32.ReadDirectoryChangesW(self.h, buf, BUF, True, NOTIFY, ctypes.byref(got), None, None)
            t = time.time()
            if not ok:
                break
            if got.value == 0:
                self.overflows += 1
                continue
            off = 0
            while True:
                nxt, action, nlen = (int.from_bytes(buf.raw[off + i:off + i + 4], "little") for i in (0, 4, 8))
                name = buf.raw[off + 12:off + 12 + nlen].decode("utf-16-le", "replace")
                self.events.append((t, ACTIONS.get(action, str(action)), self.root + name))
                if not nxt:
                    break
                off += nxt

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.stop_flag = True
        k32.CancelIoEx(self.h, None)
        self.thread.join(timeout=5)
        k32.CloseHandle(self.h)


# P7: user-approved driver exception (2026-12-07): the NVIDIA driver's NGX runtime keeps the RTX Video Super
# Resolution / TrueHDR models in its machine-wide store (path set by the driver's global registry key, shared with
# DLSS). Reported separately, never counted as noise.
DRIVER_EXCEPTION = [r"c:\programdata\nvidia\ngx\models"]


def _classify(path):
    user = os.environ.get("USERNAME", "").lower()
    low = path.lower()
    if any(low.startswith(d) for d in DRIVER_EXCEPTION):
        return "driver_exception"
    for n in NOISE:
        if low.startswith(n.replace("{u}", user)):
            return "noise"
    return "suspect" if any(s in low for s in SUSPECT) else "unclassified"


def _anonymise(path):
    prof = os.environ.get("USERPROFILE", "")
    return path.replace(prof, "%USERPROFILE%") if prof else path


def summarise(label, events, overflows, started, ended, extra=None):
    by_dir = defaultdict(Counter)
    detail = defaultdict(list)
    for t, act, p in events:
        d = "\\".join(p.split("\\")[:6])
        cls = _classify(p)
        by_dir[(cls, d)][act] += 1
        if cls != "noise" and len(detail[d]) < 40:
            detail[d].append({"t": round(t - started, 2), "action": act, "path": _anonymise(p)})
    groups = [{"class": c, "dir": _anonymise(d), "actions": dict(a), "count": sum(a.values())} for (c, d), a in by_dir.items()]
    groups.sort(key=lambda g: ({"suspect": 0, "driver_exception": 1, "unclassified": 2, "noise": 3}[g["class"]], -g["count"]))
    return {"label": label, "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
            "seconds": round(ended - started, 1), "events": len(events), "overflows": overflows,
            "classes": dict(Counter(_classify(p) for _, _, p in events)), "groups": groups,
            "non_noise_detail": {_anonymise(k): v for k, v in detail.items()}, **(extra or {})}


def guard_lines_since(pos):
    log = paths.LOGS / "write_guard.log"
    if not log.exists():
        return []
    with open(log, encoding="utf-8", errors="replace") as f:
        f.seek(pos)
        return [ln.rstrip("\n") for ln in f]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["run", "idle"])
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seconds", type=float, default=120)
    argv = sys.argv[1:]
    cmd = argv[argv.index("--") + 1:] if "--" in argv else []
    a = ap.parse_args(argv[:argv.index("--")] if "--" in argv else argv)
    out = paths.ensure_inside(Path(a.out).resolve(), "wynik monitora")
    out.mkdir(parents=True, exist_ok=True)
    log = paths.LOGS / "write_guard.log"
    pos = log.stat().st_size if log.exists() else 0
    w = Watcher().start()
    started = time.time()
    extra = {}
    try:
        if a.mode == "idle":
            time.sleep(a.seconds)
        else:
            with open(out / f"{a.label}.log", "w", encoding="utf-8", errors="replace") as lf:
                rc = subprocess.call(cmd, cwd=str(ROOT), stdout=lf, stderr=subprocess.STDOUT,
                                     env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            extra = {"command": " ".join(cmd), "exit_code": rc}
            time.sleep(3)  # late flushes of child processes
    finally:
        ended = time.time()
        w.stop()
    extra["write_guard_log"] = guard_lines_since(pos)
    s = summarise(a.label, w.events, w.overflows, started, ended, extra)
    (out / f"{a.label}.json").write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: s[k] for k in ("label", "seconds", "events", "overflows", "classes")} | {"exit_code": extra.get("exit_code")},
                     ensure_ascii=False))
    for g in s["groups"]:
        if g["class"] != "noise":
            print(f"  {g['class']:12s} {g['count']:6d} {g['dir']} {g['actions']}")
    print("  guard:", len(extra["write_guard_log"]), "lines")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
