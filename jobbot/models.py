from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Literal

Track = Literal["fulltime", "consulting"]


@dataclass
class Job:
    source: str            # e.g. "jsearch", "adzuna", "greenhouse:bosch"
    source_id: str         # id within that source
    title: str
    company: str
    location: str = ""
    url: str = ""
    description: str = ""
    posted_at: str = ""    # ISO 8601 when known
    employment_type: str = ""
    publisher: str = ""    # where the listing lives (LinkedIn, Naukri, ...)
    remote: bool | None = None
    country: str = ""      # ISO2 lower when known
    language: str = ""     # "en", "other" or "" (unknown); see lang.py

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"

    @property
    def dedupe_key(self) -> str:
        """Same role reposted on several boards collapses to one key."""
        norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
        loc = norm(self.location).split(" ")[0] if self.location else ""
        return hashlib.sha1(f"{norm(self.title)}|{norm(self.company)}|{loc}".encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["id"] = self.id
        return d


@dataclass
class TargetRole:
    title: str
    query: str                      # search string sent to sources
    track: Track = "fulltime"
    why: str = ""
    selected: bool = False


@dataclass
class Profile:
    """Derived from the *redacted* CV. Contains no direct identifiers."""
    headline: str = ""
    years_experience: float | None = None
    seniority: str = ""
    skills: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    summary: str = ""
    suggested_roles: list[TargetRole] = field(default_factory=list)

    # User preferences (set in the UI)
    locations: list[str] = field(default_factory=lambda: ["Bengaluru", "Remote"])
    exclude_keywords: list[str] = field(default_factory=list)
    greenhouse_boards: list[str] = field(default_factory=list)
    lever_companies: list[str] = field(default_factory=list)
    watch_pages: list[str] = field(default_factory=list)   # niche board presets or listing URLs
    career_pages: list[str] = field(default_factory=lambda: ["https://jobs.lever.co/woven-by-toyota"])
    alert_senders: list[str] = field(default_factory=list)  # extra email domains to read alerts from

    # Geo fit (computed locally, see geo.py)
    geo_weights: dict = field(default_factory=lambda: {"dl": 1.0, "visa": 1.0, "vehicle": 1.0})
    geo_overrides: dict = field(default_factory=dict)       # {"jp": {"vehicle": "poor"}}
    geo_share: float = 0.2                                  # weight of geo in the overall score
    keep_redacted_cv: bool = True                           # needed for job-link CV suggestions

    @property
    def selected_roles(self) -> list[TargetRole]:
        return [r for r in self.suggested_roles if r.selected]

    def fingerprint(self) -> str:
        """Changes whenever anything that affects scoring changes."""
        # Only what the keyword filter and the AI scorer actually read (see ranking.profile_brief).
        # Locations are NOT included: geography is a separate note, so adding a country
        # must not throw away every score.
        payload = {
            "skills": sorted(self.skills),
            "domains": sorted(self.domains),
            "summary": self.summary,
            "headline": self.headline,
            "years": self.years_experience,
            "seniority": self.seniority,
            "roles": sorted(f"{r.title}|{r.query}|{r.track}" for r in self.selected_roles or self.suggested_roles),
            "exclude": sorted(k.strip().lower() for k in self.exclude_keywords if k.strip()),
        }
        return hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:12]

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str) -> "Profile":
        d = json.loads(raw)
        d["suggested_roles"] = [TargetRole(**r) for r in d.get("suggested_roles", [])]
        known = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class Score:
    """LLM fit for a job. Geo fit is NOT stored here: it's computed live from
    your geo preferences, so changing weights re-ranks instantly."""
    job_id: str
    score: int              # 0-100 overall fit (role + skills + seniority + work mode)
    verdict: str            # "strong" | "possible" | "weak"
    reasons: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    track: str = ""
    model: str = ""
    role: int | None = None       # 0-100 sub-scores
    skills: int | None = None
    seniority: int | None = None
