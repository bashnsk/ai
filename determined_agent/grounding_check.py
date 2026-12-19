from __future__ import annotations

import re

URL_RE = re.compile(r"https?://[^\s\)\]>\"']+")
VERSION_RE = re.compile(r"\b\d+\.\d+(?:\.\d+)*\b")
PATH_RE = re.compile(r"(?<![A-Za-z0-9_:/])/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+")


def _clean_url(raw: str) -> str:
    return raw.rstrip(".,;:!?")


def extract_claims(text: str) -> dict[str, list[str]]:
    urls = list(dict.fromkeys(_clean_url(m) for m in URL_RE.findall(text)))
    without_urls = URL_RE.sub(" ", text)
    paths = list(dict.fromkeys(PATH_RE.findall(without_urls)))
    versions = list(dict.fromkeys(VERSION_RE.findall(without_urls)))
    return {"urls": urls, "paths": paths, "versions": versions}


def check_grounding(answer: str, evidence_texts: list[str]) -> dict:
    corpus = "\n".join(evidence_texts)
    claims = extract_claims(answer)
    missing: list[str] = []

    for url in claims["urls"]:
        base = url.split("#", 1)[0]
        if url not in corpus and base not in corpus:
            missing.append(f"url:{url}")

    for path in claims["paths"]:
        if path not in corpus:
            missing.append(f"path:{path}")

    for ver in claims["versions"]:
        if ver not in corpus:
            missing.append(f"version:{ver}")

    return {"ok": not missing, "missing": missing}
