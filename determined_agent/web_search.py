from __future__ import annotations

import re
import subprocess
from urllib.parse import parse_qs, unquote, urlencode, urlparse, urlunsplit

REF_RE = re.compile(r"^\s*(\d+)\.\s+(https?://\S+)\s*$")

def _build_search_url(query: str) -> str:
    host = ".".join(("html", "duckduckgo", "com"))
    return urlunsplit(("https", host, "/html/", urlencode({"q": query}), ""))

def _unwrap_url(raw_url: str) -> str:
    parsed = urlparse(raw_url)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg", [""])[0]
        if target:
            return unquote(target)
    return raw_url

def search_web(query: str, timeout: int = 30, limit: int = 8) -> dict:
    clean = query.strip()
    if not clean:
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": "empty query"}

    url = _build_search_url(clean)
    cmd = ["lynx", "-dump", "-width=120", f"-connect_timeout={timeout}", url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return {"ok": False, "returncode": 127, "stdout": "", "stderr": "not found: lynx"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": f"timeout after {timeout}s"}

    urls: list[str] = []
    for line in proc.stdout.splitlines():
        match = REF_RE.match(line)
        if not match:
            continue
        target = _unwrap_url(match.group(2))
        if "duckduckgo.com" in urlparse(target).netloc:
            continue
        if target not in urls:
            urls.append(target)
        if len(urls) >= limit:
            break

    body = "\n".join(f"{idx}. {link}" for idx, link in enumerate(urls, start=1))
    return {
        "ok": proc.returncode == 0 and bool(urls),
        "returncode": proc.returncode if urls else (proc.returncode or 1),
        "stdout": body,
        "stderr": "" if urls else (proc.stderr.strip() or "no search results"),
    }
