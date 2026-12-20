from __future__ import annotations
import re

import json
import sys
import time
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from schemas import SCHEMAS, SYSTEM_PROMPTS

DEFAULT_OLLAMA_URL = (
    "http://" + ".".join(("127", "0", "0", "1")) + ":11434/api/chat"
)

FAST_ROLES = {"decompose", "worker", "critic"}


ROLE_NUM_PREDICT = {
    "decompose": 1024,
    "worker": 1536,
    "critic": 1024,
    "synthesize": 8192,
}

ROLE_RULES = {
    "decompose": (
        " Создавай подзадачи только для получения сырых данных инструментами; "
        "не создавай отдельную подзадачу на пересказ или форматирование — это делает synthesize. "
        "Если данные находятся на одной странице (например, топ-N списка или сводная таблица), "
        "создавай одну подзадачу сбора вместо нескольких однотипных."
    ),
    "worker": (
        "При поиске вызовов функций/методов по маске пути используй python3 + ast строго по этой маске "
        "(не расширяй поиск на соседние папки, если не просили git ls-files) и печатай file:line in func() -> call. "
        "При работе с git ls-files всегда переходи в корень репозитория (cd \"$(git rev-parse --show-toplevel)\") "
        "и считай размеры, строки и итоговые суммы одним скриптом python3, печатая готовые числа в stdout. "
        "Если нужно сохранить результат предыдущих шагов в файл (в том числе в ~), "
        "прочитай свежие артефакты из SHARED/ и CACHE/ внутри текущего запуска, запиши файл "
        "используй Path.expanduser() или $HOME вместо кавычек вокруг ~, проверь наличие файла через ls -la и выведи его полный путь и содержимое в stdout. "
        " Если вопрос про изменение цены, динамику или статистику за период, "
        "добавляй в web_search слова 'аналитика цен', 'динамика' или 'подорожал', "
        "чтобы не попадать только на лендинги подключения. "
        "При подсчёте строк по каталогу обходи все подпапки рекурсивно и сортируй по убыванию до обрезки."
    ),
    "critic": (
        "Если задача проверяет наличие пакета, файла, процесса или настройки, "
        "и локальная команда вернула сообщение об отсутствии (not installed, not found, "
        "No module named, не найден), это валидное доказательство: ставь ok=true и has_evidence=true. "

        " Поле tool_run.stdout — достоверный вывод реальной ОС, не считай его галлюцинацией. "
        "Если tool=web_search и задача ищет источники или ссылки, непустой список URL в stdout — "
        "достаточное доказательство (ok=true, has_evidence=true). "
        "Проверяй только наличие нужных данных для task; сырой вывод инструмента допустим, "
        "потому что итоговую выжимку и форматирование делает этап synthesize."
    ),
    "synthesize": (
        " Точно интерпретируй вывод CLI: в uptime запись 'up HH:MM' означает часы и минуты "
        "(дни пишутся явно словом 'day'/'days'). "
        "Если запрос состоит из нескольких частей, дай явный ответ по каждой части на основе всех артефактов. "
        "В локальных задачах без веб-источников не пиши про отсутствие кликабельных URL. Никогда не утверждай, что у агента нет доступа к файловой системе: файлы создают и проверяют узлы worker через bash/python."
    ),
}

SPINNER = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


def normalize_chat_url(url: str) -> str:
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") or "/api/chat"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def _safe_task_id(raw: object, idx: int) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(raw or "")).strip("_")[:48]
    return cleaned or f"task_{idx}"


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


class _ProgressLine:
    def __init__(self, label: str) -> None:
        self.label = label
        self.tty = sys.stderr.isatty()
        self.start = time.monotonic()
        self.first_tok: float | None = None
        self.last_draw = 0.0
        self.frame = 0
        self.width = 0

    def update(self, phase: str, tokens: int, force: bool = False) -> None:
        if not self.tty:
            return
        now = time.monotonic()
        if not force and (now - self.last_draw) < 0.08:
            return
        if tokens > 0 and self.first_tok is None:
            self.first_tok = now
        elapsed = now - self.start
        gen_time = (now - self.first_tok) if self.first_tok is not None else 0.0
        speed = (tokens / gen_time) if gen_time > 0.05 else 0.0
        glyph = SPINNER[self.frame % len(SPINNER)]
        self.frame += 1
        line = f"{glyph} [{phase:<7}] {self.label:<20} {tokens:>5} tok  {speed:>6.1f} tok/s  {elapsed:>5.1f}s"
        self.width = max(self.width, len(line))
        sys.stderr.write("\r" + line.ljust(self.width))
        sys.stderr.flush()
        self.last_draw = now

    def finish(self, tokens: int, speed: float, prompt_tokens: int) -> None:
        elapsed = time.monotonic() - self.start
        tail = f"  (prompt {prompt_tokens} tok)" if prompt_tokens else ""
        line = f"✓ [done   ] {self.label:<20} {tokens:>5} tok  {speed:>6.1f} tok/s  {elapsed:>5.1f}s{tail}"
        if self.tty:
            sys.stderr.write("\r" + line.ljust(self.width) + "\n")
        else:
            sys.stderr.write(line + "\n")
        sys.stderr.flush()


def _stream_chat(req: urllib.request.Request, timeout: int, label: str) -> tuple[str, dict]:
    bar = _ProgressLine(label)
    bar.update("prefill", 0, force=True)
    content_parts: list[str] = []
    chunks = 0
    meta: dict = {}

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw_line in resp:
            text = raw_line.decode("utf-8").strip()
            if not text:
                continue
            item = json.loads(text)
            msg = item.get("message") or {}
            think_piece = msg.get("thinking") or ""
            content_piece = msg.get("content") or ""
            if think_piece:
                chunks += 1
                bar.update("think", chunks)
            if content_piece:
                chunks += 1
                content_parts.append(content_piece)
                bar.update("json", chunks)
            if item.get("done"):
                meta = item

    eval_count = int(meta.get("eval_count") or chunks)
    eval_ns = int(meta.get("eval_duration") or 0)
    prompt_count = int(meta.get("prompt_eval_count") or 0)
    speed = (eval_count / (eval_ns / 1_000_000_000)) if eval_ns > 0 else 0.0
    bar.finish(eval_count, speed, prompt_count)
    return "".join(content_parts).strip(), meta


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
        label = f"role={role}{tag}"
        system_text = SYSTEM_PROMPTS[role] + ROLE_RULES.get(role, "")
        body = {
            "model": model,
            "stream": True,
            "think": role not in FAST_ROLES,
            "format": SCHEMAS[role],
            "options": {
            "num_predict": ROLE_NUM_PREDICT.get(role, 2048),
            "repeat_penalty": 1.1,"temperature": 0, "seed": seed, "num_ctx": num_ctx},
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
            raw, _ = _stream_chat(req, timeout, label)
            if raw:
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    if role == "critic":
                        return {"ok": False, "has_evidence": False, "reason": "truncated_or_invalid_json"}
                    if role == "worker":
                        return {"tool": "bash", "payload": ""}
                    if role == "decompose":
                        return {"tasks": []}
                    return {"answer": raw}
                if role == "decompose":
                    _normalize_plan(parsed["tasks"])
                return parsed
            print(f"[llm] empty content on {role}, retry={retry + 1}", file=sys.stderr, flush=True)
        raise RuntimeError(f"Ollama returned empty JSON content for role={role}")

    return call
