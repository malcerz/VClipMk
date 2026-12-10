"""1.0.6: Mandatory vocal activity map (``vocal_timeline.json``).

Combines all available evidence without assuming that missing subtitles prove
the absence of vocals (shouts, vocalizations, ad-libs, whispers):

* ``lyrics_alignment.json`` (lines, word timestamps, status, flags,
  ``instrumental_regions``, ``unidentified_fragments``, ``vocal_activity``);
* ``lyrics_alignment.srt`` (optional cross-check; already offset-adjusted);
* manual corrections (``status == "manual"`` lines/words + ``manual_overrides``);
* Demucs isolated vocals (``cache/lyrics/<sha256>/sep-*/vocals.wav``);
* SongFormer structure (``analysis.json`` sections / ``segments_detailed``);
* optional mix RMS curve from ``analysis.json`` (for silence detection).

``global_offset_seconds`` from ``lyrics_alignment.json`` is applied **exactly once**
to raw JSON timestamps (never to SRT timestamps, which already include it).

Vocal activity states:
* ``instrumental`` — instruments only, no vocals;
* ``singing``      — active singing / shouted vocals;
* ``spoken``       — spoken word / recitation / rap;
* ``whispered``    — quiet breathy whisper;
* ``uncertain``    — ambiguous vocal activity, unidentified fragments, or
                     possible ad-libs / bleed where singing lips must be avoided;
* ``silence``      — silence / near-silence.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from src import paths

STATES = ("instrumental", "singing", "spoken", "whispered", "uncertain", "silence")
STATE_PL = {
    "instrumental": "Instrumentalny",
    "singing": "Śpiew",
    "spoken": "Mowa / recytacja",
    "whispered": "Szept",
    "uncertain": "Niepewny (możliwy wokal / okrzyk)",
    "silence": "Cisza",
}
STATE_COLOR = {
    "instrumental": "#3B82F6",  # blue
    "singing": "#EF4444",       # red
    "spoken": "#F59E0B",        # amber
    "whispered": "#A855F7",     # purple
    "uncertain": "#EAB308",     # yellow
    "silence": "#6B7280",       # gray
}
VOCAL_STATES = {"singing", "spoken", "whispered"}
NON_VOCAL_STATES = {"instrumental", "silence"}

VOCAL_ROLES = (
    "instrumental",
    "singing",
    "singing_male",
    "singing_female",
    "spoken",
    "whispered",
    "uncertain",
    "silence",
)
VOCAL_ROLE_PL = {
    "instrumental": "Występ instrumentalny",
    "singing": "Śpiew (płeć głosu nieokreślona)",
    "singing_male": "Śpiewający wokalista",
    "singing_female": "Śpiewająca wokalistka",
    "spoken": "Mowa",
    "whispered": "Szept",
    "uncertain": "Niepewna aktywność wokalna",
    "silence": "Cisza",
}

INSTRUMENTAL_SECTION_TYPES = {"intro", "inst", "instrumental", "solo", "break", "outro", "interlude"}
SILENCE_SECTION_TYPES = {"silence"}

WHISPER_RE = re.compile(r"\b(whisper(?:ed|ing|s)?|szept(?:em|y|ać)?|hushed|breathy)\b", re.I)
SPOKEN_RE = re.compile(r"\b(spoken|recit(?:ed|ation)|narrat(?:ed|ion)|mówion\w*|recytacj\w*|rap(?:ped|ping)?)\b", re.I)
SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)

GRID_HOP = 0.10  # 100 ms grid (~2.4 frames at 24 fps)


def timeline_path(project_dir: str | Path) -> Path:
    return Path(project_dir) / "vocal_timeline.json"


def _parse_srt(srt_path: Path | None) -> list[dict]:
    """Parse an SRT file into [{start, end, text}]. SRT timestamps already include global_offset_seconds."""
    if not srt_path or not srt_path.exists():
        return []
    try:
        raw = srt_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    entries = []
    blocks = re.split(r"\r?\n\r?\n+", raw.strip())
    for blk in blocks:
        lines = [l.strip() for l in blk.splitlines() if l.strip()]
        if len(lines) < 2:
            continue
        m = None
        text_idx = 1
        for i, l in enumerate(lines):
            m = SRT_TIME_RE.search(l)
            if m:
                text_idx = i + 1
                break
        if not m:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = (int(x) for x in m.groups())
        t0 = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
        t1 = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0
        txt = " ".join(lines[text_idx:]).strip()
        if t1 > t0:
            entries.append({"start": round(t0, 3), "end": round(t1, 3), "text": txt})
    return entries


def find_demucs_vocals(sha256: str | None) -> Path | None:
    if not sha256:
        return None
    cache_dir = paths.CACHE / "lyrics" / str(sha256)
    if not cache_dir.exists():
        return None
    cands = sorted(cache_dir.glob("sep-*/vocals.wav"))
    return cands[-1] if cands else None


def _estimate_f0_hz(y: np.ndarray, sr: int, t0: float, t1: float) -> float | None:
    """Fast autocorrelation pitch estimate (Hz) on a vocal segment [t0, t1] in 75–420 Hz."""
    i0 = max(0, int(t0 * sr))
    i1 = min(len(y), int(t1 * sr))
    seg = y[i0:i1]
    win = int(0.04 * sr)  # 40 ms
    hop = int(0.02 * sr)  # 20 ms
    if len(seg) < win:
        return None
    min_lag = max(1, int(sr / 420.0))
    max_lag = min(win - 1, int(sr / 75.0))
    f0s = []
    for pos in range(0, len(seg) - win, hop):
        frame = seg[pos:pos + win]
        rms = float(np.sqrt(np.mean(frame * frame)))
        if rms < 0.015:
            continue
        frame = frame - float(np.mean(frame))
        ac = np.correlate(frame, frame, mode="full")[win - 1:]
        if ac[0] <= 1e-8:
            continue
        sub = ac[min_lag:max_lag + 1]
        if len(sub) == 0:
            continue
        pk = int(np.argmax(sub))
        if sub[pk] / ac[0] >= 0.35:
            f0s.append(sr / float(min_lag + pk))
    if len(f0s) < 3:
        return None
    return float(np.median(f0s))


def _gender_from_f0(f0_hz: float | None, analysis_gender: str | None = None) -> str:
    if f0_hz is not None:
        if f0_hz <= 165.0:
            return "male"
        if f0_hz >= 205.0:
            return "female"
    if analysis_gender in ("male", "female"):
        return analysis_gender
    return "uncertain"


def _analysis_vocal_gender(analysis: dict | None) -> str | None:
    if not analysis:
        return None
    mf = (analysis.get("music_flamingo") or {}).get("answers") or {}
    v = " ".join(str(x or "") for x in (analysis.get("vocals"), mf.get("vocals")))
    has_f = bool(re.search(r"\b(female|woman|women|soprano|alto|wokalistka|żeński)\b", v, re.I))
    has_m = bool(re.search(r"\b(male|man|men|baritone|tenor|bass voice|wokalista|męski)\b", v, re.I))
    if has_f and not has_m:
        return "female"
    if has_m and not has_f:
        return "male"
    return None


def _analyze_vocals_wav(vocals_wav: Path, duration: float, hop: float = GRID_HOP) -> dict | None:
    """Decode Demucs isolated vocals and compute per-bin RMS, harmonicity, and spectral flatness."""
    try:
        from src.lyrics import audio as LA
        y = LA.decode(vocals_wav, sr=16000, channels=1)
    except Exception:
        return None
    if len(y) == 0:
        return None
    sr = 16000
    env, _ = LA.rms_envelope(y, sr, hop_s=hop)
    if len(env) == 0:
        return None
    p90 = float(np.percentile(env, 90))
    p95 = float(np.percentile(env, 95))
    # Compute coarse 0.5s harmonicity & spectral flatness for voice character
    n_bins = max(1, int(np.ceil(duration / hop)))
    rel_rms = np.zeros(n_bins, dtype=np.float32)
    m = min(n_bins, len(env))
    denom = max(p90, 1e-5)
    rel_rms[:m] = env[:m] / denom

    harm = np.full(n_bins, -1.0, dtype=np.float32)
    flat = np.full(n_bins, -1.0, dtype=np.float32)
    step_s = 0.5
    step_bins = max(1, int(round(step_s / hop)))
    for b0 in range(0, n_bins, step_bins):
        t0 = b0 * hop
        t1 = min(duration, t0 + step_s)
        if t1 - t0 < 0.2:
            continue
        # Only compute expensive autocorrelation when there is some signal
        seg_max = float(rel_rms[b0:min(n_bins, b0 + step_bins)].max())
        if seg_max < 0.025:
            continue
        vc = LA.voice_character(y, sr, t0, t1)
        if vc:
            b1 = min(n_bins, b0 + step_bins)
            harm[b0:b1] = float(vc["harmonicity"])
            flat[b0:b1] = float(vc["spectral_flatness_loud"])

    return {
        "path": str(vocals_wav),
        "p90_rms": round(p90, 6),
        "p95_rms": round(p95, 6),
        "rel_rms": rel_rms,
        "harmonicity": harm,
        "flatness": flat,
        "samples": y,
        "sr": sr,
    }


def _mix_energy_on_grid(analysis: dict | None, n_bins: int, hop: float = GRID_HOP) -> np.ndarray | None:
    ec = (analysis or {}).get("energy_curve") or {}
    ts = ec.get("time_seconds") or []
    rms = ec.get("rms") or []
    if not ts or not rms or len(ts) != len(rms):
        return None
    arr_t = np.asarray(ts, dtype=np.float64)
    arr_r = np.asarray(rms, dtype=np.float64)
    p95 = float(np.percentile(arr_r, 95))
    if p95 <= 1e-9:
        return np.zeros(n_bins, dtype=np.float32)
    grid_t = (np.arange(n_bins, dtype=np.float64) + 0.5) * hop
    interp = np.interp(grid_t, arr_t, arr_r / p95, left=0.0, right=0.0)
    return interp.astype(np.float32)


def _sections_from_analysis(analysis: dict | None) -> list[dict]:
    a = analysis or {}
    segs = (a.get("segments_detailed") or {}).get("items") or []
    if not segs:
        segs = (a.get("sections") or {}).get("items") or []
    out = []
    for s in segs:
        out.append({
            "id": s.get("id") or f"S{s.get('index', 0):02d}",
            "type": str(s.get("type") or s.get("label") or "").lower().strip(),
            "start": float(s.get("start") or 0.0),
            "end": float(s.get("end") or 0.0),
            "silent": bool(s.get("silent", False)),
        })
    return out


def _apply_offset_once(t: float | None, offset: float, duration: float) -> float | None:
    if t is None:
        return None
    return round(min(duration, max(0.0, float(t) + offset)), 4)


def _line_voice_style(line: dict, section_hints: str = "") -> str:
    """Detect explicit whisper/spoken cues in line text, flags, or section hints."""
    txt = str(line.get("text") or "")
    flags = " ".join(str(f) for f in (line.get("flags") or []))
    combined = f"{txt} {flags} {section_hints}"
    if WHISPER_RE.search(combined):
        return "whispered"
    if SPOKEN_RE.search(combined):
        return "spoken"
    return "singing"


def build_vocal_timeline(
    project_dir: str | Path,
    analysis: dict | None = None,
    alignment: dict | None = None,
    srt_path: str | Path | None = None,
    vocals_wav: str | Path | None = None,
    manual_overrides: list[dict] | None = None,
    save: bool = True,
) -> dict:
    """Build (and optionally persist) ``vocal_timeline.json`` for a project."""
    pdir = Path(project_dir)
    if analysis is None:
        ap = pdir / "analysis.json"
        if ap.exists():
            analysis = json.loads(ap.read_text(encoding="utf-8"))
        else:
            analysis = {}
    if alignment is None:
        lp = pdir / "lyrics" / "lyrics_alignment.json"
        if lp.exists():
            alignment = json.loads(lp.read_text(encoding="utf-8"))

    # Preserve existing manual_overrides unless explicitly passed
    existing_path = timeline_path(pdir)
    if manual_overrides is None and existing_path.exists():
        try:
            old = json.loads(existing_path.read_text(encoding="utf-8"))
            manual_overrides = list(old.get("manual_overrides") or [])
        except Exception:
            manual_overrides = []
    manual_overrides = list(manual_overrides or [])

    audio_meta = (analysis or {}).get("audio") or (alignment or {}).get("audio") or {}
    duration = float(
        audio_meta.get("duration_seconds")
        or ((analysis or {}).get("analysis_facts") or {}).get("duration_seconds")
        or 0.0
    )
    if duration <= 0.0 and alignment:
        ends = [float(ln.get("end") or 0.0) for ln in alignment.get("lines") or [] if ln.get("end") is not None]
        duration = max(ends) if ends else 1.0
    duration = max(0.1, duration)

    sha = audio_meta.get("sha256")
    offset = float((alignment or {}).get("global_offset_seconds") or 0.0)

    # SRT cross-check (already has global_offset_seconds applied — NEVER add offset again)
    srt_p = Path(srt_path) if srt_path else (pdir / "lyrics" / "lyrics_alignment.srt")
    srt_entries = _parse_srt(srt_p if srt_p.exists() else None)

    # Optional ACE-Step metadata hints (only for whisper/spoken hints, never replacing audio timing)
    acestep_hints = ""
    am_p = pdir / "acestep_metadata.json"
    if am_p.exists():
        try:
            am = json.loads(am_p.read_text(encoding="utf-8"))
            acestep_hints = " ".join(str(s.get("hints") or "") for s in (am.get("sections") or []))
        except Exception:
            pass

    # Demucs isolated vocals
    vw = Path(vocals_wav) if vocals_wav else find_demucs_vocals(sha)
    demucs = _analyze_vocals_wav(vw, duration, hop=GRID_HOP) if (vw and vw.exists()) else None

    sections = _sections_from_analysis(analysis)
    n_bins = max(1, int(np.ceil(duration / GRID_HOP)))
    mix_rel = _mix_energy_on_grid(analysis, n_bins, hop=GRID_HOP)

    # Shift lyrics alignment timestamps by global_offset_seconds EXACTLY ONCE
    timed_lines = []
    if alignment:
        for ln in alignment.get("lines") or []:
            st = _apply_offset_once(ln.get("start"), offset, duration)
            en = _apply_offset_once(ln.get("end"), offset, duration)
            if st is None or en is None or en <= st:
                # Try word-level bounds if line bounds are missing
                words = [w for w in (ln.get("words") or []) if w.get("start") is not None and w.get("end") is not None]
                if words:
                    st = _apply_offset_once(min(float(w["start"]) for w in words), offset, duration)
                    en = _apply_offset_once(max(float(w["end"]) for w in words), offset, duration)
            if st is not None and en is not None and en > st:
                timed_lines.append({
                    "id": ln.get("id") or f"L{len(timed_lines) + 1:03d}",
                    "start": st,
                    "end": en,
                    "status": ln.get("status") or "aligned",
                    "flags": list(ln.get("flags") or []),
                    "text": ln.get("text") or "",
                    "style_hint": _line_voice_style(ln),
                })

    # If no timed lines from JSON but SRT exists, use SRT (offset NOT added again)
    if not timed_lines and srt_entries:
        for i, e in enumerate(srt_entries, 1):
            timed_lines.append({
                "id": f"SRT_{i:03d}",
                "start": min(duration, max(0.0, e["start"])),
                "end": min(duration, max(0.0, e["end"])),
                "status": "aligned",
                "flags": ["from_srt"],
                "text": e["text"],
                "style_hint": _line_voice_style({"text": e["text"]}),
            })

    inst_regions = [
        {
            "start": _apply_offset_once(r.get("start"), offset, duration) or 0.0,
            "end": _apply_offset_once(r.get("end"), offset, duration) or 0.0,
        }
        for r in ((alignment or {}).get("instrumental_regions") or [])
        if r.get("start") is not None and r.get("end") is not None
    ]
    unid_regions = [
        {
            "start": _apply_offset_once(u.get("start"), offset, duration) or 0.0,
            "end": _apply_offset_once(u.get("end"), offset, duration) or 0.0,
            "kind": u.get("kind") or "unidentified",
        }
        for u in ((alignment or {}).get("unidentified_fragments") or [])
        if u.get("start") is not None and u.get("end") is not None
    ]

    # Classify each 100 ms bin
    bin_state = ["instrumental"] * n_bins
    bin_conf = [0.6] * n_bins
    bin_source = ["default"] * n_bins
    bin_reason = ["Brak sygnału wokalnego"] * n_bins
    bin_lines: list[list[str]] = [[] for _ in range(n_bins)]
    bin_manual = [False] * n_bins

    # Check if the whole track is declared purely instrumental (no lyrics and no Demucs vocals)
    has_any_lyrics = bool(timed_lines)
    demucs_has_vocals = bool(demucs and demucs["p90_rms"] > 0.004)

    for b in range(n_bins):
        t0 = b * GRID_HOP
        t1 = min(duration, (b + 1) * GRID_HOP)
        tmid = 0.5 * (t0 + t1)

        # 1. SongFormer section at tmid
        sec = next((s for s in sections if s["start"] - 1e-6 <= tmid < s["end"]), None)
        sec_type = (sec or {}).get("type", "")
        in_silence_sec = (sec_type in SILENCE_SECTION_TYPES) or bool((sec or {}).get("silent"))
        in_inst_sec = sec_type in INSTRUMENTAL_SECTION_TYPES

        # 2. Mix & Demucs energy at bin b
        m_rms = float(mix_rel[b]) if mix_rel is not None else None
        v_rms = float(demucs["rel_rms"][b]) if demucs is not None else None
        v_harm = float(demucs["harmonicity"][b]) if demucs is not None else -1.0
        v_flat = float(demucs["flatness"][b]) if demucs is not None else -1.0

        # 3. Overlapping timed lyrics lines
        ov_lines = [ln for ln in timed_lines if ln["start"] < t1 and t0 < ln["end"]]
        bin_lines[b] = [ln["id"] for ln in ov_lines]

        # 4. Overlapping P2 instrumental_regions and unidentified_fragments
        in_p2_inst = any(r["start"] < t1 and t0 < r["end"] for r in inst_regions)
        in_unid = any(u["start"] < t1 and t0 < u["end"] for u in unid_regions)

        # Decision hierarchy
        # A. Silence: SongFormer silence section OR mix near zero with no lyrics
        if not ov_lines and not in_unid and (
            in_silence_sec or (m_rms is not None and m_rms < 0.02 and (v_rms is None or v_rms < 0.05))
        ):
            bin_state[b] = "silence"
            bin_conf[b] = 0.92 if in_silence_sec else 0.80
            bin_source[b] = "songformer+mix" if in_silence_sec else "mix_rms"
            bin_reason[b] = "Cisza (SongFormer / bardzo niski poziom sygnału)"
            continue

        # B. Active timed lyrics line
        if ov_lines:
            primary = ov_lines[0]
            st_kind = primary["status"]
            style = primary["style_hint"]
            # Refine singing vs spoken vs whispered from Demucs voice character when available
            if style == "singing" and v_rms is not None and demucs_has_vocals:
                if v_rms < 0.25 and v_harm >= 0 and v_harm < 0.35 and v_flat > 0.15:
                    style = "whispered"
                elif v_rms >= 0.25 and v_harm >= 0 and v_harm < 0.30 and "shouted_vocal" not in primary["flags"]:
                    style = "spoken"

            if st_kind in ("manual", "aligned"):
                bin_state[b] = style
                bin_conf[b] = 0.95 if st_kind == "manual" else 0.88
                bin_source[b] = "lyrics_manual" if st_kind == "manual" else "lyrics_aligned+demucs"
                bin_reason[b] = f"Wers {primary['id']} ({st_kind})"
            else:
                # Uncertain line: if Demucs confirms strong vocal energy, mark singing/style with medium conf;
                # otherwise mark uncertain so we don't force frontal lip-sync on weak evidence
                if v_rms is not None and demucs_has_vocals and v_rms >= 0.28:
                    bin_state[b] = style
                    bin_conf[b] = 0.68
                    bin_source[b] = "lyrics_uncertain+demucs"
                    bin_reason[b] = f"Wers {primary['id']} (niepewny, potwierdzony energią wokalu Demucs)"
                else:
                    bin_state[b] = "uncertain"
                    bin_conf[b] = 0.45
                    bin_source[b] = "lyrics_uncertain"
                    bin_reason[b] = f"Wers {primary['id']} o niepewnej synchronizacji"
            continue

        # C. Unidentified fragment (extra words / vocalizations detected by Whisper/P2 outside lyrics)
        if in_unid:
            if v_rms is not None and demucs_has_vocals and v_rms >= 0.35:
                bin_state[b] = "uncertain"
                bin_conf[b] = 0.55
                bin_source[b] = "unidentified_fragment+demucs"
                bin_reason[b] = "Nierozpoznany fragment wokalny (możliwy śpiew / okrzyk / wokaliza)"
            else:
                bin_state[b] = "uncertain"
                bin_conf[b] = 0.45
                bin_source[b] = "unidentified_fragment"
                bin_reason[b] = "Nierozpoznany fragment (brak w tekście, możliwy wokal)"
            continue

        # D. No lyrics line and no unidentified fragment — use Demucs + SongFormer + P2 instrumental_regions!
        # NEVER treat missing subtitles alone as absolute proof of no vocals!
        if demucs is not None and demucs_has_vocals:
            if in_inst_sec:
                # Inside SongFormer intro/inst/solo/outro: allow minor guitar/instrument bleed up to 0.28*p90
                if v_rms >= 0.42:
                    bin_state[b] = "uncertain"
                    bin_conf[b] = 0.55
                    bin_source[b] = "demucs_in_inst_section"
                    bin_reason[b] = f"Silny sygnał na ścieżce wokalu w sekcji {sec_type} (możliwy okrzyk / wokaliza)"
                else:
                    bin_state[b] = "instrumental"
                    bin_conf[b] = 0.90 if (in_p2_inst or v_rms < 0.15) else 0.80
                    bin_source[b] = "songformer+demucs"
                    bin_reason[b] = f"Sekcja instrumentalna ({sec_type}) bez wokalu"
            else:
                # Non-instrumental section (verse/chorus/bridge) without a subtitle line
                if v_rms >= 0.40:
                    # Strong vocal energy outside subtitles -> likely shout / vocalization / sustained note
                    if v_harm >= 0 and v_harm < 0.32 and v_flat > 0.18:
                        bin_state[b] = "spoken"
                        bin_conf[b] = 0.58
                        bin_source[b] = "demucs_vocal_energy"
                        bin_reason[b] = "Aktywność głosowa (mowa/okrzyk) poza napisami"
                    else:
                        bin_state[b] = "uncertain"
                        bin_conf[b] = 0.58
                        bin_source[b] = "demucs_vocal_energy"
                        bin_reason[b] = "Sygnał wokalny Demucs poza napisami (wokaliza / okrzyk / przedłużenie frazy)"
                elif v_rms >= 0.16:
                    # Moderate energy in a vocal section — could be whisper, quiet vocalization, or bleed
                    if v_harm >= 0 and v_harm < 0.33 and v_flat > 0.16:
                        bin_state[b] = "whispered"
                        bin_conf[b] = 0.52
                        bin_source[b] = "demucs_whisper_heuristic"
                        bin_reason[b] = "Cichy szmerowy sygnał na ścieżce wokalu (możliwy szept)"
                    else:
                        bin_state[b] = "uncertain"
                        bin_conf[b] = 0.48
                        bin_source[b] = "demucs_ambiguous"
                        bin_reason[b] = "Umiarkowana energia na ścieżce wokalu (niepewne — unikaj zbliżeń ust)"
                else:
                    # Low Demucs vocal energy (< 0.16 * p90) -> instrumental break!
                    bin_state[b] = "instrumental"
                    bin_conf[b] = 0.86 if in_p2_inst else 0.78
                    bin_source[b] = "demucs+p2_inst" if in_p2_inst else "demucs_low_vocal"
                    bin_reason[b] = "Przerwa instrumentalna (niska energia izolowanego wokalu)"
        else:
            # No Demucs vocals available
            if in_inst_sec or in_p2_inst or not has_any_lyrics:
                bin_state[b] = "instrumental"
                bin_conf[b] = 0.80 if (in_inst_sec or in_p2_inst) else 0.65
                bin_source[b] = "songformer_or_p2"
                bin_reason[b] = f"Fragment instrumentalny ({sec_type or 'brak tekstu'})"
            else:
                # Gap in a vocal section without Demucs -> mark uncertain rather than falsely claiming instrumental
                bin_state[b] = "uncertain"
                bin_conf[b] = 0.45
                bin_source[b] = "no_subtitles_no_demucs"
                bin_reason[b] = "Brak napisów w sekcji wokalnej (brak ścieżki Demucs — stan niepewny)"

    # Apply manual overrides (highest priority)
    for ov in manual_overrides:
        st_ov = str(ov.get("state") or "").strip().lower()
        if st_ov not in STATES:
            continue
        a = max(0.0, float(ov.get("start") or 0.0))
        b_end = min(duration, float(ov.get("end") or 0.0))
        if b_end <= a:
            continue
        i0 = max(0, int(np.floor(a / GRID_HOP)))
        i1 = min(n_bins, int(np.ceil(b_end / GRID_HOP)))
        note = str(ov.get("note_pl") or "Korekta ręczna użytkownika").strip()
        for idx in range(i0, i1):
            bin_state[idx] = st_ov
            bin_conf[idx] = 1.0
            bin_source[idx] = "manual_override"
            bin_reason[idx] = note
            bin_manual[idx] = True

    # Smooth tiny 1-bin (100 ms) glitches between identical neighbours (unless manual)
    for idx in range(1, n_bins - 1):
        if not bin_manual[idx] and bin_state[idx - 1] == bin_state[idx + 1] and bin_state[idx] != bin_state[idx - 1]:
            if not bin_lines[idx]:
                bin_state[idx] = bin_state[idx - 1]
                bin_conf[idx] = min(bin_conf[idx - 1], bin_conf[idx + 1])

    # Merge contiguous bins with the same state into regions
    regions = []
    cur_start = 0
    for idx in range(1, n_bins + 1):
        same = (
            idx < n_bins
            and bin_state[idx] == bin_state[cur_start]
            and bin_manual[idx] == bin_manual[cur_start]
        )
        if not same:
            t0 = round(cur_start * GRID_HOP, 3)
            t1 = round(min(duration, idx * GRID_HOP), 3)
            st_name = bin_state[cur_start]
            confs = bin_conf[cur_start:idx]
            lids = sorted({x for sub in bin_lines[cur_start:idx] for x in sub})
            regions.append({
                "id": f"VT_{len(regions) + 1:03d}",
                "start": t0,
                "end": t1,
                "duration": round(t1 - t0, 3),
                "state": st_name,
                "state_pl": STATE_PL[st_name],
                "confidence": round(sum(confs) / max(1, len(confs)), 3),
                "mouth_sync_required": st_name in VOCAL_STATES,
                "allow_singing_lips": st_name in VOCAL_STATES,
                "source": bin_source[cur_start],
                "reason_pl": bin_reason[cur_start],
                "line_ids": lids,
                "manual": bool(bin_manual[cur_start]),
            })
            cur_start = idx

    # 1.0.11 / 1.0.12: Annotate each region with vocal_role without ever losing vocal activity when gender is uncertain
    an_gender = _analysis_vocal_gender(analysis)
    voc_y = demucs.get("samples") if isinstance(demucs, dict) else None
    voc_sr = int(demucs.get("sr", 16000)) if isinstance(demucs, dict) else 16000
    f0_all: list[float] = []
    gender_secs = {"male": 0.0, "female": 0.0, "uncertain": 0.0}
    for r in regions:
        st_name = r["state"]
        f0 = None
        g = "uncertain"
        if st_name in VOCAL_STATES:
            if voc_y is not None and r["duration"] >= 0.25:
                f0 = _estimate_f0_hz(voc_y, voc_sr, r["start"], r["end"])
                if f0 is not None:
                    f0_all.append(f0)
            g = _gender_from_f0(f0, an_gender)
            gender_secs[g] = gender_secs.get(g, 0.0) + r["duration"]
        if st_name == "singing":
            role = "singing_male" if g == "male" else "singing_female" if g == "female" else "singing"
        elif st_name in ("instrumental", "spoken", "whispered", "uncertain", "silence"):
            role = st_name
        else:
            role = "uncertain"
        r["vocal_role"] = role
        r["vocal_role_pl"] = VOCAL_ROLE_PL.get(role, STATE_PL.get(st_name, st_name))
        r["voice_gender"] = g if st_name in VOCAL_STATES else None
        r["median_f0_hz"] = round(f0, 1) if f0 is not None else None

    # Summary statistics per state
    totals = {s: 0.0 for s in STATES}
    for r in regions:
        totals[r["state"]] += r["duration"]
    if gender_secs["male"] > gender_secs["female"] * 1.25 and gender_secs["male"] > 0.5:
        dom_gender = "male"
    elif gender_secs["female"] > gender_secs["male"] * 1.25 and gender_secs["female"] > 0.5:
        dom_gender = "female"
    elif an_gender in ("male", "female"):
        dom_gender = an_gender
    else:
        dom_gender = "uncertain"
    summary = {
        "duration_seconds": round(duration, 3),
        "region_count": len(regions),
        "seconds_by_state": {k: round(v, 3) for k, v in totals.items()},
        "share_by_state": {k: round(v / max(0.001, duration), 4) for k, v in totals.items()},
        "has_vocals": any(totals[s] > 0.2 for s in VOCAL_STATES) or totals["uncertain"] > 0.2,
        "voice_summary": {
            "dominant_gender": dom_gender,
            "median_f0_hz": round(float(np.median(f0_all)), 1) if f0_all else None,
            "seconds_by_gender": {k: round(v, 3) for k, v in gender_secs.items()},
            "singing_seconds": round(totals["singing"], 3),
        },
    }

    tl = {
        "format": "vclipmk.vocal_timeline",
        "format_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "audio": {
            "path": audio_meta.get("path"),
            "name": audio_meta.get("name"),
            "sha256": sha,
            "duration_seconds": round(duration, 4),
        },
        "global_offset_seconds": round(offset, 4),
        "offset_applied_once": True,
        "sources": {
            "lyrics_alignment": bool(alignment),
            "lyrics_srt": bool(srt_entries),
            "demucs_vocals": str(vw) if (vw and vw.exists()) else None,
            "songformer_sections": len(sections),
            "manual_overrides": len(manual_overrides),
        },
        "states": list(STATES),
        "summary": summary,
        "regions": regions,
        "manual_overrides": manual_overrides,
    }

    if save:
        p = paths.ensure_inside(timeline_path(pdir), "zapis vocal_timeline.json")
        p.write_text(json.dumps(tl, ensure_ascii=False, indent=2), encoding="utf-8")
    return tl


def ensure_schema_fields(tl: dict, analysis: dict | None = None) -> tuple[dict, bool]:
    """1.0.12: Backfill 1.0.11+ vocal_role / voice_summary fields onto older cached vocal_timeline.json
    without discarding existing regions or manual_overrides."""
    changed = False
    an_gender = _analysis_vocal_gender(analysis)
    regions = tl.get("regions") or []
    gender_secs = {"male": 0.0, "female": 0.0, "uncertain": 0.0}
    f0_all: list[float] = []
    singing_secs = 0.0

    for r in regions:
        st_name = str(r.get("state") or "uncertain")
        dur = float(r.get("duration") or max(0.0, float(r.get("end") or 0.0) - float(r.get("start") or 0.0)))
        if st_name == "singing":
            singing_secs += dur
        f0 = r.get("median_f0_hz")
        if f0 is not None:
            f0_all.append(float(f0))
        if st_name in VOCAL_STATES:
            g = r.get("voice_gender")
            if g not in ("male", "female", "uncertain"):
                g = _gender_from_f0(f0, an_gender)
                r["voice_gender"] = g
                changed = True
            gender_secs[g] = gender_secs.get(g, 0.0) + dur
        else:
            if "voice_gender" not in r:
                r["voice_gender"] = None
                changed = True
            g = None
        if "median_f0_hz" not in r:
            r["median_f0_hz"] = None
            changed = True
        if not r.get("vocal_role") or (st_name == "singing" and r.get("vocal_role") == "uncertain"):
            if st_name == "singing":
                role = "singing_male" if g == "male" else "singing_female" if g == "female" else "singing"
            elif st_name in ("instrumental", "spoken", "whispered", "uncertain", "silence"):
                role = st_name
            else:
                role = "uncertain"
            r["vocal_role"] = role
            r["vocal_role_pl"] = VOCAL_ROLE_PL.get(role, STATE_PL.get(st_name, st_name))
            changed = True
        elif "vocal_role_pl" not in r:
            r["vocal_role_pl"] = VOCAL_ROLE_PL.get(r["vocal_role"], STATE_PL.get(st_name, st_name))
            changed = True

    summ = tl.setdefault("summary", {})
    if "voice_summary" not in summ:
        if gender_secs["male"] > gender_secs["female"] * 1.25 and gender_secs["male"] > 0.5:
            dom_gender = "male"
        elif gender_secs["female"] > gender_secs["male"] * 1.25 and gender_secs["female"] > 0.5:
            dom_gender = "female"
        elif an_gender in ("male", "female"):
            dom_gender = an_gender
        else:
            dom_gender = "uncertain"
        summ["voice_summary"] = {
            "dominant_gender": dom_gender,
            "median_f0_hz": round(float(np.median(f0_all)), 1) if f0_all else None,
            "seconds_by_gender": {k: round(v, 3) for k, v in gender_secs.items()},
            "singing_seconds": round(singing_secs, 3),
        }
        changed = True
    return tl, changed


def load_or_build(
    project_dir: str | Path,
    analysis: dict | None = None,
    alignment: dict | None = None,
    rebuild: bool = False,
) -> dict:
    """Load ``vocal_timeline.json`` if valid and up-to-date, otherwise build and save it."""
    pdir = Path(project_dir)
    p = timeline_path(pdir)
    if not rebuild and p.exists():
        try:
            tl = json.loads(p.read_text(encoding="utf-8"))
            if tl.get("format") == "vclipmk.vocal_timeline" and tl.get("regions"):
                # Verify global_offset_seconds matches current lyrics_alignment if provided
                if alignment is not None:
                    cur_off = round(float(alignment.get("global_offset_seconds") or 0.0), 4)
                    if abs(cur_off - float(tl.get("global_offset_seconds") or 0.0)) > 1e-3:
                        return build_vocal_timeline(pdir, analysis=analysis, alignment=alignment, save=True)
                tl, changed = ensure_schema_fields(tl, analysis=analysis)
                if changed:
                    try:
                        out_p = paths.ensure_inside(p, "aktualizacja vocal_timeline.json")
                        out_p.write_text(json.dumps(tl, ensure_ascii=False, indent=2), encoding="utf-8")
                    except OSError:
                        pass
                return tl
        except (OSError, ValueError, TypeError):
            pass
    return build_vocal_timeline(pdir, analysis=analysis, alignment=alignment, save=True)


def apply_manual_override(
    project_dir: str | Path,
    start: float,
    end: float,
    state: str,
    note_pl: str = "",
) -> dict:
    """Add a user manual override for [start, end) and rebuild ``vocal_timeline.json``."""
    st = str(state or "").strip().lower()
    if st not in STATES:
        raise ValueError(f"Nieznany stan wokalny: {state!r}. Dozwolone: {', '.join(STATES)}")
    a, b = float(start), float(end)
    if b <= a:
        raise ValueError("Koniec przedziału musi być większy od początku.")
    pdir = Path(project_dir)
    cur = load_or_build(pdir)
    ovs = list(cur.get("manual_overrides") or [])
    ovs.append({
        "start": round(a, 3),
        "end": round(b, 3),
        "state": st,
        "note_pl": note_pl.strip() or f"Korekta ręczna: {STATE_PL[st]}",
    })
    return build_vocal_timeline(pdir, manual_overrides=ovs, save=True)


def clear_manual_overrides(project_dir: str | Path) -> dict:
    return build_vocal_timeline(Path(project_dir), manual_overrides=[], save=True)


def query_interval(timeline: dict | None, t0: float, t1: float) -> dict:
    """Query vocal activity over [t0, t1).

    Returns per-state fractions, dominant state, and safe recommendations for
    band clip framing and vocal_mode.
    """
    t0, t1 = float(t0), float(t1)
    dur = max(1e-6, t1 - t0)
    fracs = {s: 0.0 for s in STATES}
    confs = []
    line_ids = []
    if not timeline or not timeline.get("regions"):
        return {
            "start": round(t0, 4),
            "end": round(t1, 4),
            "dominant_state": "uncertain",
            "fractions": {**fracs, "uncertain": 1.0},
            "has_vocals": False,
            "has_singing": False,
            "has_spoken": False,
            "has_whisper": False,
            "is_instrumental": False,
            "is_silence": False,
            "is_uncertain": True,
            "allow_singing_lips": False,
            "recommended_vocal_mode": "unknown",
            "sync_confidence": 0.0,
            "line_ids": [],
        }

    for r in timeline["regions"]:
        lo = max(t0, float(r["start"]))
        hi = min(t1, float(r["end"]))
        if hi <= lo:
            continue
        w = (hi - lo) / dur
        st = r.get("state") or "uncertain"
        if st in fracs:
            fracs[st] += w
        confs.append((float(r.get("confidence") or 0.5), w))
        for lid in r.get("line_ids") or []:
            if lid not in line_ids:
                line_ids.append(lid)

    tot_w = sum(w for _, w in confs)
    if tot_w < 0.999:
        fracs["uncertain"] += max(0.0, 1.0 - tot_w)
    conf = sum(c * w for c, w in confs) / max(1e-6, tot_w) if confs else 0.0

    voc_share = fracs["singing"] + fracs["spoken"] + fracs["whispered"]
    inst_share = fracs["instrumental"] + fracs["silence"]
    dominant = max(STATES, key=lambda s: fracs[s])

    # Strict rule: singing/spoken/whispered lips ONLY when vocal state actually dominates
    # and instrumental/silence doesn't dominate the shot!
    if fracs["singing"] >= 0.35 and inst_share < 0.55:
        rec_mode = "singing"
        allow_lips = True
    elif fracs["spoken"] >= 0.35 and inst_share < 0.55:
        rec_mode = "spoken"
        allow_lips = True
    elif fracs["whispered"] >= 0.35 and inst_share < 0.55:
        rec_mode = "whispered"
        allow_lips = True
    elif inst_share >= 0.70 and voc_share < 0.10:
        rec_mode = "no_vocals"
        allow_lips = False
    else:
        # Uncertain or mixed boundary -> prefer instrumentalists / no visible lips
        rec_mode = "no_vocals" if (voc_share < 0.15 and fracs["uncertain"] < 0.35) else "unknown"
        allow_lips = False

    return {
        "start": round(t0, 4),
        "end": round(t1, 4),
        "dominant_state": dominant,
        "fractions": {k: round(v, 4) for k, v in fracs.items()},
        "has_vocals": voc_share >= 0.20,
        "has_singing": fracs["singing"] >= 0.20,
        "has_spoken": fracs["spoken"] >= 0.20,
        "has_whisper": fracs["whispered"] >= 0.20,
        "is_instrumental": inst_share >= 0.70 and voc_share < 0.10 and fracs["uncertain"] < 0.25,
        "is_silence": fracs["silence"] >= 0.70,
        "is_uncertain": fracs["uncertain"] >= 0.25 or (not allow_lips and voc_share >= 0.10),
        "allow_singing_lips": allow_lips,
        "recommended_vocal_mode": rec_mode,
        "sync_confidence": round(conf, 3),
        "line_ids": line_ids,
    }


def check_frame_compliance(
    timeline: dict | None,
    shots: list[dict],
    clips_by_id: dict[str, dict],
    fps: float = 24.0,
) -> list[dict]:
    """Frame-level verification of vocal synchronization across all montage shots.

    Flags:
    * ``singing_during_instrumental``: a clip with vocal_mode in (singing, spoken, whispered)
      or visible singing lips plays during instrumental / silence frames.
    * ``vocal_mode_mismatch``: singing clip during whispered/spoken or vice versa.
    * ``singing_clip_reused_out_of_sync``: a vocal-bound clip reused outside its bound audio range.
    """
    if not timeline or not timeline.get("regions"):
        return []
    fps = float(fps or 24.0)
    issues = []
    # Precompute per-region list for fast frame lookup
    regions = timeline["regions"]

    def _state_at(t: float) -> str:
        for r in regions:
            if float(r["start"]) - 1e-6 <= t < float(r["end"]):
                return r.get("state") or "uncertain"
        return regions[-1].get("state") if regions else "uncertain"

    for sh in shots or []:
        cid = sh.get("clip_id")
        if not cid:
            continue
        clip = clips_by_id.get(cid) or {}
        kind = sh.get("shot_kind") or clip.get("shot_kind") or "narrative"
        if kind == "narrative":
            continue
        vmode = clip.get("vocal_mode") or _infer_clip_vocal_mode(clip)
        if vmode not in ("singing", "spoken", "whispered"):
            continue

        sf = int(sh.get("start_frame") or round(float(sh.get("start") or 0.0) * fps))
        ef = int(sh.get("end_frame") or round(float(sh.get("end") or 0.0) * fps))
        if ef <= sf:
            continue

        # Check every frame of the shot
        bad_inst_frames = 0
        bad_uncertain_frames = 0
        for f in range(sf, ef):
            t = (f + 0.5) / fps
            st = _state_at(t)
            if st in NON_VOCAL_STATES:
                bad_inst_frames += 1
            elif st == "uncertain":
                bad_uncertain_frames += 1

        n_frames = ef - sf
        # Allow at most 20% tolerance at exact phrase boundaries (~0.4s lead-in/out)
        if bad_inst_frames / n_frames > 0.25:
            issues.append({
                "kind": "singing_during_instrumental",
                "severity": "error",
                "shot_id": sh.get("id"),
                "clip_id": cid,
                "vocal_mode": vmode,
                "bad_frames": bad_inst_frames,
                "total_frames": n_frames,
                "start": round(sf / fps, 3),
                "end": round(ef / fps, 3),
                "message_pl": (
                    f"Ujęcie {sh.get('id')} ({sf/fps:.2f}–{ef/fps:.2f} s) używa klipu {cid} "
                    f"(vocal_mode={vmode}) podczas fragmentu instrumentalnego/ciszy "
                    f"({bad_inst_frames}/{n_frames} klatek)."
                ),
            })
        elif bad_uncertain_frames / n_frames > 0.50 and clip.get("vocalist_mouth_visible", True):
            issues.append({
                "kind": "singing_lips_during_uncertain",
                "severity": "warning",
                "shot_id": sh.get("id"),
                "clip_id": cid,
                "vocal_mode": vmode,
                "bad_frames": bad_uncertain_frames,
                "total_frames": n_frames,
                "start": round(sf / fps, 3),
                "end": round(ef / fps, 3),
                "message_pl": (
                    f"Ujęcie {sh.get('id')} ({sf/fps:.2f}–{ef/fps:.2f} s) pokazuje widoczne usta wokalisty ({cid}) "
                    f"w niepewnym fragmencie wokalnym ({bad_uncertain_frames}/{n_frames} klatek)."
                ),
            })

        # Check bound audio range for vocal clips
        sync = clip.get("audio_sync") or clip.get("audio_binding")
        if sync and sync.get("start_s") is not None:
            bind_start = float(sync["start_s"])
            bind_dur = float(sync.get("duration_s") or clip.get("duration_seconds") or 5.0)
            src_in = float(sh.get("source_in") or 0.0)
            expected_song_t = bind_start + src_in
            actual_song_t = sf / fps
            if abs(expected_song_t - actual_song_t) > 0.25 or sh.get("reuses_material"):
                issues.append({
                    "kind": "singing_clip_reused_out_of_sync",
                    "severity": "error",
                    "shot_id": sh.get("id"),
                    "clip_id": cid,
                    "expected_song_s": round(expected_song_t, 3),
                    "actual_song_s": round(actual_song_t, 3),
                    "message_pl": (
                        f"Klip wokalny {cid} (przypisany do {bind_start:.2f}–{bind_start + bind_dur:.2f} s) "
                        f"został użyty poza swoją pozycją audio w ujęciu {sh.get('id')} ({actual_song_t:.2f} s)."
                    ),
                })

    return issues


SINGING_TEXT_RE = re.compile(
    r"\b(sing(?:s|ing)\b|vocalist\s+sing|singer\s+sing|mouth\s+open\s+singing|belting|screaming\s+into\s+(?:the\s+)?mic)",
    re.I,
)
NO_SINGING_TEXT_RE = re.compile(
    r"\b(no\s+singing|not\s+singing|lips\s+closed|remains\s+silent|without\s+singing|no\s+lip\s+movement)\b",
    re.I,
)


def _infer_clip_vocal_mode(clip: dict) -> str:
    vm = clip.get("vocal_mode")
    if vm in ("no_vocals", "singing", "spoken", "whispered", "unknown"):
        return vm
    txt = " ".join(
        str(clip.get(k) or "")
        for k in ("image_prompt_en", "keyframe_prompt_en", "video_prompt_en", "motion_prompt_en")
    )
    if NO_SINGING_TEXT_RE.search(txt):
        return "no_vocals"
    if SINGING_TEXT_RE.search(txt):
        return "singing"
    if clip.get("framing") in ("vocalist_mic", "vocalist_profile"):
        return "singing"
    return "no_vocals"
