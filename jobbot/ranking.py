"""Two-stage ranking.

1. prefilter(): cheap, local keyword scoring. Drops obvious misses and decides
   which jobs are worth spending LLM tokens on.
2. LLMScorer: Claude reads the profile (redacted) and a batch of job
   descriptions and returns a 0-100 fit score with reasons and gaps.

Only the derived profile is sent to the LLM, never the CV itself.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping

from .llm import LLM
from .models import Profile, Score

_WORD = re.compile(r"[a-z0-9+#.]+")
_STOP = {"and", "the", "for", "with", "senior", "junior", "lead", "manager", "engineer", "of", "in"}


def _tokens(s: str) -> set[str]:
    return {w.strip(".") for w in _WORD.findall(s.lower()) if len(w) > 1} - _STOP


def prefilter(job: Mapping, profile: Profile) -> float:
    """0.0 = drop. Higher = more promising. Not a calibrated probability."""
    title = (job.get("title") or "").lower()
    text = f"{title}\n{(job.get('description') or '')[:6000]}".lower()

    for kw in profile.exclude_keywords:
        if kw.strip() and re.search(rf"\b{re.escape(kw.strip().lower())}\b", text):
            return 0.0

    role_words: set[str] = set()
    for r in profile.selected_roles or profile.suggested_roles:
        role_words |= _tokens(r.title) | _tokens(r.query)
    title_hit = len(_tokens(title) & role_words) / max(1, min(4, len(role_words)))

    skills = [s.lower() for s in profile.skills + profile.domains if s.strip()]
    skill_hits = sum(1 for s in skills if s in text)
    skill_score = min(1.0, skill_hits / 6)

    # Email-alert jobs have no description yet; give them the benefit of the doubt.
    if not job.get("description"):
        return 0.3 + 0.7 * min(1.0, title_hit)

    if title_hit == 0 and skill_hits < 2:
        return 0.0
    return round(0.55 * min(1.0, title_hit) + 0.45 * skill_score, 3)


SYSTEM = """You screen job postings for one candidate. Be strict and specific;
a recruiter reads your notes. Geography is scored separately, so IGNORE the
country/city when judging fit (but do note visa or language requirements in gaps).

The candidate's headline, summary and domains describe their background. Their
target_roles (listed first = highest priority) say what they want next. Judge
role fit against target_roles, not against the industry they come from: a target
role with no industry in its title (e.g. "Data Scientist") is a full match for a
job in any industry, and a job in their past industry is not a better fit for
that reason alone.

Give three sub-scores, each 0-100:
- role: is this the kind of work the candidate targets and is credible for?
- skills: overlap with the must-have requirements, not the nice-to-haves.
- seniority: too junior or too senior both score low.
Then "score" (0-100) = overall fit, roughly 0.45*role + 0.40*skills + 0.15*seniority,
adjusted down for hard blockers (e.g. "native German required", security clearance).

If RECENT_APPLICATIONS is given, these are jobs the candidate actually chose to
apply to in the last few searches: their revealed preference. Use them to
calibrate the role sub-score (work clearly like them may score up to ~10 points
higher on role). Don't raise skills or seniority because of them, and don't mark
a job down just for being unlike them.

verdict: "strong" (>=75), "possible" (50-74), "weak" (<50).
reasons: up to 3 short bullets on why it fits, citing the posting.
gaps: up to 3 short bullets on missing requirements or red flags.
track: "consulting" if it's freelance/contract/advisory work, else "fulltime".

Return a JSON array, one object per job, in input order:
[{"id": str, "score": int, "role": int, "skills": int, "seniority": int,
  "verdict": str, "reasons": [str], "gaps": [str], "track": str}]
"""


def profile_brief(p: Profile) -> str:
    roles = p.selected_roles or p.suggested_roles
    return json.dumps({
        "headline": p.headline,
        "summary": p.summary,
        "years_experience": p.years_experience,
        "seniority": p.seniority,
        "skills": p.skills,
        "domains": p.domains,
        "target_roles": [{"title": r.title, "track": r.track} for r in roles],
    }, indent=1)


class LLMScorer:
    def __init__(self, llm: LLM, model: str, batch_size: int = 5, desc_chars: int = 3500):
        self.llm, self.model = llm, model
        self.batch_size, self.desc_chars = batch_size, desc_chars

    def score(self, jobs: list[Mapping], profile: Profile,
              on_batch: Callable[[list[Score]], None] | None = None,
              recent_apps: list[dict] | None = None) -> list[Score]:
        """recent_apps: see DB.applications_for_scoring (title, company, JD excerpt...)."""
        brief = profile_brief(profile)
        signal = f"\n\nRECENT_APPLICATIONS:\n{json.dumps(recent_apps, indent=1)}" if recent_apps else ""
        out: list[Score] = []
        for i in range(0, len(jobs), self.batch_size):
            batch = jobs[i:i + self.batch_size]
            payload = [{
                # Short per-batch ids: real ids (e.g. JSearch v2) can be hundreds of
                # characters, and echoing them back eats the output-token budget.
                "id": str(n + 1),
                "title": j.get("title"),
                "company": j.get("company"),
                "location": j.get("location"),
                "employment_type": j.get("employment_type"),
                "description": (j.get("description") or "(not available, judge from title)")[: self.desc_chars],
            } for n, j in enumerate(batch)]
            user = f"CANDIDATE:\n{brief}{signal}\n\nJOBS:\n{json.dumps(payload, indent=1)}"
            result = self.llm.complete_json(self.model, SYSTEM, user, max_tokens=400 * len(batch))
            scores = self._parse(result, batch)
            out += scores
            if on_batch:
                on_batch(scores)
        return out

    def _parse(self, result, batch: list[Mapping]) -> list[Score]:
        if isinstance(result, dict):
            result = result.get("jobs") or result.get("results") or [result]
        by_id = {str(r.get("id")): r for r in result if isinstance(r, dict)}
        scores = []
        for idx, j in enumerate(batch):
            r = by_id.get(str(idx + 1)) or (result[idx] if idx < len(result) else None)
            if not r:
                continue
            clamp = lambda v: None if v is None else max(0, min(100, int(v)))
            s = clamp(r.get("score", 0))
            verdict = r.get("verdict") or ("strong" if s >= 75 else "possible" if s >= 50 else "weak")
            scores.append(Score(
                job_id=j["id"], score=s, verdict=verdict,
                reasons=[str(x) for x in r.get("reasons", [])][:3],
                gaps=[str(x) for x in r.get("gaps", [])][:3],
                track=r.get("track") or j.get("track") or "",
                model=self.model,
                role=clamp(r.get("role")), skills=clamp(r.get("skills")), seniority=clamp(r.get("seniority")),
            ))
        return scores
