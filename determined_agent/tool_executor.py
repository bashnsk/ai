from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from urllib.parse import urlparse

from web_search import search_web

def _clip(text: str, limit: int = 40000) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n...[truncated {len(text) - limit} chars]"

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
    return {"tool": tool, **res}

def format_evidence(run: dict) -> str:
    body = run["stdout"].strip() or run["stderr"].strip() or "(empty output)"
    return f"tool={run['tool']} rc={run['returncode']}\n{body}"
