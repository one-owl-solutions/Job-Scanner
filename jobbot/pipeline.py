"""Fetch -> dedupe/store -> prefilter -> LLM score. Used by the web app."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .config import Config
from .db import DB
from .geo import parse_location
from .llm import LLM
from .models import Profile, Score
from .ranking import LLMScorer, prefilter
from .quota import MonthlyQuota, QuotaExhausted, ReportedQuota
from .lang import guess_language
from .sources import (ArbeitnowSource, AshbySource, EmailAlertSource, GreenhouseSource, LeverSource,
                      PageWatchSource, PersonioSource, RecruiteeSource, SearchQuery, SmartRecruitersSource,
                      TeamtailorSource, WorkableSource, board_match, build_sources)

Progress = Callable[[str], None]

# Sources that return a whole board once and are filtered locally per role/place.
_BULK = (GreenhouseSource, LeverSource, PageWatchSource, AshbySource, SmartRecruitersSource,
         PersonioSource, WorkableSource, TeamtailorSource, RecruiteeSource)


def adzuna_quota(cfg: Config, db: DB) -> MonthlyQuota:
    return MonthlyQuota(db, "adzuna", cfg.adzuna_monthly_limit)


def jsearch_quota(db: DB) -> ReportedQuota:
    """JSearch's quota as RapidAPI last reported it (e.g. 200/month on the free BASIC plan)."""
    return ReportedQuota(db, "jsearch")


@dataclass
class FetchReport:
    fetched: int = 0
    new: int = 0
    errors: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)   # not errors: e.g. a free quota used up
    non_english: int = 0           # postings dropped by the English-only rule (never stored)
    cleared_non_english: int = 0   # already-stored, unsaved postings taken out by that rule


def _english_only(jobs: list, report: FetchReport, on: bool) -> list:
    """Tag each job's language; with the rule on, drop the ones confidently not in English.
    Jobs with too little text to tell (e.g. alert emails, title only) are kept."""
    keep = []
    for j in jobs:
        j.language = j.language or (guess_language(f"{j.title}\n{j.description}") if j.description else "")
        if on and j.language == "other":
            report.non_english += 1
            continue
        keep.append(j)
    return keep


def clear_non_english(db: DB) -> int:
    """Apply the English-only rule to jobs already stored. Saved/applied ones are never touched,
    and cleared ones stay as a short record so a later search won't re-add them."""
    rows = db.conn.execute("SELECT id, title, description FROM jobs "
                           "WHERE COALESCE(aged, 0) < 2 AND COALESCE(description, '') != ''").fetchall()
    ids = [r["id"] for r in rows if guess_language(f"{r['title']}\n{r['description']}") == "other"]
    return db.remove_jobs(ids) if ids else 0


def fetch_jobs(cfg: Config, db: DB, profile: Profile, enabled: set[str] | None = None,
               days: int = 14, per_query: int = 30, progress: Progress = lambda _: None,
               english_only: bool = False, on_step: Callable[[int, int], None] | None = None) -> FetchReport:
    """english_only: drop postings written in another language before they're stored
    (the app turns it on by default; off here so older callers behave as before).
    on_step(done, total): called as each source x role x place step starts, for a progress bar."""
    report = FetchReport()
    roles = profile.selected_roles
    if not roles:
        report.errors.append("No target roles selected on the Profile tab.")
        return report

    sources = build_sources(cfg, profile, enabled, skip_url=db.has_url, adzuna_quota=adzuna_quota(cfg, db),
                            jsearch_quota=jsearch_quota(db), kv=(db._kv_get, db._kv_set))
    exhausted: set[str] = set()
    if not sources:
        report.errors.append("No sources enabled or configured. Add keys to .env or pick free sources.")
        return report
    db.record_search_round()  # applications steer scoring for the next few rounds

    places = [parse_location(l) for l in (profile.locations or [])] or [parse_location("")]
    all_words = {w for r in roles for w in re.findall(r"[a-z0-9+#]+", r.query.lower()) if len(w) > 2}
    bulk_cache: dict[str, list] = {}
    email_done = False
    n_email = 1 if any(isinstance(s, EmailAlertSource) for s in sources) else 0
    total = n_email + sum(1 for s in sources if not isinstance(s, EmailAlertSource)) * len(roles) * len(places)
    done = 0

    def tick() -> None:
        nonlocal done
        if on_step:
            on_step(done, total)
        done += 1

    for src in sources:
        if isinstance(src, EmailAlertSource):
            if email_done:
                continue
            email_done = True
            tick()
            progress("email alerts")
            try:
                jobs = src.fetch(days=days)
                report.fetched += len(jobs)
                jobs = _english_only(jobs, report, english_only)
                report.new += db.upsert_jobs(jobs, track="fulltime", query="email alert")
            except Exception as e:
                report.errors.append(f"email: {type(e).__name__}: {e}"[:300])
            continue

        for role in roles:
            for place in places:
                tick()
                if src.name in exhausted:
                    continue
                q = SearchQuery.for_place(role.query, place, track=role.track, max_results=per_query, days=days)
                progress(f"{src.name}: '{role.query}' {place.label}".strip())
                try:
                    if isinstance(src, _BULK):
                        if src.name not in bulk_cache:
                            bulk_cache[src.name] = (src.fetch_all(all_words) if isinstance(src, PageWatchSource)
                                                    else src.fetch_all())
                        jobs = [j for j in bulk_cache[src.name] if board_match(j, q)][:per_query]
                    else:
                        jobs = src.search(q)
                except QuotaExhausted as e:
                    exhausted.add(src.name)
                    report.notices.append(str(e) + ". Other sources still ran.")
                    continue
                except Exception as e:  # keep going if one source fails
                    msg = f"{src.name} ({role.query}, {place.label}): {type(e).__name__}: {e}"[:300]
                    report.errors.append(msg)
                    if isinstance(src, (*_BULK, ArbeitnowSource)):
                        bulk_cache[src.name] = []  # don't retry a failing board for every role
                    continue
                report.fetched += len(jobs)
                jobs = _english_only(jobs, report, english_only)
                report.new += db.upsert_jobs(jobs, track=role.track, query=role.query)
                if getattr(src, "exhausted_msg", "") and src.name not in exhausted:
                    exhausted.add(src.name)  # ran out mid-search: pages already fetched were kept
                    report.notices.append(src.exhausted_msg + ". Other sources still ran.")
    if english_only:
        report.cleared_non_english = clear_non_english(db)
    if on_step:
        on_step(total, total)
    return report


@dataclass
class ScoreReport:
    candidates: int = 0
    dropped: int = 0
    scored: int = 0
    errors: list[str] = field(default_factory=list)


def score_jobs(cfg: Config, db: DB, profile: Profile, top_n: int = 40,
               progress: Progress = lambda _: None, job_ids: set[str] | None = None,
               on_step: Callable[[int, int], None] | None = None) -> ScoreReport:
    """job_ids: only score these (e.g. the backlog for chosen countries).
    on_step(done, total): called after each scored batch, for a progress bar."""
    report = ScoreReport()
    fp = profile.fingerprint()
    rows = [dict(r) for r in db.jobs_needing_score(fp, limit=1_000_000)]
    if job_ids is not None:
        rows = [r for r in rows if r["id"] in job_ids]
    report.candidates = len(rows)

    ranked = []
    for r in rows:
        pre = prefilter(r, profile)
        if pre == 0.0:
            # Remember the drop so we don't re-check it until the profile changes.
            db.save_score(Score(r["id"], 0, "filtered", gaps=["Filtered out by keywords"],
                                track=r.get("track") or "", model="prefilter"), fp)
            report.dropped += 1
        else:
            ranked.append((pre, r))
    ranked.sort(key=lambda x: x[0], reverse=True)
    todo = [r for _, r in ranked[:top_n]]
    if not todo:
        return report

    try:
        scorer = LLMScorer(LLM(cfg.llm_api_key, cfg.llm_provider), cfg.scoring_model)
    except Exception as e:
        report.errors.append(str(e))
        return report

    recent = db.applications_for_scoring(cfg.applied_signal_rounds)
    if recent:
        progress(f"Using {len(recent)} recent application(s) as a preference signal")

    def save(batch: list[Score]):
        for s in batch:
            db.save_score(s, fp)
        report.scored += len(batch)
        progress(f"Scored {report.scored}/{len(todo)}")
        if on_step:
            on_step(report.scored, len(todo))

    try:
        scorer.score(todo, profile, on_batch=save, recent_apps=recent)
    except Exception as e:
        report.errors.append(f"Scoring stopped: {type(e).__name__}: {e}"[:300])
    return report
