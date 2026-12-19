from __future__ import annotations

import json
import sys
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from schemas import SCHEMAS, SYSTEM_PROMPTS

DEFAULT_OLLAMA_URL = (
    "http://" + ".".join(("127", "0", "0", "1")) + ":11434/api/chat"
)

ROLE_RULES = {
    "decompose": (
        " Создавай подзадачи только для получения сырых данных инструментами; "
        "не создавай отдельную подзадачу на пересказ или форматирование — это делает synthesize."
    ),
    "critic": (
        " Поле tool_run.stdout — достоверный вывод реальной ОС, не считай его галлюцинацией. "
        "Проверяй только наличие нужных данных для task; сырой вывод инструмента допустим, "
        "потому что итоговую выжимку и форматирование делает этап synthesize."
    ),
}

def normalize_chat_url(url: str) -> str:
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") or "/api/chat"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))

def _normalize_plan(tasks: list[dict]) -> None:
    id_map: dict[str, str] = {}
    for idx, item in enumerate(tasks, start=1):
        raw_id = str(item.get("task_id", "")).strip()
        new_id = raw_id or f"task_{idx}"
        if new_id in id_map.values():
            new_id = f"task_{idx}"
        if raw_id:
            id_map[raw_id] = new_id
        id_map[str(idx)] = new_id
        item["task_id"] = new_id
        item["max_tries"] = min(max(int(item["max_tries"]), 1), 15)

    valid = {item["task_id"] for item in tasks}
    for item in tasks:
        deps = [id_map.get(str(d).strip(), str(d).strip()) for d in item.get("depends_on", [])]
        item["depends_on"] = [d for d in dict.fromkeys(deps) if d in valid and d != item["task_id"]]

def make_ollama_caller(
    model: str = "qwen3.5:9b",
    url: str = DEFAULT_OLLAMA_URL,
    num_ctx: int = 16384,
    seed: int = 42,
    timeout: int = 300,
):
    endpoint = normalize_chat_url(url)

    def call(role: str, payload: dict) -> dict:
        tag = f" try={payload['attempt']}" if "attempt" in payload else ""
        print(f"[llm] role={role}{tag} ...", file=sys.stderr, flush=True)
        system_text = SYSTEM_PROMPTS[role] + ROLE_RULES.get(role, "")
        body = {
            "model": model,
            "stream": False,
            "format": SCHEMAS[role],
            "options": {"temperature": 0, "seed": seed, "num_ctx": num_ctx},
            "messages": [
                {"role": "system", "content": system_text},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
        }
        for retry in range(2):
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw = (data.get("message", {}).get("content") or "").strip()
            if raw:
                parsed = json.loads(raw)
                if role == "decompose":
                    _normalize_plan(parsed["tasks"])
                return parsed
            print(f"[llm] empty content on {role}, retry={retry + 1}", file=sys.stderr, flush=True)
        raise RuntimeError(f"Ollama returned empty JSON content for role={role}")

    return call
