"""1.0.20: storyboard -> video currency, absolute Lip-Sync (LTX A2V) anchors and A2V start picture diversity.

Checks without ComfyUI / GPU: a film made from another start picture becomes ``needs_update`` the moment the picture
changes (and current again when it is restored); A2V shots keep ``source_in = (start - audio_start) * fps`` at speed 1
whatever the cut / trim / speed edits; the take coverage moves a cut, never the picture; the plan validator refuses a
shifted anchor; the bank pictures are spread evenly without consecutive repeats (near duplicates included) and a
picture of the other orientation is used only with a face-safe crop; the A2V camera moves rotate."""
import src  # noqa: F401  (paths bootstrap + write guard)
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from src import paths
from src.editing import sync_verify as SV

FPS = "24/1"


def _png(path, color, w=64, h=64):
    from PySide6.QtGui import QColor, QImage
    im = QImage(w, h, QImage.Format.Format_RGB888)
    im.fill(QColor(color))
    assert im.save(str(path), "PNG")
    return path


def _tmp(prefix):
    root = paths.ensure_inside(Path(paths.ROOT) / "temp", "temp")
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=root))


class FilmCurrency(unittest.TestCase):
    KEY = "clip:CLIP_001:start"

    def setUp(self):
        self.tmp = _tmp("t1020c_")
        self.pdir = self.tmp / "proj_00000000"
        self.pdir.mkdir()
        from src.imagegen.assets import AssetStore
        self.imgs = AssetStore(self.pdir)
        self.v1 = self.imgs.add_image(self.KEY, src_path=_png(self.tmp / "a.png", "#802020"), choose=True)
        self.imgs.set_accepted(self.KEY, True)
        mp4 = self.tmp / "clip.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=64x64:r=24:d=1",
                        "-pix_fmt", "yuv420p", str(mp4)], check=True, env=paths.child_env())
        from src.videogen.assets import VideoAssetStore
        vs = VideoAssetStore(self.pdir)
        vs.add_video("CLIP_001", src_path=mp4, choose=True,
                     meta={"start_frame_sha256": self.v1["sha256"], "start_frame": self.v1["path"]})
        vs.set_accepted("CLIP_001", True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _state(self):
        from src.videogen import currency as CUR
        ia = json.loads((self.pdir / "assets" / "image_assets.json").read_text(encoding="utf-8"))
        va = json.loads((self.pdir / "assets" / "video_assets.json").read_text(encoding="utf-8"))
        return va["clips"]["CLIP_001"], CUR.clip_currency(ia, va, "CLIP_001")

    def test_replaced_picture_marks_film_at_once_and_restore_clears_it(self):
        clip, cur = self._state()
        self.assertTrue(cur["current"])
        v2 = self.imgs.add_image(self.KEY, src_path=_png(self.tmp / "b.png", "#208020"), choose=True)
        self.imgs.set_accepted(self.KEY, True)
        clip, cur = self._state()
        self.assertFalse(cur["current"])
        self.assertEqual(clip["status"], "needs_update")
        self.assertFalse(clip.get("accepted"))
        self.assertIn(v2["sha256"], clip["source_changed"]["image_sha256"])
        self.imgs.choose(self.KEY, self.v1["id"])  # the user goes back to the picture the film was made from
        clip, cur = self._state()
        self.assertTrue(cur["current"])
        self.assertNotEqual(clip.get("status"), "needs_update")
        self.assertNotIn("source_changed", clip)


def _anchor(start=10.0, frames=121):
    return {"audio_start_s": start, "audio_end_s": start + frames / 24, "version_id": "CLIP_016_v001",
            "engine": "ltx_a2v", "offset_ms": 0.0, "num_frames": frames, "fps": FPS}


def _shot(i, cid, f0, f1, **kw):
    return {"id": f"SHOT_{i:03d}", "clip_id": cid, "start_frame": f0, "end_frame": f1, "start": f0 / 24, "end": f1 / 24,
            "speed": 1.0, "source_in_frame": 0, **kw}


class Anchors(unittest.TestCase):
    probes = {"A": {"video": {"fps_rational": FPS, "num_frames": 121}}, "B": {"video": {"fps_rational": FPS, "num_frames": 240}}}

    def test_lock_anchor_ignores_trim_and_speed(self):
        a = {"A": _anchor()}
        s = _shot(1, "A", 252, 300, speed=1.25, source_in_frame=40, manual_trim=True)
        out = SV.lock_anchors([s], a, self.probes, FPS)[0]
        self.assertEqual(out["source_in_frame"], 12)  # (252/24 - 10.0) * 24
        self.assertEqual(out["speed"], 1.0)
        self.assertNotIn("manual_trim", out)
        v = SV.validate_plan({"video": {"fps_rational": FPS}, "shots": [out]}, a, self.probes)
        self.assertTrue(v["pass"], v["issues"])
        self.assertLessEqual(v["max_abs_error_frames"], 0.001)

    def test_validator_refuses_drift_speed_and_out_of_take(self):
        a = {"A": _anchor()}
        bad = [_shot(1, "A", 252, 300, source_in_frame=14),          # 2 frames late
               _shot(2, "A", 300, 330, source_in_frame=60, speed=1.1),  # speed change
               _shot(3, "A", 340, 380, source_in_frame=100)]           # past the end of the 121-frame take
        v = SV.validate_plan({"video": {"fps_rational": FPS}, "shots": bad}, a, self.probes)
        self.assertFalse(v["pass"])
        self.assertEqual({i["shot_id"] for i in v["issues"]}, {"SHOT_001", "SHOT_002", "SHOT_003"})

    def test_cut_moves_into_cutaway_never_the_picture(self):
        a = {"A": _anchor()}  # take covers song frames [240, 361)
        self.assertEqual(SV.take_coverage(a["A"], self.probes, "A", FPS), (240, 361))
        shots = [_shot(1, "B", 200, 230), _shot(2, "A", 230, 380), _shot(3, "B", 380, 420)]
        fit, notes = SV.fit_anchors(shots, a, self.probes, FPS)
        self.assertEqual([(s["start_frame"], s["end_frame"]) for s in fit], [(200, 240), (240, 361), (361, 420)])
        self.assertEqual(len(notes), 2)
        locked = SV.lock_anchors(fit, a, self.probes, FPS)
        self.assertEqual(locked[1]["source_in_frame"], 0)
        self.assertTrue(SV.validate_plan({"video": {"fps_rational": FPS}, "shots": locked}, a, self.probes)["pass"])

    def test_same_anchor_at_every_intensity(self):
        """Re-cutting the montage (other cut points around the anchor) never changes its song position."""
        a = {"A": _anchor()}
        rows = set()
        for cut in (240, 250, 263, 281):
            sh = SV.lock_anchors([_shot(1, "A", cut, 330)], a, self.probes, FPS)[0]
            rows.add(round(sh["start_frame"] / 24 - sh["source_in_frame"] / 24, 6))
        self.assertEqual(rows, {10.0})


class FakeBank:
    def __init__(self, root):
        self.root = Path(root)

    def get_band(self, bid):
        return {"band_id": bid, "lineup": [{"id": "V1", "band_role": "vocalist", "gender": "female"}]}


class StartPictures(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmp("t1020b_")
        folder = self.tmp / "bands" / "b1" / "a2v_start"
        folder.mkdir(parents=True)
        rows = []
        spec = [("p1", "9:16", "aaaa0000ffff0000", None), ("p2", "9:16", "aaaa0000ffff0001", None),   # near-duplicates
                ("l1", "16:9", "0f0f0f0f0f0f0f0f", [445, 0, 426, 756]), ("l2", "16:9", "0f0f0f0f0f0f0f0e", [445, 0, 426, 756]),
                ("x9", "16:9", "123456789abcdef0", None)]  # landscape without a face-safe crop
        for n, (name, asp, dh, crop) in enumerate(spec):
            f = folder / f"{name}.png"
            _png(f, f"#4040{n:02d}", *((1344, 756) if asp == "16:9" else (756, 1344)))
            sha = paths.sha256_file(f)
            rows.append({"file": f.name, "sha256": sha, "venue": "concert", "aspect": asp, "framing": "medium_closeup",
                         "gender": "female", "vocalist_id": "V1", "accepted": True,
                         "analysis": {"sha256": sha, "dhash": dh, "crops": {"9:16": crop or (None if asp == "16:9" else [0, 0, 756, 1344])}}})
        (self.tmp / "bands" / "b1" / "a2v_start.json").write_text(json.dumps(rows), encoding="utf-8")
        self.bank = FakeBank(self.tmp)
        self.sha = {r["file"][:2]: r["sha256"] for r in rows}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def clips(self, n=6):
        return [{"id": f"CLIP_{i:03d}", "performance_venue": "concert", "vocalist_gender": "female", "vocalist_id": "V1"}
                for i in range(n)]

    def test_even_spread_without_consecutive_repeats(self):
        from src.clipbank import a2v_images as AI
        rows = AI.compatible(self.bank, "b1", venue="concert", aspect="9:16", gender="female", vocalist_id="V1")
        self.assertEqual(sorted(r["file"][:2] for r in rows), ["l1", "l2", "p1", "p2"])  # x9: face would be cut
        self.assertEqual(len({r["look"] for r in rows}), 2)
        plan = AI.distribute(self.bank, "b1", self.clips(), "9:16")
        seq = [plan[c["id"]] for c in self.clips()]
        counts = {}
        for r in seq:
            counts[r["sha256"]] = counts.get(r["sha256"], 0) + 1
        self.assertEqual(len(counts), 4)
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        for a, b in zip(seq, seq[1:]):
            self.assertNotEqual(a["sha256"], b["sha256"])
            self.assertNotEqual(a["look"], b["look"])
        self.assertTrue(all(r["crop"] for r in seq if r["aspect"] == "16:9"))

    def test_fixed_pictures_are_kept_and_counted(self):
        from src.clipbank import a2v_images as AI
        plan = AI.distribute(self.bank, "b1", self.clips(4), "9:16", fixed={"CLIP_001": self.sha["l2"]})
        self.assertEqual(plan["CLIP_001"]["sha256"], self.sha["l2"])
        self.assertNotEqual(plan["CLIP_000"]["look"], plan["CLIP_001"]["look"])
        self.assertNotEqual(plan["CLIP_002"]["look"], plan["CLIP_001"]["look"])

    def test_other_orientation_needs_analysis(self):
        from src.clipbank import a2v_images as AI
        self.assertEqual(AI.crop_for({"aspect": "16:9", "sha256": "x"}, "9:16"), (False, None))
        self.assertEqual(AI.crop_for({"aspect": "9:16", "sha256": "x"}, "9:16"), (True, None))

    def test_face_crop_window(self):
        from src.clipbank.a2v_faces import crop_window
        face = {"box": [555, 140, 205, 297], "mouth": [[610, 360], [700, 360]]}
        self.assertEqual(crop_window(1344, 756, face, "9:16"), [444, 0, 426, 756])
        left = {"box": [20, 140, 205, 297], "mouth": [[60, 360], [150, 360]]}
        self.assertEqual(crop_window(1344, 756, left, "9:16"), [0, 0, 426, 756])  # window follows the face
        edge = {"box": [0, 100, 420, 400], "mouth": [[100, 420], [300, 420]]}
        self.assertIsNone(crop_window(1344, 756, edge, "9:16"))  # a too wide face does not fit the strip


class CameraMoves(unittest.TestCase):
    def test_rotation_and_prompt(self):
        from src.lipsync import a2v as A2V
        ids = [f"C{i}" for i in range(9)]
        mv = A2V.camera_moves(ids, {"C3": "static"})
        seq = [mv[c] for c in ids]
        self.assertEqual(mv["C3"], "static")
        self.assertTrue(all(a != b for a, b in zip(seq, seq[1:])))
        clip = {"vocalist_gender": "female", "performance_venue": "concert"}
        legacy = A2V.prompt(clip)
        self.assertIn(A2V.CAMERA_LEGACY, legacy)
        moved = A2V.prompt(clip, camera="push_in")
        self.assertNotIn(A2V.CAMERA_LEGACY, moved)
        self.assertIn("dolly-in", moved)
        self.assertIn("mouth always visible", moved)


class RenderMeasurement(unittest.TestCase):
    """Frame matching of a rendered file against the take finds a known shift, also in an interpolated export."""

    def test_known_shift_at_24_and_48_fps(self):
        tmp = _tmp("t1020m_")
        try:
            take = tmp / "take.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=224x416:r=24:d=4",
                            "-pix_fmt", "yuv420p", str(take)], check=True, env=paths.child_env())
            for fps, shift in ((24, 0), (24, 3), (48, 0), (48, 2)):
                outp = tmp / f"o{fps}_{shift}.mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=224x416:r=24:d=10",
                                "-i", str(take), "-filter_complex",
                                f"[1:v]trim=start_frame={shift},setpts=PTS-STARTPTS[t];[0:v][t]concat=n=2:v=1,fps={fps}",
                                "-pix_fmt", "yuv420p", str(outp)], check=True, env=paths.child_env())
                plan = {"video": {"fps_rational": f"{fps}/1"},
                        "shots": [{"id": "S1", "clip_id": "A", "start_frame": 10 * fps, "end_frame": 13 * fps}]}
                m = SV.measure_render_sync(outp, plan, {"A": take}, {"A": {"audio_start_s": 10.0, "fps": FPS}}, 224, 416)
                row = m["shots"][0]
                self.assertEqual(row["measured_drift_frames"], shift, (fps, shift, row))
                self.assertEqual(m["pass"], shift <= 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
