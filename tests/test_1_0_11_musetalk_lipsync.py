"""Tests for VClipMk 1.0.11: MuseTalk 1.5 Lip-Sync integration, vocal roles, sync guard, and QC."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import src  # noqa: E402,F401
from src.clipbank.store import VALID_VOCAL_MODES, VOCALIST_BASE_CATEGORIES  # noqa: E402
from src.director import performance as PERF  # noqa: E402
from src.lipsync import LICENSE_NOTES, model_status  # noqa: E402
from src.lipsync.qc import evaluate_lipsync_qc  # noqa: E402
from src.lipsync.sync_guard import validate_lipsync_bindings  # noqa: E402
from src.lyrics.vocal_timeline import VOCAL_ROLES, _gender_from_f0  # noqa: E402


class TestMuseTalkLipSync(unittest.TestCase):
    def test_vocal_roles_and_gender_from_f0(self):
        for role in ("instrumental", "singing_male", "singing_female", "spoken", "whispered", "uncertain"):
            self.assertIn(role, VOCAL_ROLES)
        self.assertEqual(_gender_from_f0(125.0), "male")
        self.assertEqual(_gender_from_f0(245.0), "female")
        self.assertEqual(_gender_from_f0(185.0), "uncertain")
        self.assertEqual(_gender_from_f0(185.0, "female"), "female")

    def test_director_lipsync_settings_and_planning(self):
        # Older projects without lipsync keys default cleanly (lipsync_enabled=False, share=0.40)
        old_st = PERF.settings_of({"band_share": 0.5})
        self.assertFalse(old_st["lipsync_enabled"])
        self.assertEqual(old_st["lipsync_engine"], "ltx_a2v")  # 1.0.15 default
        self.assertEqual(old_st["lipsync_vocal_gender"], "auto")
        self.assertAlmostEqual(old_st["lipsync_vocal_share"], 0.40, places=3)
        self.assertTrue(old_st["lipsync_use_isolated_vocals"])

        # Singing shots planned ONLY in active vocal regions (never in instrumental intro/outro)
        vt = {
            "regions": [
                {"start": 0.0, "end": 10.0, "state": "instrumental", "allow_singing_lips": False},
                {"start": 10.0, "end": 30.0, "state": "singing", "vocal_role": "singing_male", "allow_singing_lips": True},
                {"start": 30.0, "end": 40.0, "state": "instrumental", "allow_singing_lips": False},
            ],
            "summary": {"voice_summary": {"dominant_gender": "male"}},
        }
        shots = [
            {"id": "S1", "kind": "performance_concert", "start": 0.0, "end": 5.0},   # intro -> excluded
            {"id": "S2", "kind": "performance_concert", "start": 10.0, "end": 15.0},  # singing -> eligible
            {"id": "S3", "kind": "performance_concert", "start": 15.0, "end": 20.0},  # singing -> eligible
            {"id": "S4", "kind": "performance_concert", "start": 20.0, "end": 25.0},  # singing -> eligible
            {"id": "S5", "kind": "performance_concert", "start": 30.0, "end": 36.0},  # outro -> excluded
        ]
        summ = PERF.plan_lipsync_summary(shots, vt, {"band_share": 0.6, "lipsync_enabled": True, "lipsync_vocal_share": 0.40})
        self.assertEqual(summ["resolved_gender"], "male")
        self.assertAlmostEqual(summ["band_vocal_seconds"], 15.0, places=2)
        self.assertNotIn("S1", summ["planned_shot_ids"])
        self.assertNotIn("S5", summ["planned_shot_ids"])
        self.assertGreaterEqual(summ["planned_lipsync_ops"], 1)

    def test_clipbank_vocalist_categories(self):
        self.assertIn("lipsync_base", VALID_VOCAL_MODES)
        for cat in ("vocalist_male_mic", "vocalist_female_mic", "vocalist_male_studio", "vocalist_female_concert"):
            self.assertIn(cat, VOCALIST_BASE_CATEGORIES)

    def test_editing_sync_guard(self):
        plan = {
            "shots": [
                {"id": "SHOT_1", "clip_id": "CLIP_V1", "start": 10.0, "end": 14.0, "speed": 1.0},
                {"id": "SHOT_2", "clip_id": "CLIP_V2", "start": 25.0, "end": 29.0, "speed": 1.25},
            ]
        }
        va = {
            "clips": {
                "CLIP_V1": {"chosen": "v1"},
                "CLIP_V2": {"chosen": "v2"},
            },
            "videos": {
                "v1": {"lipsync": {"active": True, "song_sha256": "abc", "audio_start_s": 10.0, "audio_end_s": 14.0}},
                "v2": {"lipsync": {"active": True, "song_sha256": "abc", "audio_start_s": 20.0, "audio_end_s": 24.0}},
            },
        }
        issues = validate_lipsync_bindings(plan, va, song_sha256="abc")
        kinds = {i["kind"] for i in issues}
        self.assertIn("lipsync_speed_changed", kinds)
        self.assertIn("lipsync_time_shifted", kinds)
        self.assertTrue(all(i["shot_id"] == "SHOT_2" for i in issues))

    def test_qc_flags_issues_and_manual_review(self):
        qc_ok = evaluate_lipsync_qc(
            total_frames=100,
            detected_frames=98,
            bboxes=[(100, 100, 300, 300)] * 98 + [None, None],
            multi_face_frames=0,
            identity_scores=[0.91] * 98,
            after_identity_scores=[0.88] * 12,
            seam_deltas=[6.0] * 98,
            mouth_motion_active=[8.5] * 60,
            mouth_motion_silent=[1.2] * 38,
            video_duration_s=4.0,
            audio_duration_s=4.01,
        )
        self.assertTrue(qc_ok["pass"])
        self.assertFalse(qc_ok["needs_manual_review"])

        qc_bad = evaluate_lipsync_qc(
            total_frames=100,
            detected_frames=40,
            bboxes=[(100, 100, 300, 300)] * 40 + [None] * 60,
            multi_face_frames=20,
            identity_scores=[0.5] * 40,
            after_identity_scores=[0.60] * 5,
            seam_deltas=[35.0] * 40,
            mouth_motion_active=[5.0] * 20,
            mouth_motion_silent=[5.0] * 20,
            video_duration_s=4.0,
            audio_duration_s=4.3,
            identity_ambiguous_frames=15,
        )
        self.assertFalse(qc_bad["pass"])
        self.assertTrue(qc_bad["needs_manual_review"])
        self.assertTrue(len(qc_bad["errors_pl"]) >= 2)

    def test_licenses_and_status_dict(self):
        st = model_status()
        self.assertIn("licenses", st)
        self.assertIn("musetalk_code", LICENSE_NOTES)


if __name__ == "__main__":
    unittest.main()
