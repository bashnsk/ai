from __future__ import annotations

import json
from pathlib import Path
import tempfile

from orchestrator import DeterministicOrchestrator
from state_store import save_state


def check_repair_and_log(tmp: Path) -> None:
    seen_methods: list[str] = []

    def fake_llm(role: str, payload: dict) -> dict:
        if role == "decompose":
            return {"tasks": [{"task_id": "t1", "goal": "g1", "depends_on": [], "max_tries": 15}]}
        if role == "worker":
            seen_methods.append(payload["method"])
            return {"method": payload["method"], "tool": "python", "payload": "print(42)", "result": "42"}
        if role == "critic":
            if payload["candidate"]["method"] == "initial":
                return {"ok": False, "has_evidence": False, "reason": "retry", "repair_method": "repaired"}
            return {"ok": True, "has_evidence": True, "reason": "", "repair_method": ""}
        return {"done": True, "answer": "OK 42", "reason": ""}

    res = DeterministicOrchestrator(tmp, fake_llm).start("goal", "repair_test")
    assert res["done"] and seen_methods == ["initial", "repaired"]
    logs = list(tmp.glob("*/SHARED/AGENT_t1/attempts.jsonl"))
    assert len(logs) == 1 and len(logs[0].read_text(encoding="utf-8").splitlines()) == 2


def check_try15_and_resume(tmp: Path) -> None:
    calls = 0

    def always_fail(role: str, payload: dict) -> dict:
        nonlocal calls
        if role == "decompose":
            return {"tasks": [{"task_id": "t1", "goal": "g1", "depends_on": [], "max_tries": 15}]}
        if role == "worker":
            calls += 1
            return {"method": "m", "tool": "python", "payload": "print(1)", "result": "1"}
        return {"ok": False, "has_evidence": False, "reason": "bad", "repair_method": "alt"}

    res = DeterministicOrchestrator(tmp, always_fail, max_replans=0).start("goal", "cap_test")
    assert not res["done"] and calls == 15

    work_dir = Path(res["work_dir"])
    save_state(work_dir, {"title": "cap_test", "replans": 0, "feedback": [], "tasks": []})
    done_res = DeterministicOrchestrator(tmp, lambda r, p: (
        {"tasks": [{"task_id": "t1", "goal": "g1", "depends_on": [], "max_tries": 15}]}
        if r == "decompose" else
        {"method": "ok", "tool": "python", "payload": "print(7)", "result": "7"}
        if r == "worker" else
        {"ok": True, "has_evidence": True, "reason": "", "repair_method": ""}
        if r == "critic" else
        {"done": True, "answer": "RESUMED 7", "reason": ""}
    )).resume(work_dir)
    assert done_res["done"] and json.dumps(done_res).find("RESUMED 7") != -1


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        check_repair_and_log(root)
        check_try15_and_resume(root)
    print("self_check: OK")
