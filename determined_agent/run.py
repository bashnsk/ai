from __future__ import annotations

import argparse
from pathlib import Path
import sys

from ollama_adapter import DEFAULT_OLLAMA_URL, make_ollama_caller
from orchestrator import DeterministicOrchestrator


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Детерминированный ИИ-агент")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--task", help="Текст задачи для нового запуска")
    mode.add_argument("--resume", type=Path, help="Путь к рабочей папке с state.json")
    parser.add_argument("--title", default="task", help="Короткий заголовок папки")
    parser.add_argument("--root", type=Path, default=Path("runs"), help="Каталог прогонов")
    parser.add_argument("--model", default="qwen3.5:9b", help="Имя модели в Ollama")
    parser.add_argument("--url", default=DEFAULT_OLLAMA_URL, help="Endpoint Ollama chat API")
    parser.add_argument("--num-ctx", type=int, default=262144, help="Размер контекста")
    parser.add_argument("--seed", type=int, default=42, help="Фиксированный seed")
    parser.add_argument("--max-replans", type=int, default=2, help="Лимит перепланирований")
    return parser.parse_args()



def _save_requested_output(task_text: str, out_obj: object) -> None:
    if not task_text:
        return
    if isinstance(out_obj, dict):
        text = str(out_obj.get("answer") or out_obj.get("final") or "").strip()
    else:
        text = str(out_obj or "").strip()
    if not text:
        return
    exts = (".txt", ".md", ".json", ".csv", ".log")
    for raw in task_text.split():
        token = raw.strip(".,;:!?()[]'\"")
        if (token.startswith("~/") or token.startswith("/")) and token.endswith(exts):
            target = Path(token).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            kept = [
                blk for blk in text.split("\n\n")
                if "Проблема с файлом" not in blk and "Если бы была возможность выполнить команду" not in blk
            ]
            clean_text = "\n\n".join(kept).strip() or text
            if isinstance(out_obj, dict) and "answer" in out_obj:
                out_obj["answer"] = clean_text
            target.write_text(clean_text + "\n", encoding="utf-8")
            print(f"\n[saved] {target} ({target.stat().st_size} bytes)")
            return


def main() -> int:
    args = parse_args()
    caller = make_ollama_caller(
        model=args.model,
        url=args.url,
        num_ctx=args.num_ctx,
        seed=args.seed,
    )
    orch = DeterministicOrchestrator(
        root_dir=args.root,
        llm_call=caller,
        max_replans=args.max_replans,
    )
    result = (
        orch.resume(args.resume)
        if args.resume
        else orch.start(args.task, args.title)
    )
    _save_requested_output(getattr(args, 'task', ''), result)
    if result.get("done"):
        print(result["answer"])
        return 0
    print("Задача не завершена:", result.get("work_dir", ""), file=sys.stderr)
    for item in result.get("dead_ends", []):
        print(f"- {item}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
