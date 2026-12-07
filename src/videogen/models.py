"""Model registry, disk-reserve guard, and installation for P5 video generators.

All files are stored exclusively inside ``J:\\VClipMk\\models\\comfyui\\`` alongside
the P4 image models (shared ComfyUI instance, zero writes to C:). Before every
download, free space on the project volume is verified so that at least
``MIN_RESERVE_BYTES`` (100 GB) remains available.
"""
import hashlib
import json
import os
import shutil
import threading
import time
import urllib.request
from pathlib import Path

from src import paths

COMFY_MODELS = paths.MODELS / "comfyui"
HF = "https://huggingface.co"
MIN_RESERVE_BYTES = 100 * 1024 ** 3  # 100 GiB production reserve on J:

# id -> file record (exact byte size & LFS SHA-256 prefix verified against Hugging Face).
FILES = {
    # --- Model A: Wan 2.2 TI2V 5B ---
    "wan22_ti2v_5b_fp16": {
        "repo": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
        "path": "split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors",
        "dir": "diffusion_models", "size": 9999658848, "sha256": "456f901338bd9ead",
    },
    "wan22_ti2v_5b_fp8": {
        "repo": "Kijai/WanVideo_comfy_fp8_scaled",
        "path": "TI2V/Wan2_2-TI2V-5B_fp8_e4m3fn_scaled_KJ.safetensors",
        "dir": "diffusion_models", "size": 5277255650, "sha256": "a83f54a2450d5471",
    },
    "wan22_ti2v_5b_fastwan_lora": {
        "repo": "Kijai/WanVideo_comfy",
        "path": "FastWan/Wan2_2_5B_FastWanFullAttn_lora_rank_128_bf16.safetensors",
        "dir": "loras", "size": 660874456, "sha256": "79290493711b022e",
    },
    "umt5_xxl_fp8": {
        "repo": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
        "path": "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
        "dir": "text_encoders", "size": 6735906897, "sha256": "c3355d30191f1f06",
    },
    "wan22_vae": {
        "repo": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
        "path": "split_files/vae/wan2.2_vae.safetensors",
        "dir": "vae", "size": 1409400960, "sha256": "e40321bd36b97099",
    },
    # --- Model B: LTX-2.5 Distilled (Blackwell NVFP4 + INT8 ConvRot) ---
    "ltx25_distilled_nvfp4": {
        "repo": "comfyicu/LTX-2.5",
        "path": "diffusion_models/ltx-2.5-22b-distilled-transformer-nvfp4.safetensors",
        "dir": "diffusion_models", "size": 18721732720, "sha256": "82d44eb8c9b5b903",
    },
    "ltx25_distilled_int8": {
        "repo": "comfyicu/LTX-2.5",
        "path": "diffusion_models/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors",
        "dir": "diffusion_models", "size": 21504034224, "sha256": "c4279eeff115cbea",
    },
    "gemma4_12b_ltx25_int8": {
        "repo": "comfyicu/LTX-2.5",
        "path": "text_encoders/gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors",
        "dir": "text_encoders", "size": 15372971786, "sha256": "09a89e084de1a149",
    },
    "ltx25_video_vae_conv_bf16": {
        "repo": "comfyicu/LTX-2.5",
        "path": "vae/ltx-2.5-video-vae-conv-bf16.safetensors",
        "dir": "vae", "size": 1452269922, "sha256": "685b06ee3d9b2039",
    },
    "ltx25_video_vae_bf16": {
        "repo": "comfyicu/LTX-2.5",
        "path": "vae/ltx-2.5-video-vae-bf16.safetensors",
        "dir": "vae", "size": 1472223346, "sha256": "847e14ca7f3355de",
    },
    "ltx25_audio_vae_bf16": {
        "repo": "comfyicu/LTX-2.5",
        "path": "vae/ltx-2.5-audio-vae-bf16.safetensors",
        "dir": "vae", "size": 364866540, "sha256": "c52733d37f6a7fb7",
    },
    "ltx25_spatial_upscaler_x2": {
        "repo": "comfyicu/LTX-2.5",
        "path": "latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors",
        "dir": "latent_upscale_models", "size": 995778752, "sha256": "eb5a71fe4068ee87",
    },
    # --- Model C (optional): Wan 2.2 I2V A14B FP8 + LightX2V 4-step LoRA ---
    "wan22_i2v_14b_high_fp8": {
        "repo": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
        "path": "split_files/diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
        "dir": "diffusion_models", "size": 14294742832, "sha256": "6122e79d55e0f235",
    },
    "wan22_i2v_14b_low_fp8": {
        "repo": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
        "path": "split_files/diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors",
        "dir": "diffusion_models", "size": 14294742832, "sha256": "5471a457b6ac4042",
    },
    "wan22_i2v_14b_lightx2v_high": {
        "repo": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
        "path": "split_files/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors",
        "dir": "loras", "size": 1226977424, "sha256": "d176c808d6fc4619",
    },
    "wan22_i2v_14b_lightx2v_low": {
        "repo": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
        "path": "split_files/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors",
        "dir": "loras", "size": 1226977424, "sha256": "024f21de095bc8fa",
    },
    "wan21_vae": {
        "repo": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
        "path": "split_files/vae/wan_2.1_vae.safetensors",
        "dir": "vae", "size": 253815318, "sha256": "2fc39d31359a4b0a",
    },
}

# Runnable video generator configurations.
GENERATORS = {
    "wan22_ti2v_5b_fp16": {
        "label": "Wan 2.2 TI2V 5B (FP16)",
        "family": "wan22_5b", "version": "2.2-TI2V-5B", "precision": "fp16 + TE fp8_scaled",
        "files": {"unet": "wan22_ti2v_5b_fp16", "clip": "umt5_xxl_fp8", "vae": "wan22_vae"},
        "workflow": "wan22_5b", "official_template": "video_wan2_2_5B_ti2v.json",
        "modes": ["i2v", "t2v"], "license": "Apache-2.0", "model_repo": "Wan-AI/Wan2.2-TI2V-5B",
        "dims_multiple": 32, "frame_step": 4, "frame_offset": 1, "native_fps": 24,
        "recommended_480p": (832, 480), "recommended_720p": (1280, 704),
    },
    "wan22_ti2v_5b_fp8": {
        "label": "Wan 2.2 TI2V 5B (FP8 scaled)",
        "family": "wan22_5b", "version": "2.2-TI2V-5B", "precision": "fp8_e4m3fn_scaled + TE fp8_scaled",
        "files": {"unet": "wan22_ti2v_5b_fp8", "clip": "umt5_xxl_fp8", "vae": "wan22_vae"},
        "workflow": "wan22_5b", "official_template": "video_wan2_2_5B_ti2v.json (FP8 UNET)",
        "modes": ["i2v", "t2v"], "license": "Apache-2.0", "model_repo": "Wan-AI/Wan2.2-TI2V-5B",
        "dims_multiple": 32, "frame_step": 4, "frame_offset": 1, "native_fps": 24,
        "recommended_480p": (832, 480), "recommended_720p": (1280, 704),
    },
    "wan22_ti2v_5b_fast": {
        "label": "Wan 2.2 TI2V 5B (FP8 + FastWan LoRA)",
        "family": "wan22_5b", "version": "2.2-TI2V-5B-FastWan", "precision": "fp8_scaled + LoRA bf16 (6–8 kroków)",
        "files": {"unet": "wan22_ti2v_5b_fp8", "clip": "umt5_xxl_fp8", "vae": "wan22_vae", "lora": "wan22_ti2v_5b_fastwan_lora"},
        "workflow": "wan22_5b", "official_template": "video_wan2_2_5B_ti2v.json + FastWanFullAttn LoRA",
        "modes": ["i2v", "t2v"], "license": "Apache-2.0", "model_repo": "FastVideo/FastWan2.2-TI2V-5B-FullAttn",
        "dims_multiple": 32, "frame_step": 4, "frame_offset": 1, "native_fps": 24,
        "recommended_480p": (832, 480), "recommended_720p": (1280, 704),
    },
    "ltx25_nvfp4": {
        "label": "LTX-2.5 22B Distilled (NVFP4, Blackwell)",
        "family": "ltx25", "version": "2.5.0-distilled", "precision": "nvfp4 + TE int8_convrot + ConvVAE bf16",
        "files": {
            "unet": "ltx25_distilled_nvfp4", "clip": "gemma4_12b_ltx25_int8",
            "vae": "ltx25_video_vae_conv_bf16", "audio_vae": "ltx25_audio_vae_bf16",
            "upscaler": "ltx25_spatial_upscaler_x2",
        },
        "workflow": "ltx25", "official_template": "video_ltx2_5_i2v.json / video_ltx2_5_flf2v.json (NVFP4)",
        "modes": ["i2v", "t2v", "flf2v", "a2v"], "license": "LTX-2.x Community License",
        "model_repo": "Lightricks/LTX-2.5",
        "dims_multiple": 32, "dims_multiple_two_stage": 64, "frame_step": 8, "frame_offset": 1, "native_fps": 24,
        "recommended_480p": (832, 448), "recommended_720p": (1280, 704),
    },
    "ltx25_nvfp4_diffvae": {
        "label": "LTX-2.5 22B Distilled (NVFP4 + DiffVAE)",
        "family": "ltx25", "version": "2.5.0-distilled", "precision": "nvfp4 + TE int8_convrot + DiffVAE bf16",
        "files": {
            "unet": "ltx25_distilled_nvfp4", "clip": "gemma4_12b_ltx25_int8",
            "vae": "ltx25_video_vae_bf16", "audio_vae": "ltx25_audio_vae_bf16",
            "upscaler": "ltx25_spatial_upscaler_x2",
        },
        "workflow": "ltx25", "official_template": "video_ltx2_5_i2v.json (NVFP4 + DiffVAE)",
        "modes": ["i2v", "t2v", "flf2v", "a2v"], "license": "LTX-2.x Community License",
        "model_repo": "Lightricks/LTX-2.5",
        "dims_multiple": 32, "dims_multiple_two_stage": 64, "frame_step": 8, "frame_offset": 1, "native_fps": 24,
        "recommended_480p": (832, 448), "recommended_720p": (1280, 704),
    },
    "ltx25_int8": {
        "label": "LTX-2.5 22B Distilled (INT8 ConvRot)",
        "family": "ltx25", "version": "2.5.0-distilled", "precision": "int8_convrot + TE int8_convrot + ConvVAE bf16",
        "files": {
            "unet": "ltx25_distilled_int8", "clip": "gemma4_12b_ltx25_int8",
            "vae": "ltx25_video_vae_conv_bf16", "audio_vae": "ltx25_audio_vae_bf16",
            "upscaler": "ltx25_spatial_upscaler_x2",
        },
        "workflow": "ltx25", "official_template": "video_ltx2_5_i2v.json / video_ltx2_5_flf2v.json",
        "modes": ["i2v", "t2v", "flf2v", "a2v"], "license": "LTX-2.x Community License",
        "model_repo": "Lightricks/LTX-2.5",
        "dims_multiple": 32, "dims_multiple_two_stage": 64, "frame_step": 8, "frame_offset": 1, "native_fps": 24,
        "recommended_480p": (832, 448), "recommended_720p": (1280, 704),
    },
    "ltx25_int8_diffvae": {
        "label": "LTX-2.5 22B Distilled (INT8 ConvRot + DiffVAE)",
        "family": "ltx25", "version": "2.5.0-distilled", "precision": "int8_convrot + TE int8_convrot + DiffVAE bf16",
        "files": {
            "unet": "ltx25_distilled_int8", "clip": "gemma4_12b_ltx25_int8",
            "vae": "ltx25_video_vae_bf16", "audio_vae": "ltx25_audio_vae_bf16",
            "upscaler": "ltx25_spatial_upscaler_x2",
        },
        "workflow": "ltx25", "official_template": "video_ltx2_5_i2v.json (oficjalny DiffVAE)",
        "modes": ["i2v", "t2v", "flf2v", "a2v"], "license": "LTX-2.x Community License",
        "model_repo": "Lightricks/LTX-2.5",
        "dims_multiple": 32, "dims_multiple_two_stage": 64, "frame_step": 8, "frame_offset": 1, "native_fps": 24,
        "recommended_480p": (832, 448), "recommended_720p": (1280, 704),
    },
    "wan22_i2v_14b_fp8": {
        "label": "Wan 2.2 I2V A14B (FP8, high+low noise)",
        "family": "wan22_14b", "version": "2.2-I2V-A14B", "precision": "fp8_scaled (high+low) + TE fp8_scaled",
        "files": {
            "unet_high": "wan22_i2v_14b_high_fp8", "unet_low": "wan22_i2v_14b_low_fp8",
            "clip": "umt5_xxl_fp8", "vae": "wan21_vae",
        },
        "workflow": "wan22_14b", "official_template": "video_wan2_2_14B_i2v.json / video_wan2_2_14B_flf2v.json",
        "modes": ["i2v", "flf2v"], "license": "Apache-2.0", "model_repo": "Wan-AI/Wan2.2-I2V-A14B",
        "dims_multiple": 16, "frame_step": 4, "frame_offset": 1, "native_fps": 16,
        "recommended_480p": (832, 480), "recommended_720p": (1280, 720),
        "optional": True,
    },
    "wan22_i2v_14b_lightx2v": {
        "label": "Wan 2.2 I2V A14B (FP8 + LightX2V 4 kroki)",
        "family": "wan22_14b", "version": "2.2-I2V-A14B-LightX2V", "precision": "fp8_scaled + LightX2V LoRA (4 kroki)",
        "files": {
            "unet_high": "wan22_i2v_14b_high_fp8", "unet_low": "wan22_i2v_14b_low_fp8",
            "lora_high": "wan22_i2v_14b_lightx2v_high", "lora_low": "wan22_i2v_14b_lightx2v_low",
            "clip": "umt5_xxl_fp8", "vae": "wan21_vae",
        },
        "workflow": "wan22_14b", "official_template": "video_wan2_2_14B_i2v.json (tryb LightX2V)",
        "modes": ["i2v", "flf2v"], "license": "Apache-2.0", "model_repo": "Wan-AI/Wan2.2-I2V-A14B",
        "dims_multiple": 16, "frame_step": 4, "frame_offset": 1, "native_fps": 16,
        "recommended_480p": (832, 480), "recommended_720p": (1280, 720),
        "optional": True,
    },
}

# Verified defaults from RTX 5070 Ti benchmark + 10-scene motion quality test (P5 §7-§8):
DEFAULT_PREVIEW = "ltx25_int8"
DEFAULT_STANDARD = "ltx25_int8"
DEFAULT_QUALITY = "ltx25_int8_diffvae"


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
    return {
        "id": gid, "label": g["label"], "family": g["family"], "version": g["version"],
        "precision": g["precision"], "installed": all(s["installed"] for s in st),
        "size_bytes": sum(FILES[s["id"]]["size"] for s in st), "files": st,
        "modes": g["modes"], "workflow": g["workflow"], "official_template": g["official_template"],
        "license": g["license"], "optional": bool(g.get("optional")),
        "dims_multiple": g["dims_multiple"], "frame_step": g["frame_step"],
        "frame_offset": g["frame_offset"], "native_fps": g["native_fps"],
    }


def check_disk_reserve(required_bytes, reserve_bytes=MIN_RESERVE_BYTES):
    """Ensure downloading ``required_bytes`` leaves at least ``reserve_bytes`` free on J:."""
    free = shutil.disk_usage(paths.ROOT).free
    after = free - int(required_bytes)
    if after < reserve_bytes:
        raise IOError(
            f"Za mało wolnego miejsca na {paths.ROOT}: wolne {free / 1e9:.1f} GB, "
            f"potrzeba {required_bytes / 1e9:.1f} GB, wymagana rezerwa {reserve_bytes / 1e9:.0f} GB."
        )
    return {"free_bytes": free, "required_bytes": int(required_bytes), "after_bytes": after}


def disk_usage():
    """Total size of installed P5 video model files (unique files counted once)."""
    total = 0
    for fid in FILES:
        p = file_path(fid)
        if p.exists():
            total += p.stat().st_size
    return total


class Cancelled(Exception):
    pass


def download_file(fid, progress=None, cancel=None, verify=True, reserve_bytes=MIN_RESERVE_BYTES, max_retries=10):
    """Resumable HTTP download into models/comfyui/<dir> with disk reserve, stall-retry & SHA-256 verification."""
    f = FILES[fid]
    dest = paths.ensure_inside(file_path(fid), "pobieranie modelu wideo")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size == f["size"]:
        return dest
    part = dest.with_suffix(dest.suffix + ".part")
    url = f"{HF}/{f['repo']}/resolve/main/{f['path']}"
    for attempt in range(1, max_retries + 1):
        have = part.stat().st_size if part.exists() else 0
        if have >= f["size"]:
            break
        need = max(0, f["size"] - have)
        check_disk_reserve(need, reserve_bytes=reserve_bytes)
        headers = {"User-Agent": "VClipMk/0.5"}
        if have:
            headers["Range"] = f"bytes={have}-"
        req = urllib.request.Request(url, headers=headers)
        t0, last = time.time(), 0.0
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                if have and r.status != 206:
                    have = 0
                with open(part, "ab" if have else "wb") as out:
                    done = have
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise Cancelled(fid)
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                        done += len(chunk)
                        now = time.time()
                        if progress and now - last > 0.5:
                            last = now
                            progress(fid, done, f["size"], (done - have) / max(1e-6, now - t0))
        except Cancelled:
            raise
        except Exception:
            if attempt >= max_retries:
                raise
            time.sleep(min(10, attempt * 2))
            continue
        if part.exists() and part.stat().st_size == f["size"]:
            break
        if attempt >= max_retries:
            break
        time.sleep(2)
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
    fids = list(dict.fromkeys(GENERATORS[gid]["files"].values()))
    missing_bytes = sum(max(0, FILES[fid]["size"] - file_status(fid)["size"]) for fid in fids if not file_status(fid)["installed"])
    check_disk_reserve(missing_bytes)
    for fid in fids:
        download_file(fid, progress=progress, cancel=cancel)


def remove_generator(gid):
    """Remove files exclusively used by ``gid`` (keep files shared with other installed generators)."""
    keep = {fid for g, d in GENERATORS.items() if g != gid and generator_status(g)["installed"] for fid in d["files"].values()}
    removed = []
    for fid in GENERATORS[gid]["files"].values():
        if fid in keep:
            continue
        p = file_path(fid)
        if p.exists():
            paths.ensure_inside(p, "usuwanie modelu wideo")
            p.unlink()
            removed.append(fid)
    _write_manifest()
    return removed


def _write_manifest():
    p = COMFY_MODELS / "video_manifest.json"
    data = {
        fid: {**FILES[fid], "file": str(file_path(fid).relative_to(paths.ROOT)), "installed": file_status(fid)["installed"]}
        for fid in FILES
    }
    COMFY_MODELS.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def download_many(fids, workers=2, log=print):
    """Parallel resumable downloader with disk-reserve check and progress log."""
    uniq = list(dict.fromkeys(fids))
    need = sum(max(0, FILES[fid]["size"] - file_status(fid)["size"]) for fid in uniq if not file_status(fid)["installed"])
    info = check_disk_reserve(need)
    log(f"Rezerwa J:: wolne {info['free_bytes']/1e9:.1f} GB, do pobrania {need/1e9:.1f} GB, po pobraniu {info['after_bytes']/1e9:.1f} GB")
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

    pending = list(uniq)
    threads = []
    while pending or any(t.is_alive() for t in threads):
        threads = [t for t in threads if t.is_alive()]
        while pending and len(threads) < workers:
            t = threading.Thread(target=run, args=(pending.pop(0),), daemon=True)
            t.start()
            threads.append(t)
        time.sleep(5)
        with lock:
            line = " | ".join(f"{k} {d / 1e9:.1f}/{t / 1e9:.1f} GB {s / 1e6:.0f} MB/s" for k, (d, t, s) in state.items() if d < t)
            if line:
                log(line)
    _write_manifest()
    return errors


if __name__ == "__main__":
    import sys
    ids = sys.argv[1:] or [
        "wan22_ti2v_5b_fp16", "wan22_ti2v_5b_fp8", "wan22_ti2v_5b_fastwan_lora", "umt5_xxl_fp8", "wan22_vae",
        "ltx25_distilled_nvfp4", "ltx25_distilled_int8", "gemma4_12b_ltx25_int8",
        "ltx25_video_vae_conv_bf16", "ltx25_video_vae_bf16", "ltx25_audio_vae_bf16", "ltx25_spatial_upscaler_x2",
    ]
    errs = download_many(ids, workers=2)
    print(json.dumps(errs, indent=1))
    raise SystemExit(1 if errs else 0)
