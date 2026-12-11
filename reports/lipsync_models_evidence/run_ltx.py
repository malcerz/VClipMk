"""Wariant B: LTX-2.5 Audio-to-Video (test porównawczy, bez integracji z produkcją).

  .venv310\\Scripts\\python.exe reports/lipsync_models_evidence/run_ltx.py prepare
  .venv310\\Scripts\\python.exe reports/lipsync_models_evidence/run_ltx.py keyframe [seed ...]
  .venv310\\Scripts\\python.exe reports/lipsync_models_evidence/run_ltx.py a2v <keyframe.png>
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import src  # noqa: F401,E402

import json  # noqa: E402
import shutil  # noqa: E402
import time  # noqa: E402

from src import paths  # noqa: E402
from src.imagegen import imgutil, models as IM, workflows as IW  # noqa: E402
from src.imagegen.client import ComfyClient  # noqa: E402
from src.imagegen.server import ComfyServer  # noqa: E402
from src.imagegen.runner import unload_ollama  # noqa: E402
from src.process_utils import silent_run  # noqa: E402
from src.videogen import profiles as PROF, workflows as VW  # noqa: E402
from src.videogen.runner import VideoTelemetry  # noqa: E402

PROJECT = next(paths.ROOT.glob("projects/*20261211_1008_T1014"))
OUT = paths.ROOT / "projects" / "lipsync_compare_CLIP_003"
IN = OUT / "inputs"
START_S, CLIP_S, FRAMES, FPS = 14.75, 5.0, 121, 24
W, H, SEED = 448, 832, 560608960

KEY_PROMPT = (
    "Tight close-up portrait photo of the woman from Picture 1: exactly the same face, same long dark hair, same ash "
    "smudge on her cheek, same white sheer dress. Her head and shoulders fill the frame, frontal view, eye level. "
    "She is singing with her mouth slightly open; lips, teeth and chin are completely unobstructed. A vintage silver "
    "studio microphone stands very low, only its top visible at the bottom edge of the frame near her chest, far below "
    "her chin, with clear space between microphone and chin. No hands in the frame. Warm recording studio from "
    "Picture 2 in the background, shallow depth of field, cinematic film grain."
)
A2V_PROMPT = (
    "Close-up of a young woman singing a slow, emotional Polish song in a recording studio. Her lips and jaw move "
    "precisely with every sung syllable, mouth opening on the vowels and closing on the consonants and pauses, lips "
    "fully visible and unobstructed, expressive eyes, subtle natural head movement, static camera. The vintage "
    "microphone stays low, far below her chin, and never covers the mouth."
)


def prepare():
    IN.mkdir(parents=True, exist_ok=True)
    song = json.loads((PROJECT / "production" / "production.json").read_text(encoding="utf-8"))["audio"]
    vocals = next(paths.CACHE.glob("lyrics/fdb0067d*/sep-htdemucs-s1/vocals.wav"))
    for src_, name, dur in ((vocals, "vocals_5s.wav", CLIP_S), (vocals, "vocals_121f.wav", FRAMES / FPS),
                            (song, "music_5s.wav", CLIP_S)):
        silent_run(["ffmpeg", "-y", "-v", "error", "-ss", f"{START_S}", "-i", str(src_), "-t", f"{dur:.6f}",
                    "-c:a", "pcm_s16le", str(IN / name)], check=True, env=paths.child_env())
    shutil.copy2(PROJECT / f"assets/videos/alternatives/CLIP_003/CLIP_003_v001.mp4", IN / "base_ltx.mp4")
    shutil.copy2(PROJECT / "assets/videos/CLIP_003_v003.mp4", IN / "musetalk_v1014.mp4")
    shutil.copy2(PROJECT / "assets/characters/CHAR_81/CHAR_81_master_v001.png", IN / "ref_master.png")
    shutil.copy2(PROJECT / "assets/keyframes/CLIP_003/CLIP_003_start_v001.png", IN / "start_base.png")
    print("OK", *sorted(p.name for p in IN.iterdir()))


def _run(server_flags, build_graph, kind, timeout=1800):
    """Cold start of an own ComfyUI, one graph, telemetry; returns (bytes, stats)."""
    unload_ollama()
    tel = VideoTelemetry().start()
    t0 = time.time()
    server = ComfyServer(extra_args=server_flags).start()
    try:
        client = ComfyClient(server.base)
        graph = build_graph(client)
        t1 = time.time()
        _, hist, timings = client.run(graph, timeout=timeout)
        outs = client.output_videos(hist) if kind == "video" else client.output_images(hist)
        t2 = time.time()
        stats = {"server_start_s": round(t1 - t0, 2), "generation_s": round(t2 - t1, 2), "total_s": round(t2 - t0, 2),
                 "buckets_s": VW.bucket_timings(graph, timings.get("nodes"))}
        client.close()
    finally:
        server.stop()
        tel.stop()
    w = tel.window(t0, t2)
    stats["vram_peak_gib"] = round(w["vram_peak_bytes"] / 1024 ** 3, 3)
    stats["vram_before_gib"] = round(tel.samples[0]["vram_used"] / 1024 ** 3, 3)
    return outs[0]["bytes"], stats


def keyframe(seeds):
    gen = "qwen_image_edit_2511"
    assert IM.generator_status(gen)["installed"]
    for seed in seeds:
        def build(client):
            refs = [client.upload_image(IN / "ref_master.png", name="lsc_ref.png"),
                    client.upload_image(IN / "start_base.png", name="lsc_studio.png")]
            g = IW.build(gen, KEY_PROMPT, 752, 1392, seed, refs=refs, prefix="vclipmk/lsc_key")
            return IW.adapt(g, client.object_info())[0]
        data, st = _run([], build, "image")
        p = IN / f"keyframe_closeup_{seed}.png"
        p.write_bytes(data)
        (IN / f"keyframe_closeup_{seed}.json").write_text(
            json.dumps({"generator": gen, "seed": seed, "prompt": KEY_PROMPT, **st}, indent=1), encoding="utf-8")
        print(p, st["total_s"], "s")


def a2v(keyframe_png):
    start = IN / "start_a2v.png"
    imgutil.cover_crop(str(keyframe_png), str(start), W, H)

    def build(client):
        img = client.upload_image(start, name="lsc_start_a2v.png")
        wav = client.upload_audio(IN / "vocals_121f.wav", name="lsc_vocals_121f.wav")
        g = VW.build("ltx25_int8", A2V_PROMPT, W, H, FRAMES, fps=FPS, seed=SEED, start_image=img,
                     audio_input=wav, audio_start=0.0, include_model_audio=False, prefix="vclipmk/lsc_a2v")
        g, notes = VW.adapt(g, client.object_info())
        (OUT / "B_ltx25_a2v_graph.json").write_text(json.dumps(g, indent=1), encoding="utf-8")
        return g

    data, st = _run(list(PROF.OFFLOAD_ARGS.get("reserve_3gb", [])), build, "video")
    raw = OUT / "raw"
    raw.mkdir(exist_ok=True)
    (raw / "B_ltx25_a2v.mp4").write_bytes(data)
    st.update({"model": "ltx25_int8", "seed": SEED, "size": [W, H], "frames": FRAMES, "prompt": A2V_PROMPT,
               "keyframe": Path(keyframe_png).name})
    (raw / "B_stats.json").write_text(json.dumps(st, indent=1), encoding="utf-8")
    print(json.dumps(st, indent=1))


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "prepare":
        prepare()
    elif cmd == "keyframe":
        keyframe([int(s) for s in args] or [SEED])
    elif cmd == "a2v":
        a2v(Path(args[0]).resolve())
