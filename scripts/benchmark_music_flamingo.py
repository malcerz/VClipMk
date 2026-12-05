"""Compare Music Flamingo configurations using existing local checkpoints."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.audio.io import decode_audio
from src.analyzers.music_flamingo.analyzer import analyze


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "P1_1_GENERATION.json")
    args = parser.parse_args()
    audio = decode_audio(args.audio)
    matrix = [
        ("auto", None, None, ("penalty", "sampling")),
        ("auto", None, ["genre"], ("official", "greedy", "sampling", "penalty")),
        ("auto", 30, ["genre"], ("penalty",)),
        ("auto", 60, ["genre"], ("penalty",)),
        ("8-bit", None, ["genre"], ("penalty",)),
        ("bf16", None, ["genre"], ("penalty",)),
    ]
    rows = []
    args.out.parent.mkdir(parents=True, exist_ok=True)
    for precision, clip, fields, profiles in matrix:
        row = {"precision": precision, "clip": clip}
        try:
            row.update(analyze(audio, precision, fields, profiles=profiles,
                               clip_seconds=clip, compare=fields is not None))
        except Exception as exc:
            row.update(status="failed", error=str(exc))
        rows.append(row)
        args.out.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
        print(precision, clip, row["status"], flush=True)


if __name__ == "__main__":
    main()
