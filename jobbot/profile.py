"""Turn a redacted CV into a structured profile plus suggested target roles."""
from __future__ import annotations

from .llm import LLM
from .models import Profile, TargetRole

SYSTEM = """You are a career analyst. You read a CV (identifiers already redacted
as [NAME], [EMAIL] etc.; ignore those) and produce a structured profile plus
target roles worth searching for.

Return JSON with exactly these keys:
{
  "headline": str,                 // one line naming the person's current direction, from the CV only
  "years_experience": number,
  "seniority": "junior" | "mid" | "senior" | "lead" | "principal",
  "skills": [str],                 // concrete tools/techniques, max 25
  "domains": [str],                // industries/problem areas, max 10
  "summary": str,                  // 3 sentences, third person, no identifiers
  "suggested_roles": [
    {"title": str, "query": str, "track": "fulltime" | "consulting", "why": str}
  ]
}

For suggested_roles give 6-10 entries mixing both tracks:
- "fulltime": employee roles the person is credible for now.
- "consulting": freelance/contract/advisory work an independent consultant could win.
"query" is a short search string (2-5 words) that works on job boards.
"""


def build_profile(llm: LLM, redacted_cv: str, model: str, existing: Profile | None = None) -> Profile:
    data = llm.complete_json(model, SYSTEM, f"CV:\n\n{redacted_cv[:20000]}", max_tokens=2500)
    roles = [
        TargetRole(
            title=r.get("title", "").strip(),
            query=(r.get("query") or r.get("title", "")).strip(),
            track="consulting" if r.get("track") == "consulting" else "fulltime",
            why=r.get("why", "").strip(),
        )
        for r in data.get("suggested_roles", [])
        if r.get("title")
    ]
    p = Profile(
        headline=data.get("headline", ""),
        years_experience=data.get("years_experience"),
        seniority=data.get("seniority", ""),
        skills=[s for s in data.get("skills", []) if isinstance(s, str)][:25],
        domains=[s for s in data.get("domains", []) if isinstance(s, str)][:10],
        summary=data.get("summary", ""),
        suggested_roles=roles,
    )
    if existing:  # keep the user's preferences when re-parsing a CV
        p.locations = existing.locations
        p.exclude_keywords = existing.exclude_keywords
        p.greenhouse_boards = existing.greenhouse_boards
        p.lever_companies = existing.lever_companies
        previously = {r.title for r in existing.selected_roles}
        for r in p.suggested_roles:
            r.selected = r.title in previously
    return p
