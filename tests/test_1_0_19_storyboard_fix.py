"""1.0.19: storyboard blocked at 56 % — references generated (3 variants, QC PASS) but the view showed „Brak obrazu”.

Checks without ComfyUI / GPU: existing images are accepted without any generation (also a chosen variant), a slot
without a picture is never accepted, the dependency graph names the waiting state and resumes the queue after the
acceptance, the ClipBank dry-run match is not repeated for unchanged inputs, the GUI view follows the worker's index,
and paths.py compiles without SyntaxWarning (Python 3.13 of the image worker)."""
import src  # noqa: F401  (paths bootstrap + write guard)
import json
import os
import shutil
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

from src import paths
from src.imagegen.assets import AssetStore
from src.production import sbgraph as G

MASTER, VIEW, FRAME = "char:CHAR_01:master", "char:CHAR_01:full_body", "clip:CLIP_001:start"


def _png(path, color):
    from PySide6.QtGui import QColor, QImage
    im = QImage(64, 64, QImage.Format.Format_RGB888)
    im.fill(QColor(color))
    assert im.save(str(path), "PNG")
    return path


class Base(unittest.TestCase):
    def setUp(self):
        root = paths.ensure_inside(Path(paths.ROOT) / "temp", "temp")
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="t1019_", dir=root))
        self.pdir = self.tmp / "proj_00000000"
        self.pdir.mkdir()
        self.store = AssetStore(self.pdir)
        src_dir = self.tmp / "src"
        src_dir.mkdir()
        for n, c in enumerate(("#802020", "#208020", "#202080"), 1):  # three QC-PASS variants of the master reference
            self.store.add_image(MASTER, src_path=_png(src_dir / f"v{n}.png", c),
                                 meta={"qc": {"pass": True, "score": 1.0}})
        self.store.ensure_slot(FRAME)  # the start frame still waits for the reference
        self.store.ensure_slot(VIEW)
        jobs = {MASTER: {"status": "done", "depends_on": []},
                VIEW: {"status": "blocked", "depends_on": [MASTER]},
                FRAME: {"status": "blocked", "depends_on": [MASTER]}}
        (self.pdir / "assets" / "image_queue.json").write_text(json.dumps({"jobs": jobs}), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def orch(self):
        from src.production.orchestrator import Orchestrator
        return Orchestrator(self.pdir, self.tmp / "song.mp3")

    def graph(self):
        ia = json.loads((self.pdir / "assets" / "image_assets.json").read_text(encoding="utf-8"))
        q = json.loads((self.pdir / "assets" / "image_queue.json").read_text(encoding="utf-8"))
        return G.from_files(ia, q, mode="manual").overview()


class AcceptExisting(Base):
    def _pngs(self):
        return sorted(p.name for p in (self.pdir / "assets").rglob("CHAR_01_master_v*.png"))

    def test_waiting_state_is_named_and_nothing_is_runnable(self):
        ov = self.graph()
        self.assertEqual(ov["references_to_accept"], [MASTER])
        self.assertEqual(ov["runnable"], [])
        self.assertIn("Zaakceptuj referencje (1)", ov["user_action_pl"])
        self.assertEqual(ov["items"][FRAME]["status"], "waiting_acceptance")
        self.assertTrue(ov["items"][MASTER]["path"].endswith("CHAR_01_master_v001.png"))

    def test_choose_variant_and_accept_without_generation(self):
        o = self.orch()
        before = self._pngs()
        o.choose_image(MASTER, "CHAR_01_master_v002")
        o.accept_images([MASTER])
        s = AssetStore(self.pdir)
        slot = s.slot(MASTER)
        self.assertTrue(slot["accepted"])
        self.assertEqual(slot["chosen"], "CHAR_01_master_v002")
        self.assertTrue(s.chosen_path(MASTER).is_file())
        self.assertEqual(self._pngs(), before)  # every variant kept (v001 / v003 in alternatives/), none generated
        self.assertEqual(len(slot["versions"]), 3)
        ov = self.graph()  # the queue continues: the derived view and the start frame are runnable now
        self.assertEqual(sorted(ov["runnable"]), sorted([VIEW, FRAME]))
        self.assertEqual(ov["references_to_accept"], [])

    def test_accept_all_valid(self):
        acc = self.orch().accept_all_valid_images()
        self.assertEqual(acc, [MASTER])  # the frame / view without an image are not "valid images"
        self.assertEqual(sorted(self.graph()["runnable"]), sorted([VIEW, FRAME]))
        self.assertEqual(self.orch().accept_all_valid_images(), [])  # nothing left: no error, nothing accepted

    def test_slot_without_image_is_never_accepted(self):
        o = self.orch()
        with self.assertRaises(ValueError):
            o.accept_images([FRAME])
        self.assertFalse(AssetStore(self.pdir).slot(FRAME)["accepted"])
        o.accept_images([FRAME], False)  # un-accepting stays possible


class BankCoverageCache(unittest.TestCase):
    """The dry-run ClipBank match ran 3–4 times per click (scenario check after every task, accept → check → check)."""

    class FakeDirector:
        def __init__(self, budget):
            self.settings = {"budget": budget}
            self.ctx = {"clip_bank": {"band": {"band_id": "b"}, "aspect": "9:16", "clips": []}}

        def load_context(self):
            return self.ctx

        def out(self, stage):
            return {"clips": [{"id": "CLIP_014", "shot_kind": "performance_concert"}],
                    "shots": [{"clip_id": "CLIP_014", "start": 0.0, "end": 2.0}]} if stage == "montage" else None

    def test_same_inputs_match_once(self):
        from src.production.orchestrator import Orchestrator
        tmp = Path(tempfile.mkdtemp(prefix="t1019b_", dir=paths.ROOT / "temp"))
        try:
            o = Orchestrator(tmp / "p_00000000", tmp / "song.mp3")
            budget = {"use_clip_bank": True, "clip_bank_max_share": 1.0}
            d = self.FakeDirector(budget)
            calls = []

            def fake(perf, shots, ctx, b, catalog=None, prefer_reuse=False, **_):
                calls.append(prefer_reuse)
                return {"enabled": True, "ok": True, "total": len(perf), "from_bank": 0, "to_generate": 1, "blocked": 0,
                        "blocked_clip_ids": [], "proposals": []}
            with patch.object(Orchestrator, "get_director", return_value=d), \
                    patch("src.clipbank.integrate.coverage_report", side_effect=fake):
                reps = [o.bank_coverage() for _ in range(4)]
                self.assertEqual(len(calls), 1)
                self.assertEqual(reps[0], reps[3])
                reps[0]["proposals"].append({"x": 1})  # a caller changing its copy never changes the cache
                self.assertEqual(o.bank_coverage()["proposals"], [])
                o.bank_coverage(prefer_reuse=True)
                self.assertEqual(len(calls), 2)
                d.settings["budget"] = {**budget, "clip_bank_max_share": 0.5}  # a real change: matched again
                o.bank_coverage()
                self.assertEqual(len(calls), 3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class NoInvalidEscapes(unittest.TestCase):
    def test_sources_compile_without_syntax_warning(self):
        for rel in ("src/paths.py", "src/gui/app.py", "src/gui/production_view.py", "src/gui/images_tab.py",
                    "src/production/orchestrator.py", "scripts/run_p7_pipeline_test.py"):
            p = paths.ROOT / rel
            with warnings.catch_warnings():
                warnings.simplefilter("error")  # SyntaxWarning (3.12+) / DeprecationWarning (3.10) -> error
                compile(p.read_text(encoding="utf-8"), str(p), "exec")


class StoryboardView(Base):
    """Offscreen GUI: after the worker made the references the view shows them (tab, selection, picture), names the
    waiting state and accepts without starting any generation except the unblocked queue."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_view_follows_index_and_waiting_state(self):
        from PySide6.QtCore import Qt
        from src.gui.production_view import ProductionView
        pv = ProductionView(None)
        try:
            started = []
            pv._start = lambda stage, kind, fn, params=None, label_pl="": started.append((kind, params)) or True
            o = self.orch()
            o.state.update(lambda d: d["gates"].update(scenario={"accepted": True, "kind": "manual"}))
            o.set_storyboard_auto(True)
            pv.orch, pv.pdir, pv.audio = o, self.pdir, self.tmp / "song.mp3"
            pv.pages.setCurrentIndex(1)
            pv.sb_tabs.setCurrentIndex(1)  # the state the live session was in: the "Storyboard" tab
            pv.sb_preview.setMinimumHeight(360)  # 9:16 project
            pv.resize(1450, 700)
            pv.show()
            pv._refresh_storyboard()
            from PySide6.QtCore import QEventLoop as _L, QTimer as _T
            _l = _L()
            _T.singleShot(150, _l.quit)
            _l.exec()
            # the picture never overlaps the status / version list / prompt (Ignored size policy before 1.0.19)
            self.assertLess(pv.sb_preview.geometry().bottom(), pv.sb_info.geometry().top())
            self.assertLess(pv.sb_info.geometry().bottom(), pv.sb_versions.geometry().top())
            self.assertEqual(pv.sb_tabs.currentIndex(), 0)  # the references waiting for the user are shown
            self.assertEqual(pv._sb_cur()["slot"], MASTER)
            self.assertFalse(pv.sb_preview.pixmap().isNull())  # the picture, not „Brak obrazu”
            self.assertIn("Czeka na Ciebie", pv.progress.format())
            self.assertIn("Generowanie wstrzymane", pv.sb_count.text())
            self.assertEqual(pv.sb_versions.count(), 3)
            self.assertTrue(pv.sb_image_actions[4].isEnabled())  # "Akceptuj"
            # a worker changes the chosen version behind the view: the preview follows the index
            AssetStore(self.pdir).choose(MASTER, "CHAR_01_master_v003")
            pv._sb_selected()
            self.assertIn("v003", pv.sb_versions.currentText())
            self.assertFalse(pv.sb_preview.pixmap().isNull())
            pv._sb_accept_valid()
            self.app.processEvents()
            from PySide6.QtCore import QEventLoop, QTimer
            loop = QEventLoop()
            QTimer.singleShot(50, loop.quit)
            loop.exec()
            self.assertTrue(AssetStore(self.pdir).slot(MASTER)["accepted"])
            self.assertEqual([k for k, _ in started], ["storyboard_auto"])  # the queue resumed by itself
            self.assertEqual(sorted(started[0][1]["slots"]), sorted([VIEW, FRAME]))
            self.assertNotIn("Czeka na Ciebie", pv.progress.format())
            # a frame without a picture: no acceptance offered
            pv.sb_tabs.setCurrentIndex(0)
            for i in range(pv.sb_ref_gallery.count()):
                if pv.sb_ref_gallery.item(i).data(Qt.UserRole)["slot"] == VIEW:
                    pv.sb_ref_gallery.setCurrentRow(i)
            self.assertFalse(pv.sb_image_actions[4].isEnabled())
            self.assertTrue(pv.sb_preview.text().startswith("Brak obrazu — "))
        finally:
            pv.deleteLater()


if __name__ == "__main__":
    unittest.main()
