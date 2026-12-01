"""Sweden: JobTech JobSearch, the open API over Arbetsförmedlingen's job ads (Platsbanken).

Official and open data (CC0), no key: checked live on 30 Nov 2026 (no `api-key` header
needed). GET https://jobsearch.api.jobtechdev.se/search?q=<keywords>&offset=<n>&limit=<=100
A query returns at most ~2,100 hits, so we keep one specific query per role.

Most ads are in Swedish; the "English postings only" rule (lang.py) drops those. Ads that
list a required language get it added to the description so the AI scorer sees it.
"""
from __future__ import annotations

from ..models import Job
from .base import PoliteSource, SearchQuery
from .boards import _location_ok, _recent

API = "https://jobsearch.api.jobtechdev.se/search"
PAGE = 100


class JobTechSource(PoliteSource):
    name = "jobtech"

    def __init__(self, max_pages: int = 2, **kw):
        super().__init__(**kw)
        self.max_pages = max_pages

    def search(self, q: SearchQuery) -> list[Job]:
        # Swedish board: only for Sweden (or a search with no place at all). Remote-only
        # searches are left to the remote boards.
        if q.remote or (q.country and q.country != "se"):
            return []
        jobs: list[Job] = []
        limit = min(PAGE, max(1, q.max_results))
        for page in range(self.max_pages):
            r = self._polite_get(API, params={"q": q.text, "offset": page * limit, "limit": limit},
                                 headers={"accept": "application/json"})
            hits = r.json().get("hits") or []
            jobs += [self.parse(h) for h in hits]
            if len(hits) < limit or len(jobs) >= q.max_results:
                break
        return [j for j in jobs if _location_ok(j, q) and _recent(j, q.days)][: q.max_results]

    @staticmethod
    def parse(h: dict) -> Job:
        addr = h.get("workplace_address") or {}
        city = addr.get("city") or addr.get("municipality") or ""
        region = addr.get("region") or ""
        desc = ((h.get("description") or {}).get("text") or "").strip()
        langs = [x.get("label") for x in ((h.get("must_have") or {}).get("languages") or []) if x.get("label")]
        if langs:
            desc += "\n\nLanguages required: " + ", ".join(langs)
        model = ((h.get("workplace_model") or {}).get("label") or "").lower()
        return Job(
            source="jobtech", source_id=str(h.get("id")),
            title=h.get("headline") or "", company=(h.get("employer") or {}).get("name") or "",
            location=", ".join(x for x in (city, region, "Sweden") if x),
            url=h.get("webpage_url") or "", description=desc,
            posted_at=h.get("publication_date") or "",
            employment_type=(h.get("employment_type") or {}).get("label") or "",
            publisher="Platsbanken (JobTech)",
            remote=True if "distans" in model else None,
            country="se",
        )
