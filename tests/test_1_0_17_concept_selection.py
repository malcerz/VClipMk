"""1.0.17: manual concept choice (C1 „Dosłowny — 100%” = index 0) wins over the automatic one and survives every
refresh, regeneration of concepts and a reopened project. No LLM, no images, no video."""
import src  # noqa: F401  (paths bootstrap + write guard)
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import PropertyMock, patch

from src import paths
from src.director import engine as E
from src.director.engine import Director

CONCEPTS = [
    {"id": "C1", "title_pl": "Dosłowny", "literalism_mode": "literal", "target_literal_pct": 100, "generation_difficulty": "medium"},
    {"id": "C2", "title_pl": "Mieszany", "literalism_mode": "mixed", "target_literal_pct": 50, "generation_difficulty": "high"},
    {"id": "C3", "title_pl": "Artystyczny", "literalism_mode": "artistic", "target_literal_pct": 20, "generation_difficulty": "low"},
]


class ConceptSelection(unittest.TestCase):
    def setUp(self):
        root = paths.ensure_inside(Path(paths.ROOT) / "temp", "temp")
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="t1017_", dir=root))
        self.pdir = self.tmp / "proj_00000000"
        self.d = Director(self.tmp / "song.mp3", project_dir=self.pdir)
        self.d._write("concepts", {"concepts": CONCEPTS})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _disk(self):
        return json.loads((self.d.work / "state.json").read_text(encoding="utf-8"))["settings"]

    def test_index_zero_is_a_choice_and_saved_atomically(self):
        self.assertEqual(self.d._auto_concept(), 2)  # the automatic choice would be C3 (lowest difficulty)
        ch = self.d.choose_concept(0)
        self.assertEqual((ch["index"], ch["id"], ch["mode"], ch["target_literal_pct"]), (0, "C1", "manual", 100))
        s = self._disk()
        self.assertEqual((s["chosen_concept"], s["concept_mode"]), (0, "manual"))
        self.assertFalse((self.d.work / "state.tmp").exists())
        self.assertEqual(self.d.concept()["id"], "C1")
        ev = [h for h in self.d.state["history"] if h.get("event") == "concept_chosen"][-1]
        self.assertEqual((ev["index"], ev["concept_id"]), (0, "C1"))

    def test_invalid_index_rejected(self):
        with self.assertRaises(ValueError):
            self.d.choose_concept(3)
        with self.assertRaises(ValueError):
            self.d.choose_concept(None)

    def test_switch_sequence_and_reopen(self):
        for i in (2, 0, 1, 2, 0):
            self.d.choose_concept(i)
            d2 = Director(self.tmp / "song.mp3", project_dir=self.pdir)  # "reopened project"
            self.assertEqual(d2.settings["chosen_concept"], i)
            self.assertEqual(d2.settings["concept_mode"], "manual")
            self.assertEqual(d2.concept()["id"], f"C{i + 1}")

    def test_regenerated_concepts_keep_manual_slot(self):
        self.d.choose_concept(0)
        with patch.object(Director, "llm", new_callable=PropertyMock) as llm, \
                patch.object(E.ST, "concepts", return_value={"concepts": CONCEPTS}), \
                patch.object(Director, "_finish"):
            llm.return_value.calls = []
            self.d._stage_concepts()
        self.assertEqual((self.d.settings["chosen_concept"], self.d.settings["concept_mode"]), (0, "manual"))

    def test_auto_mode_still_auto(self):
        with patch.object(Director, "llm", new_callable=PropertyMock) as llm, \
                patch.object(E.ST, "concepts", return_value={"concepts": CONCEPTS}), \
                patch.object(Director, "_finish"):
            llm.return_value.calls = []
            self.d._stage_concepts()
        self.assertEqual((self.d.settings["chosen_concept"], self.d.settings["concept_mode"]), (2, "auto"))

    def test_bible_dependency_tracks_choice(self):
        self.d.state["stages"]["concepts"] = {"status": "done", "output_fp": "x"}
        with patch.object(E.PERF, "deps", return_value={}):
            self.d.ctx = {}
            self.d.choose_concept(2)
            a = self.d._deps("bible")
            self.d.choose_concept(0)
            self.assertNotEqual(a, self.d._deps("bible"))

    def test_stale_copy_never_overwrites_newer_state(self):
        other = Director(self.tmp / "song.mp3", project_dir=self.pdir)  # e.g. the advanced Director tab
        other.choose_concept(0)
        self.assertTrue(self.d.reload_if_changed())
        self.assertEqual(self.d.settings["chosen_concept"], 0)

    def test_orchestrator_selection_and_director_dir_skips_partial(self):
        from src.production.state import ProductionState
        self.d.choose_concept(0)
        v = self.pdir / "director" / "versions"
        (v / "v001").mkdir(parents=True)
        (v / ".v002.part").mkdir()
        self.assertEqual(ProductionState(self.pdir).director_dir().name, "v001")
        from src.production.orchestrator import Orchestrator
        sel = Orchestrator.concept_selection(type("O", (), {"pdir": self.pdir})())
        self.assertEqual((sel["index"], sel["id"], sel["mode"], sel["target_literal_pct"]), (0, "C1", "manual", 100))


if __name__ == "__main__":
    unittest.main()
