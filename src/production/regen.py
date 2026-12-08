"""1.0.3: automatic regeneration of rejected material (storyboard images and video clips).

A manual rejection ("Odrzuć") keeps the rejected version in the history and puts *one* regeneration task in
the persistent production queue (``production.json``). The task is fulfilled when the slot / clip has a new
chosen version that differs from the rejected one. Duplicate tasks for the same item are never created while
one is still open; QC never creates new tasks on its own (no endless regeneration loop).

When a worker of the same stage is already running (P4 ``src.imagegen.runner`` or P5 ``src.videogen.runner``),
the item is handed to it through an *inbox* file next to its queue — the worker picks it up between two jobs,
so no second generator (and no second ComfyUI) is ever started. Items the worker did not pick up before it
finished stay open in the production queue and are run next.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from src import paths

INBOX = {"image": "image_queue.append.json", "clip": "video_queue.append.json"}
TASK_KIND = {"image": "regen_image", "clip": "regen_clip"}
STAGE = {"image": "storyboard", "clip": "shots"}
OPEN = ("pending", "running", "paused", "interrupted")


def inbox_path(store_root, what) -> Path:
    return paths.ensure_inside(Path(store_root) / INBOX[what], "kolejka regeneracji")


def post(store_root, what, keys) -> list:
    """Append ``keys`` to the worker inbox (deduplicated). Returns the inbox content."""
    p = inbox_path(store_root, what)
    cur = []
    if p.exists():
        try:
            cur = json.loads(p.read_text(encoding="utf-8")).get("keys") or []
        except (ValueError, OSError):
            cur = []
    for k in keys:
        if k not in cur:
            cur.append(k)
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"keys": cur, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    return cur


def take(store_root, what) -> list:
    """Atomically take every key from the inbox (worker side). Never raises."""
    p = Path(store_root) / INBOX[what]
    if not p.exists():
        return []
    claim = p.with_suffix(f".taken.{os.getpid()}")
    try:
        os.replace(p, claim)
    except OSError:
        return []
    try:
        keys = json.loads(claim.read_text(encoding="utf-8")).get("keys") or []
    except (ValueError, OSError):
        keys = []
    try:
        claim.unlink()
    except OSError:
        pass
    return [k for k in keys if isinstance(k, str)]


def new_seed(project_id, key, n) -> int:
    """A new deterministic seed for the n-th regeneration of ``key`` (P5 clips use a fixed seed otherwise,
    so regenerating without a new seed would reproduce the rejected clip)."""
    return int(hashlib.sha256(f"{project_id}:{key}:regen:{n}".encode()).hexdigest()[:8], 16) % 2_147_483_647
