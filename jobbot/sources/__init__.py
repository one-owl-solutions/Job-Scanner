from __future__ import annotations

from collections.abc import Callable

from ..config import Config
from ..models import Profile
from .adzuna import ADZUNA_COUNTRIES, AdzunaSource
from .arbeitnow import ArbeitnowSource
from .ats import (AshbySource, PersonioSource, RecruiteeSource, SmartRecruitersSource, TeamtailorSource,
                  WorkableSource, WorkdaySource, detect, source_for)
from .base import SearchQuery, Source
from .boards import GreenhouseSource, LeverSource, board_match
from .bundesagentur import BundesagenturSource
from .email_alerts import SUGGESTED_SENDERS, EmailAlertSource
from .jobtech import JobTechSource
from .jsearch import JSearchSource
from .pagewatch import PRESETS as WATCH_PRESETS, PageWatchSource
from .eures import EuresSource
from .remote_boards import HimalayasSource, JobicySource, RemotiveSource

SOURCE_LABELS = {
    "jsearch": "JSearch: LinkedIn, Naukri, Indeed, company sites (paid key)",
    "adzuna": "Adzuna: 19 countries incl. IN, UK, DE, NL, ES, IT (free key)",
    "arbeitnow": "Arbeitnow: Germany/EU + UK, visa-sponsored only (free, no key)",
    "bundesagentur": "Bundesagentur für Arbeit: Germany's federal job board (free, no key)",
    "jobtech": "JobTech: Sweden's public job ads, Platsbanken (free, no key)",
    "boards": "Career pages: Lever, Greenhouse, Ashby, SmartRecruiters, Workday, Personio, Workable, "
              "Teamtailor, Recruitee, others (free)",
    "watch": "Niche boards: motorsport, Japan, relocation (page watcher)",
    "email": "Email alerts: LinkedIn, Naukri, niche boards (IMAP)",
    "himalayas": "Himalayas: remote jobs (free, no key; needs 'Remote' in your locations)",
    "jobicy": "Jobicy: remote jobs (free, no key; needs 'Remote' in your locations)",
    "remotive": "Remotive: remote jobs, 24 h delay (free, no key; needs 'Remote' in your locations)",
    "eures": "EURES: EU/EEA job portal, English versions only (unofficial, slow: 10 s per request)",
}

# Undocumented endpoints: unticked in the app until you choose them, and left out when a
# caller doesn't pass a source list.
UNOFFICIAL = frozenset({"eures"})


def build_sources(cfg: Config, profile: Profile, enabled: set[str] | None = None,
                  skip_url: Callable[[str], bool] = lambda _: False, adzuna_quota=None,
                  jsearch_quota=None, kv=None) -> list[Source]:
    """All configured sources, filtered by kind (keys of SOURCE_LABELS)."""
    want = lambda k: (k not in UNOFFICIAL) if enabled is None else k in enabled
    out: list[Source] = []
    if want("jsearch") and cfg.jsearch_api_key:
        out.append(JSearchSource(cfg.jsearch_api_key, cfg.jsearch_provider, cfg.country,
                                 base_url=cfg.jsearch_base_url, quota=jsearch_quota))
    if want("adzuna") and cfg.adzuna_app_id and cfg.adzuna_app_key:
        out.append(AdzunaSource(cfg.adzuna_app_id, cfg.adzuna_app_key, cfg.country, quota=adzuna_quota))
    if want("arbeitnow"):
        out.append(ArbeitnowSource())
    if want("bundesagentur"):
        out.append(BundesagenturSource())
    if want("jobtech"):
        out.append(JobTechSource())
    if want("boards"):
        out += [GreenhouseSource(t) for t in profile.greenhouse_boards if t.strip()]
        out += [LeverSource(c) for c in profile.lever_companies if c.strip()]
        for url in profile.career_pages:
            if url.strip():
                try:
                    out.append(source_for(url, skip_url=skip_url))
                except ValueError:
                    pass
    if want("watch"):
        out += [PageWatchSource(p, skip_url=skip_url) for p in profile.watch_pages if p.strip()]
    if want("email") and cfg.imap_user and cfg.imap_password:
        out.append(EmailAlertSource(cfg.imap_host, cfg.imap_user, cfg.imap_password, profile.alert_senders))
    if want("himalayas"):
        out.append(HimalayasSource())
    if want("jobicy"):
        out.append(JobicySource(kv=kv))
    if want("remotive"):
        out.append(RemotiveSource())
    if want("eures"):
        out.append(EuresSource())
    return out


__all__ = [
    "AshbySource", "SmartRecruitersSource", "WorkdaySource", "detect", "source_for",
    "PersonioSource", "WorkableSource", "TeamtailorSource", "RecruiteeSource", "JobTechSource",
    "HimalayasSource", "JobicySource", "RemotiveSource", "EuresSource", "UNOFFICIAL",
    "ADZUNA_COUNTRIES", "AdzunaSource", "ArbeitnowSource", "BundesagenturSource", "EmailAlertSource",
    "GreenhouseSource", "JSearchSource", "LeverSource", "PageWatchSource", "SOURCE_LABELS",
    "SUGGESTED_SENDERS", "SearchQuery", "Source", "WATCH_PRESETS", "board_match", "build_sources",
]
