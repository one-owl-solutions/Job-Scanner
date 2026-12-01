"""Watch niche job boards that have no API (motorsport, Japan, relocation).

How it works, politely:
  1. Fetch the board's listing page (respecting robots.txt).
  2. Collect links on the same site that look like job pages and whose link
     text matches one of your target roles.
  3. Open at most `max_details` new ones (1 request/second) and read the
     schema.org JobPosting data the page embeds for Google.
Pages already in your database are never fetched again.

Check each site's terms before enabling it: some boards forbid automated
access. If a board blocks you or has no JobPosting data, use its email
alerts instead (Profile tab > alert senders) or paste links into
"Check a job link".

Presets are starting points; site layouts change. If one returns nothing,
paste the board's search-results URL for your role instead.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from ..models import Job
from .base import USER_AGENT, SearchQuery, Source
from .jsonld import find_postings, posting_to_job

PRESETS: dict[str, dict] = {
    "motorsportjobs": {"label": "Motorsport Jobs (F1, WEC, NASCAR, motorsport suppliers)",
                       "url": "https://www.motorsportjobs.com/en/jobs", "country": "", "pages": 3},
    "tokyodev": {"label": "TokyoDev (English-friendly tech jobs in Japan)",
                 "url": "https://www.tokyodev.com/jobs", "country": "jp"},
    "japandev": {"label": "Japan Dev (curated tech jobs in Japan)",
                 "url": "https://japan-dev.com/jobs", "country": "jp"},
    "wantedly": {"label": "Wantedly (Japan; mostly Japanese-language posts)",
                 "url": "https://www.wantedly.com/projects", "country": "jp",
                 "pattern": r"/projects/\d+"},
    "relocateme": {"label": "Relocate.me (tech jobs with visa + relocation)",
                   "url": "https://relocate.me/search", "country": ""},
}

JOB_PATH = re.compile(r"/(jobs?|vacanc\w*|positions?|careers?|stellen\w*|opening\w*)/", re.I)
SKIP_PATH = re.compile(r"/(login|register|signup|employers?|pricing|blog|companies/?$|search$)", re.I)


class _Anchors(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._buf = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join("".join(self._buf).split())))
            self._href = None


def candidate_links(html: str, base_url: str, words: set[str], pattern: str | None = None) -> list[str]:
    """Same-site job-looking links whose anchor text matches a role word (or is empty).
    `pattern` overrides the default job-URL test for sites like Wantedly (/projects/123)."""
    custom = re.compile(pattern) if pattern else None
    host = urlparse(base_url).netloc
    p = _Anchors()
    p.feed(html)
    seen, out = set(), []
    for href, text in p.links:
        url = urljoin(base_url, href).split("#")[0]
        u = urlparse(url)
        if u.netloc != host or url.rstrip("/") == base_url.rstrip("/"):
            continue
        if custom:
            if not custom.search(u.path):
                continue
        else:
            if not JOB_PATH.search(u.path + "/") or SKIP_PATH.search(u.path):
                continue
            # Need something after the /jobs/ segment, i.e. a specific posting.
            if not re.search(r"/(jobs?|vacanc\w*|positions?|careers?|stellen\w*|opening\w*)/[^/]+", u.path, re.I):
                continue
        t = text.lower()
        # Non-Latin link text (e.g. Japanese) can't be matched to English role words; let it through.
        if words and t and re.search(r"[a-z]", t) and not any(w in t for w in words):
            continue
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


class PageWatchSource(Source):
    def __init__(self, key_or_url: str, skip_url: Callable[[str], bool] = lambda _: False,
                 max_details: int = 20, delay: float = 1.0, **kw):
        super().__init__(**kw)
        preset = PRESETS.get(key_or_url)
        self.url = preset["url"] if preset else key_or_url
        self.default_country = preset["country"] if preset else ""
        self.pattern = (preset or {}).get("pattern")
        self.pages = (preset or {}).get("pages", 1)
        self.key = key_or_url if preset else urlparse(self.url).netloc
        self.name = f"watch:{self.key}"
        self.skip_url, self.max_details, self.delay = skip_url, max_details, delay
        self._robots: RobotFileParser | None = None
        self._cache: list[Job] | None = None

    def _allowed(self, url: str) -> bool:
        if self._robots is None:
            rp = RobotFileParser()
            try:
                r = self.session.get(urljoin(self.url, "/robots.txt"), timeout=15)
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except Exception:
                rp.parse([])
            self._robots = rp
        return self._robots.can_fetch(USER_AGENT, url)

    def fetch_all(self, words: set[str]) -> list[Job]:
        if self._cache is not None:
            return self._cache
        if not self._allowed(self.url):
            raise PermissionError(f"robots.txt disallows {self.url}")
        jobs: list[Job] = []
        links: list[str] = []
        for n in range(1, self.pages + 1):
            page_url = self.url if n == 1 else f"{self.url}{'&' if '?' in self.url else '?'}page={n}"
            if n > 1:
                time.sleep(self.delay)
            try:
                listing = self._get(page_url).text
            except Exception:
                if n == 1:
                    raise
                break
            # The listing page itself may carry JobPosting data (some boards do).
            jobs += [posting_to_job(d, page_url, self.name) for d in find_postings(listing)]
            links += [l for l in candidate_links(listing, self.url, words, self.pattern) if l not in links]
        fetched = 0
        for link in links:
            if fetched >= self.max_details:
                break
            if self.skip_url(link) or not self._allowed(link):
                continue
            time.sleep(self.delay)
            fetched += 1
            try:
                page = self._get(link).text
            except Exception:
                continue
            jobs += [posting_to_job(d, link, self.name) for d in find_postings(page)]
        for j in jobs:
            j.country = j.country or self.default_country
        self._cache = jobs
        return jobs

    def search(self, q: SearchQuery) -> list[Job]:
        from .boards import board_match
        words = {w for w in re.findall(r"[a-z0-9+#]+", q.text.lower()) if len(w) > 2}
        return [j for j in self.fetch_all(words) if board_match(j, q)][: q.max_results]
