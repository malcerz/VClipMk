import src

import unittest
from pathlib import Path

from src.clipbank import integrate as CB


class TestClipBankFirst(unittest.TestCase):
    def setUp(self):
        self.budget = {"aspect": "9:16", "use_clip_bank": True, "clip_bank_band_id": "band",
                       "clip_bank_max_share": 1.0}
        self.catalog = {"clips": [], "band": {"band_id": "band", "lineup": [{"id": "CHAR_81"}]},
                        "explicit": True, "aspect": "9:16"}
        self.row = {"clip_id": "bank_clip", "band_id": "band", "accepted": True, "status": "accepted",
                    "aspect": "9:16", "venue": "concert", "vocal_mode": "no_vocals", "duration_seconds": 6,
                    "file_path": __file__, "original_path": __file__, "framing": "full_band", "bpm": None,
                    "visible_musicians": [], "instruments": [], "musician_refs": [], "origin": "Veo"}

    def plan(self, clip_frames=(70, 40, 30), **clip_fields):
        clips, shots = [], []
        for i, count in enumerate(clip_frames):
            cid = f"clip{i}"
            clips.append({"id": cid, "shot_kind": "performance_concert", "vocal_mode": "no_vocals",
                          "duration_seconds": 5, **clip_fields})
            shots.append({"clip_id": cid, "shot_kind": "performance_concert", "start_frame": 0,
                          "end_frame": count, "source_out": count / 24})
        report = CB.apply_bank_to_performance(clips, shots, {}, self.budget, catalog=self.catalog)
        return clips, shots, report

    def test_limit_is_strict_and_maximizes_screen_time(self):
        self.catalog["clips"] = [self.row]
        for share, expected in ((0.0, 0), (0.25, 1), (0.5, 1), (1.0, 3)):
            self.budget["clip_bank_max_share"] = share
            _, _, report = self.plan()
            self.assertEqual(report["matched"], expected)
            self.assertLessEqual(report["bank_share_planned"], share)
        self.budget["clip_bank_max_share"] = 0.5
        _, _, report = self.plan((81, 50, 38, 11))
        self.assertAlmostEqual(report["bank_share_planned"], 88 / 180, places=4)
        self.assertEqual(report["matched_bank_clip_ids"], ["bank_clip"])

    def test_required_metadata_and_diagnostics(self):
        for overrides, reason in [
            ({"aspect": "16:9"}, "nie ma klipów w formacie"),
            ({"status": "pending", "accepted": False}, "do akceptacji: 1"),
            ({"vocal_mode": "singing"}, "trybu wokalnego"),
            ({"venue": "studio"}, "miejsca występu"),
            ({"file_path": str(Path(__file__).with_suffix(".absent"))}, "Brakuje plików MP4"),
            ({"duration_seconds": 0.1}, "zakres źródłowy"),
        ]:
            with self.subTest(overrides=overrides):
                self.catalog["clips"] = [{**self.row, **overrides}]
                _, _, report = self.plan()
                self.assertEqual(report["matched"], 0)
                self.assertIn(reason, report["reason_pl"])

    def test_audio_bound_and_wrong_band_never_match(self):
        self.catalog["clips"] = [self.row, {**self.row, "clip_id": "foreign", "band_id": "foreign"}]
        for fields in ({"vocal_mode": "spoken"}, {"audio_binding": {"source": "vocals"}},
                       {"vocalist_mouth_visible": True}):
            _, _, report = self.plan(**fields)
            self.assertEqual(report["matched"], 0)
        clips, shots, _ = self.plan((40,))
        self.assertEqual([x["clip_id"] for x in CB.alternatives(clips[0], self.catalog, shots, {})], ["bank_clip"])
        shots[0]["shot_kind"] = "performance_studio"
        self.assertEqual(CB.alternatives(clips[0], self.catalog, shots, {}), [])

    def test_missing_identity_does_not_schedule_a_replacement_band(self):
        self.catalog["band"]["lineup"] = []
        clips, _, report = self.plan()
        self.assertEqual(report["unavailable"], len(clips))
        self.assertTrue(all(c["material"] == "bank_unavailable" and not c["consumes_ai_budget"] for c in clips))
        self.catalog["clips"] = [self.row]
        clips, _, report = self.plan()
        self.assertEqual(report["matched"], len(clips))
        self.assertEqual(report["unavailable"], 0)

    def test_existing_definition_supplies_identity_and_reference(self):
        source = Path(__file__).resolve()
        self.catalog.update(root=source.parent)
        self.catalog["band"].update(
            name="Wybrany zespół",
            lineup=[{"id": "CHAR_81", "band_role": "guitarist", "instrument_en": "electric guitar",
                     "clothing_en": "red jacket", "invariant_traits_en": ["short brown hair"]}],
            refs={"CHAR_81": source.name},
        )
        bible = CB.band_bible({"characters": [{"id": "CHAR_01", "name_pl": "Postać fabuły"}]}, self.catalog)
        story, guitarist = bible["characters"]
        self.assertEqual(story["id"], "CHAR_01")
        self.assertEqual(guitarist["clothing_en"], "red jacket")
        self.assertEqual(guitarist["instrument_en"], "electric guitar")
        self.assertEqual(Path(guitarist["bank_refs"]["master"]), source)

    def test_legacy_bank_export_does_not_enter_generation_queues(self):
        from src.imagegen import plan as images
        from src.videogen import plan as videos

        export = {"bible": {}, "storyboard": {"shots": []}, "editing_plan": {"shots": []},
                  "queue": {"clips": [{"neutral": {"clip_id": "CLIP_001", "bank_clip_id": "bank_clip"}}]}}
        self.assertEqual(images.build_plan(export, {}), [])
        self.assertEqual(videos.build_plan(export, None), [])


if __name__ == "__main__":
    unittest.main()
