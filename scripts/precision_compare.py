"""P4 §4–6 precision comparison from the benchmark images (environments/comfyui, CPU).

    environments\\comfyui\\Scripts\\python.exe scripts\\precision_compare.py --bench reports\\p4_evidence\\benchmark

Same prompt + seed + size in every configuration → per image:
  * DINOv2 cosine to the reference precision of the family (Z-Image BF16,
    Klein BF16) — how much the lower precision changes the picture;
  * SigLIP prompt score (relative; long prompts are split into sentences);
  * mean/std of the pixels (empty / broken outputs).
Boards (JPEG): rows = configurations, columns = the 5 prompts at 1280×720.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.imagegen import imgutil  # noqa: E402
from src.imagegen.qc import QC  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
from benchmark_images import EDIT_PROMPT, PROMPTS  # noqa: E402

FAMILIES = {"zimage": ("zimage_turbo_bf16", ["zimage_turbo_bf16", "zimage_turbo_int8", "zimage_turbo_nvfp4"]),
            "klein": ("flux2_klein_4b", ["flux2_klein_4b", "flux2_klein_4b_fp8"]),
            "edit1": ("flux2_klein_4b_edit1", ["flux2_klein_4b_edit1", "flux2_klein_4b_fp8_edit1", "qwen_image_edit_2511_edit1"]),
            "edit3": ("flux2_klein_4b_edit3", ["flux2_klein_4b_edit3", "flux2_klein_4b_fp8_edit3", "qwen_image_edit_2511_edit3"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", required=True)
    a = ap.parse_args()
    bench = paths.ensure_inside(Path(a.bench).resolve(), "benchmark")
    img = bench / "images"
    qc = QC(use_faces=False)
    res = {}
    for fam, (ref, cfgs) in FAMILIES.items():
        cfgs = [c for c in cfgs if (img / c).exists()]
        if not cfgs:
            continue
        res[fam] = {"reference": ref, "configs": {}}
        tags = [f"warm_1280x720_{i}" for i in range(5)]
        for c in cfgs:
            rows = []
            for i, t in enumerate(tags):
                p, r = img / c / f"{t}.png", img / ref / f"{t}.png"
                if not p.exists():
                    continue
                prompt = EDIT_PROMPT if fam.startswith("edit") else PROMPTS[i % len(PROMPTS)]
                row = {"tag": t, **{k: round(v, 4) for k, v in imgutil.stats(p).items()},
                       "prompt_score": round(qc.prompt_score(p, prompt)["score"], 4)}
                if r.exists() and c != ref:
                    row["dino_to_reference"] = round(float(qc.dino_vec(p) @ qc.dino_vec(r)), 4)
                rows.append(row)
            d = [x["dino_to_reference"] for x in rows if "dino_to_reference" in x]
            res[fam]["configs"][c] = {"images": rows, "prompt_score_mean": round(sum(x["prompt_score"] for x in rows) / len(rows), 4)
                                      if rows else None, "dino_to_reference_mean": round(sum(d) / len(d), 4) if d else None,
                                      "dino_to_reference_min": round(min(d), 4) if d else None}
        res[fam]["board"] = str(board(img, fam, cfgs, tags, bench).relative_to(paths.ROOT))
    (bench / "precision_compare.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps({f: {c: {k: v for k, v in x.items() if k != "images"} for c, x in r["configs"].items()} for f, r in res.items()},
                     indent=1))


def board(img, fam, cfgs, tags, out, tw=384, th=216):
    from PIL import Image, ImageDraw, ImageFont
    try:
        font = ImageFont.truetype("arial.ttf", 16)
    except OSError:
        font = ImageFont.load_default()
    B = Image.new("RGB", (230 + tw * len(tags), 30 + (th + 8) * len(cfgs)), (24, 24, 24))
    dr = ImageDraw.Draw(B)
    for c, t in enumerate(tags):
        dr.text((230 + c * tw + 6, 6), f"prompt {c + 1} · 1280×720 · seed {1000 + c}", fill=(210, 210, 210), font=font)
    for r, cfg in enumerate(cfgs):
        y = 30 + r * (th + 8)
        dr.text((8, y + th // 2 - 8), cfg, fill=(230, 230, 230), font=font)
        for c, t in enumerate(tags):
            p = img / cfg / f"{t}.png"
            if p.exists():
                with Image.open(p) as im:
                    im = im.convert("RGB")
                    im.thumbnail((tw - 6, th - 4))
                    B.paste(im, (230 + c * tw, y))
    dest = out / f"board_precision_{fam}.jpg"
    B.save(dest, quality=85)
    return dest


if __name__ == "__main__":
    main()
