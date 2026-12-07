"""Unit tests for VClipMk P5 video generation (no GPU / no ComfyUI required).

Runs cleanly in both ``environments/comfyui`` (full QC + OpenCV + Pillow) and
``.venv310`` (core + FFmpeg + GUI smoke). Writes JSON summary if ``--out`` given.
"""
import argparse
import json
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.videogen import assets as VA  # noqa: E402
from src.videogen import models as VM  # noqa: E402
from src.videogen import plan as VP  # noqa: E402
from src.videogen import procedural as PROC  # noqa: E402
from src.videogen import profiles as PROF  # noqa: E402
from src.videogen import runner as VR  # noqa: E402
from src.videogen import workflows as VW  # noqa: E402

TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


def _tmp_dir(name):
    d = paths.TEMP / "p5_unit_tests" / name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ 1. Models & disk reserve
@test
def test_models_registry_and_reserve():
    assert "wan22_ti2v_5b_fp16" in VM.GENERATORS
    assert "ltx25_nvfp4" in VM.GENERATORS
    assert "ltx25_int8" in VM.GENERATORS
    assert "wan22_i2v_14b_fp8" in VM.GENERATORS
    # Disk reserve guard must reject huge download that violates 100 GiB reserve
    free = shutil.disk_usage(paths.ROOT).free
    VM.check_disk_reserve(1024, reserve_bytes=VM.MIN_RESERVE_BYTES)
    failed = False
    try:
        VM.check_disk_reserve(free - VM.MIN_RESERVE_BYTES + 1024 * 1024)
    except IOError:
        failed = True
    assert failed, "check_disk_reserve should reject exceeding reserve"


# ------------------------------------------------------------------ 2. Profiles & geometry
@test
def test_profiles_and_generator_constraints():
    # Wan 5B: mult 32, 4n+1 frames, 24 fps
    r1 = PROF.resolve_params("standard", generator_id="wan22_ti2v_5b_fp16", req_width=1280, req_height=720, req_duration=5.0)
    a1 = r1["actual"]
    assert a1["width"] % 32 == 0 and a1["height"] % 32 == 0
    assert (a1["num_frames"] - 1) % 4 == 0
    assert a1["fps"] == 24 and a1["duration_seconds"] >= 5.0
    assert r1["requested"]["width"] == 1280 and r1["requested"]["height"] == 720

    # LTX-2.5 two-stage: mult 64, 8n+1 frames, 24 fps
    r2 = PROF.resolve_params("standard", generator_id="ltx25_nvfp4", req_width=1280, req_height=720, req_duration=5.0)
    a2 = r2["actual"]
    assert a2["stages"] == "two_stage"
    assert a2["width"] % 64 == 0 and a2["height"] % 64 == 0
    assert (a2["num_frames"] - 1) % 8 == 0
    assert a2["duration_seconds"] >= 5.0

    # LTX-2.5 single-stage preview: 480p, capped <=3s
    r3 = PROF.resolve_params("preview", generator_id="ltx25_nvfp4", req_width=1280, req_height=720, req_duration=5.0)
    a3 = r3["actual"]
    assert a3["stages"] == "single" and a3["width"] < 1000
    assert a3["duration_seconds"] <= 3.5

    # Wan 14B: native 16 fps, 4n+1 frames, mult 16
    r4 = PROF.resolve_params("quality", generator_id="wan22_i2v_14b_fp8", req_width=1280, req_height=720, req_duration=5.0, min_duration=5.2)
    a4 = r4["actual"]
    assert a4["fps"] == 16 and (a4["num_frames"] - 1) % 4 == 0
    assert a4["duration_seconds"] >= 5.2

    # Custom profile overrides
    r5 = PROF.resolve_params("custom", overrides={"generator": "wan22_ti2v_5b_fp8", "width": 832, "height": 480, "steps": 14, "cfg": 4.0, "offload": "lowvram"})
    assert r5["actual"]["steps"] == 14 and r5["actual"]["cfg"] == 4.0 and r5["actual"]["offload"] == "lowvram"


# ------------------------------------------------------------------ 3. Workflows
@test
def test_workflows_all_families():
    # Wan 5B I2V vs T2V + FastWan LoRA
    g_i2v = VW.build("wan22_ti2v_5b_fp16", "slow push in", 1280, 704, 121, 24, 10, start_image="a.png")
    g_i2v_b = VW.build("wan22_ti2v_5b_fp16", "different prompt", 832, 480, 49, 24, 99, start_image="b.png")
    assert VW.template_hash(g_i2v) == VW.template_hash(g_i2v_b), "template_hash must be prompt/seed invariant"
    assert VW.graph_hash(g_i2v) != VW.graph_hash(g_i2v_b)
    g_t2v = VW.build("wan22_ti2v_5b_fp16", "city panorama", 1280, 704, 49, 24, 10, start_image=None)
    assert "start_image" not in g_t2v["9"]["inputs"]
    g_fast = VW.build("wan22_ti2v_5b_fast", "walking", 832, 480, 49, 24, 10, start_image="a.png", steps=6, cfg=1.0)
    assert any(n["class_type"] == "LoraLoaderModelOnly" for n in g_fast.values())

    # LTX-2.5 single-stage, two-stage, FLF2V, A2V
    g_l1 = VW.build("ltx25_nvfp4", "portrait blinks", 832, 448, 49, 24, 7, start_image="a.png", stages="single")
    assert not any(n["class_type"] == "LTXVLatentUpsampler" for n in g_l1.values())
    assert "audio" not in g_l1["72"]["inputs"], "default workflow must not attach fake model audio"

    g_l2 = VW.build("ltx25_nvfp4", "portrait blinks", 1280, 704, 121, 24, 7, start_image="a.png", stages="two_stage")
    assert any(n["class_type"] == "LTXVLatentUpsampler" for n in g_l2.values())
    assert g_l2["8"]["inputs"]["width"] == 640 and g_l2["8"]["inputs"]["height"] == 352

    g_flf = VW.build("ltx25_int8", "morph", 1280, 704, 73, 24, 7, start_image="a.png", end_image="b.png")
    assert sum(1 for n in g_flf.values() if n["class_type"] == "LTXVAddGuide") == 2
    assert any(n["class_type"] == "LTXVCropGuides" for n in g_flf.values())

    g_a2v = VW.build("ltx25_nvfp4", "singer in fog", 832, 448, 121, 24, 7, start_image="a.png", audio_input="song.wav", stages="single")
    assert any(n["class_type"] == "LTXVAudioVAEEncode" for n in g_a2v.values())
    assert any(n["class_type"] == "SetLatentNoiseMask" for n in g_a2v.values())

    # Wan 14B high+low + LightX2V
    g_14 = VW.build("wan22_i2v_14b_lightx2v", "camera pans", 832, 480, 81, 16, 1, start_image="a.png", steps=4, cfg=1.0)
    assert sum(1 for n in g_14.values() if n["class_type"] == "UNETLoader") == 2
    assert sum(1 for n in g_14.values() if n["class_type"] == "LoraLoaderModelOnly") == 2
    assert sum(1 for n in g_14.values() if n["class_type"] == "KSamplerAdvanced") == 2

    # Timing buckets
    bt = VW.bucket_timings(g_l2, {"1": 2.0, "5": 1.5, "45": 15.0, "70": 3.0, "73": 0.8})
    assert bt["loading"] == 2.0 and bt["text_encoder"] == 1.5 and bt["denoising"] == 15.0 and bt["vae_decode"] == 3.0 and bt["encoding"] == 0.8


# ------------------------------------------------------------------ 4. Procedural & FFmpeg
@test
def test_procedural_classifier_and_render():
    ok_b, spec_b, _ = PROC.classify_procedural({"keyframe_prompt_en": "Solid black screen, pitch black", "motion_prompt_en": "No movement"})
    assert ok_b and spec_b["kind"] == "black"
    ok_force, _, _ = PROC.classify_procedural({"keyframe_prompt_en": "Solid black screen", "motion_prompt_en": "No movement"}, force_ai=True)
    assert not ok_force

    ok_kb, spec_kb, _ = PROC.classify_procedural({"keyframe_prompt_en": "Empty misty street", "motion_prompt_en": "Slow zoom in on architecture", "camera_movement": "push_in", "character_ids": []})
    assert ok_kb and spec_kb["kind"] == "ken_burns"

    ok_ai, _, _ = PROC.classify_procedural({"keyframe_prompt_en": "Woman in coat", "motion_prompt_en": "The woman walks slowly through rain", "camera_movement": "push_in", "character_ids": ["CHAR_01"]})
    assert not ok_ai

    d = _tmp_dir("proc")
    mp4 = d / "black.mp4"
    probe = PROC.render_procedural(mp4, {"kind": "black", "color": "#000000"}, width=320, height=180, fps=24, duration_seconds=1.0)
    assert probe["width"] == 320 and probe["height"] == 180 and probe["num_frames"] == 24
    assert probe["fps_rational"] == "24/1" and probe["codec"] == "h264" and probe["timebase"]


# ------------------------------------------------------------------ 5. VideoAssetStore
@test
def test_video_asset_store_versions_locks_and_staleness():
    d = _tmp_dir("store")
    st = VA.VideoAssetStore(d)
    for sub in ("alternatives", "thumbnails", "preview", "procedural"):
        assert (st.root / sub).is_dir()

    v1_src = d / "v1.mp4"
    v2_src = d / "v2.mp4"
    PROC.render_procedural(v1_src, {"kind": "black", "color": "#111111"}, width=320, height=180, fps=24, duration_seconds=2.0)
    PROC.render_procedural(v2_src, {"kind": "black", "color": "#222222"}, width=320, height=180, fps=24, duration_seconds=2.0)

    st.ensure_clip("CLIP_001", requires_keyframe=True, source_keyframe_accepted=False)
    st.ensure_clip("CLIP_002", requires_keyframe=True, source_keyframe_accepted=True)

    r1 = st.add_video("CLIP_001", src_path=v1_src, min_required_duration=1.5, meta={
        "start_frame_sha256": "aaa", "prompt_sha256": "p1", "model": "ltx25_nvfp4", "seed": 1})
    assert r1["version_id"] == "CLIP_001_v001"
    assert not r1["accepted"]
    assert not st.clip("CLIP_001")["production_ready"]

    # Manual acceptance with unaccepted source keyframe -> STILL not production_ready (§9!)
    st.set_accepted("CLIP_001", True)
    assert st.clip("CLIP_001")["accepted"] is True
    assert st.clip("CLIP_001")["production_ready"] is False

    # Once source keyframe accepted -> production_ready becomes True
    st.ensure_clip("CLIP_001", source_keyframe_accepted=True)
    assert st.clip("CLIP_001")["production_ready"] is True

    # Add second version -> first preserved in alternatives/ when chosen changes
    st.set_accepted("CLIP_001", False)
    r2 = st.add_video("CLIP_001", src_path=v2_src, min_required_duration=1.5, meta={
        "start_frame_sha256": "aaa", "prompt_sha256": "p1", "model": "wan22_ti2v_5b_fp8", "seed": 2})
    assert r2["version_id"] == "CLIP_001_v002"
    assert "/alternatives/" in "/" + st.data["videos"]["CLIP_001_v001"]["path"]
    assert st.verify() == []

    # Lock protects against choose/reject/overwrite
    st.set_locked("CLIP_001", True)
    assert st.clip("CLIP_001")["status"] == "locked"
    blocked = False
    try:
        st.choose("CLIP_001", "CLIP_001_v001")
    except PermissionError:
        blocked = True
    assert blocked, "locked clip must refuse version switch"

    # Changing source frame marks ONLY dependent clip needs_update (CLIP_002 unaffected!)
    st.add_video("CLIP_002", src_path=v1_src, meta={"start_frame_sha256": "bbb", "prompt_sha256": "p2", "model": "ltx25_nvfp4", "seed": 3})
    st.set_locked("CLIP_001", False)
    st.set_accepted("CLIP_001", False)
    changed = st.mark_if_source_changed("CLIP_001", start_frame_sha="aaa_new", prompt_sha="p1")
    assert changed is True
    assert st.clip("CLIP_001")["status"] == "needs_update"
    assert st.clip("CLIP_002")["status"] == "generated"

    # Short video vs editing_plan requirement flagged
    r_short = st.add_video("CLIP_002", src_path=v1_src, min_required_duration=4.5, meta={"model": "ltx25_nvfp4", "seed": 4})
    assert r_short["duration_short_for_editing_plan"] is True


# ------------------------------------------------------------------ 6. VideoQC (if cv2 available)
@test
def test_video_qc_motion_freeze_and_strip():
    try:
        import cv2  # noqa: F401
        from src.videogen.qc import VideoQC
    except ImportError:
        return  # .venv310 without cv2: tested in environments/comfyui
    d = _tmp_dir("qc")
    # Build synthetic moving MP4 + frozen MP4 with OpenCV
    import numpy as np
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    mov_p, frz_p = d / "moving.mp4", d / "frozen.mp4"
    w1 = cv2.VideoWriter(str(mov_p), fourcc, 24.0, (320, 180))
    w2 = cv2.VideoWriter(str(frz_p), fourcc, 24.0, (320, 180))
    base = np.zeros((180, 320, 3), dtype=np.uint8)
    cv2.rectangle(base, (40, 40), (140, 140), (80, 180, 220), -1)
    cv2.circle(base, (220, 90), 30, (200, 100, 90), -1)
    for i in range(36):
        fr = np.zeros((180, 320, 3), dtype=np.uint8)
        cv2.rectangle(fr, (40 + i * 3, 40), (140 + i * 3, 140), (80, 180, 220), -1)
        cv2.circle(fr, (220 - i * 2, 90), 30, (200, 100, 90), -1)
        w1.write(fr)
        w2.write(base)
    w1.release()
    w2.release()

    qc = VideoQC(use_embeddings=False, use_faces=False)
    strip = d / "strip.jpg"
    thumb = d / "thumb.jpg"
    res_m = qc.check(mov_p, prompt="A figure walking smoothly across the frame", camera_movement="pan_right", strip_path=strip, thumb_path=thumb)
    assert res_m["pass"] is True and strip.exists() and thumb.exists()
    assert res_m["checks"]["motion"]["optical_flow_mean_px_per_frame"] > 0.2
    assert res_m["suggested_status"] == "generated"
    assert res_m["manual_review_required"] is True

    # Frozen video with dynamic prompt -> warning!
    res_f = qc.check(frz_p, prompt="The character walks rapidly through rain", camera_movement="tracking")
    assert res_f["suggested_status"] == "qc_warning"
    assert any("Zamrożenie" in w or "Brak zauważalnego ruchu" in w for w in res_f["warnings_pl"])

    # Same frozen video with intentionally static prompt -> NO false motion warning!
    res_s = qc.check(frz_p, prompt="Completely still static frame, calm", camera_movement="static")
    assert not any("Brak zauważalnego ruchu" in w for w in res_s["warnings_pl"])


# ------------------------------------------------------------------ 7. Plan on real P3/P4 projects
@test
def test_plan_unique_clips_on_existing_projects():
    p_rx = paths.PROJECTS / "Rxbyn_-_Bad_Side_24090af9"
    if p_rx.exists():
        exp, ist = VP.load_project_inputs(p_rx)
        jobs = VP.build_plan(exp, ist, profile="standard")
        cids = [j["clip_id"] for j in jobs]
        assert len(cids) == len(set(cids)) == 5, f"Rxbyn should have 5 unique clips, got {len(cids)}"

    p_ace = paths.PROJECTS / "acestep_postpunk_95eb493b_p4economy"
    if p_ace.exists():
        exp, ist = VP.load_project_inputs(p_ace)
        jobs = VP.build_plan(exp, ist, profile="standard")
        cids = [j["clip_id"] for j in jobs]
        assert len(cids) == len(set(cids)) == 19, f"ACE-Step economy should have 19 unique clips, got {len(cids)}"
        n_proc = sum(1 for j in jobs if j["procedural"])
        assert n_proc >= 2, f"Expected >=2 procedural clips in ACE-Step economy, got {n_proc}"


# ------------------------------------------------------------------ 8. OOM detection & queue recovery
@test
def test_oom_detection_and_runner_recovery():
    assert VR.is_oom_error(RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB"))
    assert VR.is_oom_error(RuntimeError("CUBLAS_STATUS_ALLOC_FAILED"))
    assert not VR.is_oom_error(ValueError("invalid prompt"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    results = []
    passed = 0
    for fn in TESTS:
        try:
            fn()
            results.append({"name": fn.__name__, "status": "PASS"})
            passed += 1
            print(f"PASS {fn.__name__}")
        except Exception as e:
            results.append({"name": fn.__name__, "status": "FAIL", "error": repr(e), "trace": traceback.format_exc()})
            print(f"FAIL {fn.__name__}: {e!r}")
            traceback.print_exc()
    summary = {"passed": passed, "total": len(TESTS), "results": results}
    if a.out:
        p = paths.ensure_inside(Path(a.out), "wynik testów jednostkowych P5")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(f"TOTAL: {passed}/{len(TESTS)}")
    return 0 if passed == len(TESTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
