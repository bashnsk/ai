from __future__ import annotations

from worker_schema import WORKER_PROMPT, WORKER_SCHEMA

SCHEMAS: dict[str, dict] = {
    "decompose": {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string"},
                        "goal": {"type": "string"},
                        "depends_on": {"type": "array", "items": {"type": "string"}},
                        "max_tries": {"type": "integer"},
                    },
                    "required": ["task_id", "goal", "depends_on", "max_tries"],
                },
            }
        },
        "required": ["tasks"],
    },
    "worker": WORKER_SCHEMA,
    "critic": {
        "type": "object",
        "properties": {
            "ok": {"type": "boolean"},
            "has_evidence": {"type": "boolean"},
            "reason": {"type": "string"},
            "repair_method": {"type": "string"},
        },
        "required": ["ok", "has_evidence", "reason", "repair_method"],
    },
    "synthesize": {
        "type": "object",
        "properties": {
            "done": {"type": "boolean"},
            "answer": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["done", "answer", "reason"],
    },
}

SYSTEM_PROMPTS: dict[str, str] = {
    "decompose": (
        "Разбей MAIN_CONTEXT на минимальные проверяемые подзадачи. "
        "Укажи depends_on и max_tries от 1 до 15. Не повторяй dead_ends."
    ),
    "worker": WORKER_PROMPT,
    "critic": (
        "Проверь candidate по task и MAIN_CONTEXT. Без реальных фактов в evidence "
        "ставь ok=false и has_evidence=false. При отказе заполни новый repair_method."
    ),
    "synthesize": (
        "Собери итоговый ответ только по подтверждённым артефактам с кликабельными URL, "
        "если они есть в фактах. Если цель не закрыта, ставь done=false и опиши пробел в reason."
    ),
}
