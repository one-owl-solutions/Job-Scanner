"""Read schema.org JobPosting data embedded in job pages.

Most job boards embed this JSON-LD so Google for Jobs can index them, which
makes it the most stable way to read a job page without site-specific
scrapers. Used by the page watcher and the "Check a job link" tab.
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser

from ..models import Job
from .base import html_to_text

_LD = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)


def _walk(obj):
    if isinstance(obj, list):
        for x in obj:
            yield from _walk(x)
    elif isinstance(obj, dict):
        yield obj
        for k in ("@graph", "itemListElement", "mainEntity"):
            if k in obj:
                yield from _walk(obj[k])


def _is_posting(d: dict) -> bool:
    t = d.get("@type")
    return t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t)


def find_postings(html: str) -> list[dict]:
    out = []
    for block in _LD.findall(html):
        raw = block.strip().replace("\n", " ")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            # Some sites leave trailing commas or HTML comments; try a light cleanup.
            try:
                data = json.loads(re.sub(r",\s*([}\]])", r"\1", re.sub(r"<!--.*?-->", "", raw)))
            except json.JSONDecodeError:
                continue
        out += [d for d in _walk(data) if _is_posting(d)]
    return out


def _first(x):
    return x[0] if isinstance(x, list) and x else x


def _text(x) -> str:
    if isinstance(x, dict):
        return str(x.get("name") or x.get("@id") or "")
    return str(x or "")


def posting_to_job(d: dict, page_url: str, source: str) -> Job:
    from ..geo import infer_country

    org = _first(d.get("hiringOrganization"))
    locs = d.get("jobLocation") or []
    locs = locs if isinstance(locs, list) else [locs]
    parts, country = [], ""
    for loc in locs[:3]:
        addr = (loc or {}).get("address", {}) if isinstance(loc, dict) else {}
        if isinstance(addr, str):
            parts.append(addr)
            continue
        cc = _text(addr.get("addressCountry"))
        bits = [addr.get("addressLocality"), addr.get("addressRegion"), cc]
        parts.append(", ".join(str(b) for b in bits if b))
        if not country and cc:
            country = cc.lower() if len(cc) == 2 else (infer_country(cc) or "")
    location = " / ".join(p for p in parts if p)
    remote = str(d.get("jobLocationType", "")).upper() == "TELECOMMUTE" or None
    etype = d.get("employmentType")
    etype = ", ".join(etype) if isinstance(etype, list) else (etype or "")
    url = d.get("url") or page_url
    ident = _first(d.get("identifier"))
    sid = (ident.get("value") if isinstance(ident, dict) else ident) or url
    return Job(
        source=source,
        source_id=str(sid)[:200],
        title=html_to_text(d.get("title") or ""),
        company=_text(org),
        location=location,
        url=url,
        description=html_to_text(d.get("description") or ""),
        posted_at=str(d.get("datePosted") or ""),
        employment_type=str(etype),
        publisher=source.split(":", 1)[-1],
        remote=remote,
        country=country or (infer_country(location) or ""),
    )


class _Readable(HTMLParser):
    """Fallback text extraction for pages without JSON-LD."""

    SKIP = {"script", "style", "noscript", "nav", "header", "footer", "svg", "form"}

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.title = ""
        self._in_title = False
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.depth += 1
        if tag == "title":
            self._in_title = True
        if tag in ("p", "li", "br", "h1", "h2", "h3", "div"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth:
            self.depth -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.depth:
            self.parts.append(data)


def readable_text(html: str) -> tuple[str, str]:
    """(page title, main text) for pages without structured data."""
    p = _Readable()
    p.feed(html)
    text = re.sub(r"[ \t]+", " ", "".join(p.parts))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return p.title.strip(), text
