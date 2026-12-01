"""JSearch v2 (OpenWeb Ninja): Google for Jobs results, which include listings
from LinkedIn, Naukri, Indeed, Glassdoor and company career sites. Each result
links back to the original posting, so you apply there as normal.

Uses GET /jsearch/search-v2 (the legacy /search endpoint is retired):
  - auth header  x-api-key
  - pagination   pass back the `cursor` from each response
  - filters      query, country, language, date_posted, work_from_home

Employment type isn't a documented v2 filter, so consulting searches add
"contract" to the query and results are filtered locally by job_employment_type.

Default provider is OpenWeb Ninja directly (app.openwebninja.com). If you
subscribed on RapidAPI instead, set JSEARCH_PROVIDER=rapidapi.
"""
from __future__ import annotations

from ..models import Job
from .base import SearchQuery, Source

PROVIDERS = {
    "openwebninja": "https://api.openwebninja.com/jsearch/search-v2",
    "rapidapi": "https://jsearch.p.rapidapi.com/search-v2",
}
CONTRACT_TYPES = {"CONTRACTOR", "PARTTIME", "PART_TIME", "CONTRACT", "FREELANCE", "TEMPORARY"}


def _date_posted(days: int) -> str:
    if days <= 1:
        return "today"
    if days <= 3:
        return "3days"
    if days <= 7:
        return "week"
    if days <= 31:
        return "month"
    return "all"


class JSearchSource(Source):
    name = "jsearch"

    def __init__(self, api_key: str, provider: str = "openwebninja", country: str = "in",
                 base_url: str = "", max_calls: int = 3, quota=None, **kw):
        super().__init__(**kw)
        self.api_key, self.provider, self.country = api_key, provider, country
        self.url = base_url or PROVIDERS.get(provider, PROVIDERS["openwebninja"])
        self.max_calls = max_calls
        self.quota = quota  # ReportedQuota or None
        self.exhausted_msg = ""  # set when the quota ran out mid-search (partial results kept)

    def _request(self, params: dict) -> dict:
        """One API call with quota handling. Raises QuotaExhausted when the monthly quota is
        used up; waits and retries briefly on a per-second rate limit."""
        import time

        import requests

        from ..quota import QuotaExhausted
        if self.exhausted_msg:
            raise QuotaExhausted(self.exhausted_msg)
        if self.quota is not None:
            self.quota.check()  # known to be used up: don't spend a call
        for attempt in range(3):
            # Google-Jobs-backed responses occasionally take >30s.
            r = self.session.get(self.url, params=params, headers=self._headers(), timeout=60)
            if self.quota is not None:
                self.quota.update_from_headers(r.headers)
            if r.status_code != 429:
                r.raise_for_status()
                return r.json()
            monthly = "quota" in r.text.lower() or (self.quota is not None and self.quota.exhausted)
            if monthly:
                if self.quota is not None:
                    self.quota.mark_exhausted()
                    raise QuotaExhausted(self.quota.message())
                raise QuotaExhausted("jsearch: monthly request quota used up")
            if attempt < 2:  # too many requests per second: back off and retry
                time.sleep(float(r.headers.get("Retry-After") or 2 * (attempt + 1)))
        raise QuotaExhausted("jsearch: rate-limited (too many requests per second); try again in a minute")

    def _headers(self) -> dict:
        if self.provider == "rapidapi":
            return {"X-RapidAPI-Key": self.api_key, "X-RapidAPI-Host": "jsearch.p.rapidapi.com"}
        return {"x-api-key": self.api_key}

    def search(self, q: SearchQuery) -> list[Job]:
        where = q.where_text
        text = f"{q.text} contract" if q.track == "consulting" else q.text
        params = {
            "query": f"{text} in {where}" if where and not q.remote else text,
            "country": q.country or self.country,
            "date_posted": _date_posted(q.days),
        }
        if q.remote:
            params["work_from_home"] = "true"

        jobs: list[Job] = []
        cursor = None
        from ..quota import QuotaExhausted
        for _ in range(self.max_calls):
            if cursor:
                params["cursor"] = cursor
            try:
                body = self._request(params)
            except QuotaExhausted as e:
                if not jobs:
                    raise
                self.exhausted_msg = str(e)  # keep the pages we got; later searches stop early
                break
            items, cursor = self._unpack(body)
            jobs += [self.parse(d) for d in items]
            if not cursor or len(jobs) >= q.max_results:
                break

        if q.track == "consulting":
            # Keep contract-type jobs, plus those with no type given (often freelance).
            jobs = [j for j in jobs if not j.employment_type or
                    any(t in j.employment_type.upper() for t in CONTRACT_TYPES)]
        return jobs[: q.max_results]

    @staticmethod
    def _unpack(body: dict) -> tuple[list[dict], str | None]:
        """v2 envelope: jobs under `data` (list, or dict with `jobs`), cursor at top level or in data."""
        data = body.get("data", [])
        if isinstance(data, dict):
            items = data.get("jobs") or data.get("results") or []
            cursor = data.get("cursor") or data.get("next_cursor")
        else:
            items, cursor = data, None
        cursor = cursor or body.get("cursor") or body.get("next_cursor")
        return [d for d in items if isinstance(d, dict)], cursor

    @staticmethod
    def parse(d: dict) -> Job:
        loc = ", ".join(x for x in (d.get("job_city"), d.get("job_state"), d.get("job_country")) if x)
        return Job(
            source="jsearch",
            source_id=str(d.get("job_id")),
            title=d.get("job_title") or "",
            company=d.get("employer_name") or "",
            location=loc or d.get("job_location") or "",
            url=d.get("job_apply_link") or d.get("job_google_link") or "",
            description=d.get("job_description") or "",
            posted_at=d.get("job_posted_at_datetime_utc") or "",
            employment_type=d.get("job_employment_type") or "",
            publisher=d.get("job_publisher") or "",
            remote=d.get("job_is_remote"),
            country=(d.get("job_country") or "").lower(),
        )
