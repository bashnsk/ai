from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import urlparse

from web_search import search_web

CACHEABLE_TOOLS = {"web_search", "web_dump"}
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BLOCK_MARKERS = (
    "captcha",
    "smartcaptcha",
    "recaptcha",
    "hcaptcha",
    "cloudflare",
    "cf-browser-verification",
    "ddos-guard",
    "qrator",
    "проверка браузера",
    "подтвердите, что вы не робот",
    "вы не робот",
    "access denied",
    "attention required",
    "enable javascript and cookies",
)

class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip += 1
        elif tag in {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            text = data.strip()
            if text:
                self._parts.append(text + " ")

    def text(self) -> str:
        raw = "".join(self._parts)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        return "\n".join(ln for ln in lines if ln)

def _html_to_text(html_doc: str) -> str:
    parser = _TextExtractor()
    parser.feed(html_doc)
    return parser.text()

def is_blocked_page(text: str) -> bool:
    sample = text[:12000].lower()
    if any(marker in sample for marker in BLOCK_MARKERS):
        return len(text.strip()) < 6000 or "smartcaptcha" in sample or "cf-browser-verification" in sample
    return False

def _clip(text: str, limit: int = 40000) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n...[truncated {len(text) - limit} chars]"

def _cache_path(work_dir: Path, tool: str, payload: str) -> Path:
    digest = hashlib.sha256(f"{tool}\n{payload.strip()}".encode("utf-8")).hexdigest()[:24]
    return work_dir / "CACHE" / f"{tool}_{digest}.json"

def _load_cache(work_dir: Path, tool: str, payload: str) -> dict | None:
    if tool not in CACHEABLE_TOOLS:
        return None
    path = _cache_path(work_dir, tool, payload)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if tool == "web_dump" and is_blocked_page(data.get("stdout", "")):
            return None
        return {**data, "cached": True}
    except (OSError, json.JSONDecodeError):
        return None

def _save_cache(work_dir: Path, tool: str, payload: str, res: dict) -> None:
    if tool not in CACHEABLE_TOOLS or not res.get("ok"):
        return
    if tool == "web_dump" and is_blocked_page(res.get("stdout", "")):
        return
    path = _cache_path(work_dir, tool, payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")

def _search_artifacts(work_dir: Path, payload: str, max_hits: int = 8) -> dict:
    raw = payload.strip()
    context = 20
    if "::" in raw:
        pattern_text, ctx_text = raw.rsplit("::", 1)
        if ctx_text.strip().isdigit():
            raw = pattern_text.strip()
            context = min(max(int(ctx_text.strip()), 0), 80)
    if not raw:
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": "empty search pattern"}
    try:
        regex = re.compile(raw, re.IGNORECASE)
    except re.error as exc:
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": f"invalid regex: {exc}"}

    shared = work_dir / "SHARED"
    if not shared.is_dir():
        return {"ok": True, "returncode": 0, "stdout": "(no artifacts yet)", "stderr": ""}

    blocks: list[str] = []
    for file_path in sorted(shared.rglob("*")):
        if not file_path.is_file() or file_path.suffix not in {".md", ".txt", ".json", ".log"}:
            continue
        lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        hit_indices = [i for i, line in enumerate(lines) if regex.search(line)]
        if not hit_indices:
            continue
        rel = file_path.relative_to(work_dir)
        for idx in hit_indices[:max_hits]:
            lo = max(0, idx - context)
            hi = min(len(lines), idx + context + 1)
            snippet = "\n".join(f"{n + 1}: {lines[n]}" for n in range(lo, hi))
            blocks.append(f"=== {rel} (line {idx + 1}) ===\n{snippet}")
            if len(blocks) >= max_hits:
                break
        if len(blocks) >= max_hits:
            break

    out = "\n\n".join(blocks) if blocks else f"(no matches for: {raw})"
    return {"ok": True, "returncode": 0, "stdout": _clip(out), "stderr": ""}

def _run_cmd(cmd: list[str], cwd: Path, timeout: int) -> dict:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": _clip(proc.stdout),
            "stderr": _clip(proc.stderr),
        }
    except FileNotFoundError:
        return {"ok": False, "returncode": 127, "stdout": "", "stderr": f"not found: {cmd[0]}"}
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "returncode": -1,
            "stdout": _clip(exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")),
            "stderr": f"timeout after {timeout}s",
        }

def _usable_text(text: str, min_len: int = 250) -> bool:
    clean = text.strip()
    return len(clean) >= min_len and not is_blocked_page(clean)

def _fetch_web_dump(url: str, work_dir: Path, timeout: int) -> dict:
    saw_block = False

    lynx_res = _run_cmd(["lynx", "-dump", "-display_charset=utf-8", "-width=120", f"-connect_timeout={timeout}", url], work_dir, timeout)
    if lynx_res["ok"] and _usable_text(lynx_res["stdout"], min_len=600):
        return lynx_res
    saw_block = saw_block or is_blocked_page(lynx_res["stdout"])

    reader_url = "https://r." + "jina.ai/" + url
    jina_res = _run_cmd(["curl", "-sSL", "--max-time", str(timeout), "-A", UA, reader_url], work_dir, timeout)
    if jina_res["ok"] and _usable_text(jina_res["stdout"]):
        return {"ok": True, "returncode": 0, "stdout": _clip(jina_res["stdout"]), "stderr": ""}
    saw_block = saw_block or is_blocked_page(jina_res["stdout"])

    curl_res = _run_cmd(["curl", "-sSL", "--max-time", str(timeout), "-A", UA, url], work_dir, timeout)
    if curl_res["ok"] and curl_res["stdout"].strip():
        extracted = _html_to_text(curl_res["stdout"])
        if _usable_text(extracted):
            return {"ok": True, "returncode": 0, "stdout": _clip(extracted), "stderr": ""}
        saw_block = saw_block or is_blocked_page(extracted)

    for browser in ("chromium", "google-chrome", "chromium-browser"):
        exe = shutil.which(browser)
        if not exe:
            continue
        b_cmd = [
            exe,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--virtual-time-budget=8000",
            f"--user-agent={UA}",
            "--dump-dom",
            url,
        ]
        b_res = _run_cmd(b_cmd, work_dir, timeout)
        if b_res["ok"] and b_res["stdout"].strip():
            extracted = _html_to_text(b_res["stdout"])
            if _usable_text(extracted):
                return {"ok": True, "returncode": 0, "stdout": _clip(extracted), "stderr": ""}
            saw_block = saw_block or is_blocked_page(extracted)

    if saw_block:
        return {
            "ok": False,
            "returncode": 403,
            "stdout": "",
            "stderr": "blocked_by_captcha: switch to web_search snippets or alternative mirror/source",
        }
    return lynx_res

def execute_tool(tool: str, payload: str, work_dir: Path, timeout: int = 30) -> dict:
    cached = _load_cache(work_dir, tool, payload)
    if cached is not None:
        return {"tool": tool, **cached}

    user_cwd = Path.cwd()
    if tool in {"bash", "python"}:
        home_dir = str(Path.home())
        payload = (
            payload.replace('"~/', f'"{home_dir}/')
            .replace("'~/", f"'{home_dir}/")
            .replace("(~/", f"({home_dir}/")
        )
    if tool == "bash":
        payload = f"export AGENT_WORK_DIR={str(work_dir)!r}\n" + payload
        res = _run_cmd(["bash", "-lc", payload], user_cwd, timeout)
    elif tool == "python":
        payload = f"import os; os.environ.setdefault('AGENT_WORK_DIR', {str(work_dir)!r})\n" + payload
        res = _run_cmd([sys.executable, "-c", payload], user_cwd, timeout)
    elif tool == "read_file":
        root = work_dir.resolve()
        target = (root / payload).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            res = {"ok": False, "returncode": 1, "stdout": "", "stderr": f"missing: {payload}"}
        else:
            text = target.read_text(encoding="utf-8", errors="replace")
            if isinstance(text, str): text = "\n".join(f"{_idx}: {_ln}" for _idx, _ln in enumerate(text.splitlines(), 1))
            res = {"ok": True, "returncode": 0, "stdout": _clip(text), "stderr": ""}
    elif tool == "search_artifact":
        res = _search_artifacts(work_dir, payload)
    elif tool == "web_dump":
        parsed = urlparse(payload.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            res = {"ok": False, "returncode": 2, "stdout": "", "stderr": f"invalid url: {payload}"}
        else:
            res = _fetch_web_dump(payload.strip(), work_dir, timeout)
    elif tool == "web_search":
        res = search_web(payload, timeout=timeout)
        if res.get("ok") and res.get("stdout"):
            urls = re.findall(r"https?://\S+", res["stdout"])
            excerpts: list[str] = []
            for url in list(dict.fromkeys(urls))[:3]:
                clean_url = url.rstrip(".,;:!?)]")
                dumped = execute_tool("web_dump", clean_url, work_dir, timeout=min(timeout, 15))
                if dumped.get("ok") and dumped.get("stdout", "").strip():
                    snippet = dumped["stdout"].strip()[:6000]
                    excerpts.append(f"--- PAGE: {clean_url} ---\n{snippet}")
            if excerpts:
                res["stdout"] = _clip(res["stdout"] + "\n\n" + "\n\n".join(excerpts))
    else:
        res = {"ok": False, "returncode": 2, "stdout": "", "stderr": f"unknown tool: {tool}"}

    _save_cache(work_dir, tool, payload, res)
    return {"tool": tool, **res}

def format_evidence(run: dict) -> str:
    body = run["stdout"].strip() or run["stderr"].strip() or "(empty output)"
    return f"tool={run['tool']} rc={run['returncode']}\n{body}"
