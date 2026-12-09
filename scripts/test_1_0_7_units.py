"""Unit & integration tests for VClipMk 1.0.7 (Google Flow import & ClipBank management).

Tests without generating AI videos or running benchmarks:
1. Audio stripping via FFmpeg stream copy (original preserved, working copy silent, same codec/dims).
2. SHA-256 duplicate detection even when source has audio.
3. Flexible Google Flow manifest JSON, ZIP archive, Google Takeout archive, folder & multi-MP4 import.
4. Pending-review enforcement (prompt saying 'no singing' does NOT auto-accept).
5. Batch accept / reject, metadata editing, filters, library_stats, origin detection (Veo/Omni/LTX/import).
6. Strict 16:9 vs 9:16 separation and hardlink reuse in a second project.
7. ClipBank/Incoming/ detection (skips .crdownload/.part/empty, never deletes sources, no re-import).
8. Google Flow production pack export (separate 16:9 & 9:16 instrumental-only prompts, refs, manifest, ZIP).
9. Qt GUI smoke: ClipBankTab + Simple UI fast-profile ACE-Step default.
"""
import json
import os
import shutil
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.clipbank import (  # noqa: E402
    ClipBank,
    detect_origin,
    export_band_flow_pack,
    import_items,
    integrate as CB_INT,
    scan_incoming,
)
from src.editing import timeline as TL  # noqa: E402

WORK = paths.TEMP / "1_0_7_tests"
REAL_916_CLIP = paths.CACHE / "comfyui" / "output" / "vclipmk" / "CLIP_TEST_INST_01_00001_.mp4"


def _make_clip(path: Path, w: int, h: int, color: str = "navy", with_audio: bool = False, dur: float = 1.5):
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={w}x{h}:d={dur}:r=24"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, env=paths.child_env(), check=True, capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class TestClipBank107(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if WORK.exists():
            shutil.rmtree(WORK)
        WORK.mkdir(parents=True, exist_ok=True)
        cls.src_dir = WORK / "sources"
        cls.src_dir.mkdir(parents=True)

        # Create small test MP4s (16:9 with audio, 9:16 with audio, 16:9 silent) + reuse real 9:16 clip if present
        cls.mp4_169_audio = cls.src_dir / "veo_concert_16x9.mp4"
        _make_clip(cls.mp4_169_audio, 848, 480, color="darkred", with_audio=True)
        cls.mp4_916_audio = cls.src_dir / "veo_studio_9x16.mp4"
        _make_clip(cls.mp4_916_audio, 480, 848, color="darkgreen", with_audio=True)
        cls.mp4_169_silent = cls.src_dir / "ltx_drums_16x9.mp4"
        _make_clip(cls.mp4_169_silent, 848, 480, color="darkblue", with_audio=False)

    def _fresh_bank(self, name: str) -> ClipBank:
        d = WORK / name
        if d.exists():
            shutil.rmtree(d)
        return ClipBank(d)

    def test_01_audio_strip_stream_copy_and_duplicate_detection(self):
        bank = self._fresh_bank("bank_audio")
        band = bank.create_band("Flow Test Band", genre="metal")

        # Verify source really has audio
        pr_src = TL.probe_media(self.mp4_169_audio)
        self.assertTrue(pr_src["has_audio"])

        rep = import_items(bank, [self.mp4_169_audio], band_id=band["band_id"])
        self.assertEqual(len(rep["imported"]), 1)
        self.assertEqual(len(rep["duplicates"]), 0)
        clip = rep["imported"][0]

        # Must enter as pending (requires user acceptance!)
        self.assertFalse(clip["accepted"])
        self.assertEqual(clip["status"], "pending")
        self.assertEqual(clip["aspect"], "16:9")
        self.assertTrue(clip["has_original_audio"])
        self.assertEqual(clip["codec"], "h264")

        # Original preserved with audio; working copy stripped of audio via stream copy
        pr_orig = TL.probe_media(Path(clip["original_path"]))
        pr_work = TL.probe_media(Path(clip["file_path"]))
        self.assertTrue(pr_orig["has_audio"])
        self.assertFalse(pr_work["has_audio"])
        self.assertEqual(pr_work["video"]["codec"], pr_orig["video"]["codec"])
        self.assertEqual(pr_work["video"]["width"], 848)
        self.assertEqual(pr_work["video"]["height"], 480)

        # Re-importing the exact same file is caught as duplicate via SHA-256
        rep2 = import_items(bank, [self.mp4_169_audio], band_id=band["band_id"])
        self.assertEqual(len(rep2["imported"]), 0)
        self.assertEqual(len(rep2["duplicates"]), 1)

    def test_02_manifest_zip_takeout_batch_import_and_classification(self):
        bank = self._fresh_bank("bank_flow")

        # 1. Build a ZIP with Band Clip Bank Generator manifest JSON + 2 MP4s (16:9 & 9:16)
        zdir = WORK / "flow_zip_src"
        zdir.mkdir(parents=True)
        shutil.copy2(self.mp4_169_audio, zdir / "veo_concert_16x9.mp4")
        shutil.copy2(self.mp4_916_audio, zdir / "veo_studio_9x16.mp4")
        manifest = {
            "tool": "Band Clip Bank Generator (Google Flow)",
            "band_name": "Obsidian Riff",
            "genre": "heavy metal",
            "model": "veo-3",
            "clips": [
                {
                    "id": "FLOW_001",
                    "filename": "veo_concert_16x9.mp4",
                    "venue": "concert",
                    "instruments": ["electric guitar"],
                    "shot_type": "single_musician",
                    "prompt": "Guitarist playing electric guitar on dark stage, strictly instrumental, no singing.",
                    "musician_refs": ["CHAR_82"],
                },
                {
                    "id": "FLOW_002",
                    "filename": "veo_studio_9x16.mp4",
                    "venue": "studio",
                    "instruments": ["bass guitar", "drum kit"],
                    "shot_type": "full_band",
                    "prompt": "Metal band in recording studio live room, lips closed, no singing.",
                    "musician_refs": ["CHAR_81", "CHAR_83", "CHAR_84"],
                },
            ],
        }
        (zdir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        zip_p = WORK / "flow_export.zip"
        with zipfile.ZipFile(zip_p, "w") as zf:
            for f in sorted(zdir.iterdir()):
                zf.write(f, f.name)

        # 2. Build a Google Takeout-style ZIP (Takeout/Flow/ltx_drums_16x9.mp4 + .mp4.json)
        takeout_zip = WORK / "takeout_flow.zip"
        with zipfile.ZipFile(takeout_zip, "w") as zf:
            zf.write(self.mp4_169_silent, "Takeout/Flow/ltx_drums_16x9.mp4")
            zf.writestr(
                "Takeout/Flow/ltx_drums_16x9.mp4.json",
                json.dumps({
                    "title": "ltx_drums_16x9.mp4",
                    "description": "Drummer behind drum kit in studio, no singing",
                    "model": "veo-2",
                    "band_name": "Obsidian Riff",
                }),
            )

        rep = import_items(bank, [zip_p, takeout_zip])
        self.assertEqual(len(rep["imported"]), 3)
        self.assertEqual(len(rep["errors"]), 0)

        # Verify classification, origin, 16:9 vs 9:16 separation, and pending status
        clips = bank.list_clips()
        self.assertEqual(len(clips), 3)
        self.assertTrue(all(c["status"] == "pending" and not c["accepted"] for c in clips))
        by_ext = {c["external_id"]: c for c in clips if c["external_id"]}
        self.assertEqual(by_ext["FLOW_001"]["origin"], "Veo")
        self.assertEqual(by_ext["FLOW_001"]["aspect"], "16:9")
        self.assertEqual(by_ext["FLOW_001"]["venue"], "concert")
        self.assertIn("electric guitar", by_ext["FLOW_001"]["instruments"])
        self.assertEqual(by_ext["FLOW_001"]["musician_refs"], ["CHAR_82"])
        self.assertEqual(by_ext["FLOW_002"]["aspect"], "9:16")
        self.assertEqual(by_ext["FLOW_002"]["venue"], "studio")

        # Pending clips MUST NOT match in production yet!
        self.assertEqual(bank.match_clips(aspect="16:9", venue="concert"), [])
        self.assertEqual(bank.match_clips(aspect="9:16", venue="studio"), [])

        # Batch accept FLOW_001 & FLOW_002, reject the 3rd
        other = [c for c in clips if c["clip_id"] not in (by_ext["FLOW_001"]["clip_id"], by_ext["FLOW_002"]["clip_id"])][0]
        bank.bulk_set_status([by_ext["FLOW_001"]["clip_id"], by_ext["FLOW_002"]["clip_id"]], "accepted")
        bank.set_status(other["clip_id"], "rejected")

        # Edit metadata
        edited = bank.update_clip_metadata(by_ext["FLOW_001"]["clip_id"], bpm=128.0, genre="thrash metal")
        self.assertEqual(edited["bpm"], 128.0)
        self.assertEqual(edited["genre"], "thrash metal")

        # Strict 16:9 vs 9:16 matching + reuse in second project
        m16 = bank.match_clips(aspect="16:9", venue="concert")
        m9 = bank.match_clips(aspect="9:16", venue="studio")
        self.assertEqual([c["clip_id"] for c in m16], [by_ext["FLOW_001"]["clip_id"]])
        self.assertEqual([c["clip_id"] for c in m9], [by_ext["FLOW_002"]["clip_id"]])

        proj2 = WORK / "proj2_reuse"
        proj2.mkdir(parents=True)
        perf_clips = [{"id": "CLIP_001", "shot_kind": "performance_concert", "performance_venue": "concert",
                       "vocal_mode": "no_vocals", "framing": "single_musician", "duration_seconds": 1.5}]
        shots = [{"id": "SHOT_001", "clip_id": "CLIP_001", "shot_kind": "performance_concert", "start_frame": 0, "end_frame": 36}]
        res = CB_INT.apply_bank_to_performance(
            perf_clips, shots, {"facts": {"genre_en": "thrash metal", "bpm": 128.0}},
            {"width": 848, "height": 480, "aspect": "16:9", "use_clip_bank": True, "clip_bank_max_share": 1.0},
            bank=bank, project_id="proj2_reuse",
        )
        self.assertEqual(res["matched"], 1)
        linked = CB_INT.materialize_bank_clips(proj2, perf_clips, bank=bank)
        self.assertEqual(linked[0]["link_mode"], "hardlink")
        # Working file linked into proj2 MUST have no audio stream!
        self.assertFalse(TL.probe_media(Path(linked[0]["path"]))["has_audio"])

        stats = bank.library_stats()
        self.assertEqual(stats["accepted"], 2)
        self.assertEqual(stats["rejected"], 1)
        self.assertGreater(stats["size_bytes"], 0)

    def test_03_incoming_folder_skips_partial_and_keeps_sources(self):
        bank = self._fresh_bank("bank_incoming")
        inc = bank.incoming_dir
        self.assertTrue(inc.exists())

        # Drop a partial download (.crdownload), an empty mp4, and a real mp4
        (inc / "downloading.mp4.crdownload").write_bytes(b"partial")
        (inc / "empty.mp4").write_bytes(b"")
        real_src = REAL_916_CLIP if REAL_916_CLIP.exists() else self.mp4_916_audio
        inc_mp4 = inc / "incoming_clip.mp4"
        shutil.copy2(real_src, inc_mp4)

        rep1 = scan_incoming(bank, stability_wait_s=0.05)
        self.assertEqual(len(rep1["imported"]), 1)
        self.assertGreaterEqual(len(rep1["skipped_incomplete"]), 2)
        # Source file MUST NOT be deleted
        self.assertTrue(inc_mp4.exists())

        # Second scan detects duplicate and does NOT re-import
        rep2 = scan_incoming(bank, stability_wait_s=0.05)
        self.assertEqual(len(rep2["imported"]), 0)
        self.assertEqual(len(rep2["duplicates"]), 1)

    def test_04_google_flow_production_pack_export(self):
        bank = self._fresh_bank("bank_pack")
        ref_img = WORK / "fake_ref_CHAR_81.png"
        ref_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        loc_img = WORK / "fake_ref_LOC_81.png"
        loc_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        band = bank.create_band(
            "Crimson Echo",
            genre="post-punk, rock",
            style="moody neon film",
            lineup=[
                {"id": "CHAR_81", "band_role": "vocalist", "role_en": "lead vocalist", "sings": True},
                {"id": "CHAR_82", "band_role": "guitarist", "role_en": "guitarist", "instrument_en": "electric guitar"},
                {"id": "CHAR_83", "band_role": "drummer", "role_en": "drummer", "instrument_en": "drum kit"},
            ],
            instruments=[
                {"id": "INSTR_82", "member_id": "CHAR_82", "role": "guitarist", "description_en": "six-string electric guitar"},
                {"id": "INSTR_83", "member_id": "CHAR_83", "role": "drummer", "description_en": "five-piece drum kit"},
            ],
            refs={"CHAR_81": ref_img, "LOC_81": loc_img},
        )

        res = export_band_flow_pack(bank, band["band_id"], create_zip=True)
        out = Path(res["export_dir"])
        self.assertTrue((out / "manifest.json").exists())
        self.assertTrue((out / "instruments.json").exists())
        self.assertTrue((out / "prompts" / "prompts_16x9.json").exists())
        self.assertTrue((out / "prompts" / "prompts_9x16.json").exists())
        self.assertTrue(Path(res["zip_path"]).exists())
        self.assertGreaterEqual(res["prompts_16x9_count"], 8)
        self.assertEqual(res["prompts_16x9_count"], res["prompts_9x16_count"])

        # Every single prompt MUST exclude singing / lip movement
        for fname in ("prompts_16x9.json", "prompts_9x16.json"):
            plist = json.loads((out / "prompts" / fname).read_text(encoding="utf-8"))
            for p in plist:
                self.assertEqual(p["vocal_mode"], "no_vocals")
                low = p["prompt"].lower()
                self.assertIn("no singing", low)
                self.assertIn("no lip movement", low)

    def test_05_gui_clipbank_and_fast_profile_acestep_default(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from src.gui.clipbank_tab import ClipBankTab
        from src.gui.production_view import ProductionView

        app = QApplication.instance() or QApplication([])
        bank = self._fresh_bank("bank_gui")
        tab = ClipBankTab(bank=bank, auto_scan_incoming=False)
        self.assertTrue(tab.acceptDrops())
        self.assertEqual(tab.table.rowCount(), 0)
        tab.close()

        # Verify fast profile selects ACE-Step in Simple UI
        pv = ProductionView()
        idx_fast = pv.profile_combo.findData("fast")
        if idx_fast < 0:
            idx_fast = pv.profile_combo.findData("preview")
        self.assertGreaterEqual(idx_fast, 0)
        pv.profile_combo.setCurrentIndex(idx_fast)
        pv._profile_changed()
        self.assertEqual(pv.understanding_mode.currentData(), "acestep")
        # Music Flamingo & Auto remain selectable
        self.assertGreaterEqual(pv.understanding_mode.findData("music_flamingo"), 0)
        self.assertGreaterEqual(pv.understanding_mode.findData("auto"), 0)
        pv.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
