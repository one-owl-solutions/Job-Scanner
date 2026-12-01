"""EURES: the EU job mobility portal (europa.eu/eures), EU/EEA countries + Norway, Iceland,
Liechtenstein, Switzerland. UNOFFICIAL: this is the JSON search the portal's own page calls,
found from the site's scripts on 30 Nov 2026. It isn't documented, so it may change; errors
show up in the run report instead of breaking the run. Off by default in the app.

  POST https://europa.eu/eures/api/jv-searchengine/public/jv-search/search
  (an older .../eures-apps/searchengine/page/jv-search/search URL from write-ups now 404s)

Politeness: europa.eu's robots.txt asks for a 10-second crawl delay, so requests are spaced
10 s apart. One request (up to 2) per role x EU country in your locations. Slow on purpose.

Language: each posting lists the languages it's published in (`availableLanguages`). When an
English version exists, its title and text are used; otherwise the job is tagged "other" and
the English-only rule drops it before it's stored. Checked live: Germany's results were all
German-only (0 of 50), Sweden's were 4 of 10 English. The `requiredLanguages` filter exists
but its value format isn't known (["en"] gave HTTP 500), so it isn't used.

Results sorted by "most recent" ignore relevance (they returned unrelated jobs), so we sort
by best match and drop postings older than the search window locally.

Job links use the portal's detail route, jv-se/jv-details/<id>. The route table was checked;
the exact route name sits in a script we didn't fetch, so this follows the known URL format.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from ..models import Job
from .base import PoliteSource, SearchQuery
from .boards import _matches, _recent

API = "https://europa.eu/eures/api/jv-searchengine/public/jv-search/search"
DETAIL = "https://europa.eu/eures/portal/jv-se/jv-details/{id}?lang=en"
PAGE = 50

# EU27 + EEA/EFTA countries EURES covers (lower-case ISO2, as the API takes them).
EURES_COUNTRIES = frozenset("""at be bg hr cy cz dk ee fi fr de gr hu ie it lv lt lu mt nl pl pt ro sk si es se
is li no ch""".split())


def search_body(text: str, country: str, page: int, session_id: str) -> dict:
    """The request body the portal sends (empty filters left as the site sends them)."""
    return {
        "resultsPerPage": PAGE, "page": page, "sortSearch": "BEST_MATCH",
        "keywords": [{"keyword": text, "specificSearchCode": "EVERYWHERE"}],
        "publicationPeriod": None, "occupationUris": [], "skillUris": [], "requiredExperienceCodes": [],
        "positionScheduleCodes": [], "sectorCodes": [], "educationAndQualificationLevelCodes": [],
        "positionOfferingCodes": [], "locationCodes": [country], "euresFlagCodes": [],
        "otherBenefitsCodes": [], "requiredLanguages": [], "minNumberPost": None, "sessionId": session_id,
    }


class EuresSource(PoliteSource):
    name = "eures"
    min_interval = 10.0  # robots.txt Crawl-delay

    def __init__(self, max_pages: int = 2, **kw):
        super().__init__(**kw)
        self.max_pages = max_pages
        self.session_id = uuid.uuid4().hex

    def _post(self, body: dict):
        import time
        from . import base
        host = "europa.eu"
        wait = base._LAST_HIT.get(host, 0.0) + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            r = self.session.post(API, json=body, timeout=30,
                                  headers={"Accept": "application/json", "Content-Type": "application/json"})
            r.raise_for_status()
            return r.json()
        finally:
            base._LAST_HIT[host] = time.monotonic()

    def search(self, q: SearchQuery) -> list[Job]:
        # Country-level only: EURES results carry a region code, not a city, so a city pick
        # searches its country. Remote, non-EU and "anywhere" searches are skipped (no request).
        if q.remote or q.country not in EURES_COUNTRIES:
            return []
        out: list[Job] = []
        for page in range(1, self.max_pages + 1):
            data = self._post(search_body(q.text, q.country, page, self.session_id))
            items = data.get("jvs") or []
            for d in items:
                j = self.parse(d)
                if _matches(j, q) and _recent(j, q.days):
                    out.append(j)
            english = sum(1 for j in out if j.language != "other")
            if len(items) < PAGE or english >= q.max_results:
                break
        # English versions first, so the cap never pushes them out in favour of ones the
        # English-only rule will drop anyway.
        out.sort(key=lambda j: j.language == "other")
        return out[: q.max_results]

    @staticmethod
    def parse(d: dict) -> Job:
        from ..geo import country_name
        langs = [str(x).lower() for x in d.get("availableLanguages") or []]
        tr = (d.get("translations") or {}).get("en") if "en" in langs else None
        title = (tr or {}).get("title") or d.get("title") or ""
        desc = (tr or {}).get("description") or d.get("description") or ""
        locs = d.get("locationMap") or {}
        cc = next(iter(locs), "").lower()
        created = d.get("creationDate")
        posted = datetime.fromtimestamp(created / 1000, tz=timezone.utc).isoformat() \
            if isinstance(created, (int, float)) else ""
        sched = ", ".join(d.get("positionScheduleCodes") or [])
        offering = d.get("positionOfferingCode") or ""
        return Job(
            source="eures", source_id=str(d.get("id")), title=title.strip(),
            company=((d.get("employer") or {}).get("name") or "").strip(),
            location=country_name(cc) or cc.upper(), url=DETAIL.format(id=d.get("id")),
            description=desc.strip(), posted_at=posted,
            employment_type=", ".join(x for x in (sched, offering) if x), publisher="EURES",
            country=cc, language="en" if "en" in langs else ("other" if langs else ""),
        )
