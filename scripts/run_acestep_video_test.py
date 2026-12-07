"""P5 §14 & §15: Real ACE-Step post-punk music video test + Audio-to-Video experiment.

Uses the EXISTING P3 storyboards & P4 keyframes (never regenerates P3/P4!):
* Stage A: ``acestep_postpunk_95eb493b`` (v001, 30 s fragment, 7 unique clips).
* Stage B: ``acestep_postpunk_95eb493b_p4economy`` (v002, full track, 24 shots, 19 unique clips).
* §15 A2V: LTX-2.5 I2V without audio vs with real 6 s audio slice from the track
  (rhythm-driven motion + optional vocalist lip-sync test). Original music track
  is NEVER modified or replaced.

Private visual/video artifacts are saved strictly inside ``reports/p5_evidence/private/``
(excluded from Git by ``.gitignore``).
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
from src.imagegen.client import ComfyClient  # noqa: E402
from src.imagegen.runner import unload_ollama  # noqa: E402
from src.imagegen.server import ComfyServer  # noqa: E402
from src.videogen import assets as VA  # noqa: E402
from src.videogen import plan as VP  # noqa: E402
from src.videogen import procedural as PROC  # noqa: E402
from src.videogen import workflows as VW  # noqa: E402
from src.videogen.qc import VideoQC, extract_frames_cv2, make_contact_strip  # noqa: E402
from src.videogen.runner import VideoRunner  # noqa: E402


def find_acestep_audio():
    hits = [p for p in paths.ROOT.rglob("*acestep*") if p.suffix.lower() in (".mp3", ".wav", ".flac", ".m4a", ".ogg")]
    return hits[0] if hits else None


def build_project_sheet(store, out_jpg, title):
    from PIL import Image, ImageDraw
    rows = []
    for cid in sorted(store.data["clips"]):
        v = store.chosen_video(cid)
        if not v or not v.get("contact_strip"):
            continue
        sp = store.abs(v["contact_strip"])
        if not sp.exists():
            continue
        im = Image.open(sp).convert("RGB")
        bar = 26
        r = Image.new("RGB", (im.width, im.height + bar), (22, 24, 30))
        dr = ImageDraw.Draw(r)
        mot = (((v.get("qc") or {}).get("checks") or {}).get("motion") or {}).get("optical_flow_mean_px_per_frame")
        bsec = (v.get("benchmark") or {}).get("total_seconds")
        dr.text((8, 6), f"{cid} | {v['model']} | {v['width']}x{v['height']} {v['num_frames']}f@{v['fps']} | {bsec}s | flow={mot} | {v['status']}", fill=(235, 240, 248))
        r.paste(im, (0, bar))
        rows.append(r)
    if not rows:
        return None
    W = max(r.width for r in rows)
    H = sum(r.height for r in rows) + 34
    canvas = Image.new("RGB", (W, H), (12, 13, 16))
    ImageDraw.Draw(canvas).text((10, 9), title, fill=(255, 220, 120))
    y = 34
    for r in rows:
        canvas.paste(r, (0, y))
        y += r.height
    out = paths.ensure_inside(out_jpg, "arkusz storyboardu wideo")
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, format="JPEG", quality=86)
    return out


def run_stage(project_name, version, profile, generator, stages, out_dir, label):
    pdir = paths.PROJECTS / project_name
    ov = {"generator": generator, "stages": stages}
    t0 = time.perf_counter()
    runner = VideoRunner(pdir, version=version, profile=profile, overrides=ov)
    q = runner.load_queue()
    n_total = len(q["jobs"])
    n_proc = sum(1 for j in q["jobs"].values() if j["procedural"])
    n_ai = n_total - n_proc
    print(f"=== {label}: {project_name} ({version}) -> {n_total} unique clips ({n_ai} AI, {n_proc} procedural) ===", flush=True)
    code = runner.run()
    dt = round(time.perf_counter() - t0, 2)

    st = VA.VideoAssetStore(pdir)
    st.reload()
    clips_summary = []
    for cid in sorted(st.data["clips"]):
        c = st.data["clips"][cid]
        v = st.chosen_video(cid)
        if not v:
            continue
        clips_summary.append({
            "clip_id": cid, "version_id": v["version_id"], "model": v["model"],
            "procedural": v["procedural"], "width": v["width"], "height": v["height"],
            "num_frames": v["num_frames"], "fps_rational": v["fps_rational"],
            "duration_s": v["duration_seconds"], "status": c["status"],
            "gen_s": (v.get("benchmark") or {}).get("total_seconds"),
            "energy_j": (v.get("benchmark") or {}).get("energy_joules"),
            "vram_peak_gib": round(((v.get("benchmark") or {}).get("vram_peak_bytes") or 0) / 2**30, 2),
            "qc_score": (v.get("qc") or {}).get("score"),
            "qc_warnings": (v.get("qc") or {}).get("warnings_pl"),
            "flow_mean": (((v.get("qc") or {}).get("checks") or {}).get("motion") or {}).get("optical_flow_mean_px_per_frame"),
            "ref_dino": (((v.get("qc") or {}).get("checks") or {}).get("appearance_drift") or {}).get("first_frame_vs_ref_dino"),
            "drift_min_dino": (((v.get("qc") or {}).get("checks") or {}).get("appearance_drift") or {}).get("dino_vs_first_min"),
        })

    sheet = build_project_sheet(st, out_dir / f"{label}_video_sheet.jpg", f"ACE-Step {label} ({generator}, {dt}s)")
    summary = {
        "label": label, "project": project_name, "version": version, "generator": generator,
        "stages": stages, "profile": profile, "exit_code": code, "total_wall_seconds": dt,
        "unique_clips": n_total, "ai_clips": n_ai, "procedural_clips": n_proc,
        "store_summary": st.summary(), "verify_errors": st.verify(),
        "sheet": str(sheet.resolve().relative_to(paths.ROOT.resolve())) if sheet else None,
        "clips": clips_summary,
    }
    (out_dir / f"{label}_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return summary


def run_a2v_experiment(generator, out_dir, port=8189):
    """§15: LTX-2.5 I2V without audio vs with real 6 s audio slice (rhythm + optional vocalist lip-sync)."""
    audio_p = find_acestep_audio()
    if audio_p is None:
        return {"status": "BLOCKED", "reason": "Nie znaleziono pliku audio ACE-Step"}
    pdir = paths.PROJECTS / "acestep_postpunk_95eb493b_p4economy"
    exp, img_store = VP.load_project_inputs(pdir, version="v002")
    # Pick a character shot for A2V test (e.g. CLIP_001 or CLIP_004)
    kf_path = None
    for cid in ("CLIP_004", "CLIP_001", "CLIP_002"):
        p = img_store.chosen_path(f"clip:{cid}:start")
        if p and p.exists():
            kf_path = p
            break
    if not kf_path:
        return {"status": "BLOCKED", "reason": "Brak klatki początkowej P4"}

    a2v_dir = out_dir / "a2v_experiment"
    a2v_dir.mkdir(parents=True, exist_ok=True)
    unload_ollama()
    qc = VideoQC(use_embeddings=True, use_faces=True)
    cases = [
        ("i2v_no_audio", None, 12.0, "Cold Wave post-punk atmosphere. The character moves subtly with slow deliberate camera drift in muted watercolor light, wind gently stirring hair and coat. No text."),
        ("a2v_rhythm_motion", audio_p, 12.0, "Cold Wave post-punk atmosphere. The character's subtle head nods, coat movement and slow camera drift respond organically to the steady driving post-punk bass and drum pulse. Consistent watercolor style. No text."),
        ("a2v_vocal_lipsync_exp", audio_p, 24.0, "Close-up of the vocalist singing along softly to the melancholic post-punk track, lips and jaw moving naturally with the vocals, subtle emotional expression, steady camera. Experimental lip-sync test. No text."),
    ]
    out = {"generator": generator, "duration_s": 6.0, "num_frames": 145, "fps": 24, "cases": []}
    with ComfyServer(port=port) as srv:
        cl = ComfyClient(srv.base)
        info = cl.object_info()
        up_img = cl.upload_image(str(kf_path), name="a2v_ref.png")
        up_aud = cl.upload_audio(str(audio_p), name="a2v_track" + audio_p.suffix)
        for cname, aud, start_s, prompt in cases:
            vp = a2v_dir / f"{cname}.mp4"
            sp = a2v_dir / f"{cname}_strip.jpg"
            t0 = time.perf_counter()
            err = None
            qres = None
            try:
                g = VW.build(
                    generator, prompt=prompt, width=832, height=448, num_frames=145, fps=24,
                    seed=901, start_image=up_img,
                    audio_input=(up_aud if aud else None), audio_start=start_s,
                    stages="single", tiled_vae=True, include_model_audio=False,
                    prefix=f"a2v/{cname}",
                )
                g, _ = VW.adapt(g, info)
                _, hist, _ = cl.run(g, timeout=1200)
                vids = cl.output_videos(hist, fetch_bytes=True)
                vp.write_bytes(vids[0]["bytes"])
                qres = qc.check(vp, ref_start_image=kf_path, prompt=prompt, strip_path=sp)
            except Exception as e:  # noqa: BLE001
                err = repr(e)
            dt = round(time.perf_counter() - t0, 2)
            out["cases"].append({
                "name": cname, "used_audio": bool(aud), "audio_start_s": start_s,
                "seconds": dt, "error": err,
                "video": str(vp.resolve().relative_to(paths.ROOT.resolve())) if vp.exists() else None,
                "strip": str(sp.resolve().relative_to(paths.ROOT.resolve())) if sp.exists() else None,
                "qc_status": qres["suggested_status"] if qres else "FAIL",
                "flow_mean": (qres["checks"]["motion"]["optical_flow_mean_px_per_frame"] if qres else None),
                "ref_dino": ((qres["checks"].get("appearance_drift") or {}).get("first_frame_vs_ref_dino") if qres else None),
            })
            print(f"  [A2V] {cname}: {dt}s err={err}", flush=True)
        cl.free(unload=True)
        cl.close()
    (a2v_dir / "a2v_summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["a", "b", "a2v", "all"])
    ap.add_argument("--generator", default="ltx25_nvfp4")
    ap.add_argument("--stages", default="two_stage")
    ap.add_argument("--profile", default="standard")
    a = ap.parse_args()
    out_dir = paths.ensure_inside(paths.REPORTS / "p5_evidence" / "private" / "acestep_video", "prywatne dowody ACE-Step")
    out_dir.mkdir(parents=True, exist_ok=True)
    res = {}
    if a.stage in ("a", "all"):
        res["stage_a"] = run_stage("acestep_postpunk_95eb493b", "v001", a.profile, a.generator, a.stages, out_dir, "stage_a_30s")
    if a.stage in ("b", "all"):
        res["stage_b"] = run_stage("acestep_postpunk_95eb493b_p4economy", "v002", a.profile, a.generator, a.stages, out_dir, "stage_b_full")
    if a.stage in ("a2v", "all"):
        res["a2v"] = run_a2v_experiment(a.generator, out_dir)
    (out_dir / "acestep_all.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
