"""P4 §15 real storyboard test: references → lock → keyframes (with cancel + resume)
→ single regeneration → locked-reference protection → VRAM release checks.

    environments\\comfyui\\Scripts\\python.exe scripts\\storyboard_test.py --project projects\\<song> --version v002
        --out reports\\p4_evidence\\private\\<name> [--variants 2] [--cancel-after 3] [--regen-clip auto]

The "user" actions (accepting and locking the references) are done through the
same AssetStore API the GUI uses. Images of private songs stay in the project
and in the (git-ignored) evidence folder.
"""
import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.imagegen import assets as A  # noqa: E402
from src.imagegen import plan as P  # noqa: E402
from src.imagegen.runner import Telemetry  # noqa: E402

PY = str(paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe")
RESULTS = []


def check(name, ok, **info):
    RESULTS.append({"name": name, "status": "PASS" if ok else "FAIL", **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:400], flush=True)
    return ok


def comfy_processes():
    import psutil
    return [p.pid for p in psutil.process_iter(["cmdline"]) if "src.imagegen.comfy_boot" in (p.info["cmdline"] or [])]


def ollama_loaded():
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:11435/api/ps", timeout=2) as r:
            return [m["name"] for m in json.loads(r.read()).get("models") or []]
    except Exception:  # noqa: BLE001
        return None  # server not running


def run(out, label, args, cancel_after=None):
    """Runner subprocess; events → <out>/events_<label>.jsonl. cancel_after: send 'cancel' after N images."""
    cmd = [PY, "-m", "src.imagegen.runner", *args]
    t0 = time.perf_counter()
    p = subprocess.Popen(cmd, cwd=str(paths.ROOT), env=paths.child_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    err = []
    threading.Thread(target=lambda: err.extend(p.stderr), daemon=True).start()
    events, images = [], 0
    cancel_t = None
    with open(out / f"events_{label}.jsonl", "w", encoding="utf-8") as f:
        for line in p.stdout:
            f.write(line)
            try:
                e = json.loads(line)
            except ValueError:
                continue
            events.append(e)
            if e.get("event") == "image":
                images += 1
                print(f"  [{label}] {e['slot']} {e['seconds']} s QC {e.get('qc_score')}", flush=True)
                if cancel_after and images == cancel_after and cancel_t is None:
                    cancel_t = time.perf_counter()
                    p.stdin.write("cancel\n")
                    p.stdin.flush()
            elif e.get("event") in ("error", "fatal", "blocked", "skip", "cancelled", "vram_release", "log", "server", "finished"):
                print(f"  [{label}] {json.dumps({k: v for k, v in e.items() if k not in ('trace', 't')}, ensure_ascii=False)[:300]}",
                      flush=True)
    code = p.wait()
    (out / f"stderr_{label}.txt").write_text("".join(err)[-20000:], encoding="utf-8")
    return {"code": code, "seconds": round(time.perf_counter() - t0, 1), "events": events, "images": images,
            "cancel_to_exit_s": round(time.perf_counter() - cancel_t, 1) if cancel_t else None}


def chosen_sha(store, keys=None):
    store.reload()
    out = {}
    for k, s in store.data["slots"].items():
        if keys is None or k in keys:
            im = store.chosen_image(k)
            out[k] = im["sha256"] if im else None
    return out


def contact_sheet(store, exp, dest, cols=6, tw=320, th=180):
    from PIL import Image, ImageDraw, ImageFont
    shots = exp["storyboard"]["shots"]
    try:
        font = ImageFont.truetype("arial.ttf", 13)
    except OSError:
        font = ImageFont.load_default()
    rows = (len(shots) + cols - 1) // cols
    B = Image.new("RGB", (cols * tw, rows * (th + 34)), (20, 20, 20))
    dr = ImageDraw.Draw(B)
    for i, s in enumerate(shots):
        x, y = (i % cols) * tw, (i // cols) * (th + 34)
        p = store.chosen_path(f"clip:{s['clip_id']}:start")
        if p and p.exists():
            with Image.open(p) as im:
                im = im.convert("RGB")
                im.thumbnail((tw - 4, th - 4))
                B.paste(im, (x + 2, y + 2))
        dr.text((x + 4, y + th + 2), f"{s['shot_id']} · {s['clip_id']} · {s['start']:.1f}–{s['end']:.1f} s", fill=(220, 220, 220), font=font)
    B.save(dest, quality=82)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--variants", type=int, default=2)
    ap.add_argument("--cancel-after", type=int, default=3)
    ap.add_argument("--regen-clip", default="auto")
    a = ap.parse_args()
    pdir = paths.ensure_inside(Path(a.project).resolve(), "projekt")
    out = paths.ensure_inside(Path(a.out).resolve(), "dowody")
    out.mkdir(parents=True, exist_ok=True)
    exp = P.load_export(pdir / "director" / "versions" / a.version)
    budget = (exp["queue"].get("config") or {}).get("budget") or {}
    plan = P.build_plan(exp, budget)
    ref_slots = [j["slot"] for j in plan if j["kind"] != "clip"]
    clip_slots = [j["slot"] for j in plan if j["kind"] == "clip"]
    base = ["--project", str(pdir), "--version", a.version]
    tel = Telemetry()
    vram0 = tel.sample().get("vram_used")
    summary = {"project": pdir.name, "director_version": a.version, "budget": budget, "clips": len(clip_slots),
               "references": len(ref_slots), "shots": len(exp["storyboard"]["shots"]), "vram_baseline": vram0,
               "ollama_before": ollama_loaded(), "runs": {}}
    t_all = time.perf_counter()

    # 1. references, manual mode, variants: masters → (user locks) → derived views → (user locks)
    store = A.AssetStore(pdir)
    have = []
    unload = []
    for stage in (0, 1):
        slots = [j["slot"] for j in plan if j["kind"] != "clip" and j["stage"] == stage]
        if not slots:
            continue
        r = run(out, f"refs_stage{stage}", [*base, "--mode", "manual", "--slots", ",".join(slots), "--variants", str(a.variants)])
        summary["runs"][f"refs_stage{stage}"] = {k: v for k, v in r.items() if k != "events"}
        unload += [e for e in r["events"] if e.get("event") == "log" and "Qwen" in (e.get("message_pl") or "")]
        if stage == 0:
            check("qwen_not_in_vram_during_images", (ollama_loaded() or []) == [], before=summary["ollama_before"],
                  unloaded=bool(unload))
        store.reload()
        got = [k for k in slots if store.chosen_image(k)]
        check(f"references_stage{stage}_generated", r["code"] == 0 and len(got) == len(slots), generated=len(got),
              planned=len(slots), code=r["code"])
        nver = {k: len(store.slot(k)["versions"]) for k in got}
        check(f"references_stage{stage}_variants", all(v >= a.variants for v in nver.values()), versions=nver)
        for k in got:  # the "user" accepts and locks the chosen variant (GUI: Zablokuj)
            store.set_locked(k, True)
        have += got
    summary["ollama_unloaded_by_runner"] = unload[0]["message_pl"] if unload else None
    locked_sha = chosen_sha(store, set(have))
    # 3. keyframes — cancel after N images, then resume
    r1 = run(out, "keyframes_cancel", [*base, "--mode", "manual"], cancel_after=a.cancel_after)
    q = json.loads((store.root / "image_queue.json").read_text(encoding="utf-8"))
    summary["runs"]["keyframes_cancel"] = {k: v for k, v in r1.items() if k != "events"}
    check("cancel_state", q["run"]["state"] == "cancelled" and r1["images"] >= a.cancel_after, state=q["run"]["state"],
          images=r1["images"], cancel_to_exit_s=r1["cancel_to_exit_s"])
    check("cancel_server_stopped", not comfy_processes())
    done_before = {k for k in clip_slots if A.AssetStore(pdir).chosen_image(k)}
    r2 = run(out, "keyframes_resume", [*base, "--mode", "manual"])
    summary["runs"]["keyframes_resume"] = {k: v for k, v in r2.items() if k != "events"}
    store.reload()
    have_clips = [k for k in clip_slots if store.chosen_image(k)]
    gen_resume = [e["slot"] for e in r2["events"] if e.get("event") == "image"]
    check("resume_completes_storyboard", r2["code"] == 0 and len(have_clips) == len(clip_slots), have=len(have_clips),
          planned=len(clip_slots))
    check("resume_skips_finished", not (set(gen_resume) & done_before), done_before=len(done_before), regenerated=len(gen_resume))
    proc = [k for k in clip_slots if (store.chosen_image(k) or {}).get("model") == "procedural"]
    summary["procedural_clips"] = proc
    check("locked_references_unchanged", chosen_sha(store, set(have)) == locked_sha)
    # 4. single regeneration of one clip
    target = a.regen_clip if a.regen_clip != "auto" else next(k for k in clip_slots if k not in proc)
    others = chosen_sha(store, set(clip_slots) - {target})
    v_before = len(store.slot(target)["versions"])
    r3 = run(out, "regen_one", [*base, "--mode", "manual", "--slots", target, "--force"])
    summary["runs"]["regen_one"] = {k: v for k, v in r3.items() if k != "events"}
    store.reload()
    check("single_regeneration", r3["code"] == 0 and len(store.slot(target)["versions"]) == v_before + 1 and
          chosen_sha(store, set(clip_slots) - {target}) == others, slot=target, images=r3["images"])
    # 5. forced regeneration of a locked reference is refused
    lk = have[0]
    r4 = run(out, "regen_locked", [*base, "--mode", "manual", "--slots", lk, "--force"])
    store.reload()
    check("locked_reference_protected", r4["images"] == 0 and any(e.get("event") == "skip" for e in r4["events"])
          and chosen_sha(store, {lk}) == {lk: locked_sha[lk]}, slot=lk)
    # 6. VRAM release after every run
    rel = []
    for k in ("refs_stage0", "refs_stage1", "keyframes_cancel", "keyframes_resume", "regen_one"):
        f = out / f"events_{k}.jsonl"
        for line in (f.read_text(encoding="utf-8").splitlines() if f.exists() else []):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("event") == "vram_release":
                rel.append({"run": k, **e})
    vram1 = tel.sample().get("vram_used")
    summary["vram_release_events"] = rel
    summary["vram_after_all"] = vram1
    check("vram_released", not comfy_processes() and vram1 is not None and vram0 is not None and vram1 <= vram0 + 600 * 2**20,
          baseline_gb=round(vram0 / 2**30, 2), after_gb=round(vram1 / 2**30, 2))
    bad = store.verify()
    check("asset_store_integrity", not bad, bad=bad[:5])
    # statistics
    imgs = [im for im in store.data["images"].values() if im.get("model") not in ("procedural", "import")]
    secs = [im["generation_seconds"] for im in imgs if im.get("generation_seconds")]
    en = [im["energy_j"] for im in imgs if im.get("energy_j")]
    qc = [(im.get("qc") or {}) for im in imgs]
    summary.update({
        "images_total": len(store.data["images"]), "generated_ai": len(imgs), "procedural": len(proc),
        "mean_generation_s": round(sum(secs) / len(secs), 2) if secs else None, "total_generation_s": round(sum(secs), 1),
        "energy_total_kj": round(sum(en) / 1000, 1) if en else None, "mean_energy_j": round(sum(en) / len(en), 1) if en else None,
        "qc_failed": sum(1 for x in qc if x and not x.get("pass", True)),
        "qc_notes": sorted({n for x in qc for n in (x.get("notes_pl") or [])})[:40],
        "by_generator": {g: sum(1 for im in imgs if im.get("generator") == g) for g in {im.get("generator") for im in imgs}},
        "wall_seconds": round(time.perf_counter() - t_all, 1)})
    contact_sheet(store, exp, out / "storyboard_contact_sheet.jpg")
    (out / "storyboard_test.json").write_text(json.dumps({"summary": summary, "results": RESULTS}, ensure_ascii=False, indent=1,
                                                         default=str), encoding="utf-8")
    ok = sum(r["status"] == "PASS" for r in RESULTS)
    print(f"{ok}/{len(RESULTS)} PASS")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
