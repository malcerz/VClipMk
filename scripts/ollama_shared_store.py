"""VClipMk 1.0.18 — shared Ollama store: detection and (optional) transfer of the private VClipMk models.

Default (report only, writes nothing outside J:):

    python scripts\\ollama_shared_store.py [--json reports\\1_0_18_evidence\\ollama_store.json]

It reports the existing installation (exe, server, version, real OLLAMA_MODELS), the models of the shared server
(/api/tags) and, for every model of the former private store ``J:\\VClipMk\\models\\ollama`` (<= 1.0.17), which
blobs / manifests the shared store already has and how many bytes a transfer would copy. Ollama stores models as
content-addressed blobs (sha256-<digest>) plus a small manifest per tag, so a model can be made available to the
shared server by copying the missing blobs and the manifest — no download.

Transfer (only on explicit request; never deletes the originals on J:):

    python scripts\\ollama_shared_store.py --execute --model qwen3.5:9b-q4_K_M --confirm qwen3.5:9b-q4_K_M

* refused when the shared store is on the system drive (C:) — report it first;
* refused when the shared store already has a manifest for that tag (nothing is overwritten);
* each copied blob is verified with SHA-256 against its digest; the manifest is written last;
* writes outside J: happen only inside ``paths.shared_store_writes`` (thread-scoped write-guard exception,
  logged in logs/write_guard.log as ``shared_store_exception``).
"""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.llm import ollama_runtime as OR  # noqa: E402

LEGACY = paths.OLLAMA_MODELS_LEGACY
MANIFEST_DIRS = ("manifests", "manifests-v2")


def _tag_of(rel):
    """manifests/registry.ollama.ai/library/qwen3.5/9b-q4_K_M -> qwen3.5:9b-q4_K_M (hf.co/... kept in full)."""
    parts = rel.parts
    host, rest = parts[0], parts[1:]
    if host in ("registry.ollama.ai", "ollama.com") and rest and rest[0] == "library":
        rest = rest[1:]
        prefix = ""
    else:
        prefix = host + "/"
    return prefix + "/".join(rest[:-1]) + ":" + rest[-1]


def manifests(store):
    out = {}
    for d in MANIFEST_DIRS:
        base = Path(store) / d
        if not base.is_dir():
            continue
        for f in base.rglob("*"):
            if f.is_file():
                try:
                    m = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                digests = [x["digest"] for x in (m.get("layers") or []) + ([m["config"]] if m.get("config") else []) if x.get("digest")]
                sizes = {x["digest"]: x.get("size") for x in (m.get("layers") or []) + ([m["config"]] if m.get("config") else [])}
                out.setdefault(_tag_of(f.relative_to(base)), []).append({"dir": d, "file": f, "digests": digests, "sizes": sizes})
    return out


def blob_path(store, digest):
    return Path(store) / "blobs" / digest.replace(":", "-")


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def analyse(store_path):
    src_m = manifests(LEGACY)
    dst_m = manifests(store_path) if store_path and Path(store_path).is_dir() else {}
    models = []
    for tag, entries in sorted(src_m.items()):
        digests = sorted({d for e in entries for d in e["digests"]})
        missing, have = [], []
        for d in digests:
            sp, dp = blob_path(LEGACY, d), blob_path(store_path, d)
            (have if dp.exists() and dp.stat().st_size == sp.stat().st_size else missing).append(
                {"digest": d, "bytes": sp.stat().st_size if sp.exists() else None, "source_exists": sp.exists()})
        models.append({"tag": tag, "manifest_files": [str(e["file"].relative_to(LEGACY)) for e in entries],
                       "already_in_shared_store": tag in dst_m, "blobs_total": len(digests), "blobs_present_in_shared": len(have),
                       "blobs_missing": missing, "bytes_to_copy": sum(m["bytes"] or 0 for m in missing),
                       "source_complete": all(m["source_exists"] for m in missing)})
    return models


def execute(model, store, log=print):
    st = OR.model_store()
    if st["on_system_drive"]:
        raise SystemExit(f"Magazyn Ollama jest na dysku systemowym ({st['path']}) — migracja wstrzymana; zgłoś to użytkownikowi.")
    if Path(store).resolve() != Path(st["path"]).resolve():
        raise SystemExit(f"Docelowy katalog {store} nie jest magazynem OLLAMA_MODELS ({st['path']}).")
    src_m = manifests(LEGACY).get(model)
    if not src_m:
        raise SystemExit(f"Brak modelu {model} w {LEGACY}.")
    if model in manifests(store):
        raise SystemExit(f"Wspólny magazyn ma już manifest {model} — nic nie nadpisuję.")
    digests = sorted({d for e in src_m for d in e["digests"]})
    need = sum(blob_path(LEGACY, d).stat().st_size for d in digests if not blob_path(store, d).exists())
    free = shutil.disk_usage(store).free
    if need > free - 5 * 2 ** 30:
        raise SystemExit(f"Za mało miejsca: potrzeba {need / 1e9:.1f} GB, wolne {free / 1e9:.1f} GB.")
    copied = []
    with paths.shared_store_writes(store):
        for d in digests:
            sp, dp = blob_path(LEGACY, d), blob_path(store, d)
            if dp.exists() and dp.stat().st_size == sp.stat().st_size:
                continue
            tmp = dp.with_name(dp.name + ".vclipmk-partial")
            log(f"kopiuję {sp.name} ({sp.stat().st_size / 1e9:.2f} GB)")
            shutil.copyfile(sp, tmp)
            got = sha256(tmp)
            if "sha256:" + got != d and "sha256-" + got != d.replace(":", "-"):
                tmp.unlink()
                raise SystemExit(f"Suma SHA-256 kopii {sp.name} się nie zgadza — przerwano (oryginał nietknięty).")
            tmp.replace(dp)
            copied.append(d)
        for e in src_m:  # manifest written last: the model appears in /api/tags only when complete
            dst = Path(store) / e["file"].relative_to(LEGACY)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(e["file"], dst)
        meta = LEGACY / "metadata"
        if meta.is_dir():
            for d in digests:
                f = meta / (d.replace(":", "-") + ".json")
                if f.exists() and not (Path(store) / "metadata" / f.name).exists():
                    (Path(store) / "metadata").mkdir(exist_ok=True)
                    shutil.copyfile(f, Path(store) / "metadata" / f.name)
    return {"model": model, "copied_blobs": copied, "visible_in_api": OR.is_installed(model, OR.list_models())}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--model")
    ap.add_argument("--confirm")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    rep = OR.detect()
    store = rep["store"]["path"]
    rep["legacy_store"] = str(LEGACY)
    rep["legacy_models"] = analyse(store)
    rep["same_volume"] = Path(store).drive.lower() == Path(str(LEGACY)).drive.lower()
    try:
        rep["shared_store_free_bytes"] = shutil.disk_usage(store).free
    except OSError:
        rep["shared_store_free_bytes"] = None
    if a.execute:
        if not a.model or a.confirm != a.model:
            raise SystemExit("--execute wymaga --model TAG i --confirm TAG (ten sam tag) — świadoma zgoda użytkownika.")
        rep["execute"] = execute(a.model, store)
    out = json.dumps(rep, ensure_ascii=False, indent=1, default=str)
    if a.json:
        p = paths.ensure_inside(Path(a.json).resolve(), "raport magazynu Ollama")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(out, encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
