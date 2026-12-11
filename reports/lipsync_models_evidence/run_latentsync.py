"""Wariant C: LatentSync 1.5 na istniejącym bazowym klipie LTX (test porównawczy, bez integracji).

  environments\\latentsync\\Scripts\\python.exe reports/lipsync_models_evidence/run_latentsync.py <video> <audio> <out.mp4>

Odpowiada scripts/inference.py z bytedance/LatentSync (stage2.yaml = 256 px, 20 kroków, guidance 1.5, DeepCache),
z wagami i VAE wyłącznie z J:\\VClipMk\\models. Ścieżki wejścia/wyjścia nie mogą zawierać spacji (ffmpeg w repo).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402  (strażnik zapisu + przekierowania na J:)

import json  # noqa: E402
import os  # noqa: E402
import time  # noqa: E402

import torch  # noqa: E402
import onnxruntime  # noqa: E402

onnxruntime.preload_dlls()

from src import paths  # noqa: E402

REPO = paths.ROOT / "engines" / "LatentSync"
HOME = paths.ROOT / "models" / "latentsync"  # kod repo szuka "checkpoints/..." względem katalogu roboczego


def main(video, audio, out):
    t0 = time.perf_counter()
    video, audio, out = (Path(p).resolve() for p in (video, audio, out))
    paths.ensure_inside(out, "wynik LatentSync")
    assert not any(" " in str(p) for p in (video, audio, out)), "ścieżki ze spacjami"
    sys.path.insert(0, str(REPO))
    os.chdir(HOME)

    from accelerate.utils import set_seed
    from DeepCache import DeepCacheSDHelper
    from diffusers import AutoencoderKL, DDIMScheduler
    from omegaconf import OmegaConf
    from latentsync.models.unet import UNet3DConditionModel
    from latentsync.pipelines.lipsync_pipeline import LipsyncPipeline
    from latentsync.utils import face_detector
    from latentsync.whisper.audio2feature import Audio2Feature

    providers = {}
    _init = face_detector.FaceDetector.__init__

    def _init_report(self, *a, **kw):
        _init(self, *a, **kw)
        providers.update({k: m.session.get_providers()[0] for k, m in self.app.models.items()})

    face_detector.FaceDetector.__init__ = _init_report

    config = OmegaConf.load(REPO / "configs" / "unet" / "stage2.yaml")
    dtype = torch.float16
    scheduler = DDIMScheduler.from_pretrained(str(REPO / "configs"))
    encoder = Audio2Feature(model_path=str(HOME / "checkpoints" / "whisper" / "tiny.pt"), device="cuda",
                            num_frames=config.data.num_frames, audio_feat_length=config.data.audio_feat_length)
    vae = AutoencoderKL.from_pretrained(str(paths.ROOT / "models" / "musetalk" / "sd-vae"), torch_dtype=dtype)
    vae.config.scaling_factor, vae.config.shift_factor = 0.18215, 0
    unet, _ = UNet3DConditionModel.from_pretrained(OmegaConf.to_container(config.model),
                                                   str(HOME / "checkpoints" / "latentsync_unet.pt"), device="cpu")
    pipeline = LipsyncPipeline(vae=vae, audio_encoder=encoder, unet=unet.to(dtype=dtype), scheduler=scheduler).to("cuda")
    helper = DeepCacheSDHelper(pipe=pipeline)
    helper.set_params(cache_interval=3, cache_branch_id=0)
    helper.enable()
    set_seed(1247)
    t_load = time.perf_counter()
    out.parent.mkdir(parents=True, exist_ok=True)
    pipeline(video_path=str(video), audio_path=str(audio), video_out_path=str(out),
             num_frames=config.data.num_frames, num_inference_steps=20, guidance_scale=1.5, weight_dtype=dtype,
             width=config.data.resolution, height=config.data.resolution,
             mask_image_path=str(REPO / config.data.mask_image_path), temp_dir=str(HOME / "temp_mux"))
    assert out.is_file(), "brak pliku wynikowego"
    stats = {"model": "LatentSync-1.5", "resolution": int(config.data.resolution), "steps": 20, "guidance": 1.5,
             "deepcache": True, "seed": 1247, "load_s": round(t_load - t0, 2),
             "pipeline_s": round(time.perf_counter() - t_load, 2),
             "torch_peak_alloc_gib": round(torch.cuda.max_memory_allocated() / 1024 ** 3, 3),
             "face_detector_providers": providers}
    out.with_suffix(".json").write_text(json.dumps(stats, indent=1), encoding="utf-8")
    print(json.dumps(stats))


if __name__ == "__main__":
    main(*sys.argv[1:4])
