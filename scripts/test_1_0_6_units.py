"""Unit and integration tests for VClipMk 1.0.6:
1. Vocal timeline (`vocal_timeline.json`) on a copy of the 71s user project + offset applied once.
2. Performance type separation, explicit no-singing prompts, venue & weather validation (CLIP_005, CLIP_010).
3. Frame-level vocal sync compliance in P6 editing across intensity/mode changes.
4. Global ClipBank (16:9 vs 9:16 separation, vocal rejection, hardlinks, safe delete, reuse in 2nd project).
5. ACE-Step analyzer availability & JSON audio_codes verification (no blind reuse).
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src
from src import paths
from src.clipbank import ClipBank, ClipInUseError, integrate as CB_INT
from src.director import bandcheck as BC
from src.director import performance as PERF
from src.editing import planner as ED_P
from src.editing import validation as ED_V
from src.lyrics import vocal_timeline as VT
from src.analyzers.acestep_understanding import analyzer as ACE

USER_71S = paths.PROJECTS / "12 czy świat umrze trochę_2026-06-12_01_14356695_20261208_1754"
TEMP_DIR = paths.TEMP / "1_0_6_tests"


def _make_dummy_mp4(path: Path, w: int, h: int, dur: float = 2.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=navy:s={w}x{h}:d={dur}:r=24",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        env=paths.child_env(), check=True, capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _sample_bible():
    prof = {"genre_text": "heavy metal", "instrumentation_text": "electric guitar, bass, drums",
            "vocals_text": "male rock vocals", "has_vocals": True, "vocal_gender": "male",
            "instruments": ["guitarist", "bassist", "drummer"], "electronic": False,
            "solo_genre": False, "rock": True, "solos": []}
    members = [PERF.fallback_member(m, i) for i, m in enumerate(PERF.lineup(prof))]
    venues = PERF.fallback_venues()
    return PERF.merge_band({"characters": [], "locations": [], "props": [], "lens_and_texture_en": "35mm film grain"},
                           members, venues, {"music_profile": prof})


def _ensure_user_copy() -> Path:
    copy_dir = TEMP_DIR / "user_71s_copy"
    if not (copy_dir / "analysis.json").exists():
        copy_dir.mkdir(parents=True, exist_ok=True)
        for rel in ("analysis.json", "acestep_metadata.json", "lyrics/lyrics_alignment.json",
                    "lyrics/lyrics_alignment.srt", "director/versions/v001/storyboard.json",
                    "director/versions/v001/editing_plan.json", "director/versions/v001/visual_bible.json",
                    "director/versions/v001/generation_queue.json", "director/versions/v001/screenplay.json"):
            src_f = USER_71S / rel
            if src_f.exists():
                dst_f = copy_dir / rel
                dst_f.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_f, dst_f)
    return copy_dir


class TestVocalTimeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.copy_dir = _ensure_user_copy()

    def test_01_full_71s_vocal_map(self):
        tl = VT.build_vocal_timeline(self.copy_dir, save=True)
        self.assertTrue((self.copy_dir / "vocal_timeline.json").exists())
        self.assertTrue(tl["offset_applied_once"])
        self.assertAlmostEqual(tl["summary"]["duration_seconds"], 71.0, places=1)
        # Contiguous coverage 0..71.0 with zero gaps
        regs = tl["regions"]
        self.assertAlmostEqual(regs[0]["start"], 0.0, places=2)
        self.assertAlmostEqual(regs[-1]["end"], 71.0, places=2)
        for a, b in zip(regs, regs[1:]):
            self.assertAlmostEqual(a["end"], b["start"], places=3)

        # Intro 0 - 19.081s must be strictly instrumental, NO singing allowed
        q_intro = VT.query_interval(tl, 0.0, 19.081)
        self.assertEqual(q_intro["dominant_state"], "instrumental")
        self.assertFalse(q_intro["allow_singing_lips"])
        self.assertEqual(q_intro["recommended_vocal_mode"], "no_vocals")

        # SHOT_001 0 - 3.083s must be strictly instrumental
        q_shot1 = VT.query_interval(tl, 0.0, 3.0833)
        self.assertTrue(q_shot1["is_instrumental"])
        self.assertFalse(q_shot1["allow_singing_lips"])

        # Instrumental gaps between lines
        q_gap1 = VT.query_interval(tl, 49.4, 51.7)
        self.assertEqual(q_gap1["dominant_state"], "instrumental")
        q_gap2 = VT.query_interval(tl, 58.9, 61.3)
        self.assertEqual(q_gap2["dominant_state"], "instrumental")

        # Unidentified fragment (54.1 - 56.7s) must NOT be blindly treated as instrumental
        q_unid = VT.query_interval(tl, 54.2, 56.5)
        self.assertEqual(q_unid["dominant_state"], "uncertain")
        self.assertFalse(q_unid["allow_singing_lips"])

        # Final whisper (61.5 - 63.1s) detected as whispered
        q_whisp = VT.query_interval(tl, 61.5, 63.0)
        self.assertEqual(q_whisp["dominant_state"], "whispered")

        # Silence (68.9 - 71.0s) detected as silence
        q_sil = VT.query_interval(tl, 69.0, 70.9)
        self.assertEqual(q_sil["dominant_state"], "silence")

    def test_02_global_offset_applied_once(self):
        an = {"audio": {"duration_seconds": 30.0, "sha256": "deadbeef"}}
        al = {
            "audio": {"duration_seconds": 30.0, "sha256": "deadbeef"},
            "global_offset_seconds": 1.5,
            "lines": [{"id": "L001", "start": 10.0, "end": 13.0, "status": "aligned", "text": "test"}],
            "instrumental_regions": [{"start": 0.0, "end": 9.5}],
        }
        tl = VT.build_vocal_timeline(self.copy_dir, analysis=an, alignment=al, save=False)
        self.assertEqual(tl["global_offset_seconds"], 1.5)
        self.assertTrue(tl["offset_applied_once"])
        # 10.0 + 1.5 = 11.5 .. 14.5 (NOT 13.0!)
        self.assertEqual(VT.query_interval(tl, 10.0, 11.2)["dominant_state"], "instrumental")
        self.assertEqual(VT.query_interval(tl, 11.6, 14.4)["dominant_state"], "singing")

    def test_03_manual_override(self):
        tl = VT.apply_manual_override(self.copy_dir, 64.0, 66.0, "whispered", "Ręcznie oznaczony szept")
        q = VT.query_interval(tl, 64.2, 65.8)
        self.assertEqual(q["dominant_state"], "whispered")
        self.assertEqual(q["sync_confidence"], 1.0)
        tl2 = VT.clear_manual_overrides(self.copy_dir)
        self.assertEqual(len(tl2["manual_overrides"]), 0)


class TestPerformanceSeparationAndValidation(unittest.TestCase):
    def test_04_intro_no_singing_and_vocal_reuse_blocked(self):
        bible = _sample_bible()
        members = PERF.band_members(bible)
        tl = VT.build_vocal_timeline(_ensure_user_copy(), save=False)
        ctx = {
            "duration": 71.0,
            "audio": {"sha256": "abc123"},
            "vocal_timeline": tl,
            "segments": [
                {"id": "S01", "type": "intro", "start": 0.0, "end": 19.081, "energy": 0.6},
                {"id": "S02", "type": "verse", "start": 19.081, "end": 47.162, "energy": 0.8},
                {"id": "S03", "type": "chorus", "start": 47.162, "end": 68.883, "energy": 0.9},
                {"id": "S04", "type": "silence", "start": 68.883, "end": 71.0, "energy": 0.05},
            ],
            "lines": [{"id": "L001", "start": 19.185, "end": 21.452, "tier": "anchor"}],
            "instrumental_regions": [{"start": 0.0, "end": 19.081}],
        }
        # Build shots across intro and verse
        fps = 24
        shots = [
            {"id": f"SHOT_{i+1:03d}", "scene_id": "SC01", "start_frame": i * 72, "end_frame": (i + 1) * 72,
             "start": i * 3.0, "end": (i + 1) * 3.0, "shot_kind": "performance_studio" if i % 2 == 0 else "performance_concert"}
            for i in range(12)
        ]
        st = PERF.settings_of({"band_share": 1.0, "band_venue": "mixed", "band_a2v": True})
        clips, info, conflicts = PERF.allocate_performance(shots, 5, 5.0, fps, ctx, members, st)
        clips_by_id = {c["id"]: c for c in clips}

        # Check SHOT_001 (0-3s intro) has no_vocals clip and explicit no-singing prompt
        c1 = clips_by_id[shots[0]["clip_id"]]
        self.assertEqual(c1["vocal_mode"], "no_vocals")
        pr1 = PERF.template_prompt(c1, bible)
        self.assertIn("no singing", pr1["image_prompt_en"].lower())
        self.assertNotIn("singing at the microphone", pr1["image_prompt_en"].lower())
        self.assertEqual(BC.check_prompt(pr1, bible, c1["shot_kind"]), [])

        # Frame-level compliance across ALL shots must have 0 errors!
        issues = VT.check_frame_compliance(tl, shots, clips_by_id, fps=fps)
        errs = [x for x in issues if x["severity"] == "error"]
        self.assertEqual(errs, [], f"Vocal compliance errors: {errs}")

    def test_05_venue_and_weather_and_vocal_contradictions(self):
        bible = _sample_bible()
        # Bug CLIP_010: performance_concert + LOC_81, yet prompt describes recording studio
        bad_venue = {
            "clip_id": "CLIP_010", "location_id": "LOC_81", "character_ids": ["CHAR_82"],
            "framing": "instrument_closeup", "vocal_mode": "no_vocals",
            "description_pl": "Koncert: zbliżenie gitary",
            "image_prompt_en": "Close-up of electric guitar played by guitarist in an intimate recording studio with acoustic panels.",
            "video_prompt_en": "Fingers move over the guitar strings in the studio live room.",
        }
        errs = BC.check_prompt(bad_venue, bible, "performance_concert")
        self.assertTrue(any("niezgodność miejsca" in e for e in errs), f"Expected venue error, got {errs}")

        # Story weather leak: rain in indoor studio
        bad_weather = {
            "clip_id": "CLIP_005", "location_id": "LOC_82", "character_ids": ["CHAR_82"],
            "framing": "single_musician", "vocal_mode": "no_vocals",
            "description_pl": "Studio: gitarzysta",
            "image_prompt_en": "Medium shot of guitarist playing electric guitar in the recording studio during heavy rain by the lakeside.",
            "video_prompt_en": "Raindrops fall over the guitar strings as he plays.",
        }
        errs2 = BC.check_prompt(bad_weather, bible, "performance_studio")
        self.assertTrue(any("pogodowy" in e for e in errs2), f"Expected weather leak error, got {errs2}")

        # Singing words in no_vocals clip
        bad_vocal = {
            "clip_id": "CLIP_005", "location_id": "LOC_82", "character_ids": ["CHAR_81", "CHAR_82"],
            "framing": "full_band", "vocal_mode": "no_vocals",
            "description_pl": "Studio: cały zespół",
            "image_prompt_en": "Wide shot of the band in the recording studio: the lead vocalist singing at the microphone and guitarist with electric guitar.",
            "video_prompt_en": "The band plays while the vocalist sings into the microphone.",
        }
        errs3 = BC.check_prompt(bad_vocal, bible, "performance_studio")
        self.assertTrue(any("sprzeczność wokalna" in e for e in errs3), f"Expected vocal error, got {errs3}")


class TestEditingVocalCompliance(unittest.TestCase):
    def test_06_intensity_change_keeps_vocal_sync(self):
        bundle = ED_V.load_project_bundle(_ensure_user_copy(), probe_clips=False)
        # Override clips in bundle to have clean 1.0.6 vocal_mode metadata (1 singing bound to 19.2s, rest no_vocals)
        for c in bundle.editing_plan.get("clips") or []:
            cid = c["id"]
            if c.get("shot_kind", "narrative") != "narrative":
                c["vocal_mode"] = "no_vocals"
                if cid in bundle.clip_neutral_by_id:
                    bundle.clip_neutral_by_id[cid]["vocal_mode"] = "no_vocals"
                    bundle.clip_neutral_by_id[cid]["keyframe_prompt_en"] = "Instrumental band performance, lips closed, no singing."
        # Mark one clip as singing bound to 19.2s and test calm/standard/dynamic intensity changes
        perf_clips = [c for c in (bundle.editing_plan.get("clips") or []) if c.get("shot_kind", "narrative") != "narrative"]
        if len(perf_clips) >= 2:
            sing_c = perf_clips[-1]
            sing_c["vocal_mode"] = "singing"
            sing_c["audio_binding"] = {"start_s": 19.2, "end_s": 24.2, "duration_s": 5.0, "source": "vocals"}
            if sing_c["id"] in bundle.clip_neutral_by_id:
                bundle.clip_neutral_by_id[sing_c["id"]]["vocal_mode"] = "singing"
                bundle.clip_neutral_by_id[sing_c["id"]]["audio_binding"] = sing_c["audio_binding"]

        for mode, inten in (("calm", 0.2), ("standard", 0.5), ("dynamic", 0.9)):
            plan = ED_P.build_editing_plan(bundle, mode=mode, intensity=inten, target_fps=24)
            vc = plan.get("vocal_compliance") or {}
            self.assertTrue(vc.get("checked"))
            errs = [i for i in vc.get("issues") or [] if i.get("severity") == "error"]
            self.assertEqual(errs, [], f"Mode={mode} intensity={inten} had vocal errors: {errs}")


class TestClipBank(unittest.TestCase):
    def test_07_clipbank_separation_hardlinks_reuse_and_safe_delete(self):
        bank_dir = TEMP_DIR / "test_clipbank"
        if bank_dir.exists():
            shutil.rmtree(bank_dir)
        bank = ClipBank(bank_dir)

        b1 = bank.create_band("Iron Pulse", genre="heavy metal, hard rock", style="cinematic dark stage")
        b2 = bank.create_band("Neon Drift", genre="synthwave", style="neon club")

        v916 = TEMP_DIR / "src_916.mp4"
        v169 = TEMP_DIR / "src_169.mp4"
        _make_dummy_mp4(v916, 480, 848, dur=3.0)
        _make_dummy_mp4(v169, 848, 480, dur=3.0)

        # Reject vocal clip
        with self.assertRaises(ValueError):
            bank.add_clip(b1["band_id"], v916, venue="concert", vocal_mode="singing", accepted=True)
        # Reject unaccepted clip
        with self.assertRaises(ValueError):
            bank.add_clip(b1["band_id"], v916, venue="concert", vocal_mode="no_vocals", accepted=False)

        c_v = bank.add_clip(b1["band_id"], v916, venue="concert", vocal_mode="no_vocals", accepted=True,
                            instruments=["electric guitar", "drums"], framing="full_band", bpm=120.0,
                            model="ltx25", prompt="Instrumental metal band on stage, no singing", seed=42)
        c_h = bank.add_clip(b1["band_id"], v169, venue="concert", vocal_mode="no_vocals", accepted=True,
                            instruments=["electric guitar", "drums"], framing="full_band", bpm=120.0,
                            model="ltx25", prompt="Instrumental metal band on stage 16:9, no singing", seed=43)

        # Strict folder separation 9x16 vs 16x9
        self.assertEqual(c_v["aspect"], "9:16")
        self.assertIn("clips/9x16/", c_v["file_relpath"])
        self.assertEqual(c_h["aspect"], "16:9")
        self.assertIn("clips/16x9/", c_h["file_relpath"])
        self.assertTrue(c_v["thumb_path"] and Path(c_v["thumb_path"]).exists())

        # Strict matching: 9:16 query returns ONLY 9:16 clip, NEVER 16:9
        m_v = bank.match_clips(aspect="9:16", band_id=b1["band_id"], venue="concert")
        self.assertEqual([x["clip_id"] for x in m_v], [c_v["clip_id"]])
        m_h = bank.match_clips(aspect="16:9", band_id=b1["band_id"], venue="concert")
        self.assertEqual([x["clip_id"] for x in m_h], [c_h["clip_id"]])

        # Reuse in a second project via integration (does NOT consume AI budget, uses hardlink)
        proj2 = TEMP_DIR / "project_2"
        if proj2.exists():
            shutil.rmtree(proj2)
        proj2.mkdir(parents=True)
        perf_clips = [{"id": "CLIP_001", "shot_kind": "performance_concert", "performance_venue": "concert",
                       "vocal_mode": "no_vocals", "framing": "full_band", "duration_seconds": 3.0}]
        shots = [{"id": "SHOT_001", "clip_id": "CLIP_001", "shot_kind": "performance_concert",
                  "start_frame": 0, "end_frame": 72}]
        res = CB_INT.apply_bank_to_performance(
            perf_clips, shots, {"facts": {"genre_en": "heavy metal", "bpm": 120.0}},
            {"width": 480, "height": 848, "aspect": "9:16", "use_clip_bank": True, "clip_bank_band_id": "auto",
             "clip_bank_max_share": 1.0},
            bank=bank, project_id="project_2",
        )
        self.assertEqual(res["matched"], 1)
        self.assertEqual(res["ai_budget_saved"], 1)
        self.assertEqual(perf_clips[0]["material"], "clip_bank")
        self.assertEqual(perf_clips[0]["bank_clip_id"], c_v["clip_id"])

        linked = CB_INT.materialize_bank_clips(proj2, perf_clips, bank=bank)
        self.assertEqual(len(linked), 1)
        self.assertEqual(linked[0]["link_mode"], "hardlink")
        self.assertTrue(os.path.samefile(c_v["file_path"], linked[0]["path"]))

        # Safe delete: refuses without force=True because project_2 uses it
        with self.assertRaises(ClipInUseError):
            bank.delete_clip(c_v["clip_id"], force=False)
        self.assertTrue(bank.delete_clip(c_v["clip_id"], force=True))


class TestAceStepAnalyzer(unittest.TestCase):
    def test_08_status_and_json_verification(self):
        st = ACE.status()
        self.assertTrue(st["available"], f"ACE-Step not available: {st}")
        # Verify JSON code duration mismatch is rejected (never blindly trusted)
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        fake_json = TEMP_DIR / "fake_ace.json"
        fake_json.write_text(json.dumps({"audio_codes": "<|audio_code_1|>" * 50}), encoding="utf-8")
        codes, info = ACE.verify_json_audio_codes(fake_json, measured_duration_s=71.0)
        self.assertIsNone(codes)
        self.assertFalse(info["verified"])
        self.assertEqual(info["reason"], "duration_mismatch")


if __name__ == "__main__":
    unittest.main(verbosity=2)
