"""Tests for VClipMk 1.0.12 HOTFIX: vocal_timeline Demucs fix, legacy cache backfill, gender uncertainty, context.py."""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.director import context as CTX  # noqa: E402
from src.director import performance as PERF  # noqa: E402
from src.lipsync.audio import find_project_vocals  # noqa: E402
from src.lyrics import vocal_timeline as VT  # noqa: E402


class TestHotfixVocalTimeline(unittest.TestCase):
    def setUp(self):
        self.tmp_root = paths.ensure_inside(paths.TEMP / "test_1_0_12_vt", "testy 1.0.12")
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.workdir = Path(tempfile.mkdtemp(dir=str(self.tmp_root)))

    def tearDown(self):
        shutil.rmtree(self.workdir, ignore_errors=True)

    def test_build_vocal_timeline_with_real_demucs_female_and_male(self):
        # 1. Female vocal project (02 Kiedy umrę...) — with real cached Demucs vocals.wav
        p_fem = paths.ROOT / "projects" / "02 Kiedy umrę_ kochanie_2026-06-05_01_fdb0067d"
        if (p_fem / "analysis.json").exists():
            a = json.loads((p_fem / "analysis.json").read_text(encoding="utf-8"))
            lp = p_fem / "lyrics" / "lyrics_alignment.json"
            al = json.loads(lp.read_text(encoding="utf-8")) if lp.exists() else None
            vw = find_project_vocals(p_fem)
            self.assertIsNotNone(vw)
            tl = VT.build_vocal_timeline(self.workdir / "fem", analysis=a, alignment=al, vocals_wav=vw, save=False)
            self.assertTrue(tl["summary"]["has_vocals"])
            self.assertEqual(tl["summary"]["voice_summary"]["dominant_gender"], "female")
            self.assertTrue(any(r["state"] == "singing" and r["vocal_role"] in ("singing_female", "singing") for r in tl["regions"]))

        # 2. Male vocal project (acestep_postpunk_95eb493b_p4economy) — with real cached Demucs vocals.wav
        p_male = paths.ROOT / "projects" / "acestep_postpunk_95eb493b_p4economy"
        if (p_male / "analysis.json").exists():
            a = json.loads((p_male / "analysis.json").read_text(encoding="utf-8"))
            vw = find_project_vocals(p_male)
            self.assertIsNotNone(vw)
            tl = VT.build_vocal_timeline(self.workdir / "male", analysis=a, alignment=None, vocals_wav=vw, save=False)
            self.assertIn("voice_summary", tl["summary"])
            self.assertEqual(tl["summary"]["voice_summary"]["dominant_gender"], "male")

    def test_build_vocal_timeline_without_vocals_wav_and_uncertain_gender(self):
        # Without vocals.wav and without gender hints in analysis -> vocal activity MUST NOT be lost!
        analysis = {
            "audio": {"sha256": "deadbeef" * 8, "duration_seconds": 12.0, "name": "test.mp3"},
            "vocals": "lead vocals singing",
            "sections": {"items": [{"id": "S01", "label": "verse", "start": 0.0, "end": 12.0}]},
        }
        alignment = {
            "global_offset_seconds": 0.0,
            "lines": [
                {"id": "L1", "start": 1.0, "end": 5.0, "text": "Hello singing line", "status": "aligned"},
                {"id": "L2", "start": 7.0, "end": 11.0, "text": "Second singing line", "status": "aligned"},
            ],
        }
        tl = VT.build_vocal_timeline(self.workdir / "no_wav", analysis=analysis, alignment=alignment, vocals_wav=None, save=False)
        sing_regions = [r for r in tl["regions"] if r["state"] == "singing"]
        self.assertGreaterEqual(len(sing_regions), 2)
        for r in sing_regions:
            self.assertEqual(r["voice_gender"], "uncertain")
            self.assertEqual(r["vocal_role"], "singing")  # NOT collapsed to "uncertain"!
            self.assertTrue(r["mouth_sync_required"])
            self.assertTrue(r["allow_singing_lips"])

        # Verify Lip-Sync ON vs OFF planning on these uncertain-gender singing regions
        shots = [{"id": "S1", "kind": "performance_concert", "start": 1.0, "end": 5.0}]
        off = PERF.plan_lipsync_summary(shots, tl, {"band_share": 0.5, "lipsync_enabled": False})
        on = PERF.plan_lipsync_summary(shots, tl, {"band_share": 0.5, "lipsync_enabled": True, "lipsync_vocal_share": 0.5})
        self.assertEqual(off["planned_lipsync_ops"], 0)
        self.assertEqual(on["planned_lipsync_ops"], 1)
        self.assertTrue(on["ambiguous_gender"])

    def test_instrumental_track(self):
        analysis = {
            "audio": {"sha256": "0" * 64, "duration_seconds": 20.0, "name": "inst.mp3"},
            "vocals": "purely instrumental track, no vocals",
            "sections": {"items": [{"id": "S01", "label": "instrumental", "start": 0.0, "end": 20.0}]},
        }
        tl = VT.build_vocal_timeline(self.workdir / "inst", analysis=analysis, alignment=None, vocals_wav=None, save=False)
        self.assertFalse(tl["summary"]["has_vocals"])
        self.assertTrue(all(r["vocal_role"] in ("instrumental", "silence") for r in tl["regions"]))

    def test_legacy_vocal_timeline_cache_backfill_preserves_manual_overrides(self):
        pdir = self.workdir / "legacy"
        pdir.mkdir(parents=True, exist_ok=True)
        legacy = {
            "format": "vclipmk.vocal_timeline",
            "format_version": 1,
            "global_offset_seconds": 0.0,
            "summary": {"duration_seconds": 10.0, "region_count": 2, "has_vocals": True},
            "regions": [
                {"id": "VT_001", "start": 0.0, "end": 4.0, "duration": 4.0, "state": "instrumental", "manual": True},
                {"id": "VT_002", "start": 4.0, "end": 10.0, "duration": 6.0, "state": "singing", "manual": False},
            ],
            "manual_overrides": [{"start": 0.0, "end": 4.0, "state": "instrumental", "note_pl": "Moja korekta"}],
        }
        (pdir / "vocal_timeline.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        loaded = VT.load_or_build(pdir, analysis={"vocals": "female vocals"})
        self.assertEqual(loaded["manual_overrides"], legacy["manual_overrides"])
        self.assertTrue(loaded["regions"][0]["manual"])
        self.assertEqual(loaded["regions"][0]["vocal_role"], "instrumental")
        self.assertEqual(loaded["regions"][1]["vocal_role"], "singing_female")
        self.assertEqual(loaded["summary"]["voice_summary"]["dominant_gender"], "female")

    def test_context_does_not_swallow_programming_error(self):
        # If load_or_build raises NameError (programming error), director/context.py must NOT catch & repeat it!
        pdir = self.workdir / "ctx_err"
        pdir.mkdir(parents=True, exist_ok=True)
        fake_audio = pdir / "a.mp3"
        fake_audio.write_bytes(b"fake")
        sha = paths.sha256_file(fake_audio)
        analysis = {
            "audio": {"sha256": sha, "duration_seconds": 10.0, "name": "a.mp3"},
            "beats": {"items": []},
            "sections": {"items": []},
        }
        with mock.patch.object(VT, "load_or_build", side_effect=NameError("boom")) as m_load, \
             mock.patch.object(VT, "build_vocal_timeline") as m_build:
            with self.assertRaises(NameError):
                CTX.load_inputs(fake_audio, analysis, alignment=None, project_dir=pdir)
            self.assertEqual(m_load.call_count, 1)
            self.assertEqual(m_build.call_count, 0)


if __name__ == "__main__":
    unittest.main()
