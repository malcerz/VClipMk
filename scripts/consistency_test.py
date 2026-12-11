"""P4 §14 character-consistency test (fictional characters, runs in environments/comfyui).

    environments\\comfyui\\Scripts\\python.exe scripts\\consistency_test.py --out reports\\p4_evidence\\consistency
        [--approaches A,B[,C]] [--size 1280x720]

Two fictional characters × 10 frames (portrait, close-up, full body, profile,
back, other location, other lighting, sitting, walking, both together):

* A — Z-Image Turbo, prompt only (full description repeated in every prompt);
* B — FLUX.2 Klein 4B edit with references: master portrait (Z-Image) and a
  full-body view derived from it by Klein (the P4 reference pipeline);
* C — Qwen-Image-Edit-2511 with the same references (only if installed).

Same seeds and scene texts for every approach. Metrics (automatic, NOT a proof
of identity): SFace face cosine between frames of the same character (only
frames where the face should be visible), DINOv2 similarity of the clothing
crop, ΔE of clothing colour. Boards: one JPEG per character with a row per
approach, for human judgement.
"""
import argparse
import itertools
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.imagegen import models as M  # noqa: E402
from src.imagegen import workflows as W  # noqa: E402
from src.imagegen.client import ComfyClient  # noqa: E402
from src.imagegen.runner import Telemetry  # noqa: E402
from src.imagegen.server import ComfyServer  # noqa: E402

CHARS = {
    "IDA": {"name": "Ida", "short": "the woman with a short copper-red bob and a mustard-yellow raincoat",
            "full": "a fictional woman in her early thirties with a short copper-red bob haircut with a straight fringe, light "
                    "freckles across the nose, green eyes, a small silver hoop earring in the left ear, wearing a mustard-yellow "
                    "raincoat over a black turtleneck, dark grey trousers and black ankle boots"},
    "BRUNO": {"name": "Bruno", "short": "the bald man with a thick grey beard, round glasses and a red scarf",
              "full": "a fictional man in his mid fifties, bald head, thick short grey beard, round tortoiseshell glasses, bushy "
                      "eyebrows, wearing a navy blue double-breasted pea coat, a red knitted scarf, brown corduroy trousers and "
                      "brown leather shoes"},
}
# (frame id, scene text with {who}, face visible?, refs for B/C: master / full)
FRAMES = [
    ("portrait", "Head-and-shoulders portrait of {who}, looking into the camera, soft window light, plain light grey wall behind.",
     True, ["master"]),
    ("closeup", "Close-up of the face of {who}, eyes in sharp focus, shallow depth of field, cinematic film still.", True, ["master"]),
    ("fullbody", "Full body shot of {who} standing on an empty city pavement, the whole figure visible from head to shoes.",
     True, ["master", "full"]),
    ("profile", "Side profile of {who}, head turned 90 degrees to the left, in front of a grey concrete wall, medium close-up.",
     False, ["master"]),
    ("back", "{who_cap} seen from behind, walking away from the camera down a long dim corridor, the face not visible.",
     False, ["full"]),
    ("location", "Medium shot of {who} standing between colourful stalls in a busy indoor flower market, daylight.",
     True, ["master", "full"]),
    ("lighting", "Medium close-up of {who} at night, lit only by red and blue neon signs, light rain, wet reflections.",
     True, ["master"]),
    ("sitting", "{who_cap} sitting at a small café table by the window holding a cup of tea, medium shot, warm interior light.",
     True, ["master", "full"]),
    ("walking", "Wide shot of {who} walking along a park path in autumn, mid stride, fallen leaves, overcast light.",
     True, ["full", "master"]),
]
TOGETHER = ("together", "Medium shot of {a} and {b} sitting next to each other on a tram seat, talking, both faces visible, "
            "soft daylight through the windows.")
MASTER_PROMPT = ("Front-facing head-and-shoulders portrait of {full}, looking straight at the camera, neutral light grey background, "
                 "soft even studio light, sharp focus on the face, photographic character reference.")
FULL_PROMPT = ("The same person as in image 1: identical face, hair, skin tone and clothes. Full body shot from head to shoes, "
               "standing naturally, the whole figure visible, neutral light grey studio background. The person is {full}.")
APPROACHES = {"A": {"gen": "zimage_turbo_bf16", "refs": False, "label": "A: Z-Image Turbo BF16 — tylko prompt"},
              "B": {"gen": "flux2_klein_4b", "refs": True, "label": "B: FLUX.2 Klein 4B — referencje"},
              "B8": {"gen": "flux2_klein_4b_fp8", "refs": True, "label": "B8: FLUX.2 Klein 4B FP8 — referencje"},
              "C": {"gen": "qwen_image_edit_2511", "refs": True, "label": "C: Qwen-Image-Edit-2511 — referencje"}}
SEED = 4242


def scene(text, ch, refs_mode, ref_idx=None):
    if not refs_mode:
        who = ch["full"]
    else:
        n = " and ".join(f"image {i}" for i in ref_idx)
        who = f"{ch['short']} (the same person as in {n}: identical face, hair and clothes)"
    return text.format(who=who, who_cap=who[0].upper() + who[1:])


class Gen:
    def __init__(self, out):
        self.out = out
        self.srv = ComfyServer()
        self.tel = Telemetry()
        self.cl = None
        self.info = None
        self.log = []

    def __enter__(self):
        self.srv.start()
        self.tel.pid = self.srv.pid
        self.tel.start(0.25)
        self.cl = ComfyClient(self.srv.base)
        self.info = self.cl.object_info()
        return self

    def __exit__(self, *exc):
        try:
            self.cl.close()
        finally:
            self.srv.stop()
            self.tel.stop()

    def run(self, gid, prompt, w, h, seed, refs, dest):
        if dest.exists():
            return json.loads(dest.with_suffix(".json").read_text(encoding="utf-8"))
        names = [self.cl.upload_image(str(r), name=f"cons_{r.parent.name}_{r.name}") for r in refs]
        g = W.build(gid, prompt, w, h, seed, refs=names, prefix=f"vclipmk_cons/{dest.stem}_{int(time.time() * 1000)}")
        g, _ = W.adapt(g, self.info)
        e0 = self.tel.energy_mj()
        a = time.time()
        _pid, hist, tm = self.cl.run(g, timeout=1800)
        b = time.time()
        e1 = self.tel.energy_mj()
        im = self.cl.output_images(hist)[0]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(im["bytes"])
        rec = {"file": dest.name, "generator": gid, "prompt": prompt, "seed": seed, "refs": [str(r.relative_to(paths.ROOT)) for r in refs],
               "seconds": round(tm["total"], 2), "energy_j": round((e1 - e0) / 1000, 1) if e0 and e1 else None, **self.tel.window(a, b)}
        dest.with_suffix(".json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({k: rec[k] for k in ("file", "generator", "seconds")}), flush=True)
        return rec


def generate(out, approaches, w, h):
    refs_dir = out / "references"
    with Gen(out) as g:
        # references (shared by B and C): master by Z-Image, full body by Klein from the master
        for cid, ch in CHARS.items():
            g.run("zimage_turbo_bf16", MASTER_PROMPT.format(full=ch["full"]), 1024, 1024, SEED, [], refs_dir / f"{cid}_master.png")
        if any(APPROACHES[a]["refs"] for a in approaches):
            for cid, ch in CHARS.items():
                g.run("flux2_klein_4b", FULL_PROMPT.format(full=ch["full"]), 832, 1216, SEED, [refs_dir / f"{cid}_master.png"],
                      refs_dir / f"{cid}_full.png")
        for ap in approaches:
            spec = APPROACHES[ap]
            if spec["gen"] not in M.GENERATORS or not M.generator_status(spec["gen"])["installed"]:
                print(f"skip {ap}: {spec['gen']} not installed", flush=True)
                continue
            d = out / ap
            for k, (cid, ch) in enumerate(CHARS.items()):
                for i, (fid, text, _face, rv) in enumerate(FRAMES):
                    refs = [refs_dir / f"{cid}_{v}.png" for v in rv] if spec["refs"] else []
                    p = scene(text, ch, spec["refs"], list(range(1, len(refs) + 1)))
                    g.run(spec["gen"], p, w, h, SEED + 10 * i + k, refs, d / f"{cid}_{fid}.png")
            a_, b_ = CHARS["IDA"], CHARS["BRUNO"]
            if spec["refs"]:
                refs = [refs_dir / "IDA_master.png", refs_dir / "BRUNO_master.png"]
                p = TOGETHER[1].format(a=f"{a_['short']} from image 1 (identical face, hair and clothes)",
                                       b=f"{b_['short']} from image 2 (identical face, hair and clothes)")
            else:
                refs = []
                p = TOGETHER[1].format(a=a_["full"], b=b_["full"])
            g.run(spec["gen"], p, w, h, SEED + 999, refs, d / "BOTH_together.png")


def metrics(out, approaches):
    from src.imagegen.qc import QC, SFACE_SAME, _body_box, _de
    import numpy as np
    qc = QC()
    res = {}
    refs_dir = out / "references"
    for ap in approaches:
        d = out / ap
        if not d.exists():
            continue
        res[ap] = {}
        for cid in CHARS:
            frames = [(fid, d / f"{cid}_{fid}.png", face) for fid, _t, face, _r in FRAMES]
            faces = {fid: qc.face(p) for fid, p, face in frames if face and p.exists()}
            det = {k: v for k, v in faces.items() if v}
            pairs = [float(det[a]["emb"] @ det[b]["emb"]) for a, b in itertools.combinations(sorted(det), 2)]
            master = qc.face(refs_dir / f"{cid}_master.png") if (refs_dir / f"{cid}_master.png").exists() else None
            vs_master = {k: round(float(v["emb"] @ master["emb"]), 4) for k, v in det.items()} if master else {}
            clothes, cl_de = [], []
            base = det.get("portrait") or det.get("fullbody")
            base_p = d / f"{cid}_{'portrait' if det.get('portrait') else 'fullbody'}.png"
            if base:
                bb = _body_box(base_p, base["box"])
                for fid, v in det.items():
                    p = d / f"{cid}_{fid}.png"
                    cb = _body_box(p, v["box"])
                    if cb and bb and p != base_p:
                        clothes.append(float(qc.dino_vec(p, cb) @ qc.dino_vec(base_p, bb)))
                        cl_de.append(_de(qc.colour(p, cb), qc.colour(base_p, bb)))
            res[ap][cid] = {
                "face_expected": sum(1 for _f, _p, face in frames if face), "faces_detected": len(det),
                "pairwise_face_cosine_mean": round(float(np.mean(pairs)), 4) if pairs else None,
                "pairwise_face_cosine_min": round(float(np.min(pairs)), 4) if pairs else None,
                "pairs_same_by_sface": f"{sum(p >= SFACE_SAME for p in pairs)}/{len(pairs)}",
                "vs_reference_master": vs_master,
                "vs_reference_mean": round(float(np.mean(list(vs_master.values()))), 4) if vs_master else None,
                "clothes_dino_mean": round(float(np.mean(clothes)), 4) if clothes else None,
                "clothes_delta_e_mean": round(float(np.mean(cl_de)), 2) if cl_de else None,
            }
        tog = d / "BOTH_together.png"
        if tog.exists():
            import cv2
            det_, _rec = qc.faces()
            img = cv2.imdecode(np.fromfile(str(tog), dtype=np.uint8), cv2.IMREAD_COLOR)  # 1.0.14: unicode-safe
            det_.setInputSize((img.shape[1], img.shape[0]))
            _, fs = det_.detect(img)
            res[ap]["together_faces_detected"] = 0 if fs is None else int(len(fs))
        times = [json.loads(p.read_text(encoding="utf-8")) for p in d.glob("*.json")]
        res[ap]["mean_seconds"] = round(float(np.mean([t["seconds"] for t in times])), 2) if times else None
        res[ap]["mean_energy_j"] = round(float(np.mean([t["energy_j"] for t in times if t.get("energy_j")])), 1) if times else None
    res["sface_threshold"] = SFACE_SAME
    return res


def boards(out, approaches, tile=(384, 216)):
    from PIL import Image, ImageDraw, ImageFont
    try:
        font = ImageFont.truetype("arial.ttf", 18)
        small = ImageFont.truetype("arial.ttf", 14)
    except OSError:
        font = small = ImageFont.load_default()
    tw, th = tile
    made = []
    for cid, ch in CHARS.items():
        cols = [("reference", None)] + [(fid, f) for fid, *_ in FRAMES for f in [fid]] + [("together", "BOTH_together")]
        rows = [a for a in approaches if (out / a).exists()]
        W_, H_ = 200 + tw * len(cols), 40 + (th + 30) * len(rows)
        board = Image.new("RGB", (W_, H_), (24, 24, 24))
        dr = ImageDraw.Draw(board)
        dr.text((10, 10), f"{ch['name']} ({cid}) — postać fikcyjna; kolumny: kadry testu §14, wiersze: podejścia", fill=(230, 230, 230),
                font=font)
        for c, (fid, _f) in enumerate(cols):
            dr.text((200 + c * tw + 6, 34), fid, fill=(200, 200, 200), font=small)
        for r, ap in enumerate(rows):
            y = 52 + r * (th + 30)
            dr.text((8, y + th // 2 - 20), APPROACHES[ap]["label"].replace(" — ", "\n"), fill=(230, 230, 230), font=small)
            for c, (fid, f) in enumerate(cols):
                if fid == "reference":
                    p = out / "references" / f"{cid}_master.png" if APPROACHES[ap]["refs"] else None
                elif fid == "together":
                    p = out / ap / "BOTH_together.png"
                else:
                    p = out / ap / f"{cid}_{fid}.png"
                x = 200 + c * tw
                if p and p.exists():
                    with Image.open(p) as im:
                        im = im.convert("RGB")
                        im.thumbnail((tw - 6, th - 6))
                        board.paste(im, (x + (tw - im.width) // 2, y + (th - im.height) // 2))
                else:
                    dr.text((x + 10, y + th // 2), "—", fill=(120, 120, 120), font=font)
        dest = out / f"board_{cid}.jpg"
        board.save(dest, quality=85)
        made.append(dest)
    # references sheet
    refs = sorted((out / "references").glob("*.png"))
    if refs:
        sheet = Image.new("RGB", (300 * len(refs), 340), (24, 24, 24))
        dr = ImageDraw.Draw(sheet)
        for i, p in enumerate(refs):
            with Image.open(p) as im:
                im = im.convert("RGB")
                im.thumbnail((290, 300))
                sheet.paste(im, (i * 300 + 5, 30))
            dr.text((i * 300 + 8, 6), p.stem, fill=(220, 220, 220), font=small)
        sheet.save(out / "board_references.jpg", quality=85)
        made.append(out / "board_references.jpg")
    return made


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--approaches", default="A,B")
    ap.add_argument("--size", default="1280x720")
    ap.add_argument("--skip-generate", action="store_true")
    a = ap.parse_args()
    out = paths.ensure_inside(Path(a.out).resolve(), "test spójności")
    out.mkdir(parents=True, exist_ok=True)
    aps = a.approaches.split(",")
    w, h = (int(x) for x in a.size.split("x"))
    t0 = time.time()
    if not a.skip_generate:
        generate(out, aps, w, h)
    res = metrics(out, aps)
    res["boards"] = [str(p.relative_to(paths.ROOT)) for p in boards(out, aps)]
    res["seconds"] = round(time.time() - t0, 1)
    (out / "consistency.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    for d in (paths.CACHE / "comfyui" / "output" / "vclipmk_cons",):
        for f in d.glob("*.png"):
            f.unlink()
    print(json.dumps(res, ensure_ascii=False, indent=1)[:3000])


if __name__ == "__main__":
    main()
