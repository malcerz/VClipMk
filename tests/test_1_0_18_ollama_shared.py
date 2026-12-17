"""1.0.18: shared Ollama installation — server address, /api/tags model list, director model per project, no
server start/stop, no pulls, scoped write-guard exception. No video, no images; the live checks only read the API."""
import src  # noqa: F401  (paths bootstrap + write guard)
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src import paths
from src.director.engine import Director
from src.director.llm import LLMError, OllamaBackend
from src.llm import ollama_runtime as OR

LIVE = OR.server_version(OR.server_url()) is not None

TAGS = [
    {"name": "hf.co/ngquocvinh/Qwen4-35B-A3B-GGUF:IQ2_M_XL", "size": 36_691_393_453, "quantization": "IQ2_M", "chat": True},
    {"name": "qwen4-35b-a3b:q3_K_M-custom", "size": 17_000_000_000, "quantization": "Q3_K_M", "chat": True},
    {"name": "gpt-oss:20b", "size": 13_793_441_566, "quantization": "MXFP4", "chat": True},
    {"name": "nomic-embed-text:latest", "size": 274_000_000, "quantization": "F16", "chat": False},
]


class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="t1018_", dir=paths.ROOT / "temp"))
        self.cfg = patch.object(OR, "CONFIG", self.tmp / "ollama.json")
        self.cfg.start()
        self.env = patch.dict(os.environ, {}, clear=False)
        self.env.start()
        os.environ.pop("VCLIPMK_OLLAMA_HOST", None)

    def tearDown(self):
        self.env.stop()
        self.cfg.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_is_existing_server_11434(self):
        self.assertEqual(OR.server_url(), "http://127.0.0.1:11434")
        self.assertNotIn("11435", OR.server_url())

    def test_normalize(self):
        self.assertEqual(OR.normalize_host("192.168.1.5"), "http://192.168.1.5:11434")
        self.assertEqual(OR.normalize_host("http://box:8080/"), "http://box:8080")
        self.assertEqual(OR.normalize_host(""), OR.DEFAULT_HOST)

    def test_config_and_env_precedence(self):
        self.assertEqual(OR.save_config("127.0.0.1:12000"), "http://127.0.0.1:12000")
        self.assertEqual(json.loads((self.tmp / "ollama.json").read_text(encoding="utf-8"))["host"], "http://127.0.0.1:12000")
        os.environ["VCLIPMK_OLLAMA_HOST"] = "127.0.0.1:13000"
        self.assertEqual(OR.server_url(), "http://127.0.0.1:13000")
        del os.environ["VCLIPMK_OLLAMA_HOST"]
        self.assertEqual(OR.save_config(""), OR.DEFAULT_HOST)  # empty field -> default, key removed
        self.assertNotIn("host", json.loads((self.tmp / "ollama.json").read_text(encoding="utf-8")))

    def test_ollama_models_not_forced_on_j(self):
        self.assertNotIn("OLLAMA_MODELS", paths.ENV)
        self.assertFalse(hasattr(paths, "ollama_env"))


class Choices(unittest.TestCase):
    def test_default_first_and_flagged_missing(self):
        rows = OR.director_choices(TAGS)
        self.assertEqual(rows[0][0], OR.DEFAULT_MODEL)
        self.assertFalse(rows[0][2])
        self.assertIn("BRAK", rows[0][1])

    def test_qwen4_all_quantizations_then_others_no_embeddings(self):
        tags = [r[0] for r in OR.director_choices(TAGS)]
        self.assertEqual(tags[1:3], ["hf.co/ngquocvinh/Qwen4-35B-A3B-GGUF:IQ2_M_XL", "qwen4-35b-a3b:q3_K_M-custom"])
        self.assertIn("gpt-oss:20b", tags)
        self.assertNotIn("nomic-embed-text:latest", tags)
        self.assertIn("Qwen4 35B A3B · IQ2_M", OR.director_choices(TAGS)[1][1])

    def test_default_installed(self):
        rows = OR.director_choices(TAGS + [{"name": OR.DEFAULT_MODEL, "size": 6_550_000_000, "quantization": "Q4_K_M", "chat": True}])
        self.assertTrue(rows[0][2])
        self.assertEqual([r[0] for r in rows].count(OR.DEFAULT_MODEL), 1)


class Runtime(unittest.TestCase):
    def test_never_starts_stops_or_pulls(self):
        rt = OR.OllamaRuntime(host="127.0.0.1:1")  # nothing listens there
        with patch("src.process_utils.silent_popen") as popen:
            with self.assertRaises(RuntimeError) as cm:
                rt.start()
            popen.assert_not_called()
        self.assertIn("nie uruchamia własnej instancji", str(cm.exception))
        self.assertEqual(rt.stop(), [])
        with self.assertRaises(RuntimeError):
            rt.pull()

    def test_backend_missing_model_message(self):
        b = OllamaBackend(model="qwen3.5:9b-q4_K_M", host="127.0.0.1:11434")
        with patch.object(b.rt, "start", return_value={"version": "x"}), patch.object(b.rt, "show", return_value=None):
            with self.assertRaises(LLMError) as cm:
                b.start()
        self.assertIn("nie jest zainstalowany na serwerze Ollama", str(cm.exception))

    def test_unload_only_vclipmk_models(self):
        posted = []
        with patch.object(OR, "loaded_models", side_effect=lambda base, timeout=3: ["qwen3.5:9b-q4_K_M", "gemma4:latest"]
                          if base == OR.server_url() else []), \
                patch.object(OR, "vclipmk_models", return_value={"qwen3.5:9b-q4_K_M"}), \
                patch.object(OR, "_post", side_effect=lambda base, path, payload, timeout=60: posted.append(payload["model"])):
            r = OR.unload_vclipmk_models()
        self.assertEqual(r, {"unloaded": ["qwen3.5:9b-q4_K_M"], "foreign": ["gemma4:latest"]})
        self.assertEqual(posted, ["qwen3.5:9b-q4_K_M"])


class ProjectModel(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="t1018p_", dir=paths.ROOT / "temp"))
        self.pdir = self.tmp / "proj_00000000"
        self.d = Director(self.tmp / "song.mp3", project_dir=self.pdir)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_choice_saved_and_reopened(self):
        self.assertIsNone(self.d.settings["model"])  # None -> default Qwen3.5 9B
        self.assertEqual(self.d.llm.backend.rt.model, OR.DEFAULT_MODEL)
        old = self.d._llm
        old.stop = MagicMock(return_value={})
        tag = "hf.co/ngquocvinh/Qwen4-35B-A3B-GGUF:IQ2_M_XL"
        self.d.update_settings({"model": tag})
        old.stop.assert_called_once()  # previous model released, server untouched
        self.assertIsNone(self.d._llm)
        self.assertEqual(self.d.llm.backend.rt.model, tag)
        disk = json.loads((self.d.work / "state.json").read_text(encoding="utf-8"))["settings"]
        self.assertEqual(disk["model"], tag)
        d2 = Director(self.tmp / "song.mp3", project_dir=self.pdir)
        self.assertEqual(d2.settings["model"], tag)


class WriteGuard(unittest.TestCase):
    """Uses a folder outside J:\\VClipMk that is not on the system drive (VCLIPMK_TEST_OUTSIDE_DIR)."""

    @unittest.skipUnless(os.environ.get("VCLIPMK_TEST_OUTSIDE_DIR"), "VCLIPMK_TEST_OUTSIDE_DIR not set")
    def test_scoped_exception(self):
        out = Path(os.environ["VCLIPMK_TEST_OUTSIDE_DIR"])
        f = out / "t1018_guard.txt"
        with self.assertRaises(paths.ProjectWriteViolation):
            f.write_text("x")
        errs = []
        with paths.shared_store_writes(out):
            f.write_text("ok")

            def other():
                try:
                    (out / "t1018_other_thread.txt").write_text("x")
                except paths.ProjectWriteViolation as e:
                    errs.append(e)
            t = threading.Thread(target=other)
            t.start()
            t.join()
            f.unlink()
        self.assertEqual(len(errs), 1)  # other threads stay guarded
        with self.assertRaises(paths.ProjectWriteViolation):
            f.write_text("x")  # guarded again after the block

    def test_exception_refuses_system_drive_and_drive_root(self):
        for bad in ((os.environ.get("SystemDrive") or "C:") + "\\Windows", "H:\\"):
            with self.assertRaises(paths.ProjectWriteViolation):
                paths.shared_store_writes(bad)


@unittest.skipUnless(LIVE, "shared Ollama server not reachable")
class Live(unittest.TestCase):
    def test_tags_and_store(self):
        models = OR.list_models()
        self.assertTrue(models)
        st = OR.model_store()
        self.assertFalse(st["on_system_drive"])
        self.assertTrue(st["exists"])

    def test_show_qwen4_if_installed(self):
        q4 = [m["name"] for m in OR.list_models() if OR.QWEN4_35B_A3B.search(m["name"])]
        if not q4:
            self.skipTest("no Qwen4 35B A3B installed")
        info = OR.OllamaRuntime(model=q4[0]).show()
        self.assertIsNotNone(info)
        self.assertIn("details", info)


if __name__ == "__main__":
    unittest.main()
