from __future__ import annotations

import html
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

import requests

from ..models import Job, Track

USER_AGENT = "JobBot/0.1 (personal job search)"


@dataclass
class SearchQuery:
    text: str                  # e.g. "automotive data scientist"
    location: str = ""         # label as picked in the app, e.g. "Munich, Germany"
    track: Track = "fulltime"
    max_results: int = 30
    days: int = 14             # only postings from the last N days, where supported
    city: str = ""             # parsed from location
    country: str = ""          # ISO2 lower, parsed from location
    remote: bool = False

    @classmethod
    def for_place(cls, text: str, place, **kw) -> "SearchQuery":
        return cls(text=text, location=place.label, city=place.city, country=place.country,
                   remote=place.remote, **kw)

    @property
    def where_text(self) -> str:
        """Human location for free-text search engines: 'Munich, Germany' / 'Germany' / ''."""
        from ..geo import country_name
        cname = country_name(self.country)
        return ", ".join(x for x in (self.city, cname) if x)


class Source(ABC):
    name: str = "source"

    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)

    @abstractmethod
    def search(self, q: SearchQuery) -> list[Job]:
        ...

    def _get(self, url: str, **kw) -> requests.Response:
        r = self.session.get(url, timeout=kw.pop("timeout", 30), **kw)
        r.raise_for_status()
        return r


_LAST_HIT: dict[str, float] = {}  # host -> time of the last request (shared by all polite sources)


class PoliteSource(Source):
    """A Source that waits so each host sees at most one request per `min_interval` seconds.
    Used by the free sources added in v0.6; older sources keep their own behaviour."""
    min_interval: float = 1.0

    def _polite_get(self, url: str, **kw) -> requests.Response:
        import time
        from urllib.parse import urlparse
        host = urlparse(url).netloc
        wait = _LAST_HIT.get(host, 0.0) + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            return self._get(url, **kw)
        finally:
            _LAST_HIT[host] = time.monotonic()


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t]+")


def html_to_text(s: str | None) -> str:
    """Good enough for job descriptions: unescape, strip tags, keep line breaks."""
    if not s:
        return ""
    s = html.unescape(html.unescape(s))  # Greenhouse double-escapes
    s = re.sub(r"(?i)<\s*(br|/p|/h\d|/div|/ul|/ol)\s*/?>", "\n", s)
    s = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", s)
    s = _TAG.sub("", s)
    s = _WS.sub(" ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()
