from __future__ import annotations

import html
from html.parser import HTMLParser
import re
import subprocess
from urllib.parse import parse_qs, unquote, urlencode, urlparse, urlunsplit

REF_RE = re.compile(r"^\s*(\d+)\.\s+(https?://\S+)\s*$")
INLINE_REF_RE = re.compile(r"\[(\d+)\]")
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _build_search_url(query: str) -> str:
    host = ".".join(("html", "duckduckgo", "com"))
    return urlunsplit(("https", host, "/html/", urlencode({"q": query}), ""))


def _unwrap_url(raw_url: str) -> str:
    if raw_url.startswith("//"):
        raw_url = "https:" + raw_url
    parsed = urlparse(raw_url)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg", [""])[0]
        if target:
            return unquote(target)
    return raw_url


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


class _DDGParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[dict[str, str]] = []
        self._in_title = False
        self._in_snippet = False
        self._cur_url = ""
        self._title_parts: list[str] = []
        self._snippet_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""
        if tag == "a" and "result__a" in cls:
            self._in_title = True
            self._cur_url = _unwrap_url(attr_map.get("href") or "")
            self._title_parts = []
        elif "result__snippet" in cls:
            self._in_snippet = True
            self._snippet_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title:
            self._in_title = False
            title = _clean("".join(self._title_parts))
            if self._cur_url and "duckduckgo.com" not in urlparse(self._cur_url).netloc:
                self.items.append({"url": self._cur_url, "title": title, "snippet": ""})
        elif self._in_snippet and tag in {"a", "div", "span"}:
            self._in_snippet = False
            snippet = _clean("".join(self._snippet_parts))
            if self.items and snippet and not self.items[-1]["snippet"]:
                self.items[-1]["snippet"] = snippet

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        elif self._in_snippet:
            self._snippet_parts.append(data)


def _parse_html_results(raw_html: str, limit: int) -> list[dict[str, str]]:
    parser = _DDGParser()
    parser.feed(raw_html)
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for item in parser.items:
        url = item["url"]
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def _extract_lynx_blocks(dump_text: str) -> dict[str, tuple[str, str]]:
    lines = dump_text.splitlines()
    blocks: dict[str, tuple[str, str]] = {}
    for idx, line in enumerate(lines):
        if REF_RE.match(line):
            break
        matches = INLINE_REF_RE.findall(line)
        if not matches:
            continue
        ref_id = matches[0]
        if ref_id in blocks:
            continue
        title = _clean(INLINE_REF_RE.sub("", line))
        if len(title) < 4:
            continue
        snippet_lines: list[str] = []
        for follow in lines[idx + 1 : idx + 7]:
            stripped = follow.strip()
            if not stripped:
                if snippet_lines:
                    break
                continue
            if REF_RE.match(follow) or INLINE_REF_RE.match(stripped):
                break
            cleaned = _clean(INLINE_REF_RE.sub("", stripped))
            if cleaned and "duckduckgo.com" not in cleaned:
                snippet_lines.append(cleaned)
        blocks[ref_id] = (title, " ".join(snippet_lines)[:380])
    return blocks


def _fallback_lynx(url: str, timeout: int, limit: int) -> tuple[int, list[dict[str, str]], str]:
    cmd = ["lynx", "-dump", "-width=120", f"-connect_timeout={timeout}", url]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    blocks = _extract_lynx_blocks(proc.stdout)
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for line in proc.stdout.splitlines():
        match = REF_RE.match(line)
        if not match:
            continue
        ref_id, raw_link = match.group(1), match.group(2)
        target = _unwrap_url(raw_link)
        if "duckduckgo.com" in urlparse(target).netloc or target in seen:
            continue
        seen.add(target)
        title, snippet = blocks.get(ref_id, ("", ""))
        items.append({"url": target, "title": title, "snippet": snippet})
        if len(items) >= limit:
            break
    return proc.returncode, items, proc.stderr.strip()


def _format_items(items: list[dict[str, str]]) -> str:
    blocks: list[str] = []
    for idx, item in enumerate(items, start=1):
        head = f"{idx}. {item['title']} — {item['url']}" if item["title"] else f"{idx}. {item['url']}"
        if item["snippet"]:
            blocks.append(f"{head}\n   {item['snippet']}")
        else:
            blocks.append(head)
    return "\n".join(blocks)


def search_web(query: str, timeout: int = 30, limit: int = 8) -> dict:
    clean = query.strip()
    if not clean:
        return {"ok": False, "returncode": 2, "stdout": "", "stderr": "empty query"}

    url = _build_search_url(clean)
    items: list[dict[str, str]] = []
    rc = 0
    err = ""
    try:
        proc = subprocess.run(
            ["curl", "-sSL", "--max-time", str(timeout), "-A", UA, url],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        rc = proc.returncode
        err = proc.stderr.strip()
        if proc.returncode == 0 and proc.stdout:
            items = _parse_html_results(proc.stdout, limit)
        if not items:
            rc, items, err = _fallback_lynx(url, timeout, limit)
    except FileNotFoundError:
        return {"ok": False, "returncode": 127, "stdout": "", "stderr": "not found: curl/lynx"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": f"timeout after {timeout}s"}

    body = _format_items(items)
    return {
        "ok": rc == 0 and bool(items),
        "returncode": rc if items else (rc or 1),
        "stdout": body,
        "stderr": "" if items else (err or "no search results"),
    }
