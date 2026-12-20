from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re


def slugify(text: str, max_len: int = 40) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁ]+", "_", text.strip())
    return cleaned.strip("_")[:max_len] or "task"


def atomic_write_json(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, path)


@dataclass
class TaskNode:
    task_id: str
    goal: str
    depends_on: list[str] = field(default_factory=list)
    max_tries: int = 15
    attempts: int = 0
    current_method: str = "initial"
    dead_ends: list[str] = field(default_factory=list)
    status: str = "PENDING"


def save_state(work_dir: Path, state: dict) -> None:
    atomic_write_json(work_dir / "state.json", state)


def load_state(work_dir: Path) -> dict:
    path = work_dir / "state.json"
    return json.loads(path.read_text(encoding="utf-8"))
