"""1.0.15: LTX-2.5 A2V as the default Lip-Sync engine (no GPU, no models)."""
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src  # noqa: F401,E402

from PySide6.QtGui import QColor, QImage  # noqa: E402

from src import paths  # noqa: E402
from src.clipbank import a2v_images as AI  # noqa: E402
from src.clipbank import integrate as CB  # noqa: E402
from src.clipbank.store import ClipBank  # noqa: E402
from src.director import performance as PERF  # noqa: E402
from src.lipsync import a2v as A2V  # noqa: E402

GIB = A2V.GIB


class TestA2VRules(unittest.TestCase):
    def test_default_engine_and_musetalk_only_when_chosen(self):
        self.assertEqual(PERF.settings_of({})["lipsync_engine"], "ltx_a2v")
        self.assertEqual(PERF.settings_of({"lipsync_engine": "musetalk"})["lipsync_engine"], "ltx_a2v")
        self.assertEqual(PERF.settings_of({"lipsync_engine": "musetalk_exp"})["lipsync_engine"], "musetalk_exp")
        self.assertTrue(A2V.is_a2v({"lipsync_required": True, "lipsync_engine": "musetalk"}))  # older plan
        self.assertFalse(A2V.is_a2v({"lipsync_required": True, "lipsync_engine": "musetalk_exp"}))
        self.assertFalse(A2V.is_a2v({"lipsync_required": False}))

    def test_resolution_follows_gpu_memory_and_never_switches_engine(self):
        self.assertEqual(A2V.choose_tier("720p", 16 * GIB, 14 * GIB)[0], "720p")
        tier, note = A2V.choose_tier("720p", 16 * GIB, 11 * GIB)
        self.assertEqual(tier, "480p")
        self.assertIn("480p", note)
        with self.assertRaises(A2V.A2VVramError) as e:
            A2V.choose_tier("480p", 16 * GIB, 5 * GIB)
        self.assertIn("MuseTalk", str(e.exception))
        self.assertEqual(A2V.size_for(720, 1280, "480p"), (448, 832))
        self.assertEqual(A2V.size_for(1280, 720, "480p"), (832, 448))
        self.assertEqual(A2V.frames_for(5.0), 121)

    def test_take_is_bound_to_its_song_position(self):
        rec = {"lipsync": {"active": True, "engine": "ltx_a2v", "audio_start_s": 14.75}}
        self.assertTrue(A2V.is_a2v_take(rec))
        self.assertTrue(A2V.bound_to(rec, 14.75))
        self.assertFalse(A2V.bound_to(rec, 26.0))
        self.assertFalse(A2V.bound_to({}, 14.75))


class TestA2VStartImages(unittest.TestCase):
    def setUp(self):
        self.tmp = paths.TEMP / "test_1_0_15_a2v"
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True)
        self.bank = ClipBank(self.tmp / "bank")
        self.mine = self.bank.create_band("Mine")["band_id"]
        self.other = self.bank.create_band("Other")["band_id"]
        self.pic = self.tmp / "singer.png"
        img = QImage(448, 832, QImage.Format_RGB32)
        img.fill(QColor(120, 80, 60))
        img.save(str(self.pic))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _add(self, band):
        return AI.add(self.bank, band, self.pic, venue="studio", framing="closeup", gender="female",
                      origin="google_flow")

    def test_orchestrator_imports_and_saves_start_images(self):
        from src.imagegen.assets import AssetStore
        from src.production.orchestrator import Orchestrator
        self._add(self.mine)
        project = self.tmp / "project"
        project.mkdir()
        clip = {"id": "CLIP_001", "performance_venue": "studio", "vocalist_gender": "female"}

        class Fake(Orchestrator):  # 1.0.20: the A2V helpers of the orchestrator are inherited, no project needed
            def __init__(self, band_id):
                self.band_id = band_id
                self.pdir = project

            def _a2v_plan(self):
                return [clip], self.band_id, "9:16"

            def image_store(self):
                return AssetStore(project)

            def band_settings(self):
                return {"clip_bank_propose_save": True}

        self.assertEqual(Orchestrator.apply_a2v_start_images(Fake(self.other), bank=self.bank), [])
        self.assertEqual(Orchestrator.apply_a2v_start_images(Fake(self.mine), bank=self.bank), ["CLIP_001"])
        slot = AssetStore(project).slot("clip:CLIP_001:start")
        self.assertTrue(slot["accepted"] and slot["chosen"])
        self.assertEqual(Orchestrator.apply_a2v_start_images(Fake(self.mine), bank=self.bank), [])
        # an image that came from the bank is not written back to it, a project keyframe is
        self.assertEqual(Orchestrator.save_a2v_start_images(Fake(self.mine), bank=self.bank), [])
        own = self.tmp / "own.png"
        img = QImage(448, 832, QImage.Format_RGB32)
        img.fill(QColor(10, 20, 30))
        img.save(str(own))
        store = AssetStore(project)
        store.import_image("clip:CLIP_001:start", own)
        store.set_accepted("clip:CLIP_001:start", True)
        self.assertEqual(Orchestrator.save_a2v_start_images(Fake(self.mine), bank=self.bank), ["CLIP_001"])
        self.assertEqual(len(AI.entries(self.bank, self.mine)), 2)

    def test_images_are_per_band_orientation_and_singer(self):
        rec = self._add(self.mine)
        self.assertEqual(rec["aspect"], "9:16")
        self.assertEqual(self._add(self.mine)["sha256"], rec["sha256"])
        self.assertEqual(len(AI.entries(self.bank, self.mine)), 1)
        kw = dict(venue="studio", aspect="9:16", gender="female")
        self.assertIsNotNone(AI.pick(self.bank, self.mine, **kw))
        self.assertIsNone(AI.pick(self.bank, self.other, **kw))
        self.assertIsNone(AI.pick(self.bank, self.mine, **{**kw, "aspect": "16:9"}))
        self.assertIsNone(AI.pick(self.bank, self.mine, **{**kw, "gender": "male"}))
        AI.set_accepted(self.bank, self.mine, rec["sha256"], False)
        self.assertIsNone(AI.pick(self.bank, self.mine, **kw))

    def _plan(self, band_id, members):
        clips = [{"id": "PERF_001", "shot_kind": "performance_studio", "performance_venue": "studio",
                  "lipsync_required": True, "lipsync_engine": "ltx_a2v", "vocal_mode": "singing",
                  "vocalist_gender": "female", "member_ids": ["CHAR_81"], "duration_seconds": 5.0}]
        shots = [{"clip_id": "PERF_001", "start_frame": 0, "end_frame": 120, "source_out": 5.0,
                  "shot_kind": "performance_studio"}]
        row = {"clip_id": "BANK_1", "band_id": band_id, "aspect": "9:16", "accepted": True, "status": "accepted",
               "venue": "studio", "vocal_mode": "lipsync_base", "duration_seconds": 6.0, "file_path": __file__,
               "framing": "medium", "visible_musicians": [], "instruments": [], "bpm": None, "musician_refs": {},
               "original_path": __file__, "origin": "Veo"}
        catalog = {"band": self.bank.get_band(band_id), "aspect": "9:16", "clips": [row], "explicit": True,
                   "root": str(self.bank.root)}
        info = CB.apply_bank_to_performance(clips, shots, {"project_band_members": members},
                                            {"use_clip_bank": True, "clip_bank_max_share": 1.0}, catalog=catalog,
                                            bank=self.bank)
        return clips[0], info

    def test_singing_shot_is_never_taken_from_bank_video(self):
        singer = [{"id": "CHAR_81", "sings": True, "band_role": "vocalist"}]
        clip, info = self._plan(self.mine, singer)
        self.assertNotIn("bank_clip_id", clip)
        self.assertEqual(info["lipsync_to_generate_ltx"], 1)

    def test_band_image_replaces_missing_references_without_mixing(self):
        clip, _ = self._plan(self.mine, [])  # bank band without line-up and no project singer
        self.assertEqual(clip.get("material"), "bank_unavailable")
        self.assertIn("A2V", clip["bank_blocked_pl"])
        self._add(self.mine)
        clip, info = self._plan(self.mine, [])
        self.assertNotEqual(clip.get("material"), "bank_unavailable")
        self.assertTrue(clip["a2v_bank_image"].endswith(".png"))
        clip, _ = self._plan(self.other, [])  # another band never sees it
        self.assertNotIn("a2v_bank_image", clip)


if __name__ == "__main__":
    unittest.main()
