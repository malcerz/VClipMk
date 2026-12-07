"""API-format ComfyUI video workflows built strictly from official templates (P5).

No custom nodes are required; every node comes from stock ComfyUI v0.47.3
(``comfy_extras/nodes_wan.py``, ``nodes_lt.py``, ``nodes_lt_audio.py``,
``nodes_lt_upsampler.py``, ``nodes_video.py``):

* ``wan22_5b``  — ``video_wan2_2_5B_ti2v.json`` (I2V + optional T2V + optional
  FastWanFullAttn LoRA + optional tiled VAE).
* ``ltx25``     — ``video_ltx2_5_i2v.json`` (two-stage with 2x spatial upscaler
  or single-stage), ``video_ltx2_5_flf2v.json`` (first+last frame via
  ``LTXVAddGuide`` + ``LTXVCropGuides``), and Audio-to-Video (``LoadAudio`` →
  ``TrimAudioDuration`` → ``LTXVAudioVAEEncode`` → ``SetLatentNoiseMask``).
* ``wan22_14b`` — ``video_wan2_2_14B_i2v.json`` & ``video_wan2_2_14B_flf2v.json``
  (high-noise + low-noise experts, optional LightX2V 4-step LoRA).
"""
import copy
import hashlib
import json

from src.imagegen import workflows as IMG_W
from src.videogen import models as M

WAN_NEG_DEFAULT = (
    "色调艳丽，过曝，静态，细节模糊不清，字幕，风格，作品，画作，画面，静止，整体发灰，"
    "最差质量，低质量，JPEG压缩残留，丑陋的，残缺的，多余的手指，画得不好的手部，"
    "画得不好的脸部，畸形的，毁容的，形态畸形的肢体，手指融合，静止不动的画面，杂乱的背景"
)
LTX_NEG_DEFAULT = (
    "blurry, out of focus, overexposed, low contrast, flickering, distorted proportions, "
    "deformed face, extra limbs, disfigured hands, text, watermark, subtitle, cartoon, CGI"
)
LTX_SIGMAS_STAGE1 = "1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0"
LTX_SIGMAS_STAGE2 = "0.85, 0.7250, 0.4219, 0.0"

VOLATILE = {
    "text", "seed", "noise_seed", "width", "height", "length", "frames_number",
    "image", "start_image", "end_image", "audio", "filename_prefix",
    "start_index", "duration",
}

# Classify ComfyUI node types into benchmark timing buckets (§7).
STAGE_BUCKETS = {
    "loading": {"UNETLoader", "CLIPLoader", "VAELoader", "LoraLoaderModelOnly", "LatentUpscaleModelLoader", "LoadImage", "LoadAudio"},
    "text_encoder": {"CLIPTextEncode", "LTXVConditioning"},
    "denoising": {
        "KSampler", "KSamplerAdvanced", "SamplerCustomAdvanced", "ModelSamplingSD3",
        "Wan22ImageToVideoLatent", "WanImageToVideo", "WanFirstLastFrameToVideo",
        "EmptyLTXVLatentVideo", "LTXVImgToVideoInplace", "LTXVEmptyLatentAudio",
        "LTXVConcatAVLatent", "LTXVSeparateAVLatent", "LTXVLatentUpsampler",
        "LTXVAddGuide", "LTXVCropGuides", "LTXVPreprocess", "LTXVAudioVAEEncode",
        "LTXVDualCFGGuider", "CFGGuider", "ManualSigmas", "RandomNoise",
        "KSamplerSelect", "SamplerEulerAncestral", "ResizeImageMaskNode",
        "SetLatentNoiseMask", "SolidMask", "TrimAudioDuration",
    },
    "vae_decode": {"VAEDecode", "VAEDecodeTiled", "LTXVAudioVAEDecode"},
    "encoding": {"CreateVideo", "SaveVideo"},
}


def node_stage(class_type):
    for bucket, names in STAGE_BUCKETS.items():
        if class_type in names:
            return bucket
    return "other"


def bucket_timings(graph, node_timings):
    """Aggregate per-node timings from ComfyClient.run() into benchmark stage buckets."""
    out = {"loading": 0.0, "text_encoder": 0.0, "denoising": 0.0, "vae_decode": 0.0, "encoding": 0.0, "other": 0.0}
    for nid, dt in (node_timings or {}).items():
        ct = (graph.get(str(nid)) or {}).get("class_type", "")
        out[node_stage(ct)] += float(dt)
    return {k: round(v, 3) for k, v in out.items()}


# ------------------------------------------------------------------ Wan 2.2 TI2V 5B
def wan22_5b(gen, prompt, width, height, num_frames, fps=24, seed=42, start_image=None,
             negative_prompt=None, steps=20, cfg=5.0, sampler=None, scheduler=None,
             shift=8.0, tiled_vae=True, prefix="vclipmk/vid_wan5b", **_):
    """Official ``video_wan2_2_5B_ti2v.json`` graph (I2V if start_image else T2V)."""
    f = M.GENERATORS[gen]["files"]
    neg = negative_prompt if negative_prompt is not None else WAN_NEG_DEFAULT
    use_lora = "lora" in f
    samp = sampler or ("euler" if use_lora else "uni_pc")
    sched = scheduler or "simple"
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": M.file_name(f["unet"]), "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": M.file_name(f["clip"]), "type": "wan", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": M.file_name(f["vae"])}},
    }
    model_ref = ["1", 0]
    if use_lora:
        g["4"] = {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": model_ref, "lora_name": M.file_name(f["lora"]), "strength_model": 1.0}}
        model_ref = ["4", 0]
    g["5"] = {"class_type": "ModelSamplingSD3", "inputs": {"model": model_ref, "shift": float(shift)}}
    g["6"] = {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}}
    g["7"] = {"class_type": "CLIPTextEncode", "inputs": {"text": neg, "clip": ["2", 0]}}
    lat_in = {"vae": ["3", 0], "width": int(width), "height": int(height), "length": int(num_frames), "batch_size": 1}
    if start_image:
        g["8"] = {"class_type": "LoadImage", "inputs": {"image": start_image}}
        lat_in["start_image"] = ["8", 0]
    g["9"] = {"class_type": "Wan22ImageToVideoLatent", "inputs": lat_in}
    g["10"] = {"class_type": "KSampler", "inputs": {
        "model": ["5", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["9", 0],
        "seed": int(seed), "steps": int(steps), "cfg": float(cfg),
        "sampler_name": samp, "scheduler": sched, "denoise": 1.0,
    }}
    if tiled_vae:
        g["11"] = {"class_type": "VAEDecodeTiled", "inputs": {
            "samples": ["10", 0], "vae": ["3", 0], "tile_size": 512, "overlap": 64, "temporal_size": 64, "temporal_overlap": 8}}
    else:
        g["11"] = {"class_type": "VAEDecode", "inputs": {"samples": ["10", 0], "vae": ["3", 0]}}
    g["12"] = {"class_type": "CreateVideo", "inputs": {"images": ["11", 0], "fps": float(fps)}}
    g["13"] = {"class_type": "SaveVideo", "inputs": {
        "video": ["12", 0], "filename_prefix": prefix, "format": "mp4", "codec": "h264"}}
    return g


# ------------------------------------------------------------------ LTX-2.5 Distilled
def ltx25(gen, prompt, width, height, num_frames, fps=24, seed=42, start_image=None,
          end_image=None, audio_input=None, audio_start=0.0, negative_prompt=None,
          stages="two_stage", cfg=1.0, sampler=None, tiled_vae=True, img_strength=0.7,
          stage2_img_strength=1.0, include_model_audio=False, prefix="vclipmk/vid_ltx25", **_):
    """Official LTX-2.5 Distilled workflow (single-stage, two-stage, I2V, T2V, FLF2V, A2V).

    NOTE: ``include_model_audio=False`` by default so model-synthesized sound
    never replaces the original music track (§4).
    """
    f = M.GENERATORS[gen]["files"]
    neg = negative_prompt if negative_prompt is not None else LTX_NEG_DEFAULT
    two_stage = (stages == "two_stage") and not end_image
    w1 = int(width // 2) if two_stage else int(width)
    h1 = int(height // 2) if two_stage else int(height)
    samp_name = sampler or "euler_ancestral"

    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": M.file_name(f["unet"]), "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": M.file_name(f["clip"]), "type": "ltxv", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": M.file_name(f["vae"])}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": M.file_name(f["audio_vae"])}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": neg, "clip": ["2", 0]}},
        "7": {"class_type": "LTXVConditioning", "inputs": {"positive": ["5", 0], "negative": ["6", 0], "frame_rate": float(fps)}},
        "8": {"class_type": "EmptyLTXVLatentVideo", "inputs": {"width": w1, "height": h1, "length": int(num_frames), "batch_size": 1}},
    }

    pos_ref, neg_ref, vlat_ref = ["7", 0], ["7", 1], ["8", 0]
    used_guides = False
    preproc_start = None

    if start_image and end_image:
        # Official FLF2V (video_ltx2_5_flf2v.json): LTXVAddGuide at frame 0 and frame -1
        used_guides = True
        g["20"] = {"class_type": "LoadImage", "inputs": {"image": start_image}}
        g["21"] = {"class_type": "LTXVPreprocess", "inputs": {"image": ["20", 0], "img_compression": 18}}
        g["22"] = {"class_type": "LoadImage", "inputs": {"image": end_image}}
        g["23"] = {"class_type": "LTXVPreprocess", "inputs": {"image": ["22", 0], "img_compression": 18}}
        g["24"] = {"class_type": "LTXVAddGuide", "inputs": {
            "positive": pos_ref, "negative": neg_ref, "vae": ["3", 0], "latent": vlat_ref,
            "image": ["21", 0], "frame_idx": 0, "strength": float(img_strength)}}
        g["25"] = {"class_type": "LTXVAddGuide", "inputs": {
            "positive": ["24", 0], "negative": ["24", 1], "vae": ["3", 0], "latent": ["24", 2],
            "image": ["23", 0], "frame_idx": -1, "strength": float(img_strength)}}
        pos_ref, neg_ref, vlat_ref = ["25", 0], ["25", 1], ["25", 2]
    elif start_image:
        g["20"] = {"class_type": "LoadImage", "inputs": {"image": start_image}}
        g["21"] = {"class_type": "LTXVPreprocess", "inputs": {"image": ["20", 0], "img_compression": 18}}
        preproc_start = ["21", 0]
        g["22"] = {"class_type": "LTXVImgToVideoInplace", "inputs": {
            "vae": ["3", 0], "image": preproc_start, "latent": vlat_ref,
            "strength": float(img_strength), "bypass": False}}
        vlat_ref = ["22", 0]

    # Audio latent: empty (normal I2V/T2V/FLF2V) OR encoded real music clip (A2V experiment, §15)
    if audio_input:
        dur_s = round(int(num_frames) / float(fps), 3)
        g["30"] = {"class_type": "LoadAudio", "inputs": {"audio": audio_input}}
        g["31"] = {"class_type": "TrimAudioDuration", "inputs": {
            "audio": ["30", 0], "start_index": float(audio_start), "duration": float(dur_s)}}
        g["32"] = {"class_type": "LTXVAudioVAEEncode", "inputs": {"audio": ["31", 0], "audio_vae": ["4", 0]}}
        g["33"] = {"class_type": "SolidMask", "inputs": {"value": 0.0, "width": int(width), "height": int(height)}}
        g["34"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["32", 0], "mask": ["33", 0]}}
        alat_ref = ["34", 0]
    else:
        g["30"] = {"class_type": "LTXVEmptyLatentAudio", "inputs": {
            "audio_vae": ["4", 0], "frames_number": int(num_frames), "frame_rate": int(round(fps)), "batch_size": 1}}
        alat_ref = ["30", 0]

    # Stage 1 sampling (8 distilled steps)
    g["40"] = {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": vlat_ref, "audio_latent": alat_ref}}
    g["41"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": int(seed)}}
    g["42"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": samp_name}}
    g["43"] = {"class_type": "ManualSigmas", "inputs": {"sigmas": LTX_SIGMAS_STAGE1}}
    g["44"] = {"class_type": "LTXVDualCFGGuider", "inputs": {
        "model": ["1", 0], "positive": pos_ref, "negative": neg_ref,
        "video_cfg": float(cfg), "audio_cfg": float(cfg)}}
    g["45"] = {"class_type": "SamplerCustomAdvanced", "inputs": {
        "noise": ["41", 0], "guider": ["44", 0], "sampler": ["42", 0], "sigmas": ["43", 0], "latent_image": ["40", 0]}}
    g["46"] = {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["45", 0]}}

    final_vlat = ["46", 0]
    final_alat = ["46", 1]

    if used_guides:
        g["47"] = {"class_type": "LTXVCropGuides", "inputs": {
            "positive": pos_ref, "negative": neg_ref, "latent": final_vlat}}
        final_vlat = ["47", 2]

    if two_stage:
        # Stage 2: 2x latent spatial upscaler + 3-step refinement
        g["50"] = {"class_type": "LatentUpscaleModelLoader", "inputs": {"model_name": M.file_name(f["upscaler"])}}
        g["51"] = {"class_type": "LTXVLatentUpsampler", "inputs": {
            "samples": final_vlat, "upscale_model": ["50", 0], "vae": ["3", 0]}}
        up_ref = ["51", 0]
        if preproc_start is not None:
            g["52"] = {"class_type": "LTXVImgToVideoInplace", "inputs": {
                "vae": ["3", 0], "image": preproc_start, "latent": up_ref,
                "strength": float(stage2_img_strength), "bypass": False}}
            up_ref = ["52", 0]
        g["53"] = {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": up_ref, "audio_latent": final_alat}}
        g["54"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": 42}}
        g["55"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": samp_name}}
        g["56"] = {"class_type": "ManualSigmas", "inputs": {"sigmas": LTX_SIGMAS_STAGE2}}
        g["57"] = {"class_type": "LTXVDualCFGGuider", "inputs": {
            "model": ["1", 0], "positive": pos_ref, "negative": neg_ref,
            "video_cfg": float(cfg), "audio_cfg": float(cfg)}}
        g["58"] = {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["54", 0], "guider": ["57", 0], "sampler": ["55", 0], "sigmas": ["56", 0], "latent_image": ["53", 0]}}
        g["59"] = {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["58", 0]}}
        final_vlat = ["59", 0]
        final_alat = ["59", 1]

    # Decode video (tiled by default for 16 GB VRAM safety)
    if tiled_vae:
        g["70"] = {"class_type": "VAEDecodeTiled", "inputs": {
            "samples": final_vlat, "vae": ["3", 0], "tile_size": 512, "overlap": 64, "temporal_size": 64, "temporal_overlap": 16}}
    else:
        g["70"] = {"class_type": "VAEDecode", "inputs": {"samples": final_vlat, "vae": ["3", 0]}}

    cv_in = {"images": ["70", 0], "fps": float(fps)}
    if include_model_audio:
        g["71"] = {"class_type": "LTXVAudioVAEDecode", "inputs": {"samples": final_alat, "audio_vae": ["4", 0]}}
        cv_in["audio"] = ["71", 0]
    g["72"] = {"class_type": "CreateVideo", "inputs": cv_in}
    g["73"] = {"class_type": "SaveVideo", "inputs": {
        "video": ["72", 0], "filename_prefix": prefix, "format": "mp4", "codec": "h264"}}
    return g


# ------------------------------------------------------------------ Wan 2.2 I2V A14B (Model C, optional)
def wan22_14b(gen, prompt, width, height, num_frames, fps=16, seed=42, start_image=None,
              end_image=None, negative_prompt=None, steps=20, cfg=3.5, sampler=None,
              scheduler=None, shift=5.0, tiled_vae=True, prefix="vclipmk/vid_wan14b", **_):
    """Official ``video_wan2_2_14B_i2v.json`` / ``flf2v.json`` (high-noise + low-noise experts)."""
    if not start_image:
        raise ValueError("Wan 2.2 I2V A14B wymaga obrazu początkowego (start_image)")
    f = M.GENERATORS[gen]["files"]
    neg = negative_prompt if negative_prompt is not None else WAN_NEG_DEFAULT
    use_lora = "lora_high" in f and "lora_low" in f
    total_steps = int(steps)
    split_step = max(1, total_steps // 2)
    samp = sampler or "euler"
    sched = scheduler or "simple"

    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": M.file_name(f["unet_high"]), "weight_dtype": "default"}},
        "2": {"class_type": "UNETLoader", "inputs": {"unet_name": M.file_name(f["unet_low"]), "weight_dtype": "default"}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": M.file_name(f["clip"]), "type": "wan", "device": "default"}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": M.file_name(f["vae"])}},
    }
    mh, ml = ["1", 0], ["2", 0]
    if use_lora:
        g["5"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": mh, "lora_name": M.file_name(f["lora_high"]), "strength_model": 1.0}}
        g["6"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ml, "lora_name": M.file_name(f["lora_low"]), "strength_model": 1.0}}
        mh, ml = ["5", 0], ["6", 0]
    g["7"] = {"class_type": "ModelSamplingSD3", "inputs": {"model": mh, "shift": float(shift)}}
    g["8"] = {"class_type": "ModelSamplingSD3", "inputs": {"model": ml, "shift": float(shift)}}
    g["9"] = {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["3", 0]}}
    g["10"] = {"class_type": "CLIPTextEncode", "inputs": {"text": neg, "clip": ["3", 0]}}
    g["11"] = {"class_type": "LoadImage", "inputs": {"image": start_image}}

    if end_image:
        g["12"] = {"class_type": "LoadImage", "inputs": {"image": end_image}}
        g["13"] = {"class_type": "WanFirstLastFrameToVideo", "inputs": {
            "positive": ["9", 0], "negative": ["10", 0], "vae": ["4", 0],
            "width": int(width), "height": int(height), "length": int(num_frames), "batch_size": 1,
            "start_image": ["11", 0], "end_image": ["12", 0],
        }}
    else:
        g["13"] = {"class_type": "WanImageToVideo", "inputs": {
            "positive": ["9", 0], "negative": ["10", 0], "vae": ["4", 0],
            "width": int(width), "height": int(height), "length": int(num_frames), "batch_size": 1,
            "start_image": ["11", 0],
        }}

    g["14"] = {"class_type": "KSamplerAdvanced", "inputs": {
        "add_noise": "enable", "noise_seed": int(seed), "steps": total_steps, "cfg": float(cfg),
        "sampler_name": samp, "scheduler": sched, "model": ["7", 0],
        "positive": ["13", 0], "negative": ["13", 1], "latent_image": ["13", 2],
        "start_at_step": 0, "end_at_step": split_step, "return_with_leftover_noise": "enable",
    }}
    g["15"] = {"class_type": "KSamplerAdvanced", "inputs": {
        "add_noise": "disable", "noise_seed": 0, "steps": total_steps, "cfg": float(cfg),
        "sampler_name": samp, "scheduler": sched, "model": ["8", 0],
        "positive": ["13", 0], "negative": ["13", 1], "latent_image": ["14", 0],
        "start_at_step": split_step, "end_at_step": total_steps, "return_with_leftover_noise": "disable",
    }}
    if tiled_vae:
        g["16"] = {"class_type": "VAEDecodeTiled", "inputs": {
            "samples": ["15", 0], "vae": ["4", 0], "tile_size": 512, "overlap": 64, "temporal_size": 64, "temporal_overlap": 8}}
    else:
        g["16"] = {"class_type": "VAEDecode", "inputs": {"samples": ["15", 0], "vae": ["4", 0]}}
    g["17"] = {"class_type": "CreateVideo", "inputs": {"images": ["16", 0], "fps": float(fps)}}
    g["18"] = {"class_type": "SaveVideo", "inputs": {
        "video": ["17", 0], "filename_prefix": prefix, "format": "mp4", "codec": "h264"}}
    return g


BUILDERS = {"wan22_5b": wan22_5b, "ltx25": ltx25, "wan22_14b": wan22_14b}


def build(gen, prompt, width, height, num_frames, fps=24, seed=42, **kw):
    g = M.GENERATORS[gen]
    return BUILDERS[g["workflow"]](gen, prompt, width, height, num_frames, fps=fps, seed=seed, **kw)


def adapt(graph, object_info):
    return IMG_W.adapt(graph, object_info)


def template_hash(graph):
    g = copy.deepcopy(graph)
    for n in g.values():
        for k in list(n["inputs"]):
            if k in VOLATILE:
                n["inputs"][k] = "*"
    return hashlib.sha256(json.dumps(g, sort_keys=True).encode()).hexdigest()[:16]


def graph_hash(graph):
    return hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest()[:16]
