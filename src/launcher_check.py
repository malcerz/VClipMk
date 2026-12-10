"""P7 §17 launcher self-check: GPU, driver, VRAM, RAM, disk, environments, models, FFmpeg, NVENC, licences.

``python -m src.launcher_check [--quiet] [--json]`` — writes ``logs/system_check.{json,txt}``.
Exit code: 0 = OK / warnings only, 2 = critical (the launcher does not start the GUI).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time

from src import __version__, paths

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RESERVE_GIB = 100


def _run(cmd, timeout=20):
    from src.process_utils import silent_run
    try:
        r = silent_run(cmd, capture_output=True, text=True, timeout=timeout, env=paths.child_env(),
                       encoding="utf-8", errors="replace", log_module="launcher_check")
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, "", str(e)


def check() -> dict:
    items = []

    def add(key, level, msg, value=None, fix=None):
        items.append({"key": key, "level": level, "message_pl": msg, "value": value, "fix_pl": fix})

    # --- location / write guard
    try:
        paths.check_root()
        bad = paths.verify_env()
        add("location", "ok" if not bad else "critical", f"Folder instalacji: {paths.ROOT}" + (f"; problemy: {bad}" if bad else ""),
            str(paths.ROOT), "Uruchom VClipMk przez VClipMk.bat z folderu instalacji." if bad else None)
    except paths.ProjectWriteViolation as e:
        add("location", "critical", str(e), str(paths.ROOT), "Zainstaluj VClipMk skryptem scripts\\install_vclipmk.ps1 w folderze poza C:.")

    # --- GPU / driver / VRAM
    rc, out, err = _run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total,memory.used,compute_cap",
                         "--format=csv,noheader,nounits"])
    if rc != 0 or not out:
        add("gpu", "error", "Nie wykryto karty NVIDIA (nvidia-smi). Generowanie obrazów/wideo i skalowanie AI nie zadziała.", None,
            "Zainstaluj aktualny sterownik NVIDIA.")
    else:
        name, drv, tot, used, cc = [x.strip() for x in out.splitlines()[0].split(",")]
        add("gpu", "ok", f"GPU: {name} (compute {cc})", name)
        major = int(drv.split(".")[0]) if drv.split(".")[0].isdigit() else 0
        add("driver", "ok" if major >= 570 else "warning", f"Sterownik NVIDIA {drv}", drv,
            None if major >= 570 else "RTX Video (VSR/VFG) i NVENC AV1 wymagają nowego sterownika (seria 570+).")
        tot_g = float(tot) / 1024
        lvl = "ok" if tot_g >= 15.5 else "warning" if tot_g >= 11.5 else "error"
        add("vram", lvl, f"VRAM: {tot_g:.1f} GB (zajęte teraz {float(used) / 1024:.1f} GB)", round(tot_g, 1),
            None if lvl == "ok" else "LTX-2.5 22B wymaga 16 GB; przy mniejszej pamięci wybierz profil Szybki lub Wan 2.2 5B.")
        if float(used) / 1024 > 4:
            add("vram_busy", "warning", f"Inne programy zajmują {float(used) / 1024:.1f} GB VRAM.", None,
                "Zamknij gry/edytory wideo przed generowaniem.")

    # --- RAM
    try:
        import psutil
        ram = psutil.virtual_memory().total / 2 ** 30
        add("ram", "ok" if ram >= 31 else "warning", f"RAM: {ram:.0f} GB", round(ram),
            None if ram >= 31 else "Zalecane 32 GB (offload modeli LTX/Qwen do RAM).")
    except Exception as e:  # noqa: BLE001
        add("ram", "warning", f"Nie można odczytać RAM: {e}")

    # --- disk
    free = shutil.disk_usage(paths.ROOT).free / 2 ** 30
    add("disk", "ok" if free >= RESERVE_GIB else "warning" if free >= 20 else "error",
        f"Wolne miejsce na {paths.ROOT.drive}: {free:.0f} GB (rezerwa produkcyjna {RESERVE_GIB} GB)", round(free),
        None if free >= RESERVE_GIB else "Usuń nieużywane modele w Menedżerze modeli albo cache projektów (P7).")

    # --- environments
    envs = {"main (.venv310)": paths.ROOT / ".venv310" / "Scripts" / "python.exe",
            "ComfyUI / P4–P7": paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe",
            "tekst piosenki (P2)": paths.ENVIRONMENTS / "lyrics" / "Scripts" / "python.exe",
            "SongFormer (WSL2)": paths.ENVIRONMENTS / "songformer" / "bin" / "python"}
    for label, exe in envs.items():
        ok = exe.parent.exists() if label.startswith("SongFormer") else exe.exists()  # WSL symlink: not stat-able from Windows
        lvl = "ok" if ok else ("critical" if label.startswith("main") else "warning")
        add(f"env:{label}", lvl, f"Środowisko {label}: {'jest' if ok else 'BRAK'}", str(exe),
            None if ok else "Uruchom setup.ps1 / scripts\\setup_*.ps1 (instalacja tylko w folderze VClipMk).")
    vfx = paths.ENVIRONMENTS / "comfyui" / "Lib" / "site-packages" / "nvvfx"
    add("nvidia_vfx", "ok" if vfx.exists() else "warning", f"NVIDIA RTX Video (nvidia-vfx): {'jest' if vfx.exists() else 'brak'}",
        None, None if vfx.exists() else "Uruchom scripts\\setup_postprocess.ps1 (skalowanie zostanie zastąpione Lanczos).")

    # --- models (defaults of the production profiles)
    try:
        from src.model_manager import registry as R
        es = R.entries()
        missing = [e["name"] for e in es if e["default"] and e["status"] != "zainstalowany"]
        add("models", "ok" if not missing else "warning",
            f"Modele domyślne: {sum(1 for e in es if e['default']) - len(missing)} zainstalowane" + (f", brak: {', '.join(missing)}" if missing else ""),
            len(missing), "Pobierz brakujące modele w zakładkach Obrazy/Wideo (tryb zaawansowany)." if missing else None)
        nc = [f"{e['name']} ({e['license']})" for e in es if e["status"] == "zainstalowany" and
              any(x in e["license"] for x in ("proprietary", "Noncommercial", "Community"))]
        add("licenses", "info", "Komponenty z licencją ograniczającą (sprawdź przed użyciem komercyjnym / redystrybucją): " + "; ".join(nc),
            len(nc))
    except Exception as e:  # noqa: BLE001
        add("models", "warning", f"Rejestr modeli: {e}")

    # --- FFmpeg / NVENC
    ff = shutil.which("ffmpeg")
    if not ff:
        add("ffmpeg", "critical", "Nie znaleziono FFmpeg w PATH.", None, "Zainstaluj FFmpeg 7+ (z NVENC) i dodaj do PATH.")
    else:
        rc, out, _ = _run([ff, "-hide_banner", "-version"])
        add("ffmpeg", "ok", (out.splitlines() or ["ffmpeg"])[0][:80], ff)
        try:
            from src.editing.renderer import detect_encoders
            enc = detect_encoders()
            hw = [k for k in ("h264_nvenc", "hevc_nvenc", "av1_nvenc") if enc.get(k)]
            add("nvenc", "ok" if len(hw) == 3 else "warning", f"NVENC: {', '.join(hw) or 'brak'}", hw,
                None if len(hw) == 3 else "Bez NVENC eksport użyje kodera CPU (wolniej).")
        except Exception as e:  # noqa: BLE001
            add("nvenc", "warning", f"Test NVENC: {e}")
    worst = max(items, key=lambda i: ("info", "ok", "warning", "error", "critical").index(i["level"]))["level"]
    return {"version": __version__, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "root": str(paths.ROOT), "worst": worst, "items": items}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    r = check()
    paths.LOGS.mkdir(parents=True, exist_ok=True)
    (paths.LOGS / "system_check.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    mark = {"ok": "OK  ", "info": "INFO", "warning": "UWAGA", "error": "BŁĄD", "critical": "KRYT"}
    lines = [f"VClipMk {r['version']} — kontrola systemu {r['at']}"]
    for i in r["items"]:
        lines.append(f"[{mark[i['level']]}] {i['message_pl']}" + (f"  → {i['fix_pl']}" if i.get("fix_pl") else ""))
    txt = "\n".join(lines)
    (paths.LOGS / "system_check.txt").write_text(txt, encoding="utf-8")
    if "--json" in argv:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    elif "--quiet" not in argv or r["worst"] in ("warning", "error", "critical"):
        print(txt)
    return 2 if r["worst"] == "critical" else 0


if __name__ == "__main__":
    raise SystemExit(main())
