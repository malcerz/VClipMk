"""P5 §8: 10-scene motion quality & visual consistency test on real P4 images.

Generates actual test videos for 10 distinct motion scenarios across the top
verified video models, computes VideoQC metrics (optical flow, DINOv2 drift,
SFace identity, flicker, dupes), saves 0%/25%/50%/75%/100% contact strips,
and builds combined comparison boards for human / visual inspection.
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.imagegen import workflows as IMG_W  # noqa: E402
from src.imagegen.client import ComfyClient  # noqa: E402
from src.imagegen.runner import unload_ollama  # noqa: E402
from src.imagegen.server import ComfyServer  # noqa: E402
from src.videogen import models as VM  # noqa: E402
from src.videogen import procedural as PROC  # noqa: E402
from src.videogen import profiles as PROF  # noqa: E402
from src.videogen import workflows as VW  # noqa: E402
from src.videogen.qc import VideoQC, extract_frames_cv2, make_contact_strip  # noqa: E402

P4_CON = paths.REPORTS / "p4_evidence" / "consistency" / "C"
P4_BENCH = paths.REPORTS / "p4_evidence" / "benchmark" / "images"
RXBYN_KF = paths.PROJECTS / "Rxbyn_-_Bad_Side_24090af9" / "assets" / "keyframes"

SCENES = [
    {
        "id": "S01_static_portrait",
        "title_pl": "1. Statyczny portret z subtelną mimiką",
        "image": P4_CON / "IDA_portrait.png",
        "camera_movement": "static",
        "prompt": "Static locked-off portrait of the woman from the start frame. Subtle natural breathing, gentle blink of eyes, a faint micro-expression and slight movement of loose copper hair strands. Identical face, freckles, clothes and lighting throughout. No text.",
    },
    {
        "id": "S02_slow_push_face",
        "title_pl": "2. Powolny najazd kamery na twarz",
        "image": P4_CON / "BRUNO_closeup.png",
        "camera_movement": "slow_push_in",
        "prompt": "Slow, smooth cinematic push-in toward the man's face from the start frame. He maintains a calm, thoughtful gaze, blinks slowly, subtle natural skin micro-motion. Identical beard, coat, scarf and lighting. No text.",
    },
    {
        "id": "S03_walking",
        "title_pl": "3. Postać idąca",
        "image": P4_CON / "IDA_walking.png",
        "camera_movement": "tracking",
        "prompt": "The woman from the start frame walks forward steadily along the path with natural arm swing and stride, her yellow coat swaying naturally with motion. Smooth eye-level tracking camera follows her pace. Consistent face, hair and outfit. No text.",
    },
    {
        "id": "S04_head_turn",
        "title_pl": "4. Postać obracająca głowę",
        "image": P4_CON / "BRUNO_profile.png",
        "camera_movement": "static",
        "prompt": "Starting from profile, the man slowly turns his head smoothly toward the camera, eyes shifting calmly to meet the lens while shoulders stay steady. Natural facial motion, consistent coat and scarf, stable background. No text.",
    },
    {
        "id": "S05_two_characters",
        "title_pl": "5. Dwie postacie w jednym kadrze",
        "image": P4_CON / "BOTH_together.png",
        "camera_movement": "slow_push_in",
        "prompt": "Both characters from the start frame remain clearly separate and consistent: the woman turns slightly toward the man and nods subtly while he glances back with a calm expression. Gentle breeze moves coats and hair, very slow camera push-in. No face morphing, no text.",
    },
    {
        "id": "S06_prop_usage",
        "title_pl": "6. Postać wykorzystująca charakterystyczny rekwizyt",
        "image": P4_BENCH / "qwen_image_edit_2511_edit3" / "warm_1280x720_0.png",
        "camera_movement": "slow_push_in",
        "prompt": "The person from the start frame slowly tilts and examines the antique brass pocket compass held in their hand, fingers adjusting the brass rim gently as soft sunlight glints off the glass lid. Steady hand anatomy and consistent compass detail. No text.",
    },
    {
        "id": "S07_city_panorama",
        "title_pl": "7. Panorama miasta",
        "image": None,  # Generated once with P4 Z-Image Turbo INT8 (non-private CC0)
        "gen_ref_prompt": "Wide panoramic view of a misty European city skyline at dusk, brutalist towers and old rooftops, sodium street lamps turning on, overcast twilight sky, 35mm architectural photography, crisp detail, no text.",
        "camera_movement": "pan_right",
        "prompt": "Smooth slow horizontal panoramic pan to the right across the misty dusk city skyline. Distant tiny car headlights move slowly along avenues, wisps of low twilight clouds drift gradually across rooftops, steady architecture without warping. No text.",
    },
    {
        "id": "S08_rain_fog_wind",
        "title_pl": "8. Mgła, deszcz lub wiatr",
        "image": P4_BENCH / "zimage_turbo_int8" / "warm_1280x720_3.png",
        "camera_movement": "slow_push_in",
        "prompt": "Steady rainfall falls through neon-lit night air over wet cobblestones, ripples shimmering in puddles, fine mist drifting past streetlamps as the lone cyclist rides slowly away down the rainy port street. Subtle forward camera drift. No text.",
    },
    {
        "id": "S09_dynamic_camera",
        "title_pl": "9. Dynamiczna kamera",
        "image": RXBYN_KF / "CLIP_004" / "CLIP_004_start_v001_video.png",
        "camera_movement": "orbit",
        "prompt": "Dynamic smooth cinematic camera orbit sweeping sideways around the woman in the brutalist concrete interior, dramatic shadow stripes shifting across the walls and her black dress as perspective changes fluidly. Consistent face and dress. No text.",
    },
    {
        "id": "S10_watercolor_style",
        "title_pl": "10. Styl ilustracyjny lub akwarelowy",
        "image": None,  # Generated once with P4 Z-Image Turbo INT8 (non-private)
        "gen_ref_prompt": "Expressive moody watercolor and ink illustration of a lone figure in a dark overcoat standing on a foggy autumn park bridge beside bare trees and pale lamp glow, muted slate blue, ochre and charcoal palette, visible cold-press watercolor paper grain, no text.",
        "camera_movement": "slow_push_in",
        "prompt": "Painterly watercolor animation maintaining the exact hand-painted ink and watercolor paper texture from first to last frame. Soft mist drifts gently across the autumn bridge, bare tree branches sway in light wind, coat hem flutters subtly, slow push-in. Consistent illustration style, never turning photorealistic. No text.",
    },
]


def ensure_extra_refs(ref_dir, port=8189):
    """Generate the 2 missing non-private P4 reference images (city panorama + watercolor) using P4 Z-Image Turbo INT8."""
    need = [s for s in SCENES if s["image"] is None]
    ref_dir.mkdir(parents=True, exist_ok=True)
    todo = []
    for s in need:
        p = ref_dir / f"{s['id']}_ref.png"
        s["image"] = p
        if not p.exists():
            todo.append((s, p))
    if not todo:
        return
    unload_ollama()
    with ComfyServer(port=port) as srv:
        cl = ComfyClient(srv.base)
        info = cl.object_info()
        for idx, (s, p) in enumerate(todo):
            g = IMG_W.build("zimage_turbo_int8", s["gen_ref_prompt"], 1280, 704, 700 + idx)
            g, _ = IMG_W.adapt(g, info)
            _, hist, _ = cl.run(g, timeout=300)
            ims = cl.output_images(hist)
            p.write_bytes(ims[0]["bytes"])
            print(f"Generated P4 ref for {s['id']} -> {p.name}", flush=True)
        cl.close()


def compose_board(scene_strips, out_path, title_text=""):
    """Stack labeled 0/25/50/75/100% strips vertically into one inspection board JPEG."""
    from PIL import Image, ImageDraw
    rows = []
    for label, sp in scene_strips:
        if not sp or not Path(sp).exists():
            continue
        im = Image.open(sp).convert("RGB")
        bar_h = 28
        row = Image.new("RGB", (im.width, im.height + bar_h), (24, 26, 32))
        dr = ImageDraw.Draw(row)
        dr.text((10, 7), label, fill=(240, 244, 250))
        row.paste(im, (0, bar_h))
        rows.append(row)
    if not rows:
        return None
    W = max(r.width for r in rows)
    H = sum(r.height for r in rows) + (36 if title_text else 0)
    canvas = Image.new("RGB", (W, H), (14, 15, 18))
    y = 0
    if title_text:
        dr = ImageDraw.Draw(canvas)
        dr.text((12, 10), title_text, fill=(255, 220, 130))
        y = 36
    for r in rows:
        canvas.paste(r, (0, y))
        y += r.height
    out = paths.ensure_inside(out_path, "plansza testu jakości ruchu")
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, format="JPEG", quality=88)
    return out


def run_model_on_scenes(model_key, gid, stages, tier, duration_s, out_dir, qc, steps=None, cfg=None, port=8189):
    unload_ollama()
    ginfo = VM.GENERATORS[gid]
    resolved = PROF.resolve_params(
        "custom", generator_id=gid, req_width=1280, req_height=720,
        req_duration=duration_s, req_fps=ginfo["native_fps"],
        overrides={"resolution_tier": tier, "stages": stages, "steps": steps, "cfg": cfg, "tiled_vae": True},
    )
    act = resolved["actual"]
    mdir = out_dir / model_key
    mdir.mkdir(parents=True, exist_ok=True)

    results = []
    strips = []
    extra_flags = ["--reserve-vram", "3.0"] if ginfo["family"] == "ltx25" else ["--use-ck-attention"]
    with ComfyServer(port=port, extra_args=extra_flags) as srv:
        cl = ComfyClient(srv.base)
        info = cl.object_info()
        for idx, sc in enumerate(SCENES):
            sid = sc["id"]
            ref_p = Path(sc["image"])
            vp = mdir / f"{sid}.mp4"
            sp = mdir / f"{sid}_strip.jpg"
            t0 = time.perf_counter()
            if not vp.exists():
                up = cl.upload_image(str(ref_p), name=f"mq_{model_key}_{sid}.png")
                g = VW.build(
                    gid, prompt=sc["prompt"], width=act["width"], height=act["height"],
                    num_frames=act["num_frames"], fps=act["fps"], seed=500 + idx,
                    start_image=up, steps=act["steps"], cfg=act["cfg"],
                    stages=stages, tiled_vae=True, prefix=f"mq/{model_key}_{sid}",
                )
                g, _ = VW.adapt(g, info)
                _, hist, _ = cl.run(g, timeout=2400)
                vids = cl.output_videos(hist, fetch_bytes=True)
                vp.write_bytes(vids[0]["bytes"])
            gen_s = round(time.perf_counter() - t0, 2)
            qres = qc.check(
                vp, ref_start_image=ref_p, prompt=sc["prompt"],
                camera_movement=sc["camera_movement"], expected_frames=act["num_frames"],
                strip_path=sp,
            )
            results.append({
                "scene_id": sid, "title_pl": sc["title_pl"], "model": model_key, "generator": gid,
                "gen_s": gen_s, "video": str(vp.resolve().relative_to(paths.ROOT.resolve())),
                "strip": str(sp.resolve().relative_to(paths.ROOT.resolve())),
                "qc_status": qres["suggested_status"], "qc_score": qres["score"],
                "warnings_pl": qres["warnings_pl"],
                "motion": qres["checks"].get("motion"),
                "drift": qres["checks"].get("appearance_drift"),
                "face": qres["checks"].get("face_consistency"),
                "temporal": qres["checks"].get("temporal"),
            })
            mot = qres["checks"].get("motion") or {}
            drf = qres["checks"].get("appearance_drift") or {}
            label = (f"{sc['title_pl']} | {model_key} ({gen_s}s) | flow={mot.get('optical_flow_mean_px_per_frame')} "
                     f"ref_DINO={drf.get('first_frame_vs_ref_dino')} min_DINO={drf.get('dino_vs_first_min')} "
                     f"warn={len(qres['warnings_pl'])}")
            strips.append((label, sp))
            print(f"  [{model_key}] {sid}: {gen_s}s QC={qres['suggested_status']} flow={mot.get('optical_flow_mean_px_per_frame')}", flush=True)
        cl.free(unload=True)
        cl.close()

    # Save 2 boards (scenes 1–5 and 6–10) for crisp visual inspection
    compose_board(strips[:5], out_dir / f"board_{model_key}_01_05.jpg", f"VClipMk P5 §8 — {model_key} (Sceny 1–5)")
    compose_board(strips[5:], out_dir / f"board_{model_key}_06_10.jpg", f"VClipMk P5 §8 — {model_key} (Sceny 6–10)")
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(paths.REPORTS / "p5_evidence" / "motion_quality"))
    ap.add_argument("--models", default="ltx25_nvfp4,wan22_ti2v_5b_fp8")
    ap.add_argument("--tier", default="720p")
    ap.add_argument("--duration", type=float, default=3.5)
    a = ap.parse_args()
    out = paths.ensure_inside(Path(a.out).resolve(), "test jakości ruchu")
    out.mkdir(parents=True, exist_ok=True)
    ensure_extra_refs(out / "refs")
    qc = VideoQC(use_embeddings=True, use_faces=True)

    summary_p = out / "motion_quality.json"
    all_res = json.loads(summary_p.read_text(encoding="utf-8")) if summary_p.exists() else {"models": {}}

    presets = {
        "ltx25_nvfp4": ("ltx25_nvfp4", "two_stage", 8, 1.0),
        "ltx25_int8": ("ltx25_int8", "two_stage", 8, 1.0),
        "wan22_ti2v_5b_fp8": ("wan22_ti2v_5b_fp8", "single", 20, 5.0),
        "wan22_ti2v_5b_fp16": ("wan22_ti2v_5b_fp16", "single", 20, 5.0),
        "wan22_i2v_14b_lightx2v": ("wan22_i2v_14b_lightx2v", "single", 4, 1.0),
    }
    for mkey in [x.strip() for x in a.models.split(",") if x.strip()]:
        gid, stages, steps, cfg = presets[mkey]
        print(f"\n=== MOTION QUALITY: {mkey} ({a.tier}, {a.duration}s) ===", flush=True)
        res = run_model_on_scenes(mkey, gid, stages, a.tier, a.duration, out, qc, steps=steps, cfg=cfg)
        all_res["models"][mkey] = res
        summary_p.write_text(json.dumps(all_res, ensure_ascii=False, indent=1), encoding="utf-8")

    # Side-by-side comparison boards per scene group when >=2 models exist
    mkeys = list(all_res["models"].keys())
    if len(mkeys) >= 2:
        for grp_name, rng in (("01_05", range(0, 5)), ("06_10", range(5, 10))):
            rows = []
            for idx in rng:
                for mk in mkeys:
                    entry = all_res["models"][mk][idx]
                    rows.append((f"{entry['title_pl']} — {mk} ({entry['gen_s']}s, flow={entry['motion']['optical_flow_mean_px_per_frame']})",
                                 paths.ROOT / entry["strip"]))
            compose_board(rows, out / f"board_compare_{grp_name}.jpg", f"Porównanie modeli P5 §8 ({', '.join(mkeys)}) — Sceny {grp_name}")

    print("DONE motion quality:", summary_p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
