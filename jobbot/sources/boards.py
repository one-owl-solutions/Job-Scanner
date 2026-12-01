"""Company career boards with public JSON APIs (no key, explicitly meant for this).

Greenhouse: https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true
Lever:      https://api.lever.co/v0/postings/{company}?mode=json

Find a company's token from its careers URL, e.g.
  job-boards.greenhouse.io/rivian  -> greenhouse token "rivian"
  jobs.lever.co/acme               -> lever company "acme"

These return a company's *whole* board, so we filter by query words here.
Workday-hosted boards (common with OEMs and tier-1s) have no public API and
are better covered through JSearch.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from ..models import Job
from .base import SearchQuery, Source, html_to_text


def _matches(job: Job, q: SearchQuery) -> bool:
    words = [w for w in re.findall(r"[a-z0-9+#]+", q.text.lower()) if len(w) > 2]
    hay = f"{job.title} {job.description[:3000]}".lower()
    title = job.title.lower()
    # Require at least one query word in the title, and half of them anywhere.
    in_title = any(w in title for w in words)
    anywhere = sum(w in hay for w in words)
    return not words or (in_title and anywhere >= max(1, len(words) // 2))


def _location_ok(job: Job, q: SearchQuery) -> bool:
    """Used for sources that return everything and must be filtered locally."""
    from ..geo import infer_country
    loc = (job.location or "").lower()
    is_remote = bool(job.remote) or any(w in loc for w in ("remote", "anywhere", "work from home"))
    if q.remote:
        return is_remote
    if not (q.city or q.country):
        return True
    if is_remote:
        return True
    cc = job.country or infer_country(job.location)
    if q.city:
        aliases = {"bengaluru": ["bengaluru", "bangalore"], "munich": ["munich", "münchen"],
                   "gothenburg": ["gothenburg", "göteborg"], "cologne": ["cologne", "köln"]}
        if any(a in loc for a in aliases.get(q.city.lower(), [q.city.lower()])):
            return True
        return False
    return cc == q.country


def _recent(job: Job, days: int) -> bool:
    if not job.posted_at:
        return True
    try:
        ts = datetime.fromisoformat(job.posted_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if ts.tzinfo is None:  # date-only or naive timestamps (common in JSON-LD)
        ts = ts.replace(tzinfo=timezone.utc)
    return ts >= datetime.now(timezone.utc) - timedelta(days=days)


def _country(loc: str) -> str:
    from ..geo import infer_country
    return infer_country(loc) or ""


def board_match(job: Job, q: SearchQuery) -> bool:
    return _matches(job, q) and _location_ok(job, q) and _recent(job, q.days * 4)


class GreenhouseSource(Source):
    def __init__(self, board_token: str, **kw):
        super().__init__(**kw)
        self.token = board_token.strip()
        self.name = f"greenhouse:{self.token}"

    def fetch_all(self) -> list[Job]:
        r = self._get(f"https://boards-api.greenhouse.io/v1/boards/{self.token}/jobs", params={"content": "true"})
        return [self.parse(d, self.token) for d in r.json().get("jobs", [])]

    def search(self, q: SearchQuery) -> list[Job]:
        jobs = [j for j in self.fetch_all() if _matches(j, q) and _location_ok(j, q) and _recent(j, q.days * 4)]
        return jobs[: q.max_results]

    @staticmethod
    def parse(d: dict, token: str) -> Job:
        company = (d.get("company_name") or token).strip()
        return Job(
            source=f"greenhouse:{token}",
            source_id=str(d.get("id")),
            title=d.get("title", ""),
            company=company,
            location=(d.get("location") or {}).get("name", ""),
            url=d.get("absolute_url", ""),
            description=html_to_text(d.get("content")),
            posted_at=d.get("first_published") or d.get("updated_at") or "",
            publisher="Greenhouse",
            country=_country((d.get("location") or {}).get("name", "")),
        )


class LeverSource(Source):
    def __init__(self, company: str, **kw):
        super().__init__(**kw)
        self.company = company.strip()
        self.name = f"lever:{self.company}"

    def fetch_all(self) -> list[Job]:
        r = self._get(f"https://api.lever.co/v0/postings/{self.company}", params={"mode": "json"})
        return [self.parse(d, self.company) for d in r.json()]

    def search(self, q: SearchQuery) -> list[Job]:
        jobs = [j for j in self.fetch_all() if _matches(j, q) and _location_ok(j, q) and _recent(j, q.days * 4)]
        return jobs[: q.max_results]

    @staticmethod
    def parse(d: dict, company: str) -> Job:
        cats = d.get("categories") or {}
        created = d.get("createdAt")
        posted = datetime.fromtimestamp(created / 1000, tz=timezone.utc).isoformat() if created else ""
        desc = d.get("descriptionPlain") or html_to_text(d.get("description"))
        for block in d.get("lists", []) or []:
            desc += f"\n\n{block.get('text', '')}\n{html_to_text(block.get('content'))}"
        return Job(
            source=f"lever:{company}",
            source_id=str(d.get("id")),
            title=d.get("text", ""),
            company=company,
            location=cats.get("location", "") or "",
            url=d.get("hostedUrl", ""),
            description=desc.strip(),
            posted_at=posted,
            employment_type=cats.get("commitment", "") or "",
            publisher="Lever",
            remote=(d.get("workplaceType") == "remote") if d.get("workplaceType") else None,
            country=(d.get("country") or "").lower() or _country(cats.get("location", "")),
        )
