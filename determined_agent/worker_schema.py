from __future__ import annotations

WORKER_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "method": {"type": "string"},
        "tool": {
            "type": "string",
            "enum": ["bash", "python", "read_file", "web_dump", "web_search"],
        },
        "payload": {"type": "string"},
    },
    "required": ["method", "tool", "payload"],
}

WORKER_PROMPT = (
    "Сформируй один вызов инструмента для текущей подзадачи task: "
    "bash (команда), python (код), read_file (относительный путь), "
    "web_search (поисковый запрос, возвращает список URL) или "
    "web_dump (полный http/https URL для чтения через lynx). "
    "Не пиши итоговый ответ заранее и не повторяй подходы из dead_ends."
)
