"""VClipMk 1.0.20: face / crop analysis of the A2V start images of a bank band (runs in the ComfyUI environment).

For every picture of ``ClipBank/bands/<band>/a2v_start.json`` it stores ``analysis``:

* ``face`` — the singer's face box [x, y, w, h] (pixels of the picture) and the mouth corners (YuNet 2023mar);
* ``crops`` — for the OTHER orientation (16:9 -> 9:16 or 9:16 -> 16:9) the largest crop window following the face,
  or ``None`` when the face / mouth would not fit inside it (the picture then serves only its own orientation);
* ``dhash`` — 64-bit difference hash; pictures within :data:`NEAR_DUP_BITS` are the same look (near duplicates).

Usage (child process of the GUI / orchestrator)::

    environments/comfyui/Scripts/python.exe -m src.clipbank.a2v_faces --bank J:/VClipMk/ClipBank --band gothicmetal
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import src  # noqa: F401
from src import paths

YUNET = paths.ROOT / "models" / "qc" / "face_detection_yunet_2023mar.onnx"
TOOL = "yunet_2023mar+dhash64 v1"
NEAR_DUP_BITS = 10
MARGIN = 0.04


def _ratio(aspect: str) -> float:
    w, h = (int(x) for x in aspect.split(":"))
    return w / h


def crop_window(W: int, H: int, face: dict | None, aspect: str) -> list[int] | None:
    """Largest ``aspect`` window of a W×H picture that follows the face; None when face or mouth would be cut."""
    if not face:
        return None
    r = _ratio(aspect)
    if abs(W / H - r) < 0.02:
        return [0, 0, W, H]
    x, y, w, h = face["box"]
    pts = [(x, y), (x + w, y + h)] + [tuple(p) for p in face.get("mouth") or []]
    if W / H > r:  # wider picture -> vertical strip
        cw, ch = int(round(H * r / 2) * 2), H
        cx = x + w / 2
        x0 = int(round(min(max(cx - cw / 2, 0), W - cw)))
        y0 = 0
    else:          # taller picture -> horizontal band; face a little above the centre (mouth + shoulders)
        cw, ch = W, int(round(W / r / 2) * 2)
        cy = y + h * 0.6
        y0 = int(round(min(max(cy - ch / 2, 0), H - ch)))
        x0 = 0
    mx, my = MARGIN * cw, MARGIN * ch
    ok = all(x0 + mx <= px <= x0 + cw - mx and y0 + my <= py <= y0 + ch - my for px, py in pts)
    return [x0, y0, cw, ch] if ok else None


def _dhash(gray) -> str:
    import cv2
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return f"{int(''.join('1' if b else '0' for b in bits), 2):016x}"


def hamming(a: str | None, b: str | None) -> int:
    if not a or not b:
        return 64
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def analyze_image(path: Path, detector=None) -> dict:
    import cv2
    import numpy as np
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"Nie można odczytać obrazu {path.name}")
    H, W = img.shape[:2]
    det = detector or cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), 0.8, 0.3, 50)
    s = 640.0 / max(W, H)
    small = cv2.resize(img, (int(W * s), int(H * s)), interpolation=cv2.INTER_AREA)
    det.setInputSize((small.shape[1], small.shape[0]))
    _, faces = det.detect(small)
    face = None
    if faces is not None and len(faces):
        f = max(faces, key=lambda r: float(r[2] * r[3]))
        box = [round(float(v) / s, 1) for v in f[:4]]
        mouth = [[round(float(f[10]) / s, 1), round(float(f[11]) / s, 1)],
                 [round(float(f[12]) / s, 1), round(float(f[13]) / s, 1)]]
        face = {"box": box, "mouth": mouth, "score": round(float(f[14]), 3)}
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return {"tool": TOOL, "width": W, "height": H, "face": face, "dhash": _dhash(gray),
            "crops": {a: crop_window(W, H, face, a) for a in ("9:16", "16:9")}}


def analyze_band(bank_root: Path, band_id: str, force: bool = False) -> dict:
    """Analyse every picture of the band that has no analysis for its current SHA-256; returns {sha: analysis}."""
    import cv2
    index = paths.ensure_inside(Path(bank_root) / "bands" / band_id / "a2v_start.json", "indeks obrazów A2V")
    rows = json.loads(index.read_text(encoding="utf-8"))
    det = cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), 0.8, 0.3, 50)
    changed, out = False, {}
    for r in rows:
        an = r.get("analysis") or {}
        if force or an.get("sha256") != r["sha256"] or an.get("tool") != TOOL:
            p = Path(bank_root) / "bands" / band_id / "a2v_start" / r["file"]
            if not p.is_file():
                continue
            an = {**analyze_image(p, det), "sha256": r["sha256"]}
            r["analysis"] = an
            changed = True
        out[r["sha256"]] = an
    if changed:
        tmp = index.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(index)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bank", required=True)
    ap.add_argument("--band", required=True)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    res = analyze_band(Path(a.bank), a.band, a.force)
    print(json.dumps({"analyzed": len(res), "faces": sum(1 for v in res.values() if v.get("face"))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
