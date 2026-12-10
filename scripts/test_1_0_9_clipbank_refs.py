"""1.0.9: band references in ClipBank, bank reuse instead of blocking, re-match of the missing shots only."""
import src

import shutil
import unittest
import zipfile
from pathlib import Path

from src import paths
from src.clipbank import integrate as CB
from src.clipbank import references as R
from src.clipbank.store import ClipBank

NAMES = ["01_female_vocalist.png", "02_electric_guitarist.png", "03_bass_guitarist.png", "04_drummer.png",
         "05_full_band.png", "06_concert_stage.png", "07_recording_studio.png"]


def make_png(path, i):
    """A valid small PNG of one colour (synthetic test material, no private data)."""
    from PySide6.QtGui import QColor, QImage
    im = QImage(64, 64, QImage.Format.Format_RGB888)
    im.fill(QColor((37 * i) % 256, (91 * i) % 256, (53 * i + 80) % 256))
    if not im.save(str(path), "PNG"):
        raise IOError(path)


class TestReferences(unittest.TestCase):
    def setUp(self):
        self.tmp = paths.ensure_inside(paths.TEMP / "test_1_0_9", "test 1.0.9")
        shutil.rmtree(self.tmp, ignore_errors=True)
        (self.tmp / "refs").mkdir(parents=True)
        for i, n in enumerate(NAMES):
            make_png(self.tmp / "refs" / n, i)
        (self.tmp / "refs" / "notes.txt").write_text("x", encoding="utf-8")
        make_png(self.tmp / "refs" / "random_picture.png", 9)
        with zipfile.ZipFile(self.tmp / "refs.zip", "w") as zf:
            for n in NAMES + ["random_picture.png"]:
                zf.write(self.tmp / "refs" / n, f"Band refs/{n}")
        self.bank = ClipBank(self.tmp / "bank")
        self.band = self.bank.create_band(name="Test Band", genre="post-punk")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_file_names(self):
        expected = ["vocalist_female", "guitarist", "bassist", "drummer", "full_band", "concert_stage", "recording_studio"]
        self.assertEqual([R.classify(n) for n in NAMES], expected)
        self.assertEqual(R.classify("Wokalista.jpg"), "vocalist_male")
        self.assertEqual(R.classify("perkusista.webp"), "drummer")
        self.assertIsNone(R.classify("random_picture.png"))

    def check_definition(self, band):
        roles = {m["band_role"]: m for m in band["lineup"]}
        self.assertEqual(set(roles), {"vocalist", "guitarist", "bassist", "drummer"})
        singer = roles["vocalist"]
        self.assertTrue(singer["sings"])
        self.assertIsNone(singer["instrument_en"])  # vocalists never play instruments
        self.assertEqual(singer["gender"], "female")
        self.assertEqual(roles["guitarist"]["instrument_en"], "electric guitar")
        self.assertEqual(roles["bassist"]["instrument_en"], "bass guitar")
        self.assertTrue(all(not m["sings"] for r, m in roles.items() if r != "vocalist"))
        self.assertTrue(all(m["id"].startswith("CHAR_8") for m in band["lineup"]))
        for m in band["lineup"]:
            self.assertTrue((self.bank.root / band["refs"][m["id"]]).is_file())
        st = R.status(band, root=self.bank.root)
        self.assertTrue(st["complete_members"])
        self.assertEqual(st["venues"], {"concert": True, "studio": True})
        refs_dir = (self.bank.root / "bands" / band["band_id"] / "refs").resolve()
        for files in band["references"].values():
            for rel in files:
                self.assertEqual((self.bank.root / rel).resolve().parent, refs_dir)  # globally, per band

    def test_import_folder_and_zip(self):
        for src in (self.tmp / "refs", self.tmp / "refs.zip"):
            with self.subTest(src=src.name):
                res = self.bank.import_band_references(self.band["band_id"], src)
                self.assertEqual(res["unrecognized"], ["random_picture.png"])
                self.assertEqual(len(res["imported"]), 7)
                self.check_definition(res["band"])
        ids = sorted(m["id"] for m in self.bank.get_band(self.band["band_id"])["lineup"])
        self.assertEqual(len(ids), 4)  # a second import replaces pictures, it never adds random musicians

    def test_partial_references_and_existing_members(self):
        bid = self.band["band_id"]
        band = self.bank.set_band_references(bid, {"drummer": self.tmp / "refs" / "04_drummer.png"})
        self.assertEqual([m["band_role"] for m in band["lineup"]], ["drummer"])
        band = self.bank.set_band_references(bid, {"guitarist": self.tmp / "refs" / "02_electric_guitarist.png"})
        self.assertEqual(sorted(m["band_role"] for m in band["lineup"]), ["drummer", "guitarist"])
        band = self.bank.set_band_references(bid, {"drummer": []})
        self.assertEqual([m["band_role"] for m in band["lineup"]], ["guitarist"])
        # a band defined from a project keeps its members; a reference only replaces the picture
        other = self.bank.create_band(name="Bible Band", lineup=[{"id": "CHAR_81", "band_role": "bassist",
                                                                  "instrument_en": "bass guitar", "hair_en": "red"}])
        band = self.bank.set_band_references(other["band_id"], {"bassist": self.tmp / "refs" / "03_bass_guitarist.png"})
        self.assertEqual(band["lineup"][0]["hair_en"], "red")
        self.assertIn("CHAR_81", band["refs"])

    def test_broken_picture_is_refused(self):
        bad = self.tmp / "refs" / "09_drummer.png"
        bad.write_bytes(b"not an image")
        with self.assertRaises(ValueError):
            self.bank.set_band_references(self.band["band_id"], {"drummer": bad})

    def test_bible_uses_reference_pictures(self):
        res = self.bank.import_band_references(self.band["band_id"], self.tmp / "refs")
        catalog = {"band": res["band"], "root": self.bank.root, "clips": [], "explicit": True, "aspect": "16:9"}
        bible = CB.band_bible({"characters": [], "locations": []}, catalog)
        musicians = [c for c in bible["characters"] if c.get("performer")]
        self.assertEqual(len(musicians), 4)
        self.assertTrue(all(Path(m["bank_refs"]["master"]).is_file() for m in musicians))
        stage = next(l for l in bible["locations"] if l.get("performance_venue") == "concert")
        self.assertTrue(Path(stage["bank_refs"]["master"]).is_file())


class TestBankReuse(unittest.TestCase):
    def setUp(self):
        self.budget = {"aspect": "16:9", "use_clip_bank": True, "clip_bank_band_id": "band", "clip_bank_max_share": 0.5}
        self.catalog = {"band": {"band_id": "band", "lineup": []}, "explicit": True, "aspect": "16:9",
                        "clips": [self.row(f"bank{i}") for i in range(3)]}

    @staticmethod
    def row(cid, **kw):
        return {"clip_id": cid, "band_id": "band", "accepted": True, "status": "accepted", "aspect": "16:9",
                "venue": "concert", "vocal_mode": "no_vocals", "duration_seconds": 8, "file_path": __file__,
                "original_path": __file__, "framing": "full_band", "bpm": None, "visible_musicians": [],
                "instruments": [], "musician_refs": [], "origin": "Veo", **kw}

    def plan(self, n=10, **kw):
        clips = [{"id": f"CLIP_{i:03d}", "shot_kind": "performance_concert", "vocal_mode": "no_vocals",
                  "duration_seconds": 5, "framing": "gear_detail", "member_ids": []} for i in range(n)]
        shots = [{"clip_id": c["id"], "start_frame": 0, "end_frame": 100, "source_out": 4} for c in clips]
        return clips, shots, CB.apply_bank_to_performance(clips, shots, {}, self.budget, catalog=self.catalog, **kw)

    def test_no_definition_reuses_same_band_instead_of_blocking(self):
        clips, _, rep = self.plan()
        self.assertEqual(rep["unavailable"], 0)
        self.assertEqual(rep["within_cap"], 5)
        self.assertEqual(rep["over_cap"], 5)
        self.assertTrue(all(c["bank_band_id"] == "band" for c in clips))
        self.assertEqual(len({c["bank_clip_id"] for c in clips}), 3)  # spread over the available footage
        self.assertTrue(rep["over_cap_note_pl"])

    def test_wrong_venue_or_vocal_stays_blocked_with_proposals(self):
        self.catalog["clips"] = [self.row("studio", venue="studio")]
        clips, shots, rep = self.plan(3)
        self.assertEqual(rep["unavailable"], 3)
        cov = CB.coverage_report(clips, shots, {}, self.budget, catalog=self.catalog)
        self.assertFalse(cov["ok"])
        self.assertEqual(cov["blocked"], 3)
        actions = [p["action"] for p in cov["proposals"]]
        self.assertIn("import_references", actions)
        self.assertIn("change_shot_kind", actions)
        self.assertTrue(cov["needs_references_pl"])

    def test_defined_band_respects_limit_unless_reuse_preferred(self):
        self.catalog["band"]["lineup"] = [{"id": "CHAR_81", "band_role": "guitarist", "instrument_en": "electric guitar"}]
        clips, _, rep = self.plan()
        self.assertEqual((rep["within_cap"], rep["over_cap"], rep["to_generate"]), (5, 0, 5))
        self.assertLessEqual(rep["bank_share_planned"], 0.5)
        _, _, rep = self.plan(prefer_reuse=True)
        self.assertEqual((rep["matched"], rep["to_generate"]), (10, 0))

    def test_locked_assignments_are_kept(self):
        self.catalog["band"]["lineup"] = [{"id": "CHAR_81"}]
        clips, shots, _ = self.plan()
        before = {c["id"]: c.get("bank_clip_id") for c in clips}
        locked = {k: v for k, v in before.items() if v}
        rep = CB.apply_bank_to_performance(clips, shots, {}, self.budget, catalog=self.catalog, locked=locked,
                                           prefer_reuse=True)
        after = {c["id"]: c.get("bank_clip_id") for c in clips}
        self.assertTrue(all(after[k] == v for k, v in locked.items()))
        self.assertEqual(rep["locked"], len(locked))
        self.assertTrue(all(after.values()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
