"""Arbeitnow: free public job-board API, no key. Germany/Europe (arbeitnow.com)
and the UK (arbeitnow.co.uk). Supports a visa_sponsorship filter, which fits
a relocation search well. Arbeitnow asks API users to link back to them; the
app shows "via Arbeitnow" on each job.

The API has no keyword search, so we pull a few pages (newest first) once per
run and filter locally per role.
"""
from __future__ import annotations

from datetime import datetime, timezone

from ..models import Job
from .base import SearchQuery, Source, html_to_text
from .boards import board_match

ENDPOINTS = {"de": "https://www.arbeitnow.com/api/job-board-api",
             "gb": "https://www.arbeitnow.co.uk/api/job-board-api"}


class ArbeitnowSource(Source):
    name = "arbeitnow"

    def __init__(self, pages: int = 3, visa_only: bool = True, **kw):
        super().__init__(**kw)
        self.pages, self.visa_only = pages, visa_only
        self._cache: dict[str, list[Job]] = {}

    def fetch_all(self, region: str = "de") -> list[Job]:
        if region in self._cache:
            return self._cache[region]
        jobs: list[Job] = []
        for page in range(1, self.pages + 1):
            params = {"page": page}
            if self.visa_only:
                params["visa_sponsorship"] = "true"
            data = self._get(ENDPOINTS[region], params=params).json()
            jobs += [self.parse(d, region) for d in data.get("data", [])]
            if not (data.get("links") or {}).get("next"):
                break
        self._cache[region] = jobs
        return jobs

    def search(self, q: SearchQuery) -> list[Job]:
        if q.country and q.country not in ENDPOINTS:
            # The DE endpoint also carries other European and remote roles.
            if not q.remote:
                return []
        regions = [q.country] if q.country in ENDPOINTS else ["de", "gb"] if q.remote else ["de"]
        out = []
        for region in regions:
            out += [j for j in self.fetch_all(region) if board_match(j, q)]
        return out[: q.max_results]

    @staticmethod
    def parse(d: dict, region: str = "de") -> Job:
        from ..geo import infer_country

        created = d.get("created_at")
        posted = datetime.fromtimestamp(created, tz=timezone.utc).isoformat() if isinstance(created, (int, float)) \
            else str(created or "")
        loc = d.get("location") or ""
        return Job(
            source="arbeitnow",
            source_id=str(d.get("slug") or d.get("url")),
            title=d.get("title") or "",
            company=d.get("company_name") or "",
            location=loc,
            url=d.get("url") or "",
            description=html_to_text(d.get("description")),
            posted_at=posted,
            employment_type=", ".join(d.get("job_types") or []),
            publisher="Arbeitnow",
            remote=bool(d.get("remote")),
            country=infer_country(loc) or ("" if d.get("remote") else region),
        )
