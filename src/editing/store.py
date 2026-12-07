"""Atomic persistence for final_editing_plan.json and Undo/Redo history (P6 §2, §10)."""
import copy
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from src import paths


class EditingStore:
    """Manages ``projects/<proj>/editing/final_editing_plan.json`` + undo/redo stack."""

    def __init__(self, project_dir: str | Path, max_history: int = 50):
        self.pdir = Path(project_dir)
        self.root = paths.ensure_inside(self.pdir / "editing", "katalog montażu projektu")
        self.root.mkdir(parents=True, exist_ok=True)
        self.plan_file = self.root / "final_editing_plan.json"
        self.max_history = max_history
        self._undo: list[dict] = []
        self._redo: list[dict] = []

    def exists(self) -> bool:
        return self.plan_file.exists()

    def load(self) -> dict | None:
        if not self.plan_file.exists():
            return None
        return json.loads(self.plan_file.read_text(encoding="utf-8"))

    def save(self, plan: dict, dest: str | Path | None = None) -> Path:
        target = paths.ensure_inside(Path(dest) if dest else self.plan_file, "zapis final_editing_plan.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        data = dict(plan)
        data["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        tmp = target.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        for k in range(20):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                time.sleep(0.05 * (k + 1))
        return target

    # ----------------------------------------------------------- undo / redo
    def push_undo(self, current_plan: dict):
        self._undo.append(copy.deepcopy(current_plan))
        if len(self._undo) > self.max_history:
            self._undo.pop(0)
        self._redo.clear()

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self, current_plan: dict) -> dict | None:
        if not self._undo:
            return None
        self._redo.append(copy.deepcopy(current_plan))
        return self._undo.pop()

    def redo(self, current_plan: dict) -> dict | None:
        if not self._redo:
            return None
        self._undo.append(copy.deepcopy(current_plan))
        return self._redo.pop()

    def clear_history(self):
        self._undo.clear()
        self._redo.clear()
