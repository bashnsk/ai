from __future__ import annotations

from pathlib import Path
from typing import Callable

from attempt_log import append_attempt
from state_store import TaskNode, atomic_write_json
from tool_executor import execute_tool, format_evidence

LLMCall = Callable[[str, dict], dict]


def run_single_node(
    work_dir: Path,
    main_context: str,
    node: TaskNode,
    llm_call: LLMCall,
    checkpoint: Callable[[], None],
) -> bool:
    if node.status == "DONE":
        return True

    agent_dir = work_dir / "SHARED" / f"AGENT_{node.task_id}"
    agent_dir.mkdir(parents=True, exist_ok=True)

    while node.attempts < node.max_tries:
        node.attempts += 1
        used_method = node.current_method
        candidate = llm_call(
            "worker",
            {
                "main_context": main_context,
                "task": node.goal,
                "attempt": node.attempts,
                "method": used_method,
                "dead_ends": node.dead_ends,
            },
        )
        run = execute_tool(candidate["tool"], candidate["payload"], work_dir)
        actual_text = run["stdout"].strip() or run["stderr"].strip()
        record = {
            **candidate,
            "result": actual_text,
            "tool_run": run,
            "evidence": [format_evidence(run)],
        }
        verdict = llm_call(
            "critic",
            {"main_context": main_context, "task": node.goal, "candidate": record},
        )
        append_attempt(agent_dir, node.attempts, used_method, run, verdict)
        if run["ok"] and actual_text and verdict.get("ok") and verdict.get("has_evidence"):
            node.status = "DONE"
            atomic_write_json(agent_dir / f"final_{node.task_id}.json", record)
            (agent_dir / f"final_{node.task_id}.md").write_text(actual_text, encoding="utf-8")
            checkpoint()
            return True

        reason = verdict.get("reason", "rejected_without_reason")
        node.current_method = verdict.get("repair_method") or f"alt_try_{node.attempts + 1}"
        node.dead_ends.append(f"try_{node.attempts} ({used_method}): {reason}")
        atomic_write_json(agent_dir / "dead_ends.json", {"dead_ends": node.dead_ends})
        checkpoint()

    node.status = "FAILED"
    checkpoint()
    return False
