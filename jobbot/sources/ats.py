"""Paste any careers URL; we work out what's behind it.

Most company career pages are hosted on an applicant-tracking system (ATS)
that exposes the job list as JSON. Using that is faster, more complete and
kinder to the site than scraping HTML:

  jobs.lever.co/<co>                    -> Lever postings API (public)
  boards.greenhouse.io/<t>, job-boards.greenhouse.io/<t>  -> Greenhouse API (public)
  jobs.ashbyhq.com/<org>                -> Ashby posting API (public)
  careers.smartrecruiters.com/<co>, jobs.smartrecruiters.com/<co>
                                        -> SmartRecruiters postings API (public)
  <tenant>.wdN.myworkdayjobs.com/<site> -> Workday job-search JSON the site itself
                                           uses (unofficial; common at OEMs/tier-1s)
  <slug>.jobs.personio.de|.com          -> Personio XML feed (public)
  apply.workable.com/<slug>, <slug>.workable.com -> Workable widget API (public, documented)
  <slug>.teamtailor.com                 -> Teamtailor jobs RSS (public)
  <slug>.recruitee.com                  -> Recruitee offers API (public)
  anything else                         -> page watcher (schema.org JobPosting)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from ..models import Job
from .base import PoliteSource, SearchQuery, Source, html_to_text
from .boards import GreenhouseSource, LeverSource, board_match


@dataclass(frozen=True)
class Detected:
    kind: str     # lever | greenhouse | ashby | smartrecruiters | workday | watch
    ident: str    # company token, or the full URL for workday/watch
    label: str


def detect(url_or_token: str) -> Detected:
    s = url_or_token.strip()
    if not s:
        return Detected("watch", s, "")
    if not s.startswith("http"):
        s = "https://" + s
    u = urlparse(s)
    host, parts = u.netloc.lower(), [p for p in u.path.split("/") if p]
    first = parts[0] if parts else ""
    if host.endswith("lever.co") and first:
        return Detected("lever", first, f"Lever · {first}")
    if "greenhouse.io" in host:
        tok = first if first not in ("embed", "v1") else (re.search(r"for=([\w-]+)", u.query) or [None, ""])[1]
        if tok:
            return Detected("greenhouse", tok, f"Greenhouse · {tok}")
    if host == "jobs.ashbyhq.com" and first:
        return Detected("ashby", first, f"Ashby · {first}")
    if host.endswith("smartrecruiters.com") and first:
        return Detected("smartrecruiters", first, f"SmartRecruiters · {first}")
    if host.endswith("myworkdayjobs.com"):
        return Detected("workday", s, f"Workday · {host.split('.')[0]}")
    # Added in v0.6. Checked after the readers above, so those URLs behave exactly as before.
    if re.fullmatch(r"[\w-]+\.jobs\.personio\.(de|com)", host):
        return Detected("personio", host, f"Personio · {host.split('.')[0]}")
    if host == "apply.workable.com" and first and first not in ("j", "api"):
        return Detected("workable", first, f"Workable · {first}")
    if host.endswith(".workable.com") and host.count(".") == 2 and host.split(".")[0] not in ("www", "apply", "jobs"):
        return Detected("workable", host.split(".")[0], f"Workable · {host.split('.')[0]}")
    if host.endswith(".teamtailor.com"):
        return Detected("teamtailor", host, f"Teamtailor · {host.split('.')[0]}")
    if host.endswith(".recruitee.com") and host.count(".") == 2:
        return Detected("recruitee", host.split(".")[0], f"Recruitee · {host.split('.')[0]}")
    return Detected("watch", s, f"Page watcher · {host}")


class AshbySource(Source):
    def __init__(self, org: str, **kw):
        super().__init__(**kw)
        self.org = org
        self.name = f"ashby:{org}"

    def fetch_all(self) -> list[Job]:
        r = self._get(f"https://api.ashbyhq.com/posting-api/job-board/{self.org}",
                      params={"includeCompensation": "false"})
        return [self.parse(d, self.org) for d in r.json().get("jobs", [])]

    def search(self, q: SearchQuery) -> list[Job]:
        return [j for j in self.fetch_all() if board_match(j, q)][: q.max_results]

    @staticmethod
    def parse(d: dict, org: str) -> Job:
        from ..geo import infer_country
        loc = d.get("location") or ""
        addr = ((d.get("address") or {}).get("postalAddress") or {})
        cc = addr.get("addressCountry") or ""
        return Job(
            source=f"ashby:{org}", source_id=str(d.get("id") or d.get("jobUrl")),
            title=d.get("title", ""), company=org, location=loc,
            url=d.get("jobUrl") or d.get("applyUrl") or "",
            description=d.get("descriptionPlain") or html_to_text(d.get("descriptionHtml")),
            posted_at=d.get("publishedAt") or "", employment_type=d.get("employmentType") or "",
            publisher="Ashby", remote=d.get("isRemote"),
            country=(cc.lower() if len(cc) == 2 else infer_country(cc) or infer_country(loc) or ""),
        )


class SmartRecruitersSource(Source):
    def __init__(self, company: str, **kw):
        super().__init__(**kw)
        self.company = company
        self.name = f"smartrecruiters:{company}"

    def fetch_all(self) -> list[Job]:
        jobs, offset = [], 0
        for _ in range(5):  # up to 500 postings
            r = self._get(f"https://api.smartrecruiters.com/v1/companies/{self.company}/postings",
                          params={"limit": 100, "offset": offset})
            data = r.json()
            jobs += [self.parse(d, self.company) for d in data.get("content", [])]
            offset += 100
            if offset >= data.get("totalFound", 0):
                break
        return jobs

    def search(self, q: SearchQuery) -> list[Job]:
        return [j for j in self.fetch_all() if board_match(j, q)][: q.max_results]

    @staticmethod
    def parse(d: dict, company: str) -> Job:
        loc = d.get("location") or {}
        place = ", ".join(x for x in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if x)
        return Job(
            source=f"smartrecruiters:{company}", source_id=str(d.get("id")),
            title=d.get("name", ""), company=(d.get("company") or {}).get("name", company), location=place,
            url=f"https://jobs.smartrecruiters.com/{company}/{d.get('id')}",
            description="",  # list API has no description; scored on title
            posted_at=d.get("releasedDate") or "",
            employment_type=((d.get("typeOfEmployment") or {}).get("label") or ""),
            publisher="SmartRecruiters", remote=loc.get("remote"),
            country=(loc.get("country") or "").lower(),
        )


_WD = re.compile(r"https?://(?P<host>(?P<tenant>[\w-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?"
                 r"(?P<site>[\w-]+)")


class WorkdaySource(Source):
    """Unofficial: uses the JSON the Workday careers page itself calls. Keyword
    search happens on Workday's side, so it runs once per role."""

    def __init__(self, url: str, **kw):
        super().__init__(**kw)
        m = _WD.match(url)
        if not m:
            raise ValueError(f"Not a Workday careers URL: {url}")
        self.host, self.tenant, self.site = m["host"], m["tenant"], m["site"]
        self.name = f"workday:{self.tenant}"

    def search(self, q: SearchQuery) -> list[Job]:
        api = f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}/jobs"
        body = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": q.text}
        r = self.session.post(api, json=body, timeout=30, headers={"Accept": "application/json"})
        r.raise_for_status()
        jobs = [self.parse(d, self.host, self.tenant, self.site) for d in r.json().get("jobPostings", [])]
        return [j for j in jobs if board_match(j, q)][: q.max_results]

    @staticmethod
    def parse(d: dict, host: str, tenant: str, site: str) -> Job:
        from ..geo import infer_country
        path = d.get("externalPath", "")
        loc = d.get("locationsText") or ""
        return Job(
            source=f"workday:{tenant}", source_id=path or d.get("title", ""),
            title=d.get("title", ""), company=tenant, location=loc,
            url=f"https://{host}/{site}{path}", description="",
            posted_at=_workday_date(d.get("postedOn", "")), publisher="Workday",
            country=infer_country(loc) or "",
        )


def _workday_date(text: str) -> str:
    """'Posted 3 Days Ago' / 'Posted Today' / 'Posted 30+ Days Ago' -> ISO date (approx.)."""
    t = text.lower()
    now = datetime.now(timezone.utc)
    if "today" in t:
        return now.date().isoformat()
    if "yesterday" in t:
        return (now - timedelta(days=1)).date().isoformat()
    m = re.search(r"(\d+)\+?\s*day", t)
    return (now - timedelta(days=int(m.group(1)))).date().isoformat() if m else ""


# ------------------------------------------------------------------ v0.6 company feeds
# All four were checked against live feeds on 30 Nov 2026 except where noted. They return a
# company's whole board, so (like Greenhouse/Lever) they're fetched once per run and filtered
# locally per role and place.

def _cc(country: str, *texts: str) -> str:
    from ..geo import infer_country
    c = (country or "").strip()
    if len(c) == 2:
        return c.lower()
    for t in (c, *texts):
        hit = infer_country(t)
        if hit:
            return hit
    return ""


class PersonioSource(PoliteSource):
    """Personio public XML feed: https://<slug>.jobs.personio.de/xml?language=en.
    Falls back to language=de when the English feed is empty. Job links are /job/<id>."""

    def __init__(self, host: str, **kw):
        super().__init__(**kw)
        self.host = host
        self.name = f"personio:{host.split('.')[0]}"

    def fetch_all(self) -> list[Job]:
        import xml.etree.ElementTree as ET
        for lang in ("en", "de"):
            r = self._polite_get(f"https://{self.host}/xml", params={"language": lang})
            root = ET.fromstring(r.content)
            jobs = [self.parse(p, self.host) for p in root.findall("position")]
            if jobs:
                return jobs
        return []

    def search(self, q: SearchQuery) -> list[Job]:
        return [j for j in self.fetch_all() if board_match(j, q)][: q.max_results]

    @staticmethod
    def parse(p, host: str) -> Job:
        offices = [p.findtext("office") or ""] + [o.text or "" for o in p.findall("additionalOffices/office")]
        offices = [o.strip() for o in offices if o and o.strip()]
        desc = "\n\n".join(f"{(d.findtext('name') or '').strip()}\n{html_to_text(d.findtext('value'))}"
                           for d in p.findall("jobDescriptions/jobDescription"))
        jid = (p.findtext("id") or "").strip()
        slug = host.split(".")[0]
        return Job(
            source=f"personio:{slug}", source_id=jid,
            title=(p.findtext("name") or "").strip(),
            company=(p.findtext("subcompany") or "").strip() or slug,
            location=" / ".join(offices), url=f"https://{host}/job/{jid}", description=desc.strip(),
            posted_at=(p.findtext("createdAt") or "").strip(),
            employment_type=", ".join(x for x in ((p.findtext("employmentType") or "").strip(),
                                                  (p.findtext("schedule") or "").strip()) if x),
            publisher="Personio", country=_cc("", *offices),
        )


class WorkableSource(PoliteSource):
    """Workable's documented public widget API:
    https://apply.workable.com/api/v1/widget/accounts/<slug>?details=true"""

    def __init__(self, slug: str, **kw):
        super().__init__(**kw)
        self.slug = slug
        self.name = f"workable:{slug}"

    def fetch_all(self) -> list[Job]:
        r = self._polite_get(f"https://apply.workable.com/api/v1/widget/accounts/{self.slug}",
                             params={"details": "true"})
        data = r.json()
        return [self.parse(d, data.get("name") or self.slug, self.slug) for d in data.get("jobs") or []]

    def search(self, q: SearchQuery) -> list[Job]:
        return [j for j in self.fetch_all() if board_match(j, q)][: q.max_results]

    @staticmethod
    def parse(d: dict, company: str, slug: str) -> Job:
        locs = d.get("locations") or []
        first = locs[0] if locs else {}
        city, country = d.get("city") or first.get("city") or "", d.get("country") or first.get("country") or ""
        return Job(
            source=f"workable:{slug}", source_id=str(d.get("shortcode") or d.get("url")),
            title=d.get("title") or "", company=company,
            location=", ".join(x for x in (city, country) if x),
            url=d.get("url") or d.get("shortlink") or "", description=html_to_text(d.get("description")),
            posted_at=d.get("published_on") or d.get("created_at") or "",
            employment_type=d.get("employment_type") or "", publisher="Workable",
            remote=bool(d.get("telecommuting")) if d.get("telecommuting") is not None else None,
            country=_cc(first.get("countryCode") or "", country, city),
        )


class TeamtailorSource(PoliteSource):
    """Teamtailor public RSS: https://<host>/jobs.rss. Checked live: `?page=2` returns the
    same items as page 1, so it's a single fetch (Teamtailor puts the whole board in it).
    Custom career domains aren't auto-detected; paste the <slug>.teamtailor.com address."""

    _NS = "{https://teamtailor.com/locations}"

    def __init__(self, host: str, **kw):
        super().__init__(**kw)
        self.host = host
        self.name = f"teamtailor:{host.split('.')[0]}"

    def fetch_all(self) -> list[Job]:
        import xml.etree.ElementTree as ET
        r = self._polite_get(f"https://{self.host}/jobs.rss")
        channel = ET.fromstring(r.content).find("channel")
        if channel is None:
            return []
        company = (channel.findtext("title") or "").strip() or self.host.split(".")[0]
        return [self.parse(it, company, self.host) for it in channel.findall("item")]

    def search(self, q: SearchQuery) -> list[Job]:
        return [j for j in self.fetch_all() if board_match(j, q)][: q.max_results]

    @classmethod
    def parse(cls, it, company: str, host: str) -> Job:
        from email.utils import parsedate_to_datetime
        try:
            posted = parsedate_to_datetime(it.findtext("pubDate") or "").isoformat()
        except (TypeError, ValueError):
            posted = ""
        places = []
        for loc in it.findall(f"{cls._NS}locations/{cls._NS}location"):
            city, country = loc.findtext(f"{cls._NS}city") or "", loc.findtext(f"{cls._NS}country") or ""
            places.append((city.strip(), country.strip()))
        status = (it.findtext("remoteStatus") or "").lower()
        link = (it.findtext("link") or "").strip()
        return Job(
            source=f"teamtailor:{host.split('.')[0]}", source_id=(it.findtext("guid") or link).strip(),
            title=(it.findtext("title") or "").strip(), company=company,
            location=" / ".join(", ".join(x for x in p if x) for p in places),
            url=link, description=html_to_text(it.findtext("description")), posted_at=posted,
            publisher="Teamtailor",
            remote=True if status in ("fully", "remote", "fully_remote") else (False if status == "none" else None),
            country=_cc("", *(c for _, c in places[:1]), *(c for c, _ in places[:1])),
        )


class RecruiteeSource(PoliteSource):
    """Recruitee public careers API: https://<slug>.recruitee.com/api/offers/
    The endpoint was checked live, but the test company had no openings, so field names
    follow Recruitee's published docs and are read defensively."""

    def __init__(self, slug: str, **kw):
        super().__init__(**kw)
        self.slug = slug
        self.name = f"recruitee:{slug}"

    def fetch_all(self) -> list[Job]:
        r = self._polite_get(f"https://{self.slug}.recruitee.com/api/offers/")
        return [self.parse(d, self.slug) for d in r.json().get("offers") or []]

    def search(self, q: SearchQuery) -> list[Job]:
        return [j for j in self.fetch_all() if board_match(j, q)][: q.max_results]

    @staticmethod
    def parse(d: dict, slug: str) -> Job:
        city, country = d.get("city") or "", d.get("country") or ""
        desc = html_to_text(d.get("description"))
        if d.get("requirements"):
            desc += "\n\n" + html_to_text(d.get("requirements"))
        return Job(
            source=f"recruitee:{slug}", source_id=str(d.get("id") or d.get("slug")),
            title=d.get("title") or "", company=d.get("company_name") or slug,
            location=d.get("location") or ", ".join(x for x in (city, country) if x),
            url=d.get("careers_url") or d.get("careers_apply_url") or "", description=desc.strip(),
            posted_at=d.get("published_at") or d.get("created_at") or "",
            employment_type=d.get("employment_type_code") or "", publisher="Recruitee",
            remote=d.get("remote") if isinstance(d.get("remote"), bool) else None,
            country=_cc(d.get("country_code") or "", country, city, d.get("location") or ""),
        )


def source_for(url_or_token: str, **kw) -> Source:
    """Build the right Source for a pasted careers URL."""
    from .pagewatch import PageWatchSource
    d = detect(url_or_token)
    session_only = {k: v for k, v in kw.items() if k == "session"}
    if d.kind in _V06:
        return _V06[d.kind](d.ident, **session_only)
    return {
        "lever": lambda: LeverSource(d.ident, **{k: v for k, v in kw.items() if k == "session"}),
        "greenhouse": lambda: GreenhouseSource(d.ident, **{k: v for k, v in kw.items() if k == "session"}),
        "ashby": lambda: AshbySource(d.ident, **{k: v for k, v in kw.items() if k == "session"}),
        "smartrecruiters": lambda: SmartRecruitersSource(d.ident, **{k: v for k, v in kw.items() if k == "session"}),
        "workday": lambda: WorkdaySource(d.ident, **{k: v for k, v in kw.items() if k == "session"}),
        "watch": lambda: PageWatchSource(d.ident, **kw),
    }[d.kind]()


_V06 = {"personio": PersonioSource, "workable": WorkableSource, "teamtailor": TeamtailorSource,
        "recruitee": RecruiteeSource}
