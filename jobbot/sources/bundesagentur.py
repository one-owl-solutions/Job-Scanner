"""Bundesagentur für Arbeit (German Federal Employment Agency) job search.

Germany's largest vacancy database. Uses the public client key that the
agency's own job portal uses (documented by the community at
github.com/bundesAPI/jobsuche-api). No sign-up needed.

The search result has no description text, only title, employer, place and a
link, so these jobs are scored from the title (like email alerts) unless you
review them via "Check a job link".
"""
from __future__ import annotations

from ..models import Job
from .base import SearchQuery, Source

URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobs"
PUBLIC_KEY = "jobboerse-jobsuche"


class BundesagenturSource(Source):
    name = "bundesagentur"

    def search(self, q: SearchQuery) -> list[Job]:
        if q.country != "de" or q.remote:
            return []
        params = {
            "was": q.text,
            "size": min(50, q.max_results),
            "page": 1,
            "veroeffentlichtseit": min(100, q.days),
            # 1 = employment, 2 = self-employment/freelance
            "angebotsart": 2 if q.track == "consulting" else 1,
        }
        if q.city:
            params["wo"] = q.city
            params["umkreis"] = 50
        r = self._get(URL, params=params, headers={"X-API-Key": PUBLIC_KEY})
        return [self.parse(d) for d in r.json().get("stellenangebote", [])]

    @staticmethod
    def parse(d: dict) -> Job:
        place = d.get("arbeitsort") or {}
        loc = ", ".join(x for x in (place.get("ort"), place.get("region"), place.get("land")) if x)
        refnr = d.get("refnr", "")
        return Job(
            source="bundesagentur",
            source_id=str(refnr),
            title=d.get("titel") or d.get("beruf") or "",
            company=d.get("arbeitgeber") or "",
            location=loc,
            url=d.get("externeUrl") or f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}",
            description="",
            posted_at=d.get("aktuelleVeroeffentlichungsdatum") or d.get("eintrittsdatum") or "",
            publisher="Arbeitsagentur",
            country="de",
        )
