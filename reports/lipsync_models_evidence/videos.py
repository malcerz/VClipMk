"""Wspólne ścieżki filmów porównawczych (baza, A, B, C)."""
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "projects" / "lipsync_compare_CLIP_003"
VIDEOS = {"base_ltx": "inputs/base_ltx.mp4", "A_musetalk": "inputs/musetalk_v1014.mp4",
          "B_ltx_a2v": "raw/B_ltx25_a2v.mp4", "C_latentsync": "raw/C_latentsync15.mp4"}
