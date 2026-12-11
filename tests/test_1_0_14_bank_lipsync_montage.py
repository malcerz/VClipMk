"""1.0.14: ClipBank fallback / share 0, mouth-animation QC verdict, manual review of Lip-Sync takes, OpenCV unicode."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import src  # noqa: F401
from src import paths
from src.clipbank import integrate as CB
from src.lipsync import qc as QC
from src.videogen.assets import VideoAssetStore


def _series(n, out_open, base_open=0.01):
    return {"base_open": [base_open] * n, "out_open": list(out_open),
            "base_open_h": [0.05] * n, "out_open_h": [o * 5 for o in out_open],
            "mouth_diff": [12.0] * n, "bg_diff": [2.0] * n}


class TestMouthAnimationQC1014(unittest.TestCase):
    def setUp(self):
        n = 96
        self.n = n
        # vocal on in the first half, silence in the second
        self.rms = [0.2 + 0.1 * np.sin(i / 2) if i < 64 else 0.0 for i in range(n)]
        self.boxes = [[100, 100, 200, 220]] * n

    def test_static_closed_mouth_while_singing_is_never_auto_accepted(self):
        a = QC.evaluate_mouth_animation(series=_series(self.n, [0.0005] * self.n), frame_rms=self.rms,
                                        bboxes=self.boxes, fps=24)
        self.assertFalse(a["auto_accept"])
        self.assertIn(a["lipsync_status"], ("sync_error", "manual_review"))

    def test_mouth_following_vocal_is_detected(self):
        out = [0.006 + 0.004 * np.sin(i / 2) if i < 64 else 0.0005 for i in range(self.n)]
        a = QC.evaluate_mouth_animation(series=_series(self.n, out), frame_rms=self.rms, bboxes=self.boxes, fps=24)
        self.assertNotEqual(a["lipsync_status"], "sync_error")

    def test_unmodified_frames_fail(self):
        s = _series(self.n, [0.006] * self.n)
        s["mouth_diff"] = [2.0] * self.n  # mouth not changed vs background noise
        a = QC.evaluate_mouth_animation(series=s, frame_rms=self.rms, bboxes=self.boxes, fps=24)
        self.assertFalse(a["auto_accept"])

    def test_merge_marks_sync_error_as_failed(self):
        qc = QC.merge_animation_verdict({"pass": True, "errors_pl": [], "warnings_pl": []},
                                        {"lipsync_status": "sync_error", "auto_accept": False,
                                         "errors_pl": ["usta statyczne"], "warnings_pl": []})
        self.assertFalse(qc["pass"])
        self.assertFalse(qc["auto_accept"])


class TestClipBankFallback1014(unittest.TestCase):
    def _catalog(self):
        return {"band": {"band_id": "b1", "lineup": []}, "aspect": "9:16", "clips": [], "explicit": False,
                "root": None, "requested": "auto"}

    def _clips(self):
        return [{"id": "PERF_001", "shot_kind": "performance_studio", "duration_seconds": 4.0},
                {"id": "PERF_002", "shot_kind": "performance_studio", "duration_seconds": 4.0,
                 "lipsync_required": True, "vocalist_gender": "female"}]

    def _shots(self):
        return [{"clip_id": "PERF_001", "start_frame": 0, "end_frame": 96, "source_out": 4.0},
                {"clip_id": "PERF_002", "start_frame": 96, "end_frame": 192, "source_out": 4.0}]

    def test_share_zero_generates_instead_of_blocking(self):
        clips = self._clips()
        CB.apply_bank_to_performance(clips, self._shots(), {}, {"use_clip_bank": True, "clip_bank_max_share": 0.0},
                                     catalog=self._catalog())
        self.assertFalse([c for c in clips if c.get("material") == "bank_unavailable"])

    def test_project_band_used_when_bank_band_has_no_references(self):
        members = [{"id": "CHAR_81", "performer": True, "band_role": "vocalist", "sings": True}]
        clips = self._clips()
        CB.apply_bank_to_performance(clips, self._shots(), {"project_band_members": members},
                                     {"use_clip_bank": True, "clip_bank_max_share": 1.0}, catalog=self._catalog())
        self.assertFalse([c for c in clips if c.get("material") == "bank_unavailable"])
        ok, needs, warns = CB.generation_support(clips[1], {"band_id": "b1", "lineup": []}, None, members)
        self.assertTrue(ok)
        self.assertIn("project_band", warns)

    def test_project_band_never_mixed_with_bank_footage(self):
        members = [{"id": "CHAR_81", "performer": True, "band_role": "vocalist", "sings": True}]
        catalog = self._catalog()
        catalog["clips"] = [{"clip_id": "BANK_1", "band_id": "b1", "aspect": "9:16", "accepted": True,
                             "status": "accepted", "venue": "studio", "vocal_mode": "no_vocals",
                             "duration_seconds": 5.0, "file_path": __file__, "original_path": __file__,
                             "origin": "test", "framing": "medium", "visible_musicians": [], "instruments": [],
                             "bpm": None, "musician_refs": {}}]
        clips = self._clips()
        clips[0].update(vocal_mode="no_vocals")
        CB.apply_bank_to_performance(clips, self._shots(), {"project_band_members": members},
                                     {"use_clip_bank": True, "clip_bank_max_share": 1.0}, catalog=catalog)
        self.assertEqual(clips[0].get("bank_clip_id"), "BANK_1")
        self.assertEqual(clips[1].get("material"), "bank_unavailable")  # not generated with the project's singer

    def test_without_any_band_definition_still_blocked(self):
        clips = self._clips()
        CB.apply_bank_to_performance(clips, self._shots(), {}, {"use_clip_bank": True, "clip_bank_max_share": 1.0},
                                     catalog=self._catalog())
        self.assertTrue(all(c.get("material") == "bank_unavailable" for c in clips))


class TestManualReview1014(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=str(paths.TEMP)))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_unverified_take_waits_for_review_and_manual_choice_clears_it(self):
        pdir = self.tmp / "p"
        (pdir / "assets" / "videos").mkdir(parents=True)
        base = pdir / "assets" / "videos" / "b.mp4"
        sync = pdir / "assets" / "lipsync" / "PERF_001" / "lipsync.mp4"
        sync.parent.mkdir(parents=True)
        base.write_bytes(b"b")
        sync.write_bytes(b"s")
        probe = {"width": 480, "height": 848, "num_frames": 96, "fps": 24.0, "fps_rational": "24/1",
                 "timebase": "1/12288", "duration_seconds": 4.0, "codec": "h264", "pix_fmt": "yuv420p",
                 "has_audio": False, "size_bytes": 1}
        st = VideoAssetStore(pdir)
        b = st.add_video("PERF_001", src_path=base, probe=probe, meta={"model": "LTX"}, choose=True)
        st.set_accepted("PERF_001", True)
        with mock.patch("src.videogen.procedural.probe_video", return_value=probe):
            r = st.register_lipsync_version("PERF_001", sync, b["version_id"],
                                            {"engine": "musetalk", "song_sha256": "f" * 64, "audio_start_s": 1.0,
                                             "audio_end_s": 5.0, "offset_ms": 0.0,
                                             "qc": {"lipsync_status": "manual_review", "auto_accept": False}},
                                            choose=False)
        c = st.data["clips"]["PERF_001"]
        self.assertEqual(c["chosen"], b["version_id"])  # base kept: no auto-acceptance of an unverified mouth
        self.assertEqual(c.get("lipsync_review_pending"), r["version_id"])
        st.choose("PERF_001", r["version_id"], reason="test")
        c = st.data["clips"]["PERF_001"]
        self.assertNotIn("lipsync_review_pending", c)
        self.assertFalse(c["accepted"])  # choosing is not accepting


class TestUnicodeImread1014(unittest.TestCase):
    def test_imread_unicode_path(self):
        try:
            import cv2  # noqa: F401
        except ImportError:
            self.skipTest("OpenCV only in the musetalk environment")
        from src.lipsync.worker import imread_unicode
        d = Path(tempfile.mkdtemp(dir=str(paths.TEMP)))
        try:
            p = d / "piosenka_zażółć_ref.png"
            import cv2
            ok, buf = cv2.imencode(".png", np.zeros((8, 8, 3), np.uint8))
            buf.tofile(str(p))
            self.assertIsNotNone(imread_unicode(p))
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
