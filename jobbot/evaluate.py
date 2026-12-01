"""'Check a job link': read one posting and give a full, actionable review.

Input: a URL (we read its schema.org JobPosting data, or the page text) or a
pasted description (needed for login-walled pages). Output: fit sub-scores,
geo fit for the job's country, gaps, concrete CV changes, and portfolio
projects that would close the gaps.

The review sees your derived profile plus your *redacted* CV (if you chose
to keep it), never the original file.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

import requests

from .geo import CATALOG, CRITERIA, CRITERIA_LABELS, effective_ratings, geo_fit, infer_country
from .llm import LLM
from .models import Job, Profile
from .ranking import profile_brief
from .sources.base import USER_AGENT
from .sources.jsonld import find_postings, posting_to_job, readable_text

BROWSER_UA = f"Mozilla/5.0 (compatible; {USER_AGENT})"


class FetchError(RuntimeError):
    pass


def fetch_job(url: str, session: requests.Session | None = None) -> Job:
    """Read a job page. Raises FetchError if blocked or empty, in which case
    the user pastes the text instead."""
    s = session or requests.Session()
    try:
        r = s.get(url, timeout=25, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en"})
    except requests.RequestException as e:
        raise FetchError(f"Couldn't reach the page ({type(e).__name__}).") from e
    if r.status_code in (401, 403, 429, 999):
        raise FetchError(f"The site blocked automated reading (HTTP {r.status_code}). Paste the description instead.")
    if r.status_code >= 400:
        raise FetchError(f"HTTP {r.status_code} from the site.")
    return parse_job_page(r.text, r.url or url)


def parse_job_page(html: str, url: str) -> Job:
    postings = find_postings(html)
    if postings:
        return posting_to_job(postings[0], url, "link")
    title, text = readable_text(html)
    if len(text) < 300:
        raise FetchError("The page has almost no readable text (probably needs a login or JavaScript). "
                         "Paste the description instead.")
    return Job(source="link", source_id=_hash(url), title=title[:200], company="", url=url,
               description=text[:20000], country=infer_country(title) or "")


_LINKEDIN_ID = re.compile(r"linkedin\.com/(?:comm/)?jobs/(?:view/(?:[\w-]*-)?|.*[?&]currentJobId=)(\d{6,})")


def normalize_job_url(url: str) -> str:
    """Canonical form so the same LinkedIn job from an alert email, a search
    page (?currentJobId=) or a share link is stored once."""
    m = _LINKEDIN_ID.search(url or "")
    return f"https://www.linkedin.com/jobs/view/{m.group(1)}/" if m else (url or "").strip()


def is_login_walled(url: str) -> bool:
    return bool(re.search(r"linkedin\.com|naukri\.com|glassdoor\.", url or "", re.I))


def job_from_text(text: str, url: str = "", title: str = "", company: str = "", location: str = "") -> Job:
    url = normalize_job_url(url)
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    m = _LINKEDIN_ID.search(url)
    sid = m.group(1) if m else _hash(url or f"{company}|{title}|{text[:500]}")
    return Job(source="linkedin" if m else "link", source_id=sid, title=title or first[:150], company=company,
               location=location, url=url, description=text[:20000],
               country=infer_country(location) or "", publisher="LinkedIn" if m else "")


def _hash(s: str) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:16]


SYSTEM = """You are a senior recruiter and career coach reviewing ONE job for ONE candidate.
Be concrete, specific to this posting, and honest. The candidate wants to know
whether to apply and exactly what to change.

Hard rules:
- Never invent experience. CV changes may only reframe, reorder or quantify what
  the CV already shows. If a change needs a fact you can't see, write it as
  "If true: ..." so the candidate can check.
- Identifiers in the CV are redacted as [NAME], [EMAIL] etc. Ignore them.
- Geography/visa is scored separately; mention language or visa requirements
  from the posting in gaps, but don't score location.
- Projects must be small enough to finish in 1-6 weeks part-time, use public data
  or open tools, and produce something linkable (repo, notebook, write-up, demo).

Return JSON with exactly these keys:
{
  "title": str, "company": str, "location": str, "country_code": str,  // ISO2 lower, "" if unknown
  "fit_score": int, "role_score": int, "skills_score": int, "seniority_score": int,   // 0-100
  "verdict": "strong" | "possible" | "weak",
  "summary": str,                         // 2-3 sentences: apply or not, and why
  "must_haves": [{"requirement": str, "status": "met" | "partly" | "missing", "evidence": str}],
  "strengths": [str],                     // max 5
  "gaps": [{"gap": str, "severity": "blocker" | "major" | "minor", "how_to_close": str}],
  "cv_changes": [{"section": str, "change": str, "example": str}],   // max 8, most impactful first
  "keywords": [str],                      // terms from the posting the CV should contain (if true)
  "projects": [{"title": str, "why": str, "what_to_build": str, "deliverables": [str],
                "weeks": number, "skills_shown": [str]}],              // 2-4
  "application_angle": str,               // the one story to lead with in the cover note
  "questions_for_recruiter": [str]        // max 4
}
"""


@dataclass
class Review:
    job: Job
    result: dict
    geo: float | None
    geo_details: list[tuple[str, str, str]]   # (criterion label, rating, note)
    overall: int | None
    model: str


def review_job(llm: LLM, model: str, job: Job, profile: Profile, redacted_cv: str | None) -> Review:
    payload = {
        "title": job.title, "company": job.company, "location": job.location,
        "employment_type": job.employment_type, "url": job.url,
        "description": job.description[:12000],
    }
    parts = [f"CANDIDATE PROFILE:\n{profile_brief(profile)}"]
    if redacted_cv:
        parts.append(f"CANDIDATE CV (redacted):\n{redacted_cv[:14000]}")
    else:
        parts.append("(No CV text available: base CV suggestions on the profile and flag them as general.)")
    parts.append(f"JOB POSTING:\n{json.dumps(payload, indent=1)}")
    result = llm.complete_json(model, SYSTEM, "\n\n".join(parts), max_tokens=4000)
    return finish_review(job, result, profile, model)


def finish_review(job: Job, result: dict, profile: Profile, model: str) -> Review:
    """Merge LLM output with locally computed geo fit (also used by tests)."""
    from .geo import overall as combine

    for k in ("title", "company", "location"):
        if not getattr(job, k) and result.get(k):
            setattr(job, k, str(result[k]))
    cc = job.country or (result.get("country_code") or "").lower() or infer_country(job.location) or ""
    job.country = cc if cc in CATALOG or len(cc) == 2 else ""
    remote = bool(job.remote) or "remote" in (job.location or "").lower()
    g = geo_fit(job.country, profile.geo_weights, profile.geo_overrides, remote=remote and not job.country)
    details = []
    if job.country in CATALOG:
        ratings = effective_ratings(job.country, profile.geo_overrides) or {}
        notes = CATALOG[job.country].notes
        details = [(CRITERIA_LABELS[c], ratings.get(c, "?"), notes.get(c, "")) for c in CRITERIA]
    fit = result.get("fit_score")
    fit = max(0, min(100, int(fit))) if isinstance(fit, (int, float)) else None
    return Review(job, result, g, details, combine(fit, g, profile.geo_share), model)
