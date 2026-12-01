"""Adzuna: official job search API with India coverage. Free key at developer.adzuna.com.
Note: Adzuna returns a truncated description; the full text is behind redirect_url.
"""
from __future__ import annotations

from ..models import Job
from .base import SearchQuery, Source, html_to_text


# Countries Adzuna's search API serves (it is NOT India-only). Unsupported
# countries are skipped silently. List as of Nov 2026; check developer.adzuna.com.
ADZUNA_COUNTRIES = {"at", "au", "be", "br", "ca", "ch", "de", "es", "fr", "gb", "in", "it",
                    "mx", "nl", "nz", "pl", "sg", "us", "za"}


class AdzunaSource(Source):
    name = "adzuna"

    def __init__(self, app_id: str, app_key: str, country: str = "in", quota=None, **kw):
        super().__init__(**kw)
        self.app_id, self.app_key, self.country = app_id, app_key, country
        self.quota = quota  # MonthlyQuota or None

    def search(self, q: SearchQuery) -> list[Job]:
        country = q.country or self.country
        if q.remote or country not in ADZUNA_COUNTRIES:
            return []
        params = {
            "app_id": self.app_id,
            "app_key": self.app_key,
            "what": q.text,
            "results_per_page": min(50, q.max_results),
            "max_days_old": q.days,
            "content-type": "application/json",
        }
        if q.city:
            params["where"] = q.city
        if q.track == "consulting":
            params["contract"] = 1
        else:
            params["permanent"] = 1
        if self.quota is not None:
            self.quota.spend()  # raises QuotaExhausted when the free calls are gone
        r = self._get(f"https://api.adzuna.com/v1/api/jobs/{country}/search/1", params=params)
        return [self.parse(d, country) for d in r.json().get("results", [])]

    @staticmethod
    def parse(d: dict, country: str = "") -> Job:
        return Job(
            source="adzuna",
            source_id=str(d.get("id")),
            title=html_to_text(d.get("title")),
            company=(d.get("company") or {}).get("display_name", ""),
            location=(d.get("location") or {}).get("display_name", ""),
            url=d.get("redirect_url", ""),
            description=html_to_text(d.get("description")),
            posted_at=d.get("created", ""),
            employment_type=" ".join(x for x in (d.get("contract_type"), d.get("contract_time")) if x),
            publisher="Adzuna",
            country=country,
        )
