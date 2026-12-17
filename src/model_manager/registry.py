"""Registry of every AI model used by VClipMk (P1–P7) and a safe-removal planner.

Sources (read-only):
* ``src.imagegen.models`` / ``src.videogen.models`` (ComfyUI files + generators, P4/P5);
* ``models/comfyui/postprocess_manifest.json`` (P7: Real-ESRGAN, RIFE, FILM, NVIDIA VFX wheel);
* the project Hugging Face cache (``cache/huggingface``), Torch Hub checkpoints,
  ``models/whisper``, ``models/qc`` and the private Ollama store (``models/ollama``).

Removal rules (P7 §11):
* nothing is removed without an explicit ``consent=True`` *and* the token of the
  plan the user saw (``plan["token"]``) — the GUI shows freed space and lost features first;
* shared text encoders / VAEs / upscalers used by another *installed* generator are never removed
  automatically; they are listed as "kept (shared)";
* default models (used by a production profile) are blocked unless ``allow_default=True``;
* every path is checked with ``paths.ensure_inside`` (J:\\VClipMk only).
"""
import hashlib
import json
import os
import shutil
from pathlib import Path

from src import paths

ROOT = paths.ROOT
HF = paths.CACHE / "huggingface"
COMFY = paths.MODELS / "comfyui"
COMFY_ENV_SITE = ROOT / "environments" / "comfyui" / "Lib" / "site-packages"

# Licenses of non-ComfyUI models. ``verified`` = checked against the model card while installing.
EXTRA = [
    # id, name, stage, purpose, kind, location (relative), license, verified, default, used_by
    ("faster_whisper_large_v3", "faster-whisper large-v3 (CTranslate2 fp16)", "P2", "Transkrypcja wokalu",
     "hf", "cache/huggingface/hub/models--Systran--faster-whisper-large-v3", "MIT", True, True, ["P2 transkrypcja"]),
    ("whisper_large_v3", "OpenAI Whisper large-v3 (.pt)", "P2", "Transkrypcja (WhisperX/whisper)",
     "dir", "models/whisper/large-v3.pt", "MIT", True, True, ["P2 transkrypcja zapasowa"]),
    ("wav2vec2_pl", "wav2vec2-large-xlsr-53-polish", "P2", "Wyrównanie słów (PL)",
     "hf", "cache/huggingface/transformers/models--jonatasgrosman--wav2vec2-large-xlsr-53-polish", "Apache-2.0", True, True,
     ["P2 wyrównanie słów PL"]),
    ("wav2vec2_torchaudio", "wav2vec2 torchaudio (EN/DE/ES/FR)", "P2", "Wyrównanie słów (inne języki)",
     "glob", "cache/torch/hub/checkpoints/wav2vec2_*", "MIT / CC-BY-NC (VoxPopuli: sprawdź)", False, False,
     ["P2 wyrównanie słów EN/DE/ES/FR"]),
    ("htdemucs", "HTDemucs", "P2", "Separacja wokalu", "hf", "cache/huggingface/hub/models--adefossez--HTDemucs",
     "MIT", True, True, ["P2 separacja wokalu (szybka)"]),
    ("htdemucs_ft", "HTDemucs-ft", "P2", "Separacja wokalu (dokładna)", "hf",
     "cache/huggingface/hub/models--adefossez--HTDemucs-ft", "MIT", True, False, ["P2 separacja wokalu (dokładna)"]),
    ("beat_this", "Beat This! final0", "P1", "Beat / downbeat", "dir", "cache/torch/hub/checkpoints/beat_this-final0.ckpt",
     "MIT", True, True, ["P1 rytm, siatka taktów"]),
    ("songformer", "SongFormer (WSL2)", "P1", "Struktura utworu", "hf", "cache/huggingface/models--ASLP-lab--SongFormer",
     "CC-BY-4.0", True, True, ["P1 sekcje utworu"]),
    ("music_flamingo", "NVIDIA Music Flamingo 2601", "P1", "Opis muzyki (nastrój, instrumenty)", "hf",
     "cache/huggingface/hub/models--nvidia--music-flamingo-2601-hf", "NVIDIA OneWay Noncommercial (tylko niekomercyjnie)", True, False,
     ["P1 analiza szczegółowa"]),
    ("qwen35_9b", "Qwen3.5 9B Q4_K_M — dawny prywatny magazyn VClipMk (J:, ≤ 1.0.17; 1.0.18 używa wspólnego serwera Ollama)",
     "P1/P3", "Kopia źródłowa do ewentualnego przeniesienia do wspólnego magazynu Ollama", "ollama",
     "models/ollama", "Apache-2.0", True, True, ["kopia źródłowa Qwen3.5 9B (bez ponownego pobierania)"]),
    ("ollama_shared", "Ollama — wspólny serwer i magazyn użytkownika (modele z /api/tags)", "P1/P3",
     "Reżyser AI, scenariusz, prompty (model wybierany w zakładce Reżyser)", "ollama_api", "", "zależnie od modelu", True, True,
     ["P1 opis PL", "P3 reżyser, scenariusz, storyboard"]),
    ("dinov2_small", "DINOv2-small", "P4/P5", "QC podobieństwa wyglądu", "hf",
     "cache/huggingface/hub/models--facebook--dinov2-small", "Apache-2.0", True, True, ["P4/P5 kontrola jakości", "P6 dryf"]),
    ("siglip_base", "SigLIP base 224", "P4/P5", "QC zgodności z promptem", "hf",
     "cache/huggingface/hub/models--google--siglip-base-patch16-224", "Apache-2.0", True, True, ["P4/P5 kontrola jakości"]),
    ("yunet_sface", "YuNet + SFace (ONNX)", "P4/P5", "QC twarzy i tożsamości", "dir", "models/qc", "MIT / Apache-2.0", True, True,
     ["P4/P5 kontrola tożsamości", "P6 dryf twarzy"]),
    ("wav2vec2_conformer_meta", "wav2vec2-conformer-rope (tylko metadane)", "P2", "Nieużywany (resztka próby)", "hf",
     "cache/huggingface/hub/models--facebook--wav2vec2-conformer-rope-large-960h-ft", "Apache-2.0", True, False, []),
]

P7_FILES = {
    "RealESRGAN_x4plus.pth": ("esrgan_x4plus", "Real-ESRGAN x4plus", "Skalowanie AI ×4 (zdjęciowe)", "BSD-3-Clause", False),
    "RealESRGAN_x2plus.pth": ("esrgan_x2plus", "Real-ESRGAN x2plus", "Skalowanie AI ×2", "BSD-3-Clause", False),
    "realesr-animevideov3.pth": ("esrgan_anime", "Real-ESRGAN animevideov3", "Skalowanie AI (styl rysunkowy)", "BSD-3-Clause", False),
    "rife_v4.26.safetensors": ("rife_426", "RIFE 4.26", "Interpolacja klatek (zapas dla VFG)", "MIT", False),
    "film_net_fp16.safetensors": ("film_fp16", "FILM (fp16)", "Interpolacja klatek (duży ruch)", "Apache-2.0", False),
}

LICENSE_OVERRIDE = {  # file licensed separately from the generator that uses it
    "gemma4_12b_ltx25_int8": "Gemma (Google) — warunki Gemma 4; używany w ramach LTX-2.x Community License",
}

BENCH = {  # measured on RTX 5070 Ti 16 GB (P4/P5/P7 reports)
    "zimage_turbo_int8": "2,8 s / obraz 1280×704 (P4)", "zimage_turbo_bf16": "7,1 s / obraz (P4)",
    "flux2_klein_4b_fp8": "edycja referencji ~25–30% szybciej niż BF16 (P4)",
    "ltx25_int8": "34–49 s / klip 5 s (P5)", "ltx25_int8_diffvae": "~55 s / klip 5 s (P5)",
    "nvidia_vfx": "VSR+VFG 1080p60: ~51 kl./s, 4,1 GB VRAM (P7)", "esrgan_x4plus": "4K: 0,6 kl./s, ~237 W (P7)",
}


def _size(p):
    """Bytes on disk; follows HF cache symlinks, each blob counted once."""
    p = Path(p)
    if not p.exists():
        return 0, set()
    if p.is_file():
        rp = os.path.realpath(p)
        return os.path.getsize(rp), {rp}
    seen, total = set(), 0
    for dp, _, fs in os.walk(p):
        for f in fs:
            rp = os.path.realpath(os.path.join(dp, f))
            if rp in seen or not os.path.exists(rp):
                continue
            seen.add(rp)
            total += os.path.getsize(rp)
    return total, seen


def _glob(pattern):
    return sorted(ROOT.glob(pattern))


def _comfy_entries():
    from src.imagegen import models as IM
    from src.videogen import models as VM
    out = []
    profiles_defaults = _profile_generators()
    for stage, M, defaults in (("P4", IM, {IM.DEFAULT_T2I, IM.DEFAULT_EDIT}),
                               ("P5", VM, {VM.DEFAULT_PREVIEW, VM.DEFAULT_STANDARD, VM.DEFAULT_QUALITY} | profiles_defaults)):
        users = {}
        for gid, g in M.GENERATORS.items():
            for role, fid in g["files"].items():
                users.setdefault(fid, []).append((gid, role))
        for fid, f in M.FILES.items():
            path = M.file_path(fid)
            size, real = _size(path)
            roles = {r for _, r in users.get(fid, [])}
            gens = [gid for gid, _ in users.get(fid, [])]
            lic = {M.GENERATORS[g].get("license") for g in gens} - {None}
            out.append({
                "id": fid, "name": Path(f["path"]).name, "stage": stage, "group": "comfyui",
                "purpose": ", ".join(sorted(roles)) or "niepowiązany", "kind": f["dir"],
                "version": f.get("repo"), "precision": _precision(fid),
                "size_bytes": size, "expected_bytes": f["size"], "paths": [str(path)], "real": real,
                "status": "zainstalowany" if size == f["size"] else ("częściowy" if size else "brak"),
                "license": LICENSE_OVERRIDE.get(fid, " / ".join(sorted(lic)) or "?"),
                "license_verified": bool(lic) and fid not in LICENSE_OVERRIDE,
                "benchmark": "", "used_by": gens, "shared_role": bool(roles & {"clip", "vae"}),
                "default": any(g in defaults for g in gens), "module": M.__name__,
            })
        for gid, g in M.GENERATORS.items():
            for e in out:
                if e["id"] in g["files"].values() and gid in BENCH and not e["benchmark"]:
                    e["benchmark"] = BENCH[gid]
    return out


def _precision(fid):
    for tag in ("nvfp4", "fp4", "int8", "fp8", "bf16", "fp16"):
        if tag in fid:
            return tag
    return "bf16/fp32"


def _profile_generators():
    try:
        from src.postprocess import profiles
        return {p.get("video_generator") for p in profiles.load().values() if p.get("video_generator")}
    except Exception:
        return set()


def _p7_entries():
    out = []
    man = COMFY / "postprocess_manifest.json"
    files = json.loads(man.read_text(encoding="utf-8-sig")).get("files", []) if man.exists() else []
    for f in files:
        name = Path(f["path"]).name
        if name not in P7_FILES:
            continue
        mid, label, purpose, lic, default = P7_FILES[name]
        p = ROOT / f["path"]
        size, real = _size(p)
        out.append({"id": mid, "name": label, "stage": "P7", "group": "postprocess", "purpose": purpose, "kind": p.parent.name,
                    "version": name, "precision": "fp16" if "fp16" in name else "fp32", "size_bytes": size,
                    "expected_bytes": f["bytes"], "paths": [str(p)], "real": real,
                    "status": "zainstalowany" if size == f["bytes"] else "brak", "license": lic, "license_verified": True,
                    "benchmark": BENCH.get(mid, ""), "used_by": [f"P7 {purpose}"], "shared_role": False,
                    "default": default or mid in _profile_postprocess(), "sha256": f["sha256"]})
    pkg = [p for p in (COMFY_ENV_SITE / "nvvfx", COMFY_ENV_SITE / "nvidia_vfx") if p.exists()]
    size = sum(_size(p)[0] for p in pkg)
    out.append({"id": "nvidia_vfx", "name": "NVIDIA RTX Video (VSR + Frame Generation) — nvidia-vfx 0.2.0.0",
                "stage": "P7", "group": "postprocess", "purpose": "Skalowanie RTX VSR, interpolacja RTX VFG", "kind": "python",
                "version": "0.2.0.0", "precision": "TensorRT/NGX", "size_bytes": size, "expected_bytes": None,
                "paths": [str(p) for p in pkg], "real": set(), "status": "zainstalowany" if pkg else "brak",
                "license": "NVIDIA proprietary (bez redystrybucji)", "license_verified": True, "benchmark": BENCH["nvidia_vfx"],
                "used_by": ["P7 skalowanie VSR", "P7 interpolacja VFG"], "shared_role": False, "default": True,
                "removal": "environment", "note": "Modele sterownika NGX (~23 MB) w C:\\ProgramData\\NVIDIA\\NGX — wyjątek sterownika, nie usuwamy."})
    return out


def _profile_postprocess():
    try:
        from src.postprocess import profiles
        ids = set()
        for p in profiles.load().values():
            up = (p.get("upscaler") or {})
            if up.get("kind") == "esrgan":
                ids.add({"RealESRGAN_x4plus.pth": "esrgan_x4plus", "RealESRGAN_x2plus.pth": "esrgan_x2plus"}.get(up.get("model"), "esrgan_anime"))
            it = (p.get("interpolator") or {})
            if it.get("kind") == "rife":
                ids.add("rife_426")
            if it.get("kind") == "film":
                ids.add("film_fp16")
        return ids
    except Exception:
        return set()


def _extra_entries():
    out = []
    for mid, name, stage, purpose, kind, loc, lic, ver, default, used in EXTRA:
        if kind == "ollama_api":
            out.append(_ollama_shared_entry(mid, name, stage, purpose, lic, ver, default, used))
            continue
        if kind == "glob":
            ps = _glob(loc)
        elif kind == "ollama":
            ps = [ROOT / loc]
        else:
            ps = [ROOT / loc]
        size, real = 0, set()
        for p in ps:
            s, r = _size(p)
            size += s
            real |= r
        status = "zainstalowany" if size > 4 * 2 ** 20 else ("tylko metadane" if size else "brak")
        out.append({"id": mid, "name": name, "stage": stage, "group": "other", "purpose": purpose, "kind": kind,
                    "version": loc.split("models--")[-1].replace("--", "/") if "models--" in loc else Path(loc).name,
                    "precision": "", "size_bytes": size, "expected_bytes": None, "paths": [str(p) for p in ps], "real": real,
                    "status": status, "license": lic, "license_verified": ver, "benchmark": BENCH.get(mid, ""),
                    "used_by": used, "shared_role": False, "default": default})
    return out


def _ollama_shared_entry(mid, name, stage, purpose, lic, ver, default, used):
    """1.0.18: the shared Ollama server — read-only (no paths: the manager never deletes anything from that store)."""
    from src.llm import ollama_runtime as OR
    size, status, version = 0, "brak", ""
    try:
        models = OR.list_models(timeout=2)
        size = sum(m["size"] for m in models)
        status = "zainstalowany" if OR.is_installed(OR.DEFAULT_MODEL, models) else ("bez modelu domyślnego" if models else "brak")
        version = f"{OR.server_url()} · {len(models)} modeli"
    except Exception:  # noqa: BLE001
        version = f"{OR.server_url()} · serwer nie odpowiada"
    return {"id": mid, "name": name, "stage": stage, "group": "other", "purpose": purpose, "kind": "ollama_api",
            "version": version, "precision": "", "size_bytes": size, "expected_bytes": None, "paths": [], "real": set(),
            "status": status, "license": lic, "license_verified": ver, "benchmark": BENCH.get(mid, ""),
            "used_by": used, "shared_role": True, "default": default}


def entries():
    """All models, JSON-ready (``real`` = resolved blob set, internal)."""
    return _comfy_entries() + _p7_entries() + _extra_entries()


def summary(es=None):
    es = es or entries()
    shared = [e for e in es if e.get("kind") == "ollama_api"]  # 1.0.18: the shared Ollama store is not on J:
    local = [e for e in es if e not in shared]
    tot = sum(e["size_bytes"] for e in local)
    by = {}
    for e in local:
        by[e["stage"]] = by.get(e["stage"], 0) + e["size_bytes"]
    free = shutil.disk_usage(ROOT).free
    return {"models": len(es), "installed": sum(e["status"] == "zainstalowany" for e in es), "bytes": tot,
            "by_stage": by, "free_bytes_j": free, "reserve_ok": free >= 100 * 2 ** 30,
            "shared_ollama_bytes": sum(e["size_bytes"] for e in shared)}


def public(es=None):
    return [{k: v for k, v in e.items() if k != "real"} for e in (es or entries())]


# ------------------------------------------------------------------ safe removal

def plan_removal(ids, allow_default=False, allow_shared=False, es=None):
    """What removing ``ids`` (model ids and/or P4/P5 generator ids) would do. Nothing is touched here.

    A generator id expands to its files not needed by any other installed generator outside the selection.
    An explicitly chosen shared text encoder / VAE still needed by a generator that stays is kept unless
    ``allow_shared`` (never automatic)."""
    from src.imagegen import models as IM
    from src.videogen import models as VM
    es = es or entries()
    by = {e["id"]: e for e in es}
    gens = {gid: (M, g) for M in (IM, VM) for gid, g in M.GENERATORS.items()}
    chosen_gens = {i for i in ids if i in gens}
    chosen = [i for i in ids if i in by]
    lost_gens = set(chosen_gens)
    for i in chosen:  # an explicitly chosen shared encoder/VAE does not by itself "lose" generators
        if not (by[i]["shared_role"] and not allow_shared):
            lost_gens |= {gid for gid, (M, g) in gens.items() if i in g["files"].values()}
    installed = {gid for gid, (M, g) in gens.items() if all(M.file_status(f)["installed"] for f in g["files"].values())}
    staying = installed - lost_gens

    def needed_by_staying(fid):
        return sorted(gid for gid in staying if fid in gens[gid][1]["files"].values())

    blocked, keep, remove = [], [], []
    cand = list(dict.fromkeys(chosen + [f for gid in chosen_gens for f in gens[gid][1]["files"].values()]))
    for mid in cand:
        e = by.get(mid)
        if not e or e["status"] == "brak":
            continue
        if e.get("removal") == "environment":
            blocked.append({"id": mid, "reason": "pakiet środowiska — usuwany przez instalator (setup_postprocess.ps1)"})
            continue
        need = needed_by_staying(mid) if e["group"] == "comfyui" else []
        if need and (mid not in chosen or (e["shared_role"] and not allow_shared)):
            keep.append({"id": mid, "reason": ("współdzielony enkoder/VAE — " if e["shared_role"] else "")
                         + "potrzebny dla: " + ", ".join(need)})
            continue
        if e["default"] and not allow_default:
            blocked.append({"id": mid, "reason": "model domyślny profilu produkcji — wymaga osobnego potwierdzenia"})
            continue
        remove.append(e)
    rm_ids = {e["id"] for e in remove}
    kept_real = set()
    for x in es:
        if x["id"] not in rm_ids:
            kept_real |= x["real"]
    files, freed = [], 0
    for e in remove:
        files += e["paths"]
        excl = e["real"] - kept_real
        files += [rp for rp in excl if not any(os.path.realpath(p) == rp for p in e["paths"])]
        freed += sum(os.path.getsize(rp) for rp in excl if os.path.exists(rp)) if e["real"] else e["size_bytes"]
    gens_lost = sorted(gid for gid in installed if set(gens[gid][1]["files"].values()) & rm_ids)
    lost = sorted({u for e in remove for u in e["used_by"] if u not in gens} | {f"generator {g}" for g in gens_lost})
    plan = {"remove": sorted(rm_ids), "files": sorted(set(files)), "freed_bytes": freed, "lost_features": lost,
            "generators_lost": gens_lost, "kept_shared": keep, "blocked": blocked,
            "options": {"allow_default": allow_default, "allow_shared": allow_shared}}
    plan["token"] = hashlib.sha256(json.dumps([plan["remove"], plan["files"]], sort_keys=True).encode()).hexdigest()[:16]
    return plan


def execute_removal(plan, consent=False, token=None, log=None):
    """Delete exactly what ``plan`` lists. Requires explicit consent and the plan token."""
    if not consent or token != plan.get("token"):
        raise PermissionError("Usuwanie modeli wymaga wyraźnej zgody użytkownika dla pokazanego planu.")
    fresh = plan_removal(plan["remove"], **plan.get("options", {}))
    if fresh["token"] != plan["token"]:
        raise RuntimeError("Stan modeli zmienił się od pokazania planu — odśwież listę i potwierdź ponownie.")
    removed = []
    for f in plan["files"]:
        p = Path(f)
        if not p.exists() and not p.is_symlink():
            continue
        paths.ensure_inside(p, "usuwanie modelu (menedżer modeli)")
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()
        removed.append(f)
    for mod in ("src.imagegen.models", "src.videogen.models"):
        try:
            from importlib import import_module
            import_module(mod)._write_manifest()
        except Exception:
            pass
    entry = {"removed": removed, "freed_bytes": plan["freed_bytes"], "lost_features": plan["lost_features"]}
    logp = paths.LOGS / "model_manager.log"
    with open(logp, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


if __name__ == "__main__":
    es = entries()
    for e in sorted(es, key=lambda x: (x["stage"], -x["size_bytes"])):
        print(f"{e['stage']:6} {e['id']:34} {e['size_bytes'] / 2 ** 30:7.2f} GiB  {e['status']:14} {'D' if e['default'] else ' '} "
              f"{e['license'][:34]:34} {', '.join(e['used_by'])[:60]}")
    print(json.dumps(summary(es), indent=1))
