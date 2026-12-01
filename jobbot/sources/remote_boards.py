"""Remote job boards with free public APIs, no key. All three were checked live on 30 Nov 2026.

  Himalayas  GET https://himalayas.app/jobs/api/search?q=<kw>&sort=recent&page=<n>   (20 a page)
  Jobicy     GET https://jobicy.com/api/jobs?count=50&tag=<kw>
             (the /api/v2/remote-jobs URL in older docs now answers with a "legacy endpoint,
             migrate to /api/jobs" notice; Jobicy asks to be credited with a link to the
             original posting, which the app shows as the job link)
  Remotive   GET https://remotive.com/api/remote-jobs?search=<kw>   (listings delayed 24 h)

Terms: personal use only. Himalayas and Remotive forbid passing their jobs on to third
parties, so results stay in your local database and are never republished.

These only run for the "Remote" location. Each board says where a remote job is open to;
jobs you couldn't take (e.g. "USA only") are dropped before they're stored. A job is kept
when it's open worldwide, to India, to Europe/EMEA/APAC, or to one of your target countries.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from ..models import Job
from .base import PoliteSource, SearchQuery, html_to_text
from .boards import board_match

# CLAUDE.md "Target country list" (keep/add + research), as ISO2 codes.
TARGET_CODES = frozenset({"de", "at", "nl", "se", "fi", "ee", "lt", "lu", "pl", "ie", "gb", "au", "jp", "in",
                          "no", "dk"})
_OPEN_WORDS = ("worldwide", "anywhere", "global", "europe", "european", "emea", "eu ", "apac", "asia")


def open_to_me(restrictions: list[str] | str | None) -> bool:
    """True when a remote job's location restriction includes somewhere you can work from."""
    from ..geo import infer_country
    items = restrictions.split(",") if isinstance(restrictions, str) else list(restrictions or [])
    items = [i.strip() for i in items if i and i.strip()]
    if not items:
        return True  # no restriction given = worldwide
    for item in items:
        low = f"{item.lower()} "
        if any(w in low for w in _OPEN_WORDS) or low.strip() == "eu":
            return True
        if infer_country(item) in TARGET_CODES:
            return True
    return False


def _remote_job(source: str, sid: str, title: str, company: str, url: str, desc: str, posted: str,
                emp: str, publisher: str, open_to: str) -> Job:
    note = f"Remote, open to: {open_to}\n\n" if open_to else "Remote, no location restriction listed\n\n"
    # Location stays a plain "Remote" so the geo note doesn't pick up a stray country name.
    return Job(source=source, source_id=sid, title=title, company=company, location="Remote", url=url,
               description=(note + desc).strip(), posted_at=posted, employment_type=emp,
               publisher=publisher, remote=True, country="")


class HimalayasSource(PoliteSource):
    name = "himalayas"
    API = "https://himalayas.app/jobs/api/search"

    def __init__(self, max_pages: int = 2, **kw):
        super().__init__(**kw)
        self.max_pages = max_pages

    def search(self, q: SearchQuery) -> list[Job]:
        if not q.remote:
            return []
        out: list[Job] = []
        for page in range(1, self.max_pages + 1):
            data = self._polite_get(self.API, params={"q": q.text, "sort": "recent", "page": page}).json()
            items = data.get("jobs") or []
            out += [self.parse(d) for d in items if open_to_me(d.get("locationRestrictions"))]
            if len(items) < (data.get("limit") or 20):
                break
        return [j for j in out if board_match(j, q)][: q.max_results]

    @staticmethod
    def parse(d: dict) -> Job:
        pub = d.get("pubDate")
        posted = datetime.fromtimestamp(pub, tz=timezone.utc).isoformat() if isinstance(pub, (int, float)) else ""
        desc = html_to_text(d.get("description"))
        if d.get("minSalary") or d.get("maxSalary"):
            desc = (f"Salary: {d.get('minSalary') or '?'}-{d.get('maxSalary') or '?'} {d.get('currency') or ''} "
                    f"({d.get('salaryPeriod') or ''})\n\n{desc}")
        link = d.get("applicationLink") or d.get("guid") or ""
        return _remote_job("himalayas", str(d.get("guid") or link), d.get("title") or "", d.get("companyName") or "",
                           link, desc, posted, d.get("employmentType") or "", "Himalayas",
                           ", ".join(d.get("locationRestrictions") or []))


class JobicySource(PoliteSource):
    """Jobicy asks API users not to poll often: each keyword is fetched at most once an hour
    (the last fetch time is kept in the app's key/value store when one is given)."""
    name = "jobicy"
    API = "https://jobicy.com/api/jobs"
    MIN_GAP_S = 3600

    def __init__(self, kv: tuple[Callable[[str], str | None], Callable[[str, str], None]] | None = None, **kw):
        super().__init__(**kw)
        self.kv = kv

    def _due(self, tag: str) -> bool:
        if not self.kv:
            return True
        get, put = self.kv
        key = f"jobicy:last:{tag.lower()}"
        now = datetime.now(timezone.utc).timestamp()
        last = get(key)
        if last and now - float(last) < self.MIN_GAP_S:
            return False
        put(key, str(now))
        return True

    def search(self, q: SearchQuery) -> list[Job]:
        if not q.remote or not self._due(q.text):
            return []
        data = self._polite_get(self.API, params={"count": 50, "tag": q.text}).json()
        jobs = [self.parse(d) for d in data.get("jobs") or [] if open_to_me(d.get("jobGeo"))]
        return [j for j in jobs if board_match(j, q)][: q.max_results]

    @staticmethod
    def parse(d: dict) -> Job:
        jt = d.get("jobType")
        return _remote_job("jobicy", str(d.get("id") or d.get("url")), d.get("jobTitle") or "",
                           d.get("companyName") or "", d.get("url") or "", html_to_text(d.get("jobDescription")),
                           d.get("pubDate") or "", ", ".join(jt) if isinstance(jt, list) else (jt or ""),
                           "Jobicy", d.get("jobGeo") or "")


class RemotiveSource(PoliteSource):
    name = "remotive"
    API = "https://remotive.com/api/remote-jobs"

    def search(self, q: SearchQuery) -> list[Job]:
        if not q.remote:
            return []
        data = self._polite_get(self.API, params={"search": q.text, "limit": 50}).json()
        jobs = [self.parse(d) for d in data.get("jobs") or [] if open_to_me(d.get("candidate_required_location"))]
        return [j for j in jobs if board_match(j, q)][: q.max_results]

    @staticmethod
    def parse(d: dict) -> Job:
        desc = html_to_text(d.get("description"))
        if d.get("salary"):
            desc = f"Salary: {d['salary']}\n\n{desc}"
        return _remote_job("remotive", str(d.get("id") or d.get("url")), d.get("title") or "",
                           d.get("company_name") or "", d.get("url") or "", desc, d.get("publication_date") or "",
                           (d.get("job_type") or "").replace("_", " "), "Remotive",
                           d.get("candidate_required_location") or "")
