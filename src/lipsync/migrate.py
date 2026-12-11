"""Migracja wyników MuseTalk sprzed 1.0.14 (rejestrowanych i akceptowanych automatycznie) do ponownej oceny.

    python -m src.lipsync.migrate <katalog_projektu> [...]      # tylko raport
    python -m src.lipsync.migrate --all [--apply]               # wszystkie projekty

Kryterium: wersja z silnika MuseTalk bez werdyktu animacji ust (``qc.animation``, dodany w 1.0.14) i bez
ręcznej decyzji użytkownika. Dla wybranej wersji przywracany jest klip bazowy, a wersja MuseTalk czeka na
decyzję (``lipsync_review_pending``) – tak jak nowe wyniki 1.0.14. Pliki nie są usuwane. Klipy zablokowane
nie są przełączane (tylko raport). Przed zapisem powstaje kopia ``assets/video_assets.pre_ls_migration.json``.
"""
from __future__ import annotations

import src  # noqa: F401
import shutil
import sys
from pathlib import Path

from src import paths
from src.videogen.assets import VideoAssetStore, now

REASON_PL = "Wynik MuseTalk sprzed 1.0.14 bez weryfikacji animacji ust — wymaga ponownej oceny."


def needs_reevaluation(v: dict) -> bool:
    ls = v.get("lipsync") or {}
    if not str(ls.get("engine") or v.get("model") or "").startswith("musetalk"):
        return False
    if ls.get("revalidation") or ls.get("manual_review"):
        return False
    return not ((v.get("qc") or {}).get("animation") or (ls.get("qc") or {}).get("animation"))


def migrate_project(project_dir: str | Path, apply: bool = False) -> list[dict]:
    pdir = paths.ensure_inside(Path(project_dir), "migracja Lip-Sync")
    index = pdir / "assets" / "video_assets.json"
    if not index.is_file():
        return []
    store = VideoAssetStore(pdir)
    with store.transaction():
        found = [(vid, v) for vid, v in store.data["videos"].items() if needs_reevaluation(v)]
        report = []
        for vid, v in found:
            c = store.data["clips"].get(v.get("clip_id")) or {}
            chosen, locked = c.get("chosen") == vid, bool(c.get("locked"))
            base = v.get("base_version_id") or (v.get("lipsync") or {}).get("base_version_id")
            base_ok = base in store.data["videos"] and store.abs(store.data["videos"][base]["path"]).is_file()
            action = ("mark" if not chosen else "locked" if locked else "review" if base_ok else "unaccept")
            report.append({"clip_id": v.get("clip_id"), "version_id": vid, "action": action,
                           "was_accepted": bool(v.get("accepted"))})
        if not apply or not found:
            return report

        backup = index.with_name("video_assets.pre_ls_migration.json")
        if not backup.exists():
            shutil.copy2(index, backup)
        for (vid, v), row in zip(found, report):
            cid = v.get("clip_id")
            c = store.data["clips"].get(cid) or {}
            v.setdefault("lipsync", {})["revalidation"] = {
                "reason_pl": REASON_PL, "at": now(), "previous_status": v.get("status"),
                "previous_accepted": bool(v.get("accepted")), "action": row["action"]}
            v["lipsync_status"] = "manual_review"
            v["accepted"] = False
            v["status"] = "qc_warning"
            if row["action"] == "locked":
                c["lipsync_revalidation_pl"] = REASON_PL  # zablokowany klip zmienia tylko użytkownik
                v["accepted"], v["status"] = True, "locked"
            elif row["action"] in ("review", "unaccept"):
                if row["action"] == "review":
                    base = v.get("base_version_id") or v["lipsync"].get("base_version_id")
                    store._choose(cid, base, reason="migracja_lipsync")
                    store.data["videos"][base]["accepted"] = False
                    c["lipsync_review_pending"] = vid
                c["accepted"] = False
                c["status"] = "qc_warning"
                store._recompute_ready(c)
            store.data["history"].append({"at": now(), "event": "lipsync_revalidation", "clip_id": cid,
                                          "version_id": vid, "action": row["action"]})
        store.save()
    return report


def main(argv: list[str]) -> int:
    apply = "--apply" in argv
    args = [a for a in argv if not a.startswith("--")]
    if "--all" in argv:
        args = [str(p.parent.parent) for p in sorted(paths.ROOT.glob("projects/*/assets/video_assets.json"))]
    if not args:
        print(__doc__)
        return 2
    for d in args:
        rows = migrate_project(d, apply=apply)
        if rows:
            print(f"{Path(d).name}: {len(rows)} wersji MuseTalk ({'zmieniono' if apply else 'tylko raport'})")
            for r in rows:
                print(f"  {r['version_id']:16s} {r['action']:9s} wcześniej zaakceptowana={r['was_accepted']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
