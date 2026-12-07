"""VClipMk P6 — Automatic Music Video Editing Engine (``src/editing/``).

Cleanly separated modules:
  * ``timeline``    — Exact rational timebase, integer frames, ffprobe inspection, FFmpeg J: env
  * ``validation``  — Source project bundle loading & clip/acceptance validation
  * ``selector``    — Intelligent clip fragment selection (VideoQC + optical flow + intent)
  * ``planner``     — Deterministic rhythmic editing modes & ``final_editing_plan.json``
  * ``transitions`` — Transitions with zero-shortening handle validation
  * ``normalize``   — Resolution, fit modes (letterbox/crop/match_frame), FPS, SDR BT.709
  * ``color``       — Optional non-destructive color grading & scene-preserving harmonization
  * ``subtitles``   — ``text_overlay``, lyrics, title/credits, Polish UTF-8 ASS + preview
  * ``audio``       — Original audio policy (stream copy / AAC 320k / MKV) & sync check
  * ``preview``     — Real-time audio-clocked preview & selective J: proxy cache
  * ``renderer``    — Single-pass FFmpeg renderer (NVENC RTX 5070 Ti + CPU fallback)
  * ``store``       — Atomic ``final_editing_plan.json`` storage & undo/redo history
  * ``auto``        — 9-step „Utwórz teledysk automatycznie” orchestrator
"""
from src.editing import audio, auto, color, normalize, planner, preview, renderer, selector, store, subtitles, timeline, transitions, validation

__all__ = [
    "audio",
    "auto",
    "color",
    "normalize",
    "planner",
    "preview",
    "renderer",
    "selector",
    "store",
    "subtitles",
    "timeline",
    "transitions",
    "validation",
]
