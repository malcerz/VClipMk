"""Quality and visual-consistency checks of generated images (P4).

Runs in the image worker (environments/comfyui, CPU only — the GPU stays
with ComfyUI). Embedding models are small, Apache/MIT-licensed and stored
under J:\\VClipMk:

* DINOv2-small (facebook/dinov2-small, Apache-2.0) — appearance similarity of
  a whole image or a crop (clothes, place, style);
* SigLIP base (google/siglip-base-patch16-224, Apache-2.0) — image ↔ prompt
  agreement (relative score: prompts are long, SigLIP reads 64 tokens, so the
  prompt is split into sentences and the best matches are averaged);
* YuNet face detector (MIT) + SFace face embedding (Apache-2.0), OpenCV zoo —
  identity similarity only when a face is expected AND detected. The SFace
  same-identity cosine threshold is 0.363 (OpenCV documentation).

None of these scores proves identity or correctness: they only rank variants
and flag likely problems for a human. A back view, a shadow or a silhouette
is never judged by face similarity, and a changed camera angle is not a
failure (only appearance cues are compared).
"""
import json
import math
import re
import urllib.request
from pathlib import Path

import numpy as np

from src import paths
from src.imagegen import imgutil

QC_MODELS = paths.MODELS / "qc"
OPENCV_ZOO = {
    "yunet": ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
              "face_detection_yunet_2023mar.onnx"),
    "sface": ("https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
              "face_recognition_sface_2021dec.onnx"),
}
HF_MODELS = {"dino": "facebook/dinov2-small", "siglip": "google/siglip-base-patch16-224"}
SFACE_SAME = 0.363
LICENSES = {"dino": "Apache-2.0", "siglip": "Apache-2.0", "yunet": "MIT", "sface": "Apache-2.0"}


def _download(url, dest):
    dest = paths.ensure_inside(dest, "model QC")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    tmp = dest.with_suffix(".part")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "VClipMk/0.4"}), timeout=120) as r, open(tmp, "wb") as f:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
    tmp.replace(dest)
    return dest


class QC:
    def __init__(self, use_embeddings=True, use_faces=True):
        self.use_embeddings = use_embeddings
        self.use_faces = use_faces
        self._dino = self._siglip = self._det = self._rec = None
        self._cache = {}

    # ----------------------------------------------------------- models (lazy)
    def _hf(self, key):
        from huggingface_hub import snapshot_download
        return snapshot_download(HF_MODELS[key], cache_dir=str(paths.CACHE / "huggingface" / "hub"),
                                 allow_patterns=["*.json", "*.safetensors", "*.txt", "*.model", "*.spm"])

    def dino(self):
        if self._dino is None:
            import torch
            from transformers import AutoImageProcessor, AutoModel
            torch.set_num_threads(4)
            p = self._hf("dino")
            self._dino = (AutoImageProcessor.from_pretrained(p), AutoModel.from_pretrained(p).eval())
        return self._dino

    def siglip(self):
        if self._siglip is None:
            from transformers import AutoModel, AutoProcessor
            p = self._hf("siglip")
            self._siglip = (AutoProcessor.from_pretrained(p), AutoModel.from_pretrained(p).eval())
        return self._siglip

    def faces(self):
        if self._det is None:
            import cv2
            det = _download(OPENCV_ZOO["yunet"][0], QC_MODELS / OPENCV_ZOO["yunet"][1])
            rec = _download(OPENCV_ZOO["sface"][0], QC_MODELS / OPENCV_ZOO["sface"][1])
            self._det = cv2.FaceDetectorYN.create(str(det), "", (320, 320), 0.8, 0.3, 50)
            self._rec = cv2.FaceRecognizerSF.create(str(rec), "")
        return self._det, self._rec

    # ----------------------------------------------------------- features
    def _rgb(self, path):
        from PIL import Image
        with Image.open(path) as im:
            return im.convert("RGB")

    def dino_vec(self, path, box=None):
        key = ("dino", str(path), box)
        if key not in self._cache:
            import torch
            proc, model = self.dino()
            im = self._rgb(path)
            if box:
                im = im.crop(box)
            with torch.no_grad():
                out = model(**proc(images=im, return_tensors="pt"))
            v = out.pooler_output[0] if getattr(out, "pooler_output", None) is not None else out.last_hidden_state[0, 0]
            v = v.numpy()
            self._cache[key] = v / (np.linalg.norm(v) + 1e-9)
        return self._cache[key]

    def prompt_score(self, path, prompt):
        """Mean of the 3 best sentence-level SigLIP probabilities (0–1)."""
        import torch
        proc, model = self.siglip()
        sents = [s.strip() for s in re.split(r"(?<=[.;])\s+", prompt or "") if len(s.strip()) > 12][:12]
        if not sents:
            return None
        im = self._rgb(path)
        with torch.no_grad():
            inp = proc(text=sents, images=im, padding="max_length", truncation=True, max_length=64, return_tensors="pt")
            logits = model(**inp).logits_per_image[0]
            prob = torch.sigmoid(logits).numpy()
        top = sorted(prob.tolist(), reverse=True)[:3]
        return {"score": float(np.mean(top)), "sentences": len(sents), "best": sents[int(np.argmax(prob))][:120]}

    def face(self, path):
        """Largest face: (box, embedding) or None."""
        key = ("face", str(path))
        if key not in self._cache:
            import cv2
            det, rec = self.faces()
            # 1.0.4: cv2.imread cannot open non-ASCII Windows paths (a project named in Polish) — it returned None and
            # QC was "niedostępne" for every image of such a project
            img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
            h, w = img.shape[:2]
            det.setInputSize((w, h))
            _, faces = det.detect(img)
            res = None
            if faces is not None and len(faces):
                f = max(faces, key=lambda r: r[2] * r[3])
                aligned = rec.alignCrop(img, f)
                emb = rec.feature(aligned).flatten()
                res = {"box": [float(x) for x in f[:4]], "score": float(f[-1]), "emb": emb / (np.linalg.norm(emb) + 1e-9),
                       "count": int(len(faces))}
            self._cache[key] = res
        return self._cache[key]

    @staticmethod
    def colour(path, box=None):
        """Mean Lab colour (approx.) and luminance of the image or a crop."""
        from PIL import Image
        with Image.open(path) as im:
            im = im.convert("RGB")
            if box:
                im = im.crop(box)
            a = np.asarray(im.resize((64, 64)), dtype=np.float32) / 255.0
        lab = _rgb2lab(a.reshape(-1, 3)).mean(0)
        return {"L": float(lab[0]), "a": float(lab[1]), "b": float(lab[2])}

    # ----------------------------------------------------------- checks
    def check(self, path, job, refs=()):
        """refs: [(slot, path)] used as references (or the masters of the
        characters / location of the clip). Returns a QC dict."""
        out = {"pass": True, "checks": {}, "notes_pl": [], "version": 1}
        st = imgutil.stats(path)
        w, h = imgutil.size(path)
        out["checks"]["image"] = {**{k: round(v, 4) for k, v in st.items()}, "width": w, "height": h}
        if st["std"] < 0.02 and job.get("generator") != "procedural":
            out["pass"] = False
            out["notes_pl"].append("obraz jednolity/pusty")
        if st["mean"] < 0.02 or st["mean"] > 0.98:
            out["notes_pl"].append("obraz bardzo ciemny/jasny")
        if job.get("width") and job.get("height") and (w, h) != (job["width"], job["height"]):
            out["notes_pl"].append(f"rozdzielczość {w}×{h} ≠ {job['width']}×{job['height']}")
        if job.get("generator") == "procedural":
            return out
        if self.use_embeddings:
            try:
                ps = self.prompt_score(path, job.get("prompt_scene") or job.get("prompt"))
                out["checks"]["prompt"] = ps
                if ps and ps["score"] < 0.02:
                    out["notes_pl"].append("słaba zgodność z promptem (SigLIP) — do oceny")
            except Exception as e:  # noqa: BLE001
                out["checks"]["prompt"] = {"error": repr(e)[:200]}
        face_expected = _face_expected(job)
        my_face = self.face(path) if self.use_faces else None
        out["checks"]["face_detected"] = None if my_face is None else {"score": round(my_face["score"], 3), "count": my_face["count"]}
        for slot, rp in refs:
            kind = slot.split(":")[0]
            r = {"slot": slot}
            if self.use_embeddings:
                try:
                    r["dino_global"] = round(float(self.dino_vec(path) @ self.dino_vec(rp)), 4)
                except Exception as e:  # noqa: BLE001
                    r["dino_error"] = repr(e)[:200]
            if kind == "char" and self.use_faces:
                rf = self.face(rp)
                if not face_expected:
                    r["face"] = "nie oceniano — twarz niewidoczna w tym kadrze (tył, cień, sylwetka lub plan bez twarzy)"
                elif rf is None:
                    r["face"] = "brak twarzy na referencji"
                elif my_face is None:
                    r["face"] = "twarz nie wykryta w kadrze (możliwy kąt/odległość) — ocena człowieka"
                    out["notes_pl"].append(f"{slot}: nie wykryto twarzy")
                else:
                    cos = float(my_face["emb"] @ rf["emb"])
                    r["face_cosine"] = round(cos, 4)
                    r["face_same_by_sface"] = cos >= SFACE_SAME
                    if cos < 0.15:
                        out["notes_pl"].append(f"{slot}: twarz wyraźnie inna (SFace {cos:.2f})")
                    # clothing colour: region below the face in both images
                    try:
                        cb, rb = _body_box(path, my_face["box"]), _body_box(rp, rf["box"])
                        if cb and rb:
                            c1, c2 = self.colour(path, cb), self.colour(rp, rb)
                            r["clothes_delta_e"] = round(_de(c1, c2), 2)
                            if self.use_embeddings:
                                r["clothes_dino"] = round(float(self.dino_vec(path, cb) @ self.dino_vec(rp, rb)), 4)
                    except Exception as e:  # noqa: BLE001
                        r["clothes_error"] = repr(e)[:200]
            if kind == "loc":
                c1, c2 = self.colour(path), self.colour(rp)
                r["lighting_delta_L"] = round(c1["L"] - c2["L"], 2)
                r["palette_delta_ab"] = round(math.hypot(c1["a"] - c2["a"], c1["b"] - c2["b"]), 2)
                if abs(r["lighting_delta_L"]) > 35:
                    out["notes_pl"].append(f"{slot}: inna jasność / pora dnia niż lokalizacja (ΔL {r['lighting_delta_L']:.0f})")
            out["checks"].setdefault("references", []).append(r)
        out["score"] = score(out)
        return out


def _face_expected(job):
    pres = job.get("presence") or []
    if job.get("kind") == "char":
        return job.get("view") in ("master", "three_quarter", "profile", "full_body", "outfit")
    if job.get("kind") != "clip":
        return False
    return any(p.get("face_visible") and p.get("presence") in ("physical", "photo", "drawing") for p in pres)


def _body_box(path, fbox):
    w, h = imgutil.size(path)
    x, y, fw, fh = fbox
    l, r = max(0, x - fw * 0.9), min(w, x + fw * 1.9)
    t, b = min(h, y + fh * 1.3), min(h, y + fh * 4.5)
    if b - t < 16 or r - l < 16:
        return None
    return (int(l), int(t), int(r), int(b))


def _rgb2lab(rgb):
    rgb = np.where(rgb > 0.04045, ((rgb + 0.055) / 1.055) ** 2.4, rgb / 12.92)
    m = np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]])
    xyz = rgb @ m.T / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[:, 1] - 16, 500 * (f[:, 0] - f[:, 1]), 200 * (f[:, 1] - f[:, 2])], 1)


def _de(a, b):
    return math.sqrt((a["L"] - b["L"]) ** 2 + (a["a"] - b["a"]) ** 2 + (a["b"] - b["b"]) ** 2)


def score(q):
    """0–1 ranking score for automatic choice among variants (not a verdict)."""
    if not q["pass"]:
        return 0.0
    s, n = 0.0, 0
    p = (q["checks"].get("prompt") or {}).get("score")
    if p is not None:
        s += min(1.0, p * 5)
        n += 1
    for r in q["checks"].get("references") or []:
        if "face_cosine" in r:
            s += max(0.0, min(1.0, (r["face_cosine"] + 0.1) / 0.7))
            n += 1.5
        if "dino_global" in r:
            s += max(0.0, r["dino_global"])
            n += 0.5
        if "clothes_dino" in r:
            s += max(0.0, r["clothes_dino"])
            n += 0.5
    return round(s / n, 4) if n else 0.5


if __name__ == "__main__":
    import sys
    q = QC()
    print(json.dumps(q.check(sys.argv[1], {"kind": "clip", "prompt": sys.argv[2] if len(sys.argv) > 2 else ""},
                             [(a, b) for a, b in zip(sys.argv[3::2], sys.argv[4::2])]), default=str, indent=1))
