"""VClipMk 1.0.15: LTX-2.5 Audio-to-Video — the main engine for singing shots.

A singing-vocalist clip is generated DIRECTLY from its start image and the matching fragment of the cached Demucs
vocals (no plain LTX base, no MuseTalk afterwards). Parameters are those of the accepted comparison take
``B_LTX25_A2V.mp4``: LTX-2.5 distilled INT8, two stages, 24 fps, ``8n+1`` frames, ComfyUI ``--reserve-vram 3.0``.
The model's own audio is never kept; the finished music video always uses the original track.

Pure helpers only (no ComfyUI, no GPU) — used by the plan builder, the P5 runner and the tests.
"""
from __future__ import annotations

from pathlib import Path

import src  # noqa: F401
from src import paths

ENGINE = "ltx_a2v"
EXPERIMENTAL_MUSETALK = "musetalk_exp"  # never started automatically; "musetalk" of older projects means A2V now
ENGINES_PL = {ENGINE: "LTX-2.5 A2V", EXPERIMENTAL_MUSETALK: "MuseTalk 1.5 (eksperymentalny)"}

GENERATOR = "ltx25_int8"
FPS = 24
STAGES = "two_stage"
OFFLOAD = "reserve_3gb"

GIB = 1024 ** 3
MIN_FREE_480P_GIB = 9.0    # the measured 480p take peaked at +13.5 GiB with dynamic offload; below this it is refused
MIN_FREE_720P_GIB = 13.0
MIN_TOTAL_720P_GIB = 15.0

PROMPT_BASE = (
    "{who} singing {mood} in {place}. Lips and jaw move precisely with every sung syllable, the mouth opens on the "
    "vowels and closes on the consonants and in the pauses. Natural, restrained facial expression that fits the "
    "character of the music, no exaggerated grimaces, relaxed eyes that stay open most of the time, natural subtle "
    "head and eye movement. The microphone stays below the chin or to the side and never covers the mouth; no hands "
    "in front of the face. Same face, hair, clothes and band styling as in the start image. The vocalist only sings "
    "and plays no instrument. Static or very slow camera. No text, no subtitles, no watermark."
)
# 1.0.20: natural camera motion varies between the singing shots of a video (never the same move twice in a row);
# every move keeps the face and the mouth in frame and in focus.
# LTX takes the motion words literally: a plain "push-in" ended as an extreme close-up of the mouth (face width x2.3
# in 5 s, measured on CLIP_018), so every move is "barely perceptible" and the framing is pinned to the start image.
_KEEP = (" The framing stays a medium close-up for the whole shot: the whole head with hair, chin and shoulders stays in "
         "frame, the mouth always visible.")
CAMERA_MOVES = [
    ("static", "Locked-off camera on a tripod, only the singer moves." + _KEEP),
    ("push_in", "Barely perceptible, very slow dolly-in (a few percent closer by the end of the shot)." + _KEEP),
    ("handheld", "Gentle handheld camera with a subtle natural sway, no zoom." + _KEEP),
    ("pull_back", "Barely perceptible, very slow dolly-out (a few percent wider by the end of the shot)." + _KEEP),
    ("lateral", "Slow, slight lateral drift of the camera to one side, no zoom." + _KEEP),
    ("arc", "Slow, slight arc of the camera around the singer (a few degrees), no zoom; the face stays towards the "
            "camera." + _KEEP),
]
CAMERA_LEGACY = "Static or very slow camera."
NEGATIVE_EXTRA = "exaggerated grimace, squinting, eyes shut, microphone covering the mouth, hand over mouth, instrument"


class A2VError(RuntimeError):
    """A singing shot cannot be generated with LTX A2V. Never answered by switching to another engine."""


class A2VVramError(A2VError):
    pass


def is_a2v(clip: dict | None) -> bool:
    """Singing shot of the plan that is produced by LTX A2V (every engine except the explicit experimental one)."""
    return bool(clip and clip.get("lipsync_required")) and clip.get("lipsync_engine") != EXPERIMENTAL_MUSETALK


def frames_for(duration_seconds: float) -> int:
    from src.videogen.profiles import snap_frames
    return snap_frames(float(duration_seconds), FPS, 8, 1)


def _mood(music: dict | None) -> str:
    m = music or {}
    words = []
    energy = m.get("energy")
    if isinstance(energy, (int, float)):
        words.append("calm, intimate" if energy < 0.35 else ("powerful, energetic" if energy > 0.65 else "expressive"))
    if str(m.get("vocal_mode") or m.get("recommended_vocal_mode") or "") == "whispered":
        words.append("whispered")
    return f"a {' '.join(words)} passage" if words else "the song with an expression matching its mood"


def camera_moves(clip_ids: list[str], overrides: dict | None = None) -> dict:
    """{clip_id: move key} for the singing shots in timeline order: the moves rotate so that two consecutive shots
    never share a move; ``overrides`` ({clip_id: key}) are kept and the rotation continues around them."""
    keys = [k for k, _ in CAMERA_MOVES]
    fixed = {cid: k for cid, k in (overrides or {}).items() if k in keys}
    out, prev = {}, None
    for i, cid in enumerate(clip_ids):
        want = fixed.get(cid)
        if want is None:
            nxt = fixed.get(clip_ids[i + 1]) if i + 1 < len(clip_ids) else None
            want = next(keys[(i + j) % len(keys)] for j in range(len(keys))
                        if keys[(i + j) % len(keys)] not in (prev, nxt))
        out[cid] = prev = want
    return out


def prompt(clip: dict, music: dict | None = None, camera: str | None = None) -> str:
    """``camera`` = a key of :data:`CAMERA_MOVES` (1.0.20); without it the 1.0.15 prompt is returned unchanged."""
    g = clip.get("vocalist_gender")
    who = "A female vocalist" if g == "female" else ("A male vocalist" if g == "male" else "The lead vocalist")
    place = "a concert stage" if clip.get("performance_venue") == "concert" or \
        clip.get("shot_kind") == "performance_concert" else "a recording studio"
    text = PROMPT_BASE.format(who=f"Close-up or medium close-up: {who.lower()}", mood=_mood(music), place=place)
    move = dict(CAMERA_MOVES).get(camera)
    return text.replace(CAMERA_LEGACY, move) if move else text


def choose_tier(requested: str, vram_total: int | None, vram_free: int | None) -> tuple[str, str | None]:
    """``(tier, note_pl)`` from the GPU memory; raises :class:`A2VVramError` when even 480p cannot start.
    Without NVML (``None``) the requested tier is kept."""
    want = "720p" if requested == "720p" else "480p"
    if vram_total is None or vram_free is None:
        return want, None
    free, total = vram_free / GIB, vram_total / GIB
    if free < MIN_FREE_480P_GIB:
        raise A2VVramError(
            f"Za mało wolnej pamięci GPU dla LTX-2.5 A2V: wolne {free:.1f} GiB z {total:.1f} GiB, potrzeba co najmniej "
            f"{MIN_FREE_480P_GIB:.0f} GiB. Zamknij programy korzystające z karty graficznej i ponów ujęcie. "
            "Nie użyto zastępczo MuseTalk ani zwykłego LTX.")
    if want == "720p" and (total < MIN_TOTAL_720P_GIB or free < MIN_FREE_720P_GIB):
        return "480p", (f"LTX A2V w 480p zamiast 720p: wolne {free:.1f} GiB z {total:.1f} GiB VRAM "
                        f"(720p wymaga {MIN_FREE_720P_GIB:.0f} GiB wolnych).")
    return want, None


def size_for(width: int, height: int, tier: str) -> tuple[int, int]:
    """16:9 or 9:16 geometry of the tier (480p: 832×448 / 448×832, as in the accepted take)."""
    from src.videogen.profiles import fit_resolution
    portrait = int(height or 0) > int(width or 0)
    return fit_resolution(9 if portrait else 16, 16 if portrait else 9, tier, GENERATOR, stages=STAGES)


def vocal_fragment(project_dir, song, out_dir, *, clip_id: str, start_s: float, frames: int, offset_ms: float = 0.0,
                   use_isolated: bool = True) -> dict:
    """Conditioning audio of one shot: ``frames / 24`` s of the CACHED Demucs vocals at the shot's song position.
    The separation is never repeated; a missing or misaligned stem is an error, not a silent change to the mix."""
    from src.lipsync.audio import extract_vocal_fragment, find_project_vocals, resolve_song_sha256, verify_vocals_alignment
    sha = resolve_song_sha256(project_dir) or paths.sha256_file(song)
    source = Path(song)
    kind = "mix"
    if use_isolated:
        voc = find_project_vocals(project_dir, audio_sha256=sha)
        if not (voc and voc.exists()):
            raise A2VError(f"{clip_id}: brak izolowanego wokalu Demucs w cache tego utworu — uruchom synchronizację "
                           "tekstu (P2) albo wyłącz „Używaj izolowanego wokalu”.")
        chk = verify_vocals_alignment(voc, song)
        if not chk["ok"]:
            raise A2VError(f"{clip_id}: {chk.get('reason_pl')}")
        source, kind = voc, "vocals"
    dur = frames / float(FPS)
    out = Path(out_dir) / f"{clip_id}_{kind}_{start_s:.3f}_{frames}f_{int(round(offset_ms)):+d}ms.wav"
    extract_vocal_fragment(source, start_s, dur, out, offset_ms=offset_ms)
    return {"path": out, "source": kind, "song_sha256": sha, "start_s": round(float(start_s), 4),
            "end_s": round(float(start_s) + dur, 4), "duration_s": round(dur, 4), "offset_ms": float(offset_ms)}


def bound_to(video_rec: dict | None, start_s: float, tolerance_s: float = 0.12) -> bool:
    """The chosen version is already synchronised to this song position (A2V, or an older Lip-Sync take that the
    user keeps until „Przelicz ujęcia Lip-Sync”)."""
    ls = (video_rec or {}).get("lipsync") or {}
    return bool(ls.get("active")) and ls.get("audio_start_s") is not None and \
        abs(float(ls["audio_start_s"]) - float(start_s)) <= tolerance_s


def is_a2v_take(video_rec: dict | None) -> bool:
    return ((video_rec or {}).get("lipsync") or {}).get("engine") == ENGINE
