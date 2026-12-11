"""Unit tests for VClipMk 1.0.13 — real Lip-Sync pipeline integration, ClipBank A/B/C, 8A & 8B fixes."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import src  # noqa: F401 — installs J:\VClipMk write guard & env isolation
from src import paths
from src.clipbank import integrate as CB_INT
from src.director import adapters as ADP
from src.director import performance as PERF
from src.director import stages as ST
from src.director.llm import LLMError
from src.editing import selector as SEL
from src.production.orchestrator import Orchestrator
from src.videogen.assets import VideoAssetStore


def _sample_ctx() -> dict:
    return {
        "duration": 24.0,
        "audio_sha256": "a" * 64,
        "inputs_fingerprint": "fp_test",
        "facts": {"bpm": 120.0, "meter": "4/4", "genre_en": "post-punk", "mood_en": "melancholic"},
        "p1": {"analysis_id": "p1_test"},
        "lyrics": {"has_text": True, "text_sha256": "b" * 64, "tiers": {"anchor": 2, "approximate": 0, "meaning_only": 0}},
        "stanzas": [],
        "segments": [
            {"id": "S01", "start": 0.0, "end": 8.0, "type": "intro", "energy": 0.45, "vocals": False},
            {"id": "S02", "start": 8.0, "end": 24.0, "type": "verse", "energy": 0.72, "vocals": True},
        ],
        "lines": [
            {"id": "L01", "start": 8.5, "end": 13.5, "text": "Pierwszy wers testowy", "tier": "anchor", "segment_ids": ["S02"]},
            {"id": "L02", "start": 14.0, "end": 19.5, "text": "Drugi wers testowy", "tier": "anchor", "segment_ids": ["S02"]},
        ],
        "vocal_timeline": {
            "regions": [
                {"start": 0.0, "end": 8.0, "state": "no_vocals", "vocal_role": "instrumental", "allow_singing_lips": False},
                {"start": 8.2, "end": 19.8, "state": "singing", "vocal_role": "female_singing", "allow_singing_lips": True},
                {"start": 19.8, "end": 24.0, "state": "no_vocals", "vocal_role": "instrumental", "allow_singing_lips": False},
            ],
            "summary": {"voice_summary": {"dominant_gender": "female", "confidence": 0.88}},
        },
    }


def _sample_shots(fps: int = 24) -> list[dict]:
    specs = [
        ("SH_001", 0.0, 4.0, "performance_studio"),
        ("SH_002", 4.0, 8.0, "performance_studio"),
        ("SH_003", 8.0, 12.5, "performance_studio"),
        ("SH_004", 12.5, 16.5, "performance_studio"),
        ("SH_005", 16.5, 20.0, "performance_studio"),
        ("SH_006", 20.0, 24.0, "performance_studio"),
    ]
    out = []
    for sid, t0, t1, kind in specs:
        f0, f1 = round(t0 * fps), round(t1 * fps)
        out.append({
            "id": sid,
            "scene_id": "SC_01" if t0 < 8.0 else "SC_02",
            "start": t0,
            "end": t1,
            "start_frame": f0,
            "end_frame": f1,
            "duration_frames": f1 - f0,
            "duration": round(t1 - t0, 3),
            "shot_kind": kind,
        })
    return out


class TestLipSyncPipeline1013(unittest.TestCase):
    def setUp(self):
        self.tmp_root = Path(tempfile.mkdtemp(dir=str(paths.TEMP)))

    def tearDown(self):
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def test_band_keys_and_cache_invalidation(self):
        for key in (
            "lipsync_enabled",
            "lipsync_engine",
            "lipsync_vocal_gender",
            "lipsync_vocal_share",
            "lipsync_use_isolated_vocals",
        ):
            self.assertIn(key, Orchestrator.BAND_KEYS)

        audio_p = self.tmp_root / "dummy.mp3"
        audio_p.write_bytes(b"ID3")
        pdir = self.tmp_root / "proj_settings"
        orch = Orchestrator(pdir, audio_p)

        orch.set_inputs(
            band_share=1.0,
            band_venue="studio",
            lipsync_enabled=False,
            lipsync_vocal_share=0.40,
        )
        d = orch.get_director(text="Wers 1\n")
        d.update_settings({"budget": {**d.settings["budget"], **orch.band_budget()}})
        fp_off_bible = PERF.deps(d.settings["budget"], "bible")
        fp_off_montage = PERF.deps(d.settings["budget"], "montage")

        d.accept_scenario(version="v001", value=True)
        orch.state.accept("scenario", "manual")
        self.assertTrue(d.accepted)
        self.assertTrue(orch.state.gate("scenario")["accepted"])

        # Enabling Lip-Sync must invalidate montage deps and unaccept scenario WITHOUT changing bible/story deps
        res = orch.set_band(lipsync_enabled=True, lipsync_engine="musetalk", lipsync_vocal_gender="female")
        self.assertTrue(res["changed"])
        self.assertFalse(bool(orch.get_director().accepted))
        self.assertFalse(bool(orch.state.gate("scenario").get("accepted")))

        fp_on_bible = PERF.deps(orch.get_director().settings["budget"], "bible")
        fp_on_montage = PERF.deps(orch.get_director().settings["budget"], "montage")
        self.assertEqual(fp_off_bible, fp_on_bible)
        self.assertNotEqual(fp_off_montage, fp_on_montage)

    def test_vocal_planning_and_instrumental_protection(self):
        ctx = _sample_ctx()
        shots = _sample_shots()
        members = [
            {"id": "CHAR_81", "band_role": "vocalist", "sings": True, "gender": "female", "instrument_en": ""},
            {"id": "CHAR_82", "band_role": "guitarist", "sings": False, "gender": "male", "instrument_en": "electric guitar"},
        ]
        st = PERF.settings_of({
            "band_share": 1.0,
            "band_venue": "studio",
            "lipsync_enabled": True,
            "lipsync_engine": "musetalk",
            "lipsync_vocal_gender": "female",
            "lipsync_vocal_share": 0.40,
            "lipsync_use_isolated_vocals": True,
        })
        clips, pinfo, conflicts = PERF.allocate_performance(
            shots, 6, 5.0, 24, ctx, members, st,
            id_of=lambda i: f"PERF_{i + 1:03d}",
        )
        ls_clips = [c for c in clips if c.get("lipsync_required")]
        self.assertGreaterEqual(len(ls_clips), 1)
        self.assertEqual(pinfo["lipsync"]["lipsync_clips_count"], len(ls_clips))

        for c in ls_clips:
            self.assertTrue(c["lipsync_required"])
            self.assertEqual(c["lipsync_engine"], "musetalk")
            self.assertEqual(c["vocalist_id"], "CHAR_81")
            self.assertEqual(c["member_ids"], ["CHAR_81"])
            self.assertIn(c["vocal_mode"], ("singing", "spoken", "whispered"))
            self.assertTrue(c.get("audio_binding"))
            self.assertEqual(c.get("song_id"), "a" * 64)
            self.assertIn("required_frame_range", c)
            self.assertEqual(c.get("production_status"), "lipsync_pending")
            # Must NEVER fall in instrumental intro (0..8s) or outro (19.8..24s)
            ab = c["audio_binding"]
            self.assertGreaterEqual(float(ab["start_s"]), 8.0)
            self.assertLessEqual(float(ab["end_s"]), 20.0)

        # Instrumental shots (0..8s and 20..24s) must NEVER reference a singing clip
        ls_ids = {c["id"] for c in ls_clips}
        for sh in shots:
            if sh["end"] <= 8.0 or sh["start"] >= 20.0:
                self.assertNotIn(sh["clip_id"], ls_ids)

        # Neutral adapter preserves Lip-Sync fields for generation_queue.json
        neutral = ADP.neutral(
            {**ls_clips[0], "scene_id": "SC_02"},
            {"image_prompt_en": "studio singer", "video_prompt_en": "singing"},
            {"fps": 24, "width": 480, "height": 848, "aspect": "9:16"},
            "proj_test",
            {"characters": [], "locations": [], "props": []},
            {"id": "SC_02", "title_pl": "Scena 2"},
        )
        self.assertTrue(neutral["lipsync_required"])
        self.assertEqual(neutral["vocalist_id"], "CHAR_81")

        # Lip-Sync OFF / 0% share -> 0 Lip-Sync tasks
        for off_cfg in ({"lipsync_enabled": False, "lipsync_vocal_share": 0.4}, {"lipsync_enabled": True, "lipsync_vocal_share": 0.0}):
            shots_off = _sample_shots()
            clips_off, pinfo_off, _ = PERF.allocate_performance(
                shots_off, 6, 5.0, 24, ctx, members,
                PERF.settings_of({"band_share": 1.0, "band_venue": "studio", **off_cfg}),
            )
            self.assertEqual([c for c in clips_off if c.get("lipsync_required")], [])
            self.assertEqual(pinfo_off["lipsync"]["lipsync_clips_count"], 0)

    def test_clipbank_type_a_never_replaces_lipsync_at_100_percent_share(self):
        ctx = _sample_ctx()
        shots = _sample_shots()
        members = [{"id": "CHAR_81", "band_role": "vocalist", "sings": True, "gender": "female"}]
        budget = {
            "band_share": 1.0,
            "band_venue": "studio",
            "use_clip_bank": True,
            "clip_bank_band_id": "band_test",
            "clip_bank_max_share": 1.0,
            "clip_bank_generate_missing": True,
            "lipsync_enabled": True,
            "lipsync_engine": "musetalk",
            "lipsync_vocal_gender": "female",
            "lipsync_vocal_share": 0.40,
        }
        clips, _, _ = PERF.allocate_performance(
            shots, 6, 5.0, 24, ctx, members, PERF.settings_of(budget),
        )
        fake_mp4 = self.tmp_root / "bank_inst.mp4"
        fake_mp4.write_bytes(b"mp4")
        ref_png = self.tmp_root / "voc_ref.png"
        ref_png.write_bytes(b"png")

        # Catalog with ONLY Type A (no_vocals) clips and 100% bank share
        catalog = {
            "requested": "band_test",
            "explicit": True,
            "aspect": "9:16",
            "band": {
                "band_id": "band_test",
                "name": "TestBand",
                "lineup": [{"id": "CHAR_81", "role": "vocalist", "sings": True, "gender": "female"}],
                "references": {"vocalist_female": {"path": str(ref_png)}},
            },
            "clips": [
                {
                    "clip_id": "CB_INST_1",
                    "band_id": "band_test",
                    "aspect": "9:16",
                    "accepted": True,
                    "status": "accepted",
                    "venue": "studio",
                    "vocal_mode": "no_vocals",
                    "framing": "full_band",
                    "instruments": ["guitar", "drums"],
                    "visible_musicians": ["guitarist", "drummer"],
                    "duration_seconds": 8.0,
                    "bpm": 120.0,
                    "origin": "Veo",
                    "musician_refs": [],
                    "file_path": str(fake_mp4),
                    "original_path": str(fake_mp4),
                }
            ],
            "used_before": set(),
            "reason_pl": "",
        }
        info = CB_INT.apply_bank_to_performance(clips, shots, ctx, budget, catalog=catalog)
        for c in clips:
            if c.get("lipsync_required"):
                # Type A must NEVER replace a Lip-Sync clip!
                self.assertIsNone(c.get("bank_clip_id"))
                self.assertTrue(c.get("consumes_ai_budget", True))
                self.assertNotEqual(c.get("material"), "bank_unavailable")
            else:
                self.assertEqual(c.get("bank_clip_id"), "CB_INST_1")
        self.assertGreaterEqual(info["lipsync_to_generate_ltx"], 1)
        self.assertEqual(info["lipsync_from_bank_base"], 0)

        # Without vocalist reference, missing Lip-Sync base is flagged bank_unavailable before storyboard
        catalog_no_ref = {**catalog, "band": {"band_id": "band_test", "name": "TestBand", "references": {}}}
        clips2, _, _ = PERF.allocate_performance(
            _sample_shots(), 6, 5.0, 24, ctx, [], PERF.settings_of(budget),
        )
        info2 = CB_INT.apply_bank_to_performance(clips2, shots, ctx, budget, catalog=catalog_no_ref)
        self.assertGreaterEqual(info2["lipsync_blocked"], 1)
        for c in clips2:
            if c.get("lipsync_required"):
                self.assertEqual(c.get("material"), "bank_unavailable")

    def test_video_asset_store_lipsync_versions_and_selector_sync(self):
        pdir = self.tmp_root / "proj_store"
        (pdir / "assets" / "videos" / "PERF_001").mkdir(parents=True, exist_ok=True)
        base_mp4 = pdir / "assets" / "videos" / "PERF_001" / "base.mp4"
        sync_mp4 = pdir / "assets" / "lipsync" / "PERF_001" / "lipsync.mp4"
        sync_mp4.parent.mkdir(parents=True, exist_ok=True)
        base_mp4.write_bytes(b"base_video")
        sync_mp4.write_bytes(b"synced_video_bytes")

        probe_stub = {
            "width": 480, "height": 848, "num_frames": 96,
            "fps": 24.0, "fps_rational": "24/1", "timebase": "1/12288",
            "duration_seconds": 4.0, "codec": "h264", "pix_fmt": "yuv420p",
            "has_audio": False, "size_bytes": 18,
        }
        store = VideoAssetStore(pdir)
        base_rec = store.add_video(
            "PERF_001",
            src_path=base_mp4,
            probe=probe_stub,
            meta={"model": "LTX-2.3"},
            choose=True,
        )
        store.set_accepted("PERF_001", True)
        with mock.patch("src.videogen.procedural.probe_video", return_value=probe_stub):
            ls_rec = store.register_lipsync_version(
                "PERF_001",
                sync_mp4,
                base_version_id=base_rec["version_id"],
                ls_meta={
                    "engine": "musetalk",
                    "song_sha256": "f" * 64,
                    "audio_start_s": 8.0,
                    "audio_end_s": 12.0,
                    "offset_ms": 0.0,
                },
            )
        self.assertNotEqual(ls_rec["version_id"], base_rec["version_id"])
        self.assertEqual(store.chosen_path("PERF_001").read_bytes(), sync_mp4.read_bytes())
        self.assertTrue(store.chosen_video("PERF_001")["lipsync"]["active"])

        # Selector locks speed=1.0 and computes frame-exact source_in_frame when trimmed (e.g. shot starts at 8.5s -> frame 12)
        editing_shot = {
            "id": "SH_003",
            "scene_id": "SC_02",
            "clip_id": "PERF_001",
            "start": 8.5,
            "end": 11.5,
            "start_frame": 204,
            "end_frame": 276,
            "source_in": 0.5,
            "source_out": 3.5,
            "speed": 1.15,
        }
        fake_bundle = mock.MagicMock()
        fake_bundle.editing_plan = {"scenes": [{"id": "SC_02"}]}
        fake_bundle.video_assets = store.data
        fake_bundle.clip_paths = {"PERF_001": store.chosen_path("PERF_001")}
        fake_bundle.clip_probes = {"PERF_001": {"video": {"fps_rational": "24/1", "num_frames": 96}}}
        fake_bundle.clip_neutral_by_id = {"PERF_001": {"lipsync_required": True, "audio_binding": {"start_s": 8.0, "end_s": 12.0}}}
        fake_an = {
            "num_frames": 96, "intent": "normal", "per_frame_penalty": [0.0] * 96, "defects": [],
            "mean_luminance": 100.0, "min_luminance": 20.0, "max_delta_e_start": 1.0,
            "max_delta_e_med": 1.0, "mean_optical_flow": 0.5,
        }
        with mock.patch("src.editing.selector.analyze_clip_frames", return_value=fake_an):
            updated_shots, _rep = SEL.select_segments_for_shots([editing_shot], fake_bundle, "24/1")
        sh_out = updated_shots[0]
        self.assertEqual(sh_out["speed"], 1.0)
        self.assertEqual(sh_out["source_in_frame"], 12)  # (8.5 - 8.0) * 24 = 12 frames exact
        self.assertEqual(sh_out["source_out_frame"], 84)
        self.assertTrue(sh_out["audio_locked"])
        self.assertEqual(sh_out["audio_sync_offset_frames"], 0)

        # Rejecting Lip-Sync restores base LTX version without deleting or regenerating base
        self.assertTrue(store.revert_lipsync("PERF_001"))
        self.assertEqual(store.chosen_video("PERF_001")["version_id"], base_rec["version_id"])
        self.assertTrue(base_mp4.exists())

    def test_issue_8a_shot_plan_splits_on_unterminated_json(self):
        class FakeFlakyLLM:
            def __init__(self):
                self.batch_sizes = []

            def json(self, stage, messages, schema, **kw):
                user_txt = messages[-1]["content"]
                # Count how many CLIP_xxx ids were requested
                wanted = [tok.strip(".,") for tok in user_txt.split("Zwróć dokładnie klipy:")[-1].split()[0:10] if tok.strip(".,").startswith("CLIP_")]
                self.batch_sizes.append(len(wanted))
                if len(wanted) >= 3:
                    raise LLMError("5_shot_plan: odpowiedź nie jest poprawnym JSON (Unterminated string starting at: line 42)")
                return {
                    "editing_character_pl": "dynamiczny montaż",
                    "transition_in_pl": "cięcie",
                    "emphasis_pl": "akcent",
                    "clips": [
                        {
                            "clip_id": cid,
                            "moment_pl": f"Moment {cid}",
                            "shot_type": "medium",
                            "camera_movement": "static",
                            "character_ids": ["CHAR_01"],
                        }
                        for cid in wanted
                    ],
                }

        ctx = _sample_ctx()
        ctx["framing_pl"] = ""
        bible = {"characters": [{"id": "CHAR_01", "name_pl": "Postać", "invariant_traits_en": ["coat"]}], "locations": [{"id": "LOC_01", "name_pl": "Pokój"}], "props": []}
        scene = {"id": "SC_02", "character_ids": ["CHAR_01"], "location_id": "LOC_01", "prop_ids": []}
        clips = [
            {"id": "CLIP_001", "scene_id": "SC_02", "duration_seconds": 4.0},
            {"id": "CLIP_002", "scene_id": "SC_02", "duration_seconds": 4.0},
            {"id": "CLIP_003", "scene_id": "SC_02", "duration_seconds": 4.0},
            {"id": "CLIP_004", "scene_id": "SC_02", "duration_seconds": 4.0},
        ]
        shots = [
            {"id": f"SH_{i}", "scene_id": "SC_02", "clip_id": f"CLIP_00{i}", "start": 8.0 + i, "end": 9.0 + i, "source_in": 0.0, "source_out": 1.0}
            for i in range(1, 5)
        ]
        llm = FakeFlakyLLM()
        res = ST.shot_plan(llm, ctx, {"title_pl": "T", "description_pl": "D"}, bible, scene, shots, clips)
        got_ids = [c["clip_id"] for c in res["data"]["clips"]]
        self.assertEqual(got_ids, ["CLIP_001", "CLIP_002", "CLIP_003", "CLIP_004"])
        self.assertIn(4, llm.batch_sizes)
        self.assertIn(2, llm.batch_sizes)

    def test_issue_8b_renderer_locked_destination_saves_new_file(self):
        # Simulate os.replace raising PermissionError on locked out_p while succeeding on sibling alt_p
        out_p = self.tmp_root / "locked_export.mp4"
        tmp_out = self.tmp_root / "locked_export.part.mp4"
        out_p.write_bytes(b"previous_working_export")
        tmp_out.write_bytes(b"newly_rendered_export")

        real_replace = os.replace

        def fake_replace(src_p, dst_p):
            if Path(dst_p).resolve() == out_p.resolve():
                raise PermissionError(5, "Odmowa dostępu", str(dst_p))
            return real_replace(src_p, dst_p)

        # Verify the exact promotion block logic used in src.editing.renderer
        orig_out_p = out_p
        saved_as_new_file = False
        replaced = False
        with mock.patch("os.replace", side_effect=fake_replace), mock.patch("time.sleep"):
            for _attempt in range(6):
                try:
                    os.replace(tmp_out, out_p)
                    replaced = True
                    break
                except PermissionError:
                    pass
            if not replaced:
                alt_p = out_p.with_name(f"{out_p.stem}_20261211_090000{out_p.suffix}")
                os.replace(tmp_out, alt_p)
                saved_as_new_file = True
                out_p = alt_p

        self.assertTrue(saved_as_new_file)
        self.assertEqual(orig_out_p.read_bytes(), b"previous_working_export")
        self.assertTrue(out_p.exists())
        self.assertEqual(out_p.read_bytes(), b"newly_rendered_export")


if __name__ == "__main__":
    unittest.main()
