from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlparse

from web_search import search_web

CACHEABLE_TOOLS = {"web_search", "web_dump"}


def _clip(text: str, limit: int = 40000) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n...[truncated {len(text) - limit} chars]"


def _cache_path(work_dir: Path, tool: str, payload: str) -> Path:
    digest = hashlib.sha256(f"{tool}\n{payload.strip()}".encode("utf-8")).hexdigest()[:24]
    return work_dir / "CACHE" / f"{tool}_{digest}.json"


def _load_cache(work_dir: Path, tool: str, payload: str) -> dict | None:
    if tool not in CACHEABLE_TOOLS:
        return None
    path = _cache_path(work_dir, tool, payload)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {**data, "cached": True}
    except (OSError, json.JSONDecodeError):
        return None


def _save_cache(work_dir: Path, tool: str, payload: str, res: dict) -> None:
    if tool not in CACHEABLE_TOOLS or not res.get("ok"):
        return
    path = _cache_path(work_dir, tool, payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")


def _search_artifacts(work_dir: Path, payload: str, max_hits: int = 8) -> dict:
    raw = payload.strip()
    context = 20
    if "::" in raw:
        pattern_text, ctx_text = raw.rsplit("::", 1)
        if ctx_text.strip().isdigit():
            raw = pattern_text.strip()
            context = min(max(int(ctx_text.strip()), 0), 80)
    if not raw:
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": "empty search pattern"}
    try:
        regex = re.compile(raw, re.IGNORECASE)
    except re.error as exc:
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": f"invalid regex: {exc}"}

    shared = work_dir / "SHARED"
    if not shared.is_dir():
        return {"ok": True, "returncode": 0, "stdout": "(no artifacts yet)", "stderr": ""}

    blocks: list[str] = []
    for file_path in sorted(shared.rglob("*")):
        if not file_path.is_file() or file_path.suffix not in {".md", ".txt", ".json", ".log"}:
            continue
        lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        hit_indices = [i for i, line in enumerate(lines) if regex.search(line)]
        if not hit_indices:
            continue
        rel = file_path.relative_to(work_dir)
        for idx in hit_indices[:max_hits]:
            lo = max(0, idx - context)
            hi = min(len(lines), idx + context + 1)
            snippet = "\n".join(f"{n + 1}: {lines[n]}" for n in range(lo, hi))
            blocks.append(f"=== {rel} (line {idx + 1}) ===\n{snippet}")
            if len(blocks) >= max_hits:
                break
        if len(blocks) >= max_hits:
            break

    out = "\n\n".join(blocks) if blocks else f"(no matches for: {raw})"
    return {"ok": True, "returncode": 0, "stdout": _clip(out), "stderr": ""}


def _run_cmd(cmd: list[str], cwd: Path, timeout: int) -> dict:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": _clip(proc.stdout),
            "stderr": _clip(proc.stderr),
        }
    except FileNotFoundError:
        return {"ok": False, "returncode": 127, "stdout": "", "stderr": f"not found: {cmd[0]}"}
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "returncode": -1,
            "stdout": _clip(exc.stdout or ""),
            "stderr": f"timeout after {timeout}s",
        }


def execute_tool(tool: str, payload: str, work_dir: Path, timeout: int = 30) -> dict:
    cached = _load_cache(work_dir, tool, payload)
    if cached is not None:
        return {"tool": tool, **cached}

    if tool == "bash":
        res = _run_cmd(["bash", "-lc", payload], work_dir, timeout)
    elif tool == "python":
        res = _run_cmd([sys.executable, "-c", payload], work_dir, timeout)
    elif tool == "read_file":
        root = work_dir.resolve()
        target = (root / payload).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            res = {"ok": False, "returncode": 1, "stdout": "", "stderr": f"missing: {payload}"}
        else:
            text = target.read_text(encoding="utf-8", errors="replace")
            res = {"ok": True, "returncode": 0, "stdout": _clip(text), "stderr": ""}
    elif tool == "search_artifact":
        res = _search_artifacts(work_dir, payload)
    elif tool == "web_dump":
        parsed = urlparse(payload.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            res = {"ok": False, "returncode": 2, "stdout": "", "stderr": f"invalid url: {payload}"}
        else:
            cmd = ["lynx", "-dump", "-width=120", f"-connect_timeout={timeout}", payload.strip()]
            res = _run_cmd(cmd, work_dir, timeout)
    elif tool == "web_search":
        res = search_web(payload, timeout=timeout)
    else:
        res = {"ok": False, "returncode": 2, "stdout": "", "stderr": f"unknown tool: {tool}"}

    _save_cache(work_dir, tool, payload, res)
    return {"tool": tool, **res}


def format_evidence(run: dict) -> str:
    body = run["stdout"].strip() or run["stderr"].strip() or "(empty output)"
    return f"tool={run['tool']} rc={run['returncode']}\n{body}"
