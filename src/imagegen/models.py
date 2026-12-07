"""Model registry, installation and status for the P4 image generators.

Files are downloaded directly from Hugging Face into ``models/comfyui/<dir>/``
(resumable HTTP, SHA-256 of the LFS object verified), never through a user
cache on C:. A *generator* is one runnable combination (diffusion model + text
encoder + VAE + workflow); files shared by several generators (e.g. the
Qwen3-4B text encoder of Z-Image Turbo and FLUX.2 Klein) are stored once.
"""
import hashlib
import json
import os
import threading
import time
import urllib.request
from pathlib import Path

from src import paths

COMFY_MODELS = paths.MODELS / "comfyui"
HF = "https://huggingface.co"

# id -> file record. sha256 = HF LFS oid (checked after download).
FILES = {
    "z_image_turbo_bf16": {"repo": "Comfy-Org/Z-Image-Turbo", "path": "split_files/diffusion_models/z_image_turbo_bf16.safetensors",
                           "dir": "diffusion_models", "size": 12309866400, "sha256": "2407613050b809ff"},
    "z_image_turbo_int8": {"repo": "Comfy-Org/Z-Image-Turbo", "path": "split_files/diffusion_models/z_image_turbo_int8_convrot.safetensors",
                           "dir": "diffusion_models", "size": 6201001296, "sha256": "be517ebd47c912a5"},
    "z_image_turbo_nvfp4": {"repo": "Comfy-Org/Z-Image-Turbo", "path": "split_files/diffusion_models/z_image_turbo_nvfp4.safetensors",
                            "dir": "diffusion_models", "size": 4509509600, "sha256": "a553c889dbcb910d"},
    "qwen_3_4b": {"repo": "Comfy-Org/Z-Image-Turbo", "path": "split_files/text_encoders/qwen_3_4b.safetensors",
                  "dir": "text_encoders", "size": 8044982048, "sha256": "6c671498573ac2f7"},
    "qwen_3_4b_fp8_mixed": {"repo": "Comfy-Org/Z-Image-Turbo", "path": "split_files/text_encoders/qwen_3_4b_fp8_mixed.safetensors",
                            "dir": "text_encoders", "size": 5631994051, "sha256": "72450b19758172c5"},
    "qwen_3_4b_fp4_mixed": {"repo": "Comfy-Org/Z-Image-Turbo", "path": "split_files/text_encoders/qwen_3_4b_fp4_mixed.safetensors",
                            "dir": "text_encoders", "size": 3479416193, "sha256": "7ca32dcf07dfe769"},
    "z_image_vae": {"repo": "Comfy-Org/Z-Image-Turbo", "path": "split_files/vae/ae.safetensors",
                    "dir": "vae", "size": 335304388, "sha256": "afc8e28272cd15db"},
    "flux2_klein_4b": {"repo": "Comfy-Org/Flux-2-Klein-4B", "path": "split_files/diffusion_models/flux-2-klein-4b.safetensors",
                       "dir": "diffusion_models", "size": 7751105712, "sha256": "ec3d4e733a771f61"},
    "flux2_klein_4b_fp8": {"repo": "black-forest-labs/FLUX.2-klein-4b-fp8", "path": "flux-2-klein-4b-fp8.safetensors",
                           "dir": "diffusion_models", "size": 4070624520, "sha256": "97ed34fe0567e436"},
    "flux2_vae": {"repo": "Comfy-Org/Flux-2-Klein-4B", "path": "split_files/vae/flux2-vae.safetensors",
                  "dir": "vae", "size": 336211292, "sha256": "868fe7b343cc8f3a"},
    # optional (C): Qwen-Image-Edit-2511, low-VRAM FP8 with ComfyUI offload, Lightning 4-step LoRA
    "qwen_image_edit_2511_fp8mixed": {"repo": "Comfy-Org/Qwen-Image-Edit_ComfyUI",
                                      "path": "split_files/diffusion_models/qwen_image_edit_2511_fp8mixed.safetensors",
                                      "dir": "diffusion_models", "size": 20533762817, "sha256": "c9fdc158e46d3b61"},
    "qwen_2_5_vl_7b_fp8": {"repo": "Comfy-Org/Qwen-Image_ComfyUI", "path": "split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors",
                           "dir": "text_encoders", "size": 9384670680, "sha256": "cb5636d852a0ea6a"},
    "qwen_image_vae": {"repo": "Comfy-Org/Qwen-Image_ComfyUI", "path": "split_files/vae/qwen_image_vae.safetensors",
                       "dir": "vae", "size": 253806246, "sha256": "a70580f0213e6796"},
    "qwen_edit_2511_lightning_4step": {"repo": "lightx2v/Qwen-Image-Edit-2511-Lightning",
                                       "path": "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
                                       "dir": "loras", "size": 849608296, "sha256": "22226e8d05d354bb"},
}

# Runnable generators. "workflow" = builder in workflows.py.
GENERATORS = {
    "zimage_turbo_bf16": {
        "label": "Z-Image Turbo BF16", "family": "zimage", "precision": "bf16",
        "files": {"unet": "z_image_turbo_bf16", "clip": "qwen_3_4b", "vae": "z_image_vae"},
        "workflow": "zimage_t2i", "official_template": "image_z_image_turbo.json",
        "modes": ["t2i"], "license": "Apache-2.0", "model_repo": "Tongyi-MAI/Z-Image-Turbo",
        "dims_multiple": 16},
    "zimage_turbo_int8": {
        "label": "Z-Image Turbo INT8 (convrot)", "family": "zimage", "precision": "int8 + TE fp8_mixed",
        "files": {"unet": "z_image_turbo_int8", "clip": "qwen_3_4b_fp8_mixed", "vae": "z_image_vae"},
        "workflow": "zimage_t2i", "official_template": "image_z_image_turbo_int8.json",
        "modes": ["t2i"], "license": "Apache-2.0", "model_repo": "Tongyi-MAI/Z-Image-Turbo",
        "dims_multiple": 16},
    "zimage_turbo_nvfp4": {
        "label": "Z-Image Turbo NVFP4", "family": "zimage", "precision": "nvfp4 + TE fp8_mixed",
        "files": {"unet": "z_image_turbo_nvfp4", "clip": "qwen_3_4b_fp8_mixed", "vae": "z_image_vae"},
        "workflow": "zimage_t2i", "official_template": "image_z_image_turbo.json (UNET podmieniony na NVFP4)",
        "modes": ["t2i"], "license": "Apache-2.0", "model_repo": "Tongyi-MAI/Z-Image-Turbo",
        "dims_multiple": 16},
    "flux2_klein_4b": {
        "label": "FLUX.2 Klein 4B (distilled, BF16)", "family": "klein", "precision": "bf16",
        "files": {"unet": "flux2_klein_4b", "clip": "qwen_3_4b", "vae": "flux2_vae"},
        "workflow": "klein", "official_template": "image_flux2_klein_text_to_image.json / image_flux2_klein_image_edit_4b_distilled.json",
        "modes": ["t2i", "edit"], "license": "Apache-2.0", "model_repo": "black-forest-labs/FLUX.2-klein-4B",
        "dims_multiple": 16},
    "flux2_klein_4b_fp8": {
        "label": "FLUX.2 Klein 4B (distilled, FP8)", "family": "klein", "precision": "fp8",
        "files": {"unet": "flux2_klein_4b_fp8", "clip": "qwen_3_4b", "vae": "flux2_vae"},
        "workflow": "klein", "official_template": "image_flux2_klein_image_edit_4b_distilled.json",
        "modes": ["t2i", "edit"], "license": "Apache-2.0", "model_repo": "black-forest-labs/FLUX.2-klein-4b-fp8",
        "dims_multiple": 16},
}
GENERATORS["qwen_image_edit_2511"] = {
    "label": "Qwen-Image-Edit-2511 (FP8 mixed + Lightning 4 kroki)", "family": "qwen_edit", "precision": "fp8 mixed (offload) + LoRA bf16",
    "files": {"unet": "qwen_image_edit_2511_fp8mixed", "clip": "qwen_2_5_vl_7b_fp8", "vae": "qwen_image_vae",
              "lora": "qwen_edit_2511_lightning_4step"},
    "workflow": "qwen_edit", "official_template": "image_qwen_image_edit_2511.json (tryb Lightning; latent pusty w rozdzielczości projektu)",
    "modes": ["edit"], "license": "Apache-2.0", "model_repo": "Qwen/Qwen-Image-Edit-2511", "dims_multiple": 16,
    "max_refs": 3, "optional": True}
for _g in GENERATORS.values():
    _g.setdefault("max_refs", 4 if _g["family"] == "klein" else 0)
DEFAULT_T2I = "zimage_turbo_int8"  # P4 benchmark: 2.8 s vs 7.1 s (BF16 does not fit 16 GB with its TE), no visible loss
DEFAULT_EDIT = "flux2_klein_4b_fp8"  # P4 benchmark: identical to BF16 (DINO 0.98-0.99), 25-30 % faster


def file_path(fid):
    f = FILES[fid]
    return COMFY_MODELS / f["dir"] / Path(f["path"]).name


def file_name(fid):
    return Path(FILES[fid]["path"]).name


def file_status(fid):
    p = file_path(fid)
    f = FILES[fid]
    if p.exists():
        size = p.stat().st_size
        return {"id": fid, "installed": size == f["size"], "size": size, "expected": f["size"], "path": str(p)}
    part = p.with_suffix(p.suffix + ".part")
    return {"id": fid, "installed": False, "size": part.stat().st_size if part.exists() else 0, "expected": f["size"], "path": str(p)}


def generator_status(gid):
    g = GENERATORS[gid]
    st = [file_status(fid) for fid in g["files"].values()]
    return {"id": gid, "label": g["label"], "precision": g["precision"], "installed": all(s["installed"] for s in st),
            "size_bytes": sum(FILES[s["id"]]["size"] for s in st), "files": st, "modes": g["modes"],
            "workflow": g["workflow"], "official_template": g["official_template"]}


def disk_usage():
    total = 0
    for p in COMFY_MODELS.rglob("*"):
        if p.is_file():
            total += p.stat().st_size
    return total


class Cancelled(Exception):
    pass


def download_file(fid, progress=None, cancel=None, verify=True):
    """Resumable download of one FILES entry into models/comfyui (SHA-256 checked)."""
    f = FILES[fid]
    dest = paths.ensure_inside(file_path(fid), "pobieranie modelu")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size == f["size"]:
        return dest
    part = dest.with_suffix(dest.suffix + ".part")
    url = f"{HF}/{f['repo']}/resolve/main/{f['path']}"
    have = part.stat().st_size if part.exists() else 0
    req = urllib.request.Request(url, headers={"User-Agent": "VClipMk/0.4", **({"Range": f"bytes={have}-"} if have else {})})
    t0, last = time.time(), 0.0
    with urllib.request.urlopen(req, timeout=60) as r:
        if have and r.status != 206:
            have = 0
        with open(part, "ab" if have else "wb") as out:
            done = have
            while True:
                if cancel is not None and cancel.is_set():
                    raise Cancelled(fid)
                chunk = r.read(1 << 22)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                now = time.time()
                if progress and now - last > 0.5:
                    last = now
                    progress(fid, done, f["size"], (done - have) / max(1e-6, now - t0))
    if part.stat().st_size != f["size"]:
        raise IOError(f"{fid}: rozmiar {part.stat().st_size} != {f['size']}")
    if verify:
        h = hashlib.sha256()
        with open(part, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 24), b""):
                if cancel is not None and cancel.is_set():
                    raise Cancelled(fid)
                h.update(block)
        if not h.hexdigest().startswith(f["sha256"]):
            raise IOError(f"{fid}: SHA-256 {h.hexdigest()[:16]} != {f['sha256']}")
    os.replace(part, dest)
    _write_manifest()
    return dest


def install_generator(gid, progress=None, cancel=None):
    for fid in GENERATORS[gid]["files"].values():
        download_file(fid, progress, cancel)


def remove_generator(gid):
    """Delete files used only by this generator (shared files are kept)."""
    keep = {fid for g, d in GENERATORS.items() if g != gid and generator_status(g)["installed"] for fid in d["files"].values()}
    removed = []
    for fid in GENERATORS[gid]["files"].values():
        if fid in keep:
            continue
        p = file_path(fid)
        if p.exists():
            paths.ensure_inside(p, "usuwanie modelu")
            p.unlink()
            removed.append(fid)
    _write_manifest()
    return removed


def _write_manifest():
    data = {fid: {**FILES[fid], "file": str(file_path(fid).relative_to(paths.ROOT)), "installed": file_status(fid)["installed"]}
            for fid in FILES}
    COMFY_MODELS.mkdir(parents=True, exist_ok=True)
    (COMFY_MODELS / "manifest.json").write_text(json.dumps(data, indent=1), encoding="utf-8")


def download_many(fids, workers=2, log=print):
    """CLI helper: parallel downloads with a simple progress log."""
    errors = {}
    lock = threading.Lock()
    state = {}

    def prog(fid, done, total, speed):
        with lock:
            state[fid] = (done, total, speed)

    def run(fid):
        try:
            download_file(fid, prog)
            log(f"OK {fid}")
        except Exception as e:  # noqa: BLE001
            errors[fid] = repr(e)
            log(f"FAIL {fid}: {e!r}")

    pending = list(fids)
    threads = []
    while pending or any(t.is_alive() for t in threads):
        threads = [t for t in threads if t.is_alive()]
        while pending and len(threads) < workers:
            t = threading.Thread(target=run, args=(pending.pop(0),), daemon=True)
            t.start()
            threads.append(t)
        time.sleep(5)
        with lock:
            log(" | ".join(f"{k} {d / 1e9:.1f}/{t / 1e9:.1f} GB {s / 1e6:.0f} MB/s" for k, (d, t, s) in state.items() if d < t))
    return errors


if __name__ == "__main__":
    import sys
    ids = sys.argv[1:] or list(FILES)
    errs = download_many(ids)
    print(json.dumps(errs, indent=1))
    raise SystemExit(1 if errs else 0)
