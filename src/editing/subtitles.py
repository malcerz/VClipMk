"""Subtitles & text_overlay engine with full Polish UTF-8 support (P6 §8).

Handles:
  * Existing ``text_overlay`` saved in P3/P4/P5 (e.g. CLIP_008 'wszystkie oddechy i słowa')
  * Optional synchronized song lyrics from P2 ``lyrics_alignment.json``
  * Title card overlay, opening credits, closing credits
  * Custom subtitle entries
  * Full styling: font name, position, size, color, opacity, outline width & color,
    appear animation (``none``, ``fade``, ``slide_up``)
  * Master enable/disable switch (can turn off all subtitles cleanly)

Generates standard UTF-8 ASS (Advanced SubStation Alpha) for FFmpeg ``libass`` AND
exports the exact same structured subtitle list for the Qt GUI preview overlay so
preview and final MP4 export match!
"""
from pathlib import Path

from src import paths

POSITIONS = {
    "bottom": {"label_pl": "Dół (środek)", "ass_align": 2, "margin_v": 42},
    "top": {"label_pl": "Góra (środek)", "ass_align": 8, "margin_v": 42},
    "center": {"label_pl": "Środek ekranu", "ass_align": 5, "margin_v": 0},
    "bottom_left": {"label_pl": "Dół (lewo)", "ass_align": 1, "margin_v": 42},
    "bottom_right": {"label_pl": "Dół (prawo)", "ass_align": 3, "margin_v": 42},
    "top_left": {"label_pl": "Góra (lewo)", "ass_align": 7, "margin_v": 42},
    "top_right": {"label_pl": "Góra (prawo)", "ass_align": 9, "margin_v": 42},
}

ANIMATIONS = {
    "none": "Brak (natychmiast)",
    "fade": "Płynne pojawienie (fade)",
    "slide_up": "Wjazd z dołu + fade",
}

DEFAULT_FONTS = [
    "Segoe UI",
    "Arial",
    "Georgia",
    "Verdana",
    "Cambria",
    "Calibri",
    "Consolas",
    "Trebuchet MS",
    "Times New Roman",
]


def _hex_to_ass_bgr(hex_color: str, opacity: float = 1.0) -> str:
    """Convert ``#RRGGBB`` + opacity [0..1] into ASS ``&HAABBGGRR`` color."""
    s = (hex_color or "#FFFFFF").strip().lstrip("#")
    if len(s) != 6:
        s = "FFFFFF"
    r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    alpha = max(0, min(255, int(round((1.0 - max(0.0, min(1.0, float(opacity)))) * 255))))
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def _fmt_ass_time(seconds: float) -> str:
    """Format seconds as ASS timestamp ``H:MM:SS.cc``."""
    s = max(0.0, float(seconds))
    cs = int(round(s * 100))
    cc = cs % 100
    tot = cs // 100
    sec = tot % 60
    mins = (tot // 60) % 60
    hrs = tot // 3600
    return f"{hrs}:{mins:02d}:{sec:02d}.{cc:02d}"


def _escape_ass_text(text: str) -> str:
    return (
        str(text or "")
        .replace("\\", "\\\\")
        .replace("{", "\\{")
        .replace("}", "\\}")
        .replace("\r\n", "\\N")
        .replace("\n", "\\N")
    )


def build_subtitle_events(
    plan: dict,
    lyrics_alignment: dict | None = None,
    time_offset_s: float = 0.0,
    clip_start_s: float = 0.0,
    clip_end_s: float | None = None,
) -> list[dict]:
    """Assemble the complete, unified list of timed subtitle events for BOTH preview and export.

    Each event: ``{id, kind, start, end, text, position, font_size, color, animation}``.
    When rendering a sub-range ``[clip_start_s, clip_end_s]``, times are shifted by
    ``-clip_start_s`` so subtitles stay perfectly synced on excerpt exports!
    """
    cfg = plan.get("subtitles") or {}
    if not cfg.get("enabled", True):
        return []

    range_s = (plan.get("editing") or {}).get("range_seconds") or [0.0, 0.0]
    total_dur = float(range_s[1]) - float(range_s[0])
    if clip_end_s is None:
        clip_end_s = float(range_s[1])

    style = cfg.get("style") or {}
    default_pos = style.get("position", "bottom")
    default_anim = style.get("animation", "fade")
    default_size = int(style.get("font_size") or 44)
    default_color = style.get("color") or "#FFFFFF"

    events: list[dict] = []

    def _add(ev_id: str, kind: str, t0: float, t1: float, text: str,
             position: str | None = None, font_size: int | None = None,
             color: str | None = None, animation: str | None = None):
        txt = str(text or "").strip()
        if not txt or t1 <= t0:
            return
        # Clip against export window
        a = max(clip_start_s, t0) - clip_start_s
        b = min(clip_end_s, t1) - clip_start_s
        if b - a < 0.08:
            return
        events.append({
            "id": ev_id,
            "kind": kind,
            "start": round(a + time_offset_s, 4),
            "end": round(b + time_offset_s, 4),
            "abs_start": round(t0, 4),
            "abs_end": round(t1, 4),
            "text": txt,
            "position": position or default_pos,
            "font_size": int(font_size or default_size),
            "color": color or default_color,
            "animation": animation or default_anim,
        })

    # 1. Title overlay (first 3.5 s if specified)
    if cfg.get("title"):
        _add("TITLE", "title", 0.4, min(4.0, max(1.5, total_dur * 0.15)), cfg["title"],
             position="center", font_size=int(default_size * 1.35), animation="fade")

    # 2. Opening credits
    if cfg.get("opening_credits"):
        start_op = 4.2 if cfg.get("title") else 0.5
        _add("OPENING", "opening_credits", start_op, min(start_op + 3.5, total_dur),
             cfg["opening_credits"], position="bottom", font_size=int(default_size * 0.85), animation="fade")

    # 3. Closing credits (last 4.0 s if specified)
    if cfg.get("closing_credits") and total_dur > 4.0:
        _add("CLOSING", "closing_credits", max(0.0, total_dur - 4.0), max(0.2, total_dur - 0.3),
             cfg["closing_credits"], position="center", font_size=int(default_size * 0.9), animation="fade")

    # 4. Script text_overlay from shots (P3/P4/P5 — e.g. CLIP_008 'wszystkie oddechy i słowa')
    if cfg.get("show_text_overlay", True):
        for sh in plan.get("shots") or []:
            ovs = sh.get("text_overlay")
            if not ovs:
                continue
            txt = "\n".join(str(x).strip() for x in (ovs if isinstance(ovs, list) else [ovs]) if str(x).strip())
            if not txt:
                continue
            s0 = float(sh["start"])
            s1 = float(sh["end"])
            pad = min(0.2, (s1 - s0) * 0.1)
            _add(
                f"OV_{sh['id']}", "text_overlay",
                s0 + pad, max(s0 + pad + 0.25, s1 - pad), txt,
                position=sh.get("text_overlay_position") or "center",
                font_size=sh.get("text_overlay_size") or int(default_size * 1.05),
                animation=sh.get("text_overlay_animation") or default_anim,
            )

    # 5. Optional synchronized song lyrics from P2 lyrics_alignment.json
    if cfg.get("show_lyrics", False) and lyrics_alignment:
        g_off = float(lyrics_alignment.get("global_offset_seconds") or 0.0)
        for ln in lyrics_alignment.get("lines") or []:
            st, en = ln.get("start"), ln.get("end")
            if st is None or en is None:
                continue
            if ln.get("status") == "unmatched":
                continue
            txt = ln.get("text") or ln.get("original_text") or ""
            _add(f"LYR_{ln.get('id', len(events))}", "lyrics",
                 float(st) + g_off, float(en) + g_off, txt,
                 position=default_pos, font_size=default_size, animation=default_anim)

    # 6. User custom subtitle entries
    for idx, ce in enumerate(cfg.get("custom_entries") or [], 1):
        _add(
            ce.get("id") or f"CUST_{idx:03d}",
            ce.get("kind") or "custom",
            float(ce.get("start", 0.0)),
            float(ce.get("end", 0.0)),
            ce.get("text") or "",
            position=ce.get("position") or default_pos,
            font_size=ce.get("font_size") or default_size,
            color=ce.get("color") or default_color,
            animation=ce.get("animation") or default_anim,
        )

    events.sort(key=lambda e: (e["start"], e["end"], e["id"]))
    return events


# 1.0.1: safe area of vertical social videos (fractions of the frame). YouTube Shorts / Instagram Reels / TikTok draw
# their caption, description and buttons over the bottom ~20 %, the action buttons along the right edge (~15 %) and
# the account / search bar over the top ~10 %. Text stays inside the common UI-free zone of all three.
SOCIAL_SAFE = {"bottom": 0.20, "top": 0.11, "left": 0.07, "right": 0.15}


def social_safe_area(width: int, height: int) -> dict | None:
    """Margins (px) and font scale for a vertical (9:16) frame; None for landscape (1.0.0 layout unchanged).
    The default font size (44 at 720 px frame height) is designed for 16:9; in 9:16 it is scaled to the frame width
    so a 2-line lyric fits between the margins at every export size (480x854 … 2160x3840)."""
    w, h = int(width), int(height)
    if h <= w:
        return None
    return {"margin_l": int(round(w * SOCIAL_SAFE["left"])), "margin_r": int(round(w * SOCIAL_SAFE["right"])),
            "margin_top": int(round(h * SOCIAL_SAFE["top"])), "margin_bottom": int(round(h * SOCIAL_SAFE["bottom"])),
            "font_scale": round(w / 720.0 * 0.85, 4)}


def write_ass_file(
    events: list[dict],
    dest_path: str | Path,
    width: int = 1280,
    height: int = 720,
    style: dict | None = None,
) -> Path | None:
    """Write a UTF-8 ASS subtitle file inside J:\\VClipMk for FFmpeg ``ass`` filter."""
    if not events:
        return None
    out = paths.ensure_inside(dest_path, "plik napisów ASS")
    out.parent.mkdir(parents=True, exist_ok=True)

    st = style or {}
    font_name = st.get("font_name") or "Segoe UI"
    font_size = int(st.get("font_size") or 44)
    opacity = float(st.get("opacity", 1.0))
    prim = _hex_to_ass_bgr(st.get("color") or "#FFFFFF", opacity)
    outline_c = _hex_to_ass_bgr(st.get("outline_color") or "#000000", opacity)
    back_c = _hex_to_ass_bgr("#000000", min(0.55, opacity * 0.55))
    outline_w = float(st.get("outline_width", 2.5))
    pos_info = POSITIONS.get(st.get("position") or "bottom", POSITIONS["bottom"])
    safe = social_safe_area(width, height)
    if safe:  # 1.0.1 vertical 9:16: Shorts / Reels / TikTok UI-free zone, font sized to the narrow frame
        font_size = int(round(font_size * safe["font_scale"]))
        outline_w = round(outline_w * safe["font_scale"], 1)
    m_l, m_r = (safe["margin_l"], safe["margin_r"]) if safe else (48, 48)
    m_v = (safe["margin_bottom"] if pos_info["ass_align"] in (1, 2, 3) else safe["margin_top"]
           if pos_info["ass_align"] in (7, 8, 9) else 0) if safe else pos_info["margin_v"]
    o_lr, o_v = (safe["margin_l"], safe["margin_r"]) if safe else (64, 64), (safe["margin_top"] if safe else 40)

    header = [
        "[Script Info]",
        "Title: VClipMk P6 Subtitles",
        "ScriptType: v4.00+",
        f"PlayResX: {int(width)}",
        f"PlayResY: {int(height)}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font_name},{font_size},{prim},&H000000FF,{outline_c},{back_c},"
        f"0,0,0,0,100,100,0,0,1,{outline_w:.1f},1,{pos_info['ass_align']},{m_l},{m_r},{m_v},1",
        f"Style: Overlay,{font_name},{int(font_size * 1.05)},{prim},&H000000FF,{outline_c},{back_c},"
        f"0,1,0,0,100,100,0,0,1,{outline_w:.1f},1,5,{o_lr[0]},{o_lr[1]},{o_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    lines = list(header)
    for ev in events:
        t0 = _fmt_ass_time(ev["start"])
        t1 = _fmt_ass_time(ev["end"])
        p_info = POSITIONS.get(ev.get("position") or "bottom", POSITIONS["bottom"])
        align = p_info["ass_align"]
        fs = int(round(int(ev["font_size"]) * safe["font_scale"])) if (safe and ev.get("font_size")) else int(ev.get("font_size") or font_size)
        ev_prim = _hex_to_ass_bgr(ev.get("color") or st.get("color") or "#FFFFFF", opacity)
        tags = [f"\\an{align}", f"\\fs{fs}", f"\\1c{ev_prim[:2]}{ev_prim[4:]}"]

        anim = ev.get("animation") or st.get("animation") or "fade"
        dur_ms = max(100, int(round((ev["end"] - ev["start"]) * 1000)))
        fad_ms = min(300, dur_ms // 4)
        if anim == "fade":
            tags.append(f"\\fad({fad_ms},{fad_ms})")
        elif anim == "slide_up":
            tags.append(f"\\fad({fad_ms},{fad_ms})")
            cx = int(width // 2) if not safe else int(safe["margin_l"] + (width - safe["margin_l"] - safe["margin_r"]) // 2)
            if safe:
                cy = int(height - safe["margin_bottom"] - fs) if align in (1, 2, 3) else (int(height // 2) if align == 5 else int(safe["margin_top"] + fs))
            else:
                cy = int(height - 70) if align in (1, 2, 3) else (int(height // 2) if align == 5 else 90)
            tags.append(f"\\move({cx},{cy + 26},{cx},{cy},0,{min(350, dur_ms // 3)})")

        style_name = "Overlay" if ev.get("kind") == "text_overlay" else "Default"
        esc = _escape_ass_text(ev["text"])
        lines.append(f"Dialogue: 0,{t0},{t1},{style_name},,0,0,0,,{{{''.join(tags)}}}{esc}")

    # UTF-8 with BOM is recommended by libass on Windows to guarantee UTF-8 detection
    out.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return out


def ffmpeg_ass_filter(ass_path: str | Path) -> str:
    """Return properly escaped FFmpeg ``ass`` filter string for Windows paths."""
    p = str(Path(ass_path).resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return f"ass='{p}'"
