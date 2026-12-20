from __future__ import annotations
import re

from dataclasses import asdict
from datetime import datetime
from pathlib import Path
import sys

from grounding_check import check_grounding
from node_runner import LLMCall, run_single_node
from state_store import TaskNode, atomic_write_json, load_state, save_state, slugify


def _maybe_save_requested_file(task: str, answer: str) -> str:
    match = re.search(r"((?:~|/)[\w./-]+\.(?:txt|md|json|csv|log))", task)
    if not match or not answer.strip():
        return _maybe_save_requested_file(main_context, answer)
    target = Path(match.group(1)).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(answer.strip() + "\n", encoding="utf-8")
    note = f"Сохранено в файл: {target}"
    return _maybe_save_requested_file(main_context, answer) if str(target) in answer else f"{answer.rstrip()}\n\n{note}"


def _collect_available_artifacts(work_dir: Path, nodes: list[TaskNode]) -> dict[str, str]:
    artifacts: dict[str, str] = {}
    for node in nodes:
        path = work_dir / "SHARED" / f"AGENT_{node.task_id}" / f"final_{node.task_id}.md"
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                artifacts[node.task_id] = text
    shared = work_dir / "SHARED"
    if shared.is_dir():
        for md in sorted(shared.rglob("final_*.md")):
            text = md.read_text(encoding="utf-8").strip()
            if text:
                key = md.stem.removeprefix('final_')
                if key not in artifacts:
                    artifacts[key] = text
    cache_dir = work_dir / "CACHE"
    if cache_dir.is_dir():
        import json
        for item in sorted(cache_dir.glob("web_dump_*.json")):
            if item.stem in artifacts:
                continue
            try:
                stdout = str(json.loads(item.read_text(encoding="utf-8")).get("stdout", "")).strip()
            except (OSError, ValueError):
                continue
            if stdout:
                artifacts[item.stem] = stdout[:12000]
    return artifacts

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
        last_nodes: list[TaskNode] = []

        while state["replans"] <= self.max_replans:
            if not state["tasks"]:
                plan = self.llm_call("decompose", {"main_context": main_context, "dead_ends": state["feedback"]})
                state["tasks"] = [asdict(TaskNode(**item)) for item in plan["tasks"]]
                atomic_write_json(work_dir / "plan.json", plan)
                save_state(work_dir, state)

            nodes = [TaskNode(**item) for item in state["tasks"]]
            last_nodes = nodes

            def checkpoint() -> None:
                state["tasks"] = [asdict(n) for n in nodes]
                save_state(work_dir, state)

            queue_ok = self._run_queue(work_dir, main_context, nodes, checkpoint)
            artifacts = _collect_available_artifacts(work_dir, nodes)
            if queue_ok or (artifacts and state["replans"] >= self.max_replans):
                synth_payload = {"main_context": main_context, "artifacts": artifacts}
                if not queue_ok:
                    synth_payload["note"] = (
                        "Часть узлов не закрылась полностью. Дай максимально полезный "
                        "ответ строго по найденным артефактам и честно отметь, чего не хватило."
                    )
                final = self.llm_call("synthesize", synth_payload)
                answer = str(final.get("answer", "")).strip()
                if answer and (final.get("done") or not queue_ok):
                    grounding = check_grounding(answer, [main_context, *artifacts.values()])
                    if grounding["ok"] or state["replans"] >= self.max_replans:
                        final["done"] = True
                        if not grounding["ok"]:
                            final["ungrounded_tokens"] = grounding["missing"]
                        atomic_write_json(work_dir / "final_answer.json", final)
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
                state["feedback"].append("; ".join(reasons) if reasons else "need_alternative_strategy")

            state["tasks"] = []
            state["replans"] += 1
            save_state(work_dir, state)

        artifacts = _collect_available_artifacts(work_dir, last_nodes)
        fallback = self.llm_call(
            "synthesize",
            {
                "main_context": main_context,
                "artifacts": artifacts,
                "dead_ends": state["feedback"],
                "note": "Лимит попыток исчерпан. Собери лучший ответ из найденного и укажи проверенные источники.",
            },
        )
        answer = str(fallback.get("answer", "")).strip()
        if answer:
            fallback["done"] = True
            atomic_write_json(work_dir / "final_answer.json", fallback)
            (work_dir / "final_answer.md").write_text(answer + "\n", encoding="utf-8")
            return fallback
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
