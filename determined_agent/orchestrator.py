from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from pathlib import Path
import sys

from grounding_check import check_grounding
from node_runner import LLMCall, run_single_node
from state_store import TaskNode, atomic_write_json, load_state, save_state, slugify


class DeterministicOrchestrator:
    def __init__(self, root_dir: Path, llm_call: LLMCall, max_replans: int = 2) -> None:
        self.root_dir = root_dir
        self.llm_call = llm_call
        self.max_replans = max_replans

    def start(self, main_context: str, title: str) -> dict:
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        work_dir = self.root_dir / f"{stamp}_{slugify(title)}"
        (work_dir / "SHARED").mkdir(parents=True, exist_ok=True)
        (work_dir / "MAIN_CONTEXT.md").write_text(main_context, encoding="utf-8")
        save_state(work_dir, {"title": title, "replans": 0, "feedback": [], "tasks": []})
        return self.resume(work_dir)

    def resume(self, work_dir: Path) -> dict:
        main_context = (work_dir / "MAIN_CONTEXT.md").read_text(encoding="utf-8")
        state = load_state(work_dir)

        while state["replans"] <= self.max_replans:
            if not state["tasks"]:
                plan = self.llm_call("decompose", {"main_context": main_context, "dead_ends": state["feedback"]})
                state["tasks"] = [asdict(TaskNode(**item)) for item in plan["tasks"]]
                atomic_write_json(work_dir / "plan.json", plan)
                save_state(work_dir, state)

            nodes = [TaskNode(**item) for item in state["tasks"]]

            def checkpoint() -> None:
                state["tasks"] = [asdict(n) for n in nodes]
                save_state(work_dir, state)

            if self._run_queue(work_dir, main_context, nodes, checkpoint):
                artifacts = {
                    n.task_id: (work_dir / "SHARED" / f"AGENT_{n.task_id}" / f"final_{n.task_id}.md").read_text(encoding="utf-8")
                    for n in nodes
                }
                final = self.llm_call("synthesize", {"main_context": main_context, "artifacts": artifacts})
                if final.get("done"):
                    answer = str(final.get("answer", "")).strip()
                    grounding = check_grounding(answer, [main_context, *artifacts.values()])
                    if grounding["ok"] or state["replans"] >= self.max_replans:
                        if not grounding["ok"]:
                            final["ungrounded_tokens"] = grounding["missing"]
                        atomic_write_json(work_dir / "final_answer.json", final)
                        if answer:
                            (work_dir / "final_answer.md").write_text(answer + "\n", encoding="utf-8")
                        return final
                    state["feedback"].append("ungrounded_claims: " + ", ".join(grounding["missing"]))
                else:
                    state["feedback"].append(final.get("reason", "incomplete_goal"))
            else:
                reasons: list[str] = []
                for n in nodes:
                    if n.status != "DONE" and n.dead_ends:
                        reasons.extend(n.dead_ends[-2:])
                state["feedback"].append("; ".join(reasons) if reasons else "queue_failed")

            state["tasks"] = []
            state["replans"] += 1
            save_state(work_dir, state)

        return {"done": False, "work_dir": str(work_dir), "dead_ends": state["feedback"]}

    def _run_queue(self, work_dir: Path, main_context: str, nodes: list[TaskNode], checkpoint) -> bool:
        while True:
            done_ids = {n.task_id for n in nodes if n.status == "DONE"}
            pending = [n for n in nodes if n.status != "DONE"]
            if not pending:
                return True
            ready = [n for n in pending if all(d in done_ids for d in n.depends_on)]
            if not ready:
                print(f"[queue] cycle fallback -> {pending[0].task_id}", file=sys.stderr, flush=True)
                ready = [pending[0]]
            if not run_single_node(work_dir, main_context, ready[0], self.llm_call, checkpoint):
                return False
