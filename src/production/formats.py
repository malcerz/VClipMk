"""1.0.1: project picture format (classic 16:9 / social 9:16) and resolutions, shared by P3–P7 and both interfaces.

* The format (aspect) is chosen once per project and is used everywhere: Director budget (scene / shot composition and
  prompts), P4 keyframes, P5 clips (generated natively vertical — never a horizontal clip cropped afterwards),
  P6 montage / subtitles and P7 export.
* Generation resolution (AI tier of P5) and export resolution (P7) are separate settings: changing only the export
  resolution never regenerates AI material.
"""
from __future__ import annotations

ASPECTS = {"16:9": "Klasyczny – 16:9", "9:16": "Społecznościowy – 9:16"}
DEFAULT_ASPECT = "16:9"

# export (final) resolutions, landscape (width, height); 9:16 = the same pair swapped
EXPORT_RESOLUTIONS = {"480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440),
                      "2160p": (3840, 2160)}
EXPORT_LABELS = {"480p": "480p", "720p": "720p", "1080p": "1080p", "1440p": "1440p", "2160p": "4K (2160p)"}
# AI generation tiers supported (and verified) by the P5 generators; exact sizes follow each model's pixel multiple
GEN_RESOLUTIONS = ("480p", "720p")
GEN_LABELS = {"480p": "480p (szybciej)", "720p": "720p"}
# Director canonical frame per aspect (only the orientation / aspect matters to P3–P5; 1280x720 keeps 1.0.0 projects)
DIRECTOR_FRAME = {"16:9": (1280, 720), "9:16": (720, 1280)}


def norm_aspect(a) -> str:
    return a if a in ASPECTS else DEFAULT_ASPECT


def is_vertical(aspect) -> bool:
    return norm_aspect(aspect) == "9:16"


def orient(w, h, aspect):
    """(w, h) in the orientation of ``aspect`` (never changes the pixel count, only swaps)."""
    w, h = int(w), int(h)
    lo, hi = min(w, h), max(w, h)
    return (lo, hi) if is_vertical(aspect) else (hi, lo)


def export_size(res_key, aspect):
    w, h = EXPORT_RESOLUTIONS[res_key]
    return orient(w, h, aspect)


def aspect_of(w, h):
    """Aspect key of a picture (None when unknown); square counts as classic."""
    try:
        w, h = int(w), int(h)
    except (TypeError, ValueError):
        return None
    if not w or not h:
        return None
    return "9:16" if h > w else "16:9"


def short_side(res_key) -> int:
    return min(EXPORT_RESOLUTIONS.get(res_key, (1280, 720)))


def director_budget(aspect, budget: dict | None = None) -> dict:
    """Budget fields for the Director. A custom size from the advanced tab is kept while its orientation matches."""
    a = norm_aspect(aspect)
    b = dict(budget or {})
    w, h = b.get("width"), b.get("height")
    if not (w and h) or aspect_of(w, h) != a or b.get("aspect") not in (a, None):
        w, h = DIRECTOR_FRAME[a]
    return {"aspect": a, "custom_aspect": None, "width": int(w), "height": int(h)}


def framing_pl(aspect) -> str:
    """Composition instruction for the Director prompts (empty for the classic format: 1.0.0 prompts unchanged)."""
    if not is_vertical(aspect):
        return ""
    return ("FORMAT PIONOWY 9:16 (teledysk społecznościowy: Shorts / Reels / TikTok). Komponuj każdą scenę i każdy kadr "
            "pionowo: postać i główny obiekt w centralnej kolumnie kadru, plany średnie, bliskie i pełna sylwetka zamiast "
            "szerokich panoram, wysokość kadru wykorzystana (niebo, sufit, schody, pionowe linie architektury), ruch kamery "
            "raczej pionowy (tilt, crane, dolly in) niż szeroki pan. Ważne elementy trzymaj z dala od dolnych ~20 % i "
            "prawej krawędzi kadru (interfejs aplikacji i napisy). W image_prompt_en opisuj kompozycję pionową "
            "(np. 'vertical 9:16 composition, subject centred, full figure fits the tall frame'). Nie zakładaj "
            "późniejszego kadrowania z obrazu poziomego.")


def framing_en(aspect) -> str:
    """Suffix added to P4 keyframe and P5 motion prompts of vertical projects (nothing for 16:9)."""
    if not is_vertical(aspect):
        return ""
    return "Vertical 9:16 portrait composition, subject centred in the tall frame, nothing important cut off at the top or bottom."


def project_aspect(project_dir, default=DEFAULT_ASPECT):
    """Format of a project, readable by every engine without the production layer.
    Director settings win (the advanced Director tab and the simple interface both write them); before the Director
    exists, the simple-interface input; otherwise 16:9. Returns None for a custom / 1:1 Director format."""
    import json
    from pathlib import Path
    pdir = Path(project_dir)

    def rd(p):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    st = rd(pdir / "director" / "work" / "state.json") or {}
    a = (((st.get("settings") or {}).get("budget")) or {}).get("aspect")
    if a:
        return a if a in ASPECTS else None
    inp = ((rd(pdir / "production" / "production.json") or {}).get("inputs")) or {}
    return norm_aspect(inp.get("aspect")) if inp.get("aspect") else default


def orient_to_project(w, h, project_dir):
    """Export size in the project's orientation (unchanged for custom formats)."""
    a = project_aspect(project_dir)
    return orient(w, h, a) if a else (int(w), int(h))
