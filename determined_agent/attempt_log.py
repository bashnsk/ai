from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path


def append_attempt(
    agent_dir: Path,
    attempt: int,
    method: str,
    tool_run: dict,
    verdict: dict,
) -> None:
    entry = {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "attempt": attempt,
        "method": method,
        "tool": tool_run.get("tool"),
        "rc": tool_run.get("returncode"),
        "ok": bool(verdict.get("ok") and verdict.get("has_evidence")),
        "reason": verdict.get("reason", ""),
        "repair_method": verdict.get("repair_method", ""),
    }
    log_path = agent_dir / "attempts.jsonl"
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
