"""Migracja wyników MuseTalk sprzed 1.0.14 do ponownej oceny (syntetyczny projekt, bez FFmpeg i GPU)."""
import json
import shutil
import unittest
import uuid

import src  # noqa: F401
from src import paths
from src.lipsync.migrate import migrate_project
from src.videogen.assets import VideoAssetStore


class LipsyncMigrationTest(unittest.TestCase):
    def setUp(self):
        self.pdir = paths.TEMP / f"ls_migrate_{uuid.uuid4().hex[:8]}"
        videos = self.pdir / "assets" / "videos"
        (videos / "alternatives").mkdir(parents=True)
        self.store = VideoAssetStore(self.pdir)
        with self.store.transaction():
            for cid, locked, qc in (("CLIP_001", False, {}), ("CLIP_002", True, {}),
                                    ("CLIP_003", False, {"animation": {"lipsync_status": "manual_review"}})):
                base, take = f"{cid}_v001", f"{cid}_v002"
                (videos / "alternatives" / f"{base}.mp4").write_bytes(b"base")
                (videos / f"{take}.mp4").write_bytes(b"take")
                self.store.data["videos"][base] = {"clip_id": cid, "version_id": base, "status": "generated",
                                                   "accepted": True, "path": f"assets/videos/alternatives/{base}.mp4"}
                self.store.data["videos"][take] = {
                    "clip_id": cid, "version_id": take, "status": "approved", "accepted": True, "qc": qc,
                    "model": "musetalk_1.5", "base_version_id": base, "path": f"assets/videos/{take}.mp4",
                    "lipsync": {"active": True, "engine": "musetalk_1.5", "base_version_id": base, "qc": qc}}
                self.store.data["clips"][cid] = {"clip_id": cid, "chosen": take, "versions": [base, take],
                                                 "accepted": True, "status": "approved", "locked": locked}
            self.store.save()

    def tearDown(self):
        shutil.rmtree(self.pdir, ignore_errors=True)

    def data(self):
        return json.loads((self.pdir / "assets" / "video_assets.json").read_text(encoding="utf-8"))

    def test_dry_run_changes_nothing(self):
        before = self.data()
        rows = migrate_project(self.pdir)
        self.assertEqual({r["clip_id"]: r["action"] for r in rows}, {"CLIP_001": "review", "CLIP_002": "locked"})
        self.assertEqual(self.data()["clips"], before["clips"])

    def test_apply_sends_legacy_take_to_review(self):
        migrate_project(self.pdir, apply=True)
        d = self.data()
        c = d["clips"]["CLIP_001"]
        self.assertEqual((c["chosen"], c["accepted"], c["lipsync_review_pending"]), ("CLIP_001_v001", False, "CLIP_001_v002"))
        take = d["videos"]["CLIP_001_v002"]
        self.assertEqual((take["accepted"], take["lipsync_status"]), (False, "manual_review"))
        self.assertTrue((self.pdir / take["path"]).is_file())
        self.assertEqual(d["clips"]["CLIP_002"]["chosen"], "CLIP_002_v002")  # zablokowany bez zmiany
        self.assertEqual(d["clips"]["CLIP_003"], {**d["clips"]["CLIP_003"], "chosen": "CLIP_003_v002", "accepted": True})
        self.assertTrue((self.pdir / "assets" / "video_assets.pre_ls_migration.json").is_file())
        self.assertEqual(migrate_project(self.pdir, apply=True), [])  # powtórzenie nic nie robi


if __name__ == "__main__":
    unittest.main()
