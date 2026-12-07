"""API-format ComfyUI graphs built from the official workflow templates
(Comfy-Org/workflow_templates, copies in ``templates_official/``):

* ``zimage_t2i``  — image_z_image_turbo.json: UNETLoader → ModelSamplingAuraFlow(shift 3)
  → KSampler(8 steps, cfg 1, res_multistep/simple), negative = ConditioningZeroOut,
  EmptySD3LatentImage, CLIPLoader type lumina2.
* ``klein``       — image_flux2_klein_text_to_image.json (distilled subgraph) and
  image_flux2_klein_image_edit_4b_distilled.json: RandomNoise + CFGGuider(cfg 1)
  + KSamplerSelect(euler) + Flux2Scheduler(4 steps) + SamplerCustomAdvanced,
  CLIPLoader type flux2; every reference image: ImageScaleToTotalPixels(1 MP)
  → VAEEncode → ReferenceLatent on the positive and on the zeroed negative.
* ``qwen_edit``   — image_qwen_image_edit_2511.json, Lightning mode: UNETLoader →
  ModelSamplingAuraFlow(3.1) → CFGNorm(1) → LoraLoaderModelOnly(4-step LoRA),
  CLIPLoader type qwen_image, TextEncodeQwenImageEditPlus (≤3 images; image 1
  through FluxKontextImageScale) → FluxKontextMultiReferenceLatentMethod
  (index_timestep_zero), KSampler(4 steps, cfg 1, euler/simple). Difference
  from the template: the latent is EmptySD3LatentImage at the project size
  instead of VAEEncode(image 1), so a square reference does not force a
  square keyframe.

Only standard ComfyUI nodes are used (no custom nodes). ``template_hash`` is
the hash of the graph structure with prompt/seed/size/images blanked, so it
identifies the workflow independently of one job's values.
"""
import copy
import hashlib
import json

from src.imagegen import models as M

ZIMAGE_DEFAULTS = {"steps": 8, "cfg": 1.0, "sampler": "res_multistep", "scheduler": "simple", "shift": 3.0}
KLEIN_DEFAULTS = {"steps": 4, "cfg": 1.0, "sampler": "euler"}
QWEN_EDIT_DEFAULTS = {"steps": 4, "cfg": 1.0, "sampler": "euler", "scheduler": "simple", "shift": 3.1, "steps_full": 40, "cfg_full": 4.0}
VOLATILE = {"text", "seed", "noise_seed", "width", "height", "image", "filename_prefix"}


def zimage_t2i(gen, prompt, width, height, seed, steps=None, prefix="vclipmk/img", **_):
    f = M.GENERATORS[gen]["files"]
    d = ZIMAGE_DEFAULTS
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": M.file_name(f["unet"]), "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": M.file_name(f["clip"]), "type": "lumina2", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": M.file_name(f["vae"])}},
        "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": d["shift"]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "6": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["5", 0]}},
        "7": {"class_type": "EmptySD3LatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
        "8": {"class_type": "KSampler", "inputs": {"model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0],
                                                    "latent_image": ["7", 0], "seed": int(seed), "steps": int(steps or d["steps"]),
                                                    "cfg": d["cfg"], "sampler_name": d["sampler"], "scheduler": d["scheduler"],
                                                    "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": prefix}},
    }


def klein(gen, prompt, width, height, seed, refs=(), steps=None, prefix="vclipmk/img", ref_megapixels=1.0, scale_inputs=None, **_):
    """FLUX.2 Klein: text-to-image (no refs) or multi-reference edit (refs = uploaded input names)."""
    f = M.GENERATORS[gen]["files"]
    d = KLEIN_DEFAULTS
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": M.file_name(f["unet"]), "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": M.file_name(f["clip"]), "type": "flux2", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": M.file_name(f["vae"])}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
        "7": {"class_type": "Flux2Scheduler", "inputs": {"steps": int(steps or d["steps"]), "width": int(width), "height": int(height)}},
        "8": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": d["sampler"]}},
        "9": {"class_type": "RandomNoise", "inputs": {"noise_seed": int(seed)}},
    }
    pos, neg = ["4", 0], ["5", 0]
    for i, name in enumerate(refs):
        b = 20 + 10 * i
        scale = {"image": [str(b), 0], "upscale_method": "lanczos", "megapixels": float(ref_megapixels)}
        scale.update(scale_inputs or {})
        g[str(b)] = {"class_type": "LoadImage", "inputs": {"image": name}}
        g[str(b + 1)] = {"class_type": "ImageScaleToTotalPixels", "inputs": scale}
        g[str(b + 2)] = {"class_type": "VAEEncode", "inputs": {"pixels": [str(b + 1), 0], "vae": ["3", 0]}}
        g[str(b + 3)] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": pos, "latent": [str(b + 2), 0]}}
        g[str(b + 4)] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": neg, "latent": [str(b + 2), 0]}}
        pos, neg = [str(b + 3), 0], [str(b + 4), 0]
    g["10"] = {"class_type": "CFGGuider", "inputs": {"model": ["1", 0], "positive": pos, "negative": neg, "cfg": d["cfg"]}}
    g["11"] = {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["9", 0], "guider": ["10", 0], "sampler": ["8", 0],
                                                                 "sigmas": ["7", 0], "latent_image": ["6", 0]}}
    g["12"] = {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["3", 0]}}
    g["13"] = {"class_type": "SaveImage", "inputs": {"images": ["12", 0], "filename_prefix": prefix}}
    return g


def qwen_edit(gen, prompt, width, height, seed, refs=(), steps=None, prefix="vclipmk/img", lightning=True, **_):
    """Qwen-Image-Edit-2511 with 1–3 reference images (uploaded input names)."""
    f = M.GENERATORS[gen]["files"]
    d = QWEN_EDIT_DEFAULTS
    if not refs or len(refs) > 3:
        raise ValueError("Qwen-Image-Edit wymaga 1–3 obrazów referencyjnych")
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": M.file_name(f["unet"]), "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": M.file_name(f["clip"]), "type": "qwen_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": M.file_name(f["vae"])}},
        "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": d["shift"]}},
        "5": {"class_type": "CFGNorm", "inputs": {"model": ["4", 0], "strength": 1.0}},
    }
    model = ["5", 0]
    if lightning:
        g["6"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": model, "lora_name": M.file_name(f["lora"]),
                                                                   "strength_model": 1.0}}
        model = ["6", 0]
    imgs = {}
    for i, name in enumerate(refs):
        b = 20 + 10 * i
        g[str(b)] = {"class_type": "LoadImage", "inputs": {"image": name}}
        if i == 0:
            g[str(b + 1)] = {"class_type": "FluxKontextImageScale", "inputs": {"image": [str(b), 0]}}
            imgs["image1"] = [str(b + 1), 0]
        else:
            imgs[f"image{i + 1}"] = [str(b), 0]
    g["7"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["2", 0], "vae": ["3", 0], "prompt": prompt, **imgs}}
    g["8"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["2", 0], "vae": ["3", 0], "prompt": "", **imgs}}
    g["9"] = {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": ["7", 0],
                                                                                "reference_latents_method": "index_timestep_zero"}}
    g["10"] = {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": ["8", 0],
                                                                                 "reference_latents_method": "index_timestep_zero"}}
    g["11"] = {"class_type": "EmptySD3LatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}}
    g["12"] = {"class_type": "KSampler", "inputs": {"model": model, "positive": ["9", 0], "negative": ["10", 0], "latent_image": ["11", 0],
                                                     "seed": int(seed), "steps": int(steps or (d["steps"] if lightning else d["steps_full"])),
                                                     "cfg": d["cfg"] if lightning else d["cfg_full"], "sampler_name": d["sampler"],
                                                     "scheduler": d["scheduler"], "denoise": 1.0}}
    g["13"] = {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["3", 0]}}
    g["14"] = {"class_type": "SaveImage", "inputs": {"images": ["13", 0], "filename_prefix": prefix}}
    return g


BUILDERS = {"zimage_t2i": zimage_t2i, "klein": klein, "qwen_edit": qwen_edit}


def build(gen, prompt, width, height, seed, refs=(), **kw):
    g = M.GENERATORS[gen]
    if refs and "edit" not in g["modes"]:
        raise ValueError(f"{gen} nie obsługuje obrazów referencyjnych")
    return BUILDERS[g["workflow"]](gen, prompt, width, height, seed, refs=refs, **kw)


def adapt(graph, object_info):
    """Fill inputs required by this ComfyUI version that the builder did not set
    (e.g. ImageScaleToTotalPixels.resolution_steps) with the node's default, and
    drop inputs the node does not know. Returns (graph, notes)."""
    notes = []
    for nid, n in graph.items():
        spec = object_info.get(n["class_type"])
        if not spec:
            continue
        req = (spec.get("input") or {}).get("required") or {}
        opt = (spec.get("input") or {}).get("optional") or {}
        for k, v in req.items():
            if k not in n["inputs"]:
                default = v[1].get("default") if len(v) > 1 and isinstance(v[1], dict) else None
                if default is None and isinstance(v[0], list) and v[0]:
                    default = v[0][0]
                if default is not None:
                    n["inputs"][k] = default
                    notes.append(f"{n['class_type']}.{k}={default!r} (domyślne)")
        for k in list(n["inputs"]):
            if k not in req and k not in opt:
                n["inputs"].pop(k)
                notes.append(f"{n['class_type']}.{k} usunięte (nieznane)")
    return graph, notes


def template_hash(graph):
    g = copy.deepcopy(graph)
    for n in g.values():
        for k in list(n["inputs"]):
            if k in VOLATILE:
                n["inputs"][k] = "*"
    return hashlib.sha256(json.dumps(g, sort_keys=True).encode()).hexdigest()[:16]


def graph_hash(graph):
    return hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest()[:16]


def snap(v, k=16):
    return max(k, int(round(v / k)) * k)


def work_size(width, height, megapixels=1.0, multiple=16):
    """Working resolution ≈ ``megapixels`` with the project aspect, both sides a
    multiple of ``multiple`` (no stretching: the aspect error is reported)."""
    ar = width / height
    h = (megapixels * 1e6 / ar) ** 0.5
    w = h * ar
    W, H = snap(w, multiple), snap(h, multiple)
    return W, H, round(abs(W / H - ar) / ar, 4)
