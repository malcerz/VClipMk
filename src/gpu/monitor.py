"""GPU (NVML) and process RAM measurement helpers.

Per-process VRAM is reported by NVML only where the driver exposes it. Under
Windows WDDM `usedGpuMemory` is usually unavailable; the value is then stored
as ``None`` and global VRAM before/after is used as the release check.
"""
import threading
import time

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None

_NVML = None


def _nvml():
    global _NVML
    if _NVML is None:
        try:
            import pynvml
            pynvml.nvmlInit()
            _NVML = pynvml
        except Exception:
            _NVML = False
    return _NVML or None


def global_vram():
    """Return {'used_bytes','total_bytes'} for GPU 0 or None."""
    n = _nvml()
    if not n:
        return None
    try:
        info = n.nvmlDeviceGetMemoryInfo(n.nvmlDeviceGetHandleByIndex(0))
        return {"used_bytes": int(info.used), "total_bytes": int(info.total)}
    except Exception:
        return None


def gpu_processes():
    """Compute processes on GPU 0: {pid: used_bytes or None}."""
    n = _nvml()
    if not n:
        return None
    try:
        handle = n.nvmlDeviceGetHandleByIndex(0)
        return {int(p.pid): (int(p.usedGpuMemory) if p.usedGpuMemory is not None else None)
                for p in n.nvmlDeviceGetComputeRunningProcesses(handle)}
    except Exception:
        return None


def process_vram(pid):
    """NVML per-process VRAM; None when the driver does not expose it."""
    procs = gpu_processes()
    if not procs:
        return None
    return procs.get(int(pid))


def _tree_rss(proc):
    total = 0
    try:
        total += proc.memory_info().rss
        for child in proc.children(recursive=True):
            try:
                total += child.memory_info().rss
            except Exception:
                pass
    except Exception:
        pass
    return total


class ResourceSampler:
    """Sample peak RSS (process tree) and peak global VRAM in a thread."""

    def __init__(self, pid=None, interval=0.1):
        self.pid = pid
        self.interval = interval
        self.peak_rss = 0
        self.peak_global_vram = 0
        self.peak_process_vram = None
        self.samples = 0
        self._stop = threading.Event()
        self._thread = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        proc = psutil.Process(self.pid) if psutil else None
        while not self._stop.is_set():
            if proc is not None:
                self.peak_rss = max(self.peak_rss, _tree_rss(proc))
            g = global_vram()
            if g:
                self.peak_global_vram = max(self.peak_global_vram, g["used_bytes"])
            if self.pid is not None:
                pv = process_vram(self.pid)
                if pv is not None:
                    self.peak_process_vram = max(self.peak_process_vram or 0, pv)
            self.samples += 1
            self._stop.wait(self.interval)

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def as_dict(self):
        return {"peak_process_tree_rss_bytes": self.peak_rss,
                "peak_global_vram_bytes": self.peak_global_vram or None,
                "peak_process_vram_nvml_bytes": self.peak_process_vram,
                "samples": self.samples}


def wait_vram_release(pid, baseline_used, timeout=20.0, tolerance=256 * 1024 ** 2):
    """After a worker exits, confirm its PID left the NVML process list and
    global VRAM returned near the pre-run baseline. Returns a dict report."""
    started = time.perf_counter()
    report = {"pid": pid, "baseline_used_bytes": baseline_used}
    while True:
        procs = gpu_processes()
        g = global_vram()
        present = bool(procs) and int(pid) in procs
        used = g["used_bytes"] if g else None
        delta = (used - baseline_used) if (used is not None and baseline_used is not None) else None
        ok = (not present) and (delta is None or delta <= tolerance)
        if ok or time.perf_counter() - started > timeout:
            report.update({
                "pid_listed_by_nvml": present,
                "used_after_bytes": used,
                "delta_vs_baseline_bytes": delta,
                "tolerance_bytes": tolerance,
                "released": ok if procs is not None else None,
                "nvml_available": procs is not None,
                "wait_seconds": round(time.perf_counter() - started, 3),
            })
            return report
        time.sleep(0.25)
