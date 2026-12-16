import src
import re
import shutil
import zipfile

from src import paths
from src.clipbank import a2v_images, importer
from src.clipbank.store import default_bank


def main():
    bank = default_bank()
    folder = paths.ensure_inside(bank.root / "Incoming/GothicMetal", "Flow")
    manifest = folder / "GothicMetal_VClipMk_manifest_import.json"
    _, records = importer.parse_manifest_json(manifest)
    videos = sorted(folder.glob("Videos/*.mp4"))
    if (len(records) != 11 or {r["filename"] for r in records} != {p.name for p in videos}
            or any(r["band_name"] != "GothicMetal" or r["vocal_mode"] != "no_vocals" for r in records)):
        raise ValueError("Unexpected GothicMetal manifest")
    bid = "gothicmetal"
    band = bank.get_band(bid)
    if not band:
        band = bank.create_band("GothicMetal", genre="Gothic Metal", band_id=bid)
    if band["name"] != "GothicMetal":
        raise ValueError(bid)
    report = importer.import_items(bank, [manifest, *videos], band_id=bid, thumbnail=False)
    if report["errors"]:
        raise ValueError(report["errors"])
    rows = [bank.find_by_sha256(paths.sha256_file(p)) for p in videos]
    if any(not r or r["band_id"] != bid or r["framing"] not in ("stage_pov", "crowd_pov", "full_band")
           or r["meta"]["source_file"] != p.name for r, p in zip(rows, videos)):
        raise ValueError("Check footage and identity")
    refs = folder / "References"
    wide = sorted(refs.glob("01_*/*/*.*"))
    group = next(refs.glob("02_*/16x9/*"))
    pair = next(refs.glob("03_*/gitar*"))
    band = bank.set_band_references(bid, {
        "full_band": wide + [group], "concert_stage": group,
        "recording_studio": next(p for p in wide if "studio" in p.name),
        "vocalist_female": next(refs.glob("02_*/9x16/*")),
        "bassist": next(refs.glob("03_*/bas*")), "guitarist": pair, "drummer": pair,
    })
    dest = paths.ensure_inside(bank.root / "bands" / bid / "flow", "Flow")
    dest.mkdir(exist_ok=True)
    shutil.copy2(manifest, dest / manifest.name)
    with zipfile.ZipFile(next(folder.glob("A2V/*.zip"))) as archive:
        for name in sorted(archive.namelist()):
            match = re.fullmatch(r"GothicMetal_A2V_(Stage|Studio)_(16x9|9x16)_0[12]\.jpg", name)
            if not match:
                raise ValueError(name)
            image = dest / name
            image.write_bytes(archive.read(name))
            rec = a2v_images.add(bank, bid, image, gender="female", framing="medium_closeup",
                                 venue="concert" if match[1] == "Stage" else "studio")
            if rec["aspect"] != match[2].replace("x", ":") or not rec["vocalist_id"]:
                raise ValueError(name)
    if len(a2v_images.entries(bank, bid)) != 8:
        raise ValueError("Check A2V images")
    bank.bulk_set_status(report["pending_ids"], "accepted")
    print(len(rows), len(report["pending_ids"]), band["references"])


if __name__ == "__main__":
    main()
