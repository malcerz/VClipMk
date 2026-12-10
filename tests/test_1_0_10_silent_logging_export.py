"""Tests for VClipMk 1.0.10: silent processes, centralized logging, VSR smart scaling, and error classification."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import src  # noqa: E402,F401
from src import logging_hub as LH  # noqa: E402
from src import process_utils as PU  # noqa: E402
from src.error_classifier import classify_error  # noqa: E402
from src.postprocess import geometry as GEO  # noqa: E402


class TestSilentLoggingExport(unittest.TestCase):
    def test_silent_kwargs_windows(self):
        kw = PU.silent_kwargs()
        if os.name == "nt":
            self.assertTrue(kw["creationflags"] & subprocess.CREATE_NO_WINDOW)
            si = kw["startupinfo"]
            self.assertIsNotNone(si)
            self.assertTrue(si.dwFlags & subprocess.STARTF_USESHOWWINDOW)
            self.assertEqual(si.wShowWindow, subprocess.SW_HIDE)

    def test_silent_run_and_stream_pipe(self):
        res = PU.silent_run([sys.executable, "-c", "print('ok_silent')"], capture_output=True, text=True, check=True)
        self.assertEqual(res.stdout.strip(), "ok_silent")

        p = PU.silent_popen(
            [sys.executable, "-c", "import sys; print('line1'); print('err1', file=sys.stderr)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            log_module="test_pipe",
        )
        out_buf, err_buf = [], []
        t1 = PU.stream_pipe(p.stdout, log_module="test_pipe", level="INFO", collect=out_buf)
        t2 = PU.stream_pipe(p.stderr, log_module="test_pipe", level="WARNING", collect=err_buf)
        rc = p.wait(timeout=10)
        t1.join(timeout=3)
        t2.join(timeout=3)
        self.assertEqual(rc, 0)
        self.assertEqual(out_buf, ["line1"])
        self.assertEqual(err_buf, ["err1"])

    def test_logging_hub_redaction_and_disk_log(self):
        LH.init_logging()
        LH.log("test_mod", "WARNING", "Token test Bearer abcdefgh12345678 and hf_secretToken123456 and sk-abcd1234efgh5678")
        entries = LH.get_entries(min_level="WARNING", module="test_mod")
        self.assertTrue(entries)
        last = entries[-1]
        self.assertNotIn("abcdefgh12345678", last.message)
        self.assertNotIn("hf_secretToken123456", last.message)
        self.assertNotIn("sk-abcd1234efgh5678", last.message)
        self.assertIn("[REDACTED", last.message)
        self.assertIn(".", last.timestamp)
        self.assertTrue(LH.MAIN_LOG_FILE.exists())

    def test_smart_scaling_rules(self):
        cases = [
            (1280, 720, 854, 480, "vsr", "downscale", False),
            (832, 480, 854, 480, "vsr", "geometry_only", False),
            (854, 480, 854, 480, "vsr", "none", False),
            (1280, 720, 1280, 720, "vsr", "none", False),
            (1280, 704, 1280, 720, "vsr", "geometry_only", False),
            (832, 480, 1920, 1080, "vsr", "ai_upscale", True),
            (854, 480, 1920, 1080, "vsr", "ai_upscale", True),
            (1280, 720, 1920, 1080, "vsr", "ai_upscale", True),
            (1280, 720, 3840, 2160, "vsr", "ai_upscale", True),
            (854, 480, 1920, 1080, "lanczos", "lanczos_upscale", False),
            (720, 1280, 480, 854, "vsr", "downscale", False),
            (480, 832, 480, 854, "vsr", "geometry_only", False),
            (720, 1280, 720, 1280, "vsr", "none", False),
            (480, 854, 1080, 1920, "vsr", "ai_upscale", True),
            (720, 1280, 1080, 1920, "vsr", "ai_upscale", True),
            (720, 1280, 2160, 3840, "vsr", "ai_upscale", True),
        ]
        for cw, ch, sw, sh, up, exp_mode, exp_ai in cases:
            with self.subTest(cw=cw, ch=ch, sw=sw, sh=sh, up=up):
                d = GEO.decide_clip_scaling(cw, ch, sw, sh, up)
                self.assertEqual(d["mode"], exp_mode)
                self.assertIs(d["use_ai"], exp_ai)

    def test_validate_vsr_params(self):
        ok, reason = GEO.validate_vsr_params(1280, 720, 856, 480)
        self.assertFalse(ok)
        self.assertIn("w dół", reason)
        ok, reason = GEO.validate_vsr_params(720, 1280, 480, 856)
        self.assertFalse(ok)
        self.assertIn("w dół", reason)
        ok, reason = GEO.validate_vsr_params(832, 480, 1920, 1080)
        self.assertTrue(ok)
        self.assertIsNone(reason)
        ok, reason = GEO.validate_vsr_params(720, 1280, 1080, 1920)
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_error_classifier_categories(self):
        vsr_tb = (
            'Worker postprocessingu zakończył się błędem: File "J:\\VClipMk\\environments\\comfyui\\Lib\\site-packages\\nvvfx\\effects.py"\n'
            "NvVFXError: NvVFX_Run failed: An invalid parameter value has been supplied for this effect+selector (code -7)"
        )
        c = classify_error(vsr_tb)
        self.assertEqual(c["category"], "vsr_params")
        self.assertTrue(c["offer_no_ai_export"])
        self.assertNotIn("Serwer generatora", c["summary_pl"])
        self.assertNotIn("Serwer generatora", c["hint_pl"])

        self.assertEqual(classify_error("CUDA out of memory. Tried to allocate 2.0 GiB")["category"], "vram")
        self.assertEqual(classify_error("OSError: [WinError 112] No space left on device")["category"], "disk_space")
        self.assertEqual(classify_error("No module named 'nvvfx'")["category"], "missing_model")
        self.assertEqual(classify_error("FFmpeg (intermediate) rc=1: hevc_nvenc failed")["category"], "encode")
        self.assertEqual(classify_error("Invalid data found when processing input")["category"], "decode")
        self.assertEqual(classify_error("FileNotFoundError: Brak lub uszkodzony klip CLIP_001")["category"], "corrupt_file")
        self.assertEqual(classify_error("ComfyUI zakończył się kodem 1 na porcie 8189")["category"], "worker_start")


if __name__ == "__main__":
    unittest.main()
