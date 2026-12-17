import src
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock

from src import paths
from src.clipbank import default_bank, integrate as cb, a2v_images as ai, importer
from src.director import performance
from src.gui.production_view import ProductionView
from src.imagegen.assets import AssetStore
from src.imagegen.runner import Runner
from src.production.orchestrator import Orchestrator
from src.videogen.plan import _keyframe_info
from tests.test_1_0_13_lipsync_pipeline import _sample_ctx, _sample_shots


class GothicMetal(unittest.TestCase):
    def test_negative(self):
        positive = importer._positive("Wide group. Never zoom on drumsticks, fingers. No guitar close-up.")
        self.assertEqual(importer._infer_framing("", positive), "full_band")
        self.assertFalse(importer._infer_instruments([], positive))

    def test_local_bank(self):
        bank = default_bank()
        bid = "gothicmetal"
        band = bank.get_band(bid)
        if not band:
            self.skipTest("Local GothicMetal package required")
        singer = next(m["id"] for m in band["lineup"] if m["band_role"] == "vocalist")
        rows = bank.list_clips(band_id=bid)
        self.assertEqual(len(rows), 11)
        manifest = bank.root / "bands" / bid / "flow/GothicMetal_VClipMk_manifest_import.json"
        records = {r["filename"]: r for r in importer.parse_manifest_json(manifest)[1]}
        for row in rows:
            meta = row["meta"]
            record = records[meta["source_file"]]
            for key in ("venue_subtype", "aspect", "source_reference_name", "vocal_mode", "shot_type"):
                self.assertEqual(meta[key], record[key])
            self.assertEqual(row["framing"], record["framing"])
            self.assertNotIn(row["framing"], cb.DETAILS)
        self.assertEqual(len(ai.entries(bank, bid)), 8)
        for venue, aspect, count in [("concert", "16:9", 3), ("concert", "9:16", 5),
                                     ("studio", "16:9", 1), ("studio", "9:16", 2)]:
            with self.subTest(venue=venue, aspect=aspect):
                opts = dict(venue=venue, aspect=aspect, gender="female")
                self.assertIsNone(ai.pick(bank, bid, **opts, vocalist_id="wrong"))
                self.assertIsNone(ai.pick(bank, "unknown", **opts))
                ui = SimpleNamespace(cb_bank_band=Mock(currentData=lambda: bid), band_venue=Mock(currentData=lambda: venue),
                                     format_combo=Mock(currentData=lambda: aspect), bank_available=Mock())
                ProductionView._bank_available(ui)
                label = ui.bank_available.setText.call_args.args[0]
                print(label)
                self.assertIn(f"klipy {count} · obrazy A2V 2", label)
                settings = dict(use_clip_bank=True, clip_bank_band_id=bid, clip_bank_max_share=1,
                                aspect=aspect, band_share=1, band_venue=venue, lipsync_enabled=True,
                                lipsync_vocal_gender="female", lipsync_vocal_share=0.4)
                ctx, shots = _sample_ctx(), _sample_shots()
                for s in shots:
                    s["shot_kind"] = "performance_" + venue
                clips, _, _ = performance.allocate_performance(shots, 6, 5, 24, ctx, band["lineup"], settings)
                cb.apply_bank_to_performance(clips, shots, ctx, settings, bank)
                self.assertTrue(any(c.get("a2v_bank_image") for c in clips))
                self.assertTrue(any(c.get("bank_clip_id") for c in clips))
                self.assertFalse(any(c["framing"] in cb.DETAILS for c in clips if not c.get("lipsync_required")))
                clips = [dict(id=str(i), performance_venue=venue, duration_seconds=4, vocal_mode="no_vocals",
                              shot_kind="performance_" + venue, framing="full_band") for i in range(10)]
                vocal = [dict(clips[i], id="v"+str(i), vocalist_id=singer, vocalist_gender="female",
                              lipsync_required=True, vocal_mode="singing") for i in range(4)]
                shots = [dict(clip_id=c["id"], start_frame=i*96, end_frame=i*96+96)
                         for i, c in enumerate(clips + vocal)]
                cb.apply_bank_to_performance(clips + vocal, shots, ctx, settings, bank)
                if venue == "concert":
                    club = dict(clips[0], venue_subtype="club")
                    options = cb.alternatives(club, cb.inventory(ctx, settings, bank), [], ctx)
                    self.assertEqual(len(options), 4 if aspect == "9:16" else 0)
                ids = [c["bank_clip_id"] for c in clips]
                self.assertEqual(len(set(ids[:count])), count)
                if count > 1:
                    self.assertTrue(all(x != y for x, y in zip(ids, ids[1:])))
                starts = [c["a2v_bank_image"] for c in vocal]
                # 1.0.20: every compatible picture (own orientation or a face-safe crop) is used evenly, no repeats
                compat = ai.compatible(bank, bid, venue=venue, aspect=aspect, gender="female", vocalist_id=singer)
                self.assertEqual(len(set(starts)), min(len(vocal), len(compat)))
                self.assertTrue(all(x != y for x, y in zip(starts, starts[1:])))
                with tempfile.TemporaryDirectory(dir=paths.TEMP) as d, patch.object(AssetStore, "_thumbnail", return_value=None):
                    store = AssetStore(d)
                    class Orch(Orchestrator):
                        def __init__(self):
                            self.pdir = Path(d)

                        def image_store(self):
                            return store

                        def _a2v_plan(self):
                            return vocal, bid, aspect
                    orch = Orch()
                    self.assertEqual(len(Orchestrator.apply_a2v_start_images(orch, bank)), 4)
                    self.assertEqual(Orchestrator.apply_a2v_start_images(orch, bank), [])
                    for c in vocal:
                        frame = _keyframe_info(store, c["id"])
                        self.assertTrue(frame["accepted"])
                        im = store.chosen_image("clip:" + c["id"] + ":start")
                        self.assertEqual(im["a2v_bank_sha256"], paths.sha256_file(c["a2v_bank_image"]))
                        if not im.get("a2v_crop"):
                            self.assertEqual(frame["sha256"], im["a2v_bank_sha256"])
                    runner = SimpleNamespace(store=store, q={"jobs": {}})
                    self.assertFalse(store.verify())
                    for c in vocal:
                        key = "clip:" + c["id"] + ":start"
                        runner.q["jobs"][key] = dict(slot=key, status="pending", stage=1, generator="test", depends_on=[])
                    self.assertEqual(Runner.select(runner), [])
                    with patch("src.imagegen.runner.emit"):
                        self.assertEqual(Runner.select(runner, slots=list(runner.q["jobs"]), force=True), [])
