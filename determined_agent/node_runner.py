from __future__ import annotations

from pathlib import Path
from typing import Callable

from attempt_log import append_attempt
from state_store import TaskNode, atomic_write_json
from tool_executor import execute_tool, format_evidence

LLMCall = Callable[[str, dict], dict]
TOOL_ORDER = ("bash", "python", "read_file", "search_artifact", "web_search", "web_dump")
DEFAULT_DEP_LIMIT = 40000

def _next_tool(failed_tool: str, tried: set[str]) -> str:
    for candidate in TOOL_ORDER:
        if candidate not in tried:
            return candidate
    idx = TOOL_ORDER.index(failed_tool) if failed_tool in TOOL_ORDER else -1
    return TOOL_ORDER[(idx + 1) % len(TOOL_ORDER)]

def _load_dep_artifacts(
    work_dir: Path,
    deps: list[str],
    limit: int = DEFAULT_DEP_LIMIT,
) -> dict[str, str]:
    found: dict[str, str] = {}
    for dep_id in deps:
        path = work_dir / "SHARED" / f"AGENT_{dep_id}" / f"final_{dep_id}.md"
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            if len(text) > limit:
                text = f"{text[:limit]}\n...[truncated {len(text) - limit} chars]"
            found[dep_id] = text
    return found

def run_single_node(
    work_dir: Path,
    main_context: str,
    node: TaskNode,
    llm_call: LLMCall,
    checkpoint: Callable[[], None],
) -> bool:
    node.task_id = __import__("re").sub(r"[^A-Za-z0-9_-]+", "_", str(node.task_id)).strip("_")[:48] or "task_node"
    if node.status == "DONE":
        return True

    agent_dir = work_dir / "SHARED" / f"AGENT_{node.task_id}"
    agent_dir.mkdir(parents=True, exist_ok=True)
    dep_artifacts = _load_dep_artifacts(work_dir, node.depends_on)
    tried_tools: set[str] = set()
    forced_tool = ""
    best_text = ""
    best_record: dict | None = None

    while node.attempts < node.max_tries:
        node.attempts += 1
        used_method = node.current_method
        payload = {
            "main_context": main_context,
            "task": node.goal,
            "attempt": node.attempts,
            "method": used_method,
            "dep_artifacts": dep_artifacts,
            "dead_ends": node.dead_ends,
            "tried_tools": sorted(tried_tools),
        }
        if forced_tool:
            payload["preferred_tool"] = forced_tool
        candidate = llm_call("worker", payload)
        tool = forced_tool or candidate["tool"]
        forced_tool = ""
        tried_tools.add(tool)

        run = execute_tool(tool, candidate["payload"], work_dir)
        actual_text = run["stdout"].strip() or run["stderr"].strip()
        record = {
            **candidate,
            "tool": tool,
            "result": actual_text,
            "tool_run": run,
            "evidence": [format_evidence(run)],
        }
        if run["ok"] and len(run["stdout"].strip()) > len(best_text):
            best_text = run["stdout"].strip()
            best_record = record

        verdict = llm_call(
            "critic",
            {"main_context": main_context, "work_dir": str(work_dir), "task": node.goal, "candidate": record},
        )
        append_attempt(agent_dir, node.attempts, used_method, run, verdict)
        if actual_text and verdict.get("ok") and verdict.get("has_evidence") and (run["ok"] or tool in {"bash", "python"}):
            node.status = "DONE"
            atomic_write_json(agent_dir / f"final_{node.task_id}.json", record)
            (agent_dir / f"final_{node.task_id}.md").write_text(actual_text, encoding="utf-8")
            checkpoint()
            return True

        blocked = "blocked_by_captcha" in run.get("stderr", "")
        if blocked or not run["ok"] or node.attempts % 2 == 0:
            forced_tool = _next_tool(tool, tried_tools)
        reason = verdict.get("reason", "rejected_without_reason")
        node.current_method = verdict.get("repair_method") or f"alt_try_{node.attempts + 1}"
        node.dead_ends.append(f"try_{node.attempts} ({tool}/{used_method}): {reason}")
        atomic_write_json(agent_dir / "dead_ends.json", {"dead_ends": node.dead_ends})
        checkpoint()

    if best_text and best_record is not None:
        atomic_write_json(agent_dir / f"partial_{node.task_id}.json", best_record)
        (agent_dir / f"final_{node.task_id}.md").write_text(best_text, encoding="utf-8")
    node.status = "FAILED"
    checkpoint()
    return False
