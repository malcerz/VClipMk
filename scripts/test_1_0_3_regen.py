"""VClipMk 1.0.3 — automatic regeneration of rejected storyboard images and video clips (no GPU, no ComfyUI).

A throw-away project in cache/test_1_0_3_regen/ gets synthetic images (PIL) and clips (ffmpeg testsrc); the
P4 / P5 workers are represented by their inbox hand-over methods, the generation itself by adding a new version.
Run alone or from scripts/test_1_0_3_units.py:
    .venv310\\Scripts\\python.exe scripts\\test_1_0_3_regen.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src  # noqa: E402,F401  (J: isolation + write guard)

import json  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from src import paths  # noqa: E402

TMP = paths.ROOT / "cache" / "test_1_0_3_regen"


def _png(p, color):
    hexc = "0x%02x%02x%02x" % color
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={hexc}:size=192x108", "-frames:v", "1", str(p)],
                   env=paths.child_env(), check=True, capture_output=True)
    return p


def _mp4(p, n):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=160x90:rate=24:duration=1,hue=h={n * 40}",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", str(p)], env=paths.child_env(), check=True, capture_output=True)
    return p


def _project():
    if TMP.exists():
        shutil.rmtree(TMP)
    pdir = TMP / "proj"
    src_dir = TMP / "src"
    pdir.mkdir(parents=True)
    src_dir.mkdir(parents=True)
    audio = src_dir / "song.wav"
    audio.write_bytes(b"")
    ver = pdir / "director" / "versions" / "v001"
    ver.mkdir(parents=True)
    (ver / "editing_plan.json").write_text(json.dumps({"shots": [
        {"id": f"SHOT_00{i}", "start": 2.0 * (i - 1), "end": 2.0 * i, "clip_id": f"CLIP_00{i}"} for i in (1, 2, 3)]}),
        encoding="utf-8")
    from src.production.orchestrator import Orchestrator
    o = Orchestrator(pdir, audio, on_event=lambda e: None)
    ims = o.image_store()
    for i, c in enumerate(((200, 40, 40), (40, 200, 40), (40, 40, 200)), 1):
        ims.add_image(f"clip:CLIP_00{i}:start", src_path=_png(src_dir / f"k{i}.png", c), meta={"prompt": f"frame {i}", "seed": 1000 + i})
    vs = o.video_store()
    for i in (1, 2):
        vs.add_video(f"CLIP_00{i}", src_path=_mp4(src_dir / f"c{i}.mp4", i), meta={"seed": 42, "prompt": f"clip {i}"})
    return o, src_dir


def _new_image(o, slot, src_dir, n):
    """What the P4 worker does after a regeneration: a new version, chosen (the old one goes to alternatives/)."""
    s = o.image_store()
    rec = s.add_image(slot, src_path=_png(src_dir / f"r{n}.png", (n * 30 % 255, 90, 160)), meta={"seed": 5000 + n})
    s.choose(slot, rec["id"], reason="nowa wersja")
    return rec["id"]


def _new_clip(o, cid, src_dir, n, seed):
    vs = o.video_store()
    return vs.add_video(cid, src_path=_mp4(src_dir / f"v{n}.mp4", n + 3), meta={"seed": seed})["version_id"]


def run(check):
    from src.imagegen.runner import Runner as ImageRunner
    from src.videogen.runner import VideoRunner
    from src.production import regen as REGEN
    o, src_dir = _project()
    st = o.state
    S1, S2, S3 = "clip:CLIP_001:start", "clip:CLIP_002:start", "clip:CLIP_003:start"
    out = {}

    # ---- images: reject → one queued regeneration, history kept
    check("ustawienie „Automatycznie regeneruj odrzucone” domyślnie włączone", o.auto_regen_enabled())
    o.accept_images([S2])
    old1 = o.image_store().slot(S1)["chosen"]
    t1 = o.reject_and_regenerate("image", S1)
    s1 = o.image_store().slot(S1)
    im_old = o.image_store().data["images"][old1]
    check("Odrzuć obraz: status „odrzucony”, obraz zostaje w historii (plik istnieje)",
          s1["status"] == "rejected" and old1 in s1["versions"] and im_old.get("rejected") and o.image_store().abs(im_old["path"]).exists())
    check("Odrzuć obraz: zadanie regeneracji w kolejce produkcji (ten sam slot, prompt i referencje bez zmian)",
          t1 and t1["kind"] == "regen_image" and t1["status"] == "pending" and t1["params"]["key"] == S1, t1)
    items = {i["slot"]: i["status"] for i in st.storyboard_items()}
    check("storyboard: odrzucona klatka widoczna jako odrzucona", items.get(S1) == "rejected", items)
    dup = o.reject_and_regenerate("image", S1)
    check("ponowne odrzucenie przed regeneracją: bez duplikatu zadania",
          dup.get("duplicate") and len([t for t in o.open_regen("image") if t["params"]["key"] == S1]) == 1)
    check("zaakceptowany materiał nienaruszony przy odrzuceniu innego obrazu",
          o.image_store().slot(S2)["accepted"] and o.image_store().slot(S2)["status"] == "accepted")

    # ---- the queue is already running: hand over to the SAME worker (no second generator)
    o.worker_running = lambda stage: stage == "storyboard"
    t3 = o.reject_and_regenerate("image", S3)
    inbox = json.loads((o.image_store().root / REGEN.INBOX["image"]).read_text(encoding="utf-8"))["keys"]
    t3r = next(t for t in st.data["queue"] if t["id"] == t3["id"])
    check("trwająca kolejka: zadanie dopisane do działającego procesu (skrzynka workera), nie nowy generator",
          inbox == [S3] and t3r["status"] == "running" and t3r.get("handed_to_worker"), inbox)
    REGEN.post(o.image_store().root, "image", [S2])  # an accepted slot posted by mistake
    fake = SimpleNamespace(store=o.image_store(), q={"jobs": {S1: {}, S2: {}, S3: {}}})
    todo = ["clip:CLIP_009:start"]
    got = ImageRunner._appended(fake, [], todo)
    check("worker P4 pobiera dopisane sloty między zadaniami (zaakceptowany pomijany)",
          got == [S3] and todo[-1] == S3 and not (o.image_store().root / REGEN.INBOX["image"]).exists(), got)
    o.worker_running = lambda stage: False

    # ---- the new image arrives → task done, back to review; the rejected one stays as a version
    new1 = _new_image(o, S1, src_dir, 1)
    _new_image(o, S3, src_dir, 3)
    left = o.settle_regen()
    s1 = o.image_store().slot(S1)
    items = {i["slot"]: i["status"] for i in st.storyboard_items()}
    check("po regeneracji: nowy obraz do akceptacji, zadanie zakończone",
          s1["chosen"] == new1 and items.get(S1) == "review" and not left["image"], (items, left))
    check("odrzucony obraz zachowany (wersje + plik w alternatives/)",
          old1 in s1["versions"] and o.image_store().abs(o.image_store().data["images"][old1]["path"]).exists())
    seeds = {o.image_store().data["images"][old1].get("seed"), o.image_store().data["images"][new1].get("seed")}
    check("regeneracja z innym seedem", len(seeds) == 2, seeds)

    # ---- every manual rejection = one regeneration; QC never adds tasks
    t1b = o.reject_and_regenerate("image", S1)
    check("kolejne ręczne odrzucenie nowej wersji → dokładnie jedna nowa regeneracja",
          not t1b.get("duplicate") and t1b["params"]["n"] == 2 and len(o.open_regen("image")) == 1)
    n_tasks = len(st.data["queue"])
    o.settle_regen()
    o.settle_regen()
    check("bez nieskończonej pętli: rozliczanie kolejki nie tworzy nowych zadań", len(st.data["queue"]) == n_tasks)

    # ---- run_regen: one worker call for all open images
    calls = []

    def fake_storyboard(slots=None, mode="auto", **_):
        calls.append(list(slots))
        for k in slots:
            _new_image(o, k, src_dir, 10 + len(calls))
    o.run_storyboard = fake_storyboard
    o.reject_and_regenerate("image", S3)
    done = o.run_regen("image")
    check("run_regen: jeden przebieg generatora dla wszystkich odrzuconych obrazów, zadania zamknięte",
          len(calls) == 1 and sorted(calls[0]) == sorted([S1, S3]) and sorted(done) == sorted([S1, S3])
          and not o.open_regen("image"), calls)

    # ---- items the worker did not reach go back to pending (run next)
    o.worker_running = lambda stage: True
    tl = o.reject_and_regenerate("image", S1)
    o.worker_running = lambda stage: False
    REGEN.take(o.image_store().root, "image")  # the worker finished before reading its inbox
    o.settle_regen()
    tl = next(t for t in st.data["queue"] if t["id"] == tl["id"])
    check("zadanie nieodebrane przez zakończony worker wraca do kolejki („pending”)", tl["status"] == "pending", tl["status"])
    _new_image(o, S1, src_dir, 30)
    o.settle_regen()

    # ---- option off / locked
    st.data["inputs"]["auto_regen_rejected"] = False
    r = o.reject_and_regenerate("image", S1)
    check("opcja wyłączona: tylko odrzucenie, bez zadania regeneracji",
          r is None and not o.open_regen("image") and o.image_store().slot(S1)["status"] == "rejected")
    st.data["inputs"]["auto_regen_rejected"] = True
    _new_image(o, S1, src_dir, 31)
    o.image_store().set_locked(S2, True)
    try:
        o.reject_and_regenerate("image", S2)
        locked_ok = False
    except PermissionError:
        locked_ok = True
    check("zablokowany obraz nie może być odrzucony ani nadpisany", locked_ok and o.image_store().slot(S2)["accepted"])

    # ---- video clips: the same mechanism, with a NEW seed (P5 seeds are fixed otherwise)
    vs = o.video_store()
    v_old = vs.clip("CLIP_001")["chosen"]
    o.accept_clip("CLIP_002", True)
    tc = o.reject_and_regenerate("clip", "CLIP_001")
    c1 = o.video_store().clip("CLIP_001")
    seed = (c1.get("override") or {}).get("seed")
    check("Odrzuć klip: status „odrzucony”, zadanie regeneracji klipu w kolejce",
          c1["status"] == "rejected" and tc["kind"] == "regen_clip" and tc["status"] == "pending")
    check("regeneracja klipu z nowym seedem (prompt i klatka startowa bez zmian)",
          seed is not None and seed != 42 and tc["params"]["seed"] == seed and not (c1.get("override") or {}).get("prompt"), seed)
    check("ponowne odrzucenie klipu: bez duplikatu",
          o.reject_and_regenerate("clip", "CLIP_001").get("duplicate") and len(o.open_regen("clip")) == 1)
    o.worker_running = lambda stage: stage == "shots"
    REGEN.post(vs.root, "clip", ["CLIP_001", "CLIP_002"])
    o.worker_running = lambda stage: False
    fake = SimpleNamespace(store=o.video_store(), q={"jobs": {"CLIP_001": {}, "CLIP_002": {}}}, load_queue=lambda: None)
    todo = ["CLIP_005"]
    got = VideoRunner._take_appended(fake, todo, 1)
    check("worker P5 pobiera odrzucony klip między zadaniami (zaakceptowany pomijany)", got == ["CLIP_001"] and todo == ["CLIP_005", "CLIP_001"], got)
    v_new = _new_clip(o, "CLIP_001", src_dir, 1, seed)
    o.settle_regen()
    c1 = o.video_store().clip("CLIP_001")
    items = {i["clip_id"]: i["status"] for i in st.shot_items()} if st.clip_order() else {}
    check("po regeneracji klipu: nowa wersja do akceptacji, zadanie zakończone, poprzednia zachowana",
          c1["chosen"] == v_new and c1["status"] != "rejected" and not o.open_regen("clip") and v_old in c1["versions"]
          and o.video_store().abs(o.video_store().data["videos"][v_old]["path"]).exists())
    check("zaakceptowany klip nienaruszony", o.video_store().clip("CLIP_002")["accepted"])
    out["queue"] = [{k: t.get(k) for k in ("kind", "status", "params", "handed_to_worker", "duplicates")} for t in st.data["queue"]]
    out["shot_items"] = items
    return out


if __name__ == "__main__":
    R = []

    def _check(name, ok, info=""):
        R.append(bool(ok))
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  → {str(info)[:300]}"))
    res = run(_check)
    print(f"\n{sum(R)} PASS, {len(R) - sum(R)} FAIL")
    sys.exit(0 if all(R) else 1)
