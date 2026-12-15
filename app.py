"""JobBot web app. Run with:  streamlit run app.py"""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

from jobbot import geo
from jobbot.config import get_config
from jobbot.cv import extract_text
from jobbot.db import DB, STAGES
from jobbot.evaluate import FetchError, fetch_job, is_login_walled, job_from_text, normalize_job_url, review_job
from jobbot.export import application_rows, to_xlsx
from jobbot.llm import LLM
from jobbot.models import Profile, Score, TargetRole
from jobbot.pii import name_variants, redact
from jobbot.pipeline import adzuna_quota, fetch_jobs, jsearch_quota, score_jobs
from jobbot.profile import build_profile
from jobbot.ranking import LLMScorer
from jobbot.sources import SOURCE_LABELS, SUGGESTED_SENDERS, UNOFFICIAL, WATCH_PRESETS, detect

st.set_page_config(page_title="JobBot", page_icon="🦉", layout="wide")
cfg = get_config()


@st.cache_resource
def get_db() -> DB:
    d = DB(cfg.db_path)
    d.archive_old_jobs(cfg.max_job_age_days)  # once per app start; each search also runs it
    return d


db = get_db()
profile: Profile = db.load_profile() or Profile()
BADGE = {"strong": "🟢", "possible": "🟡", "weak": "🔴"}
LEVEL_ICON = {"good": "🟢", "mixed": "🟡", "poor": "🔴"}


def csv_list(label: str, values: list[str], **kw) -> list[str]:
    return [s.strip() for s in st.text_input(label, ", ".join(values), **kw).split(",") if s.strip()]


def geo_for(row: dict) -> tuple[float | None, str | None]:
    return geo.job_geo(row, profile.geo_weights, profile.geo_overrides)


def pct(x: float | None) -> str:
    return "?" if x is None else f"{round(x * 100)}"


def snapshot(row: dict, g: float | None, total: int | None) -> dict:
    """Scores frozen at the moment you apply."""
    return {"overall": total, "fit": row.get("score"), "role": row.get("role"), "skills": row.get("skills"),
            "seniority": row.get("seniority"), "geo": None if g is None else round(g * 100),
            "country": row.get("country") or geo.infer_country(row.get("location")),
            "verdict": row.get("verdict"), "reasons": row.get("reasons"), "gaps": row.get("gaps")}


def track_open(job_id: str, snap: dict | None = None) -> None:
    """Opening a posting from the app starts an application at 'in progress'.
    Jobs already in the tracker keep their stage."""
    db.set_status(job_id, "applied", snapshot=snap, stage="in progress")


def geo_caption(cc: str | None) -> None:
    if cc in geo.CATALOG:
        c = geo.CATALOG[cc]
        r = geo.effective_ratings(cc, profile.geo_overrides) or {}
        st.caption(f"{c.flag} {c.name}: " + " · ".join(
            f"{geo.CRITERIA_LABELS[k]} {LEVEL_ICON.get(r.get(k), '⚪')}" for k in geo.CRITERIA))


# ---------------------------------------------------------------- sidebar
with st.sidebar:
    st.title("JobBot")
    st.caption("Find and rank jobs against your CV.")
    st.subheader("Integrations")
    for name, ok in cfg.status().items():
        st.write(("✅ " if ok else "⚪ ") + name)
    st.caption("Keys are read from `.env`. They are never stored in the database.")
    c = db.counts()
    st.metric("Active jobs", c["active"],
              help=f"Fresh and 'Older' postings still in play. {c['jobs'] - c['active']} more are removed or "
                   f"archived (past {cfg.max_job_age_days} days); they're kept only as a short record so a "
                   "later search doesn't bring them back.")
    s1, s2 = st.columns(2)
    s1.metric("Applied", c["applied"])
    s2.metric("Link reviews", c["reviews"])
    due = db.follow_ups_due(date.today().isoformat())
    if due:
        st.warning("**Follow-ups due**\n\n" + "\n".join(f"- {d['company']}: {d['title']}" for d in due))
    jq = jsearch_quota(db)
    if cfg.jsearch_api_key and jq.known:
        used = jq.limit - jq.remaining
        st.progress(min(1.0, used / max(1, jq.limit)),
                    text=f"JSearch requests: {used}/{jq.limit} used, resets {jq.resets_on:%d %b}")
        if jq.exhausted:
            st.warning(f"JSearch's monthly quota is used up. Skipped until {jq.resets_on:%d %b}.")
    if cfg.adzuna_app_id and cfg.adzuna_monthly_limit:
        aq = adzuna_quota(cfg, db)
        st.progress(min(1.0, aq.used / aq.limit), text=f"Adzuna free calls: {aq.used}/{aq.limit} this month")
        if aq.exhausted:
            st.warning(f"Adzuna's free calls are used up. Skipped until {aq.resets_on:%d %b}.")

tabs = st.tabs(["1 · Profile", "2 · Where", "3 · Find jobs", "4 · Shortlist", "5 · Check a job / JD",
                "6 · Applications"])

# ================================================================ 1. profile
with tabs[0]:
    st.header("Your profile")
    st.write("Upload your CV. Identifiers are stripped **before** anything is sent to the AI, "
             "and the original file is never saved.")
    col1, col2 = st.columns([2, 1])
    with col1:
        upload = st.file_uploader("CV (PDF, DOCX or TXT)", type=["pdf", "docx", "txt"])
    with col2:
        full_name = st.text_input("Your full name (to redact)", help="Used only for redaction, not stored.")
        extra = st.text_input("Other terms to redact", placeholder="street name, family names…",
                              help="Comma separated. Used only for redaction, not stored.")

    profile.keep_redacted_cv = st.checkbox(
        "Keep the redacted CV on this computer for job-link reviews (needed for CV change suggestions)",
        value=profile.keep_redacted_cv)
    if not profile.keep_redacted_cv and db.load_redacted_cv():
        db.save_redacted_cv(None)
        db.delete_cv_texts()
        st.caption("Stored redacted CV deleted (version names and dates are kept for your tracker).")

    if upload:
        raw = extract_text(upload.name, upload.getvalue())
        terms = name_variants(full_name) + [t.strip() for t in extra.split(",") if t.strip()]
        red = redact(raw, terms)
        with st.expander(f"Preview what the AI will see ({red.total} items redacted: "
                         f"{', '.join(f'{k} ×{v}' for k, v in red.counts.items()) or 'none'})"):
            st.text_area("Redacted CV", red.text, height=300, disabled=True)
            st.caption("Check this. Redaction is pattern based. Add anything it missed above.")

        cv_label = st.text_input("Name this CV version (optional)", placeholder="e.g. Data/AI CV Nov 2026",
                                 help="Your Applications tracker records which version was current for each job.")
        if st.button("Analyse CV", type="primary", disabled=not cfg.llm_api_key):
            with st.spinner("Reading your CV…"):
                try:
                    profile = build_profile(LLM(cfg.llm_api_key, cfg.llm_provider), red.text, cfg.profile_model, profile)
                    db.save_profile(profile)
                    if profile.keep_redacted_cv:
                        db.save_redacted_cv(red.text)
                    # Every application records which CV version was current when you applied.
                    db.save_cv_version(red.text, label=cv_label.strip(), keep_text=profile.keep_redacted_cv)
                    st.success("Profile built. Pick your target roles below.")
                except Exception as e:
                    st.error(f"Couldn't build profile: {e}")
        if not cfg.llm_api_key:
            st.warning("Set ANTHROPIC_API_KEY or OPENAI_API_KEY in .env to analyse the CV.")

    if profile.headline or profile.suggested_roles:
        st.divider()
        st.subheader("Profile")
        st.caption("The AI scorer reads the headline, summary and domains. Rewrite them to match what you want next.")
        profile.headline = st.text_input("Headline", profile.headline).strip()
        profile.summary = st.text_area("Summary", profile.summary, height=100).strip()
        st.caption(f"Seniority: {profile.seniority or '?'} · Experience: {profile.years_experience or '?'} yrs")
        profile.skills = [s.strip() for s in st.text_area(
            "Skills (one per line, edit freely)", "\n".join(profile.skills), height=150).splitlines() if s.strip()]
        profile.domains = csv_list("Domains (comma separated)", profile.domains)

    st.divider()
    st.subheader("Target roles")
    st.caption("Tick the roles to search for. Edit the search query if needed, or add your own.")
    rc1, rc2 = st.columns(2)
    for col, label, track in ((rc1, "Full-time roles", "fulltime"), (rc2, "Consulting gigs", "consulting")):
        with col:
            st.markdown(f"**{label}**")
            for i, r in enumerate([r for r in profile.suggested_roles if r.track == track]):
                key = f"{r.track}-{i}-{r.title}"
                r.selected = st.checkbox(r.title, value=r.selected, key=f"sel-{key}", help=r.why or None)
                if r.selected:
                    r.query = st.text_input("Search query", r.query, key=f"q-{key}", label_visibility="collapsed")

    with st.form("add_role", clear_on_submit=True):
        a1, a2, a3 = st.columns([2, 2, 1])
        new_title = a1.text_input("Add a role")
        new_query = a2.text_input("Search query (optional)")
        new_track = a3.selectbox("Track", ["fulltime", "consulting"])
        if st.form_submit_button("Add") and new_title.strip():
            profile.suggested_roles.append(TargetRole(new_title.strip(), (new_query or new_title).strip(),
                                                      new_track, "Added by you", True))
            db.save_profile(profile)
            st.rerun()

    st.divider()
    st.subheader("Filters and extra sources")
    profile.exclude_keywords = csv_list("Exclude jobs mentioning", profile.exclude_keywords,
                                        placeholder="e.g. unpaid, internship, security clearance")
    # v0.2 stored Greenhouse/Lever tokens separately; fold them into career pages.
    profile.career_pages += [f"https://job-boards.greenhouse.io/{t}" for t in profile.greenhouse_boards] + \
                            [f"https://jobs.lever.co/{c}" for c in profile.lever_companies]
    profile.greenhouse_boards, profile.lever_companies = [], []
    pages_text = st.text_area(
        "Company career pages to watch (one URL per line)", "\n".join(dict.fromkeys(profile.career_pages)),
        height=110, placeholder="https://jobs.lever.co/woven-by-toyota\nhttps://bosch.wd3.myworkdayjobs.com/...",
        help="Paste the page that lists a company's open jobs. Lever, Greenhouse, Ashby, SmartRecruiters, "
             "Workday, Personio (<company>.jobs.personio.de), Workable (apply.workable.com/<company>), "
             "Teamtailor (<company>.teamtailor.com) and Recruitee (<company>.recruitee.com) are read through "
             "their job feeds; anything else goes to the page watcher.")
    profile.career_pages = [ln.strip() for ln in pages_text.splitlines() if ln.strip()]
    if profile.career_pages:
        st.caption("Detected: " + " · ".join(detect(u).label for u in profile.career_pages))
    presets = list(WATCH_PRESETS)
    w1, w2 = st.columns(2)
    with w1:
        picked = st.multiselect("Niche boards to watch", presets,
                                default=[p for p in profile.watch_pages if p in presets],
                                format_func=lambda k: WATCH_PRESETS[k]["label"],
                                help="Read politely via the job data these sites embed for Google. "
                                     "Check each site's terms first.")
        custom = csv_list("Other board listing URLs", [p for p in profile.watch_pages if p not in presets],
                          placeholder="https://example.com/jobs?q=data")
        profile.watch_pages = picked + custom
    with w2:
        known = sorted(set(SUGGESTED_SENDERS) | set(profile.alert_senders))
        profile.alert_senders = st.multiselect(
            "Also read alert emails from", known, default=profile.alert_senders,
            help="LinkedIn and Naukri are always read. Subscribe to these boards' alerts or newsletters first.")

    if st.button("Save profile"):
        db.save_profile(profile)
        st.success("Saved.")

# ================================================================ 2. where
with tabs[1]:
    st.header("Where you'd go")
    st.write("Geo fit uses your three rules. Rate how much each matters, pick places, and adjust any "
             "country rating you know better.")
    st.caption(f"Ratings were researched in {geo.CHECKED}. Rules change, so confirm with official sources "
               "before deciding. Notes marked *unverified* weren't checked against a source.")

    g1, g2, g3 = st.columns(3)
    wt = dict(profile.geo_weights)
    wt["dl"] = g1.slider("Driving test in English", 0.0, 3.0, float(wt.get("dl", 1)), 0.5)
    wt["visa"] = g2.slider("Visa simplicity", 0.0, 3.0, float(wt.get("visa", 1)), 0.5)
    wt["vehicle"] = g3.slider("Car/bike ownership", 0.0, 3.0, float(wt.get("vehicle", 1)), 0.5)
    profile.geo_weights = wt
    st.caption("Geo fit is a note shown next to each job. It doesn't change the ranking or hide any job.")

    st.subheader("Recommended for you")
    recs = geo.recommend(profile.domains or ["automotive", "data"], profile.skills,
                         profile.geo_weights, profile.geo_overrides)
    table = pd.DataFrame([{
        "Country": f"{r.country.flag} {r.country.name}",
        "Match": round(r.score * 100),
        "Geo fit": round(r.geo * 100),
        "Domain fit": round(r.hub * 100),
        "Driving test": LEVEL_ICON[r.ratings.get("dl", "mixed")],
        "Visa": LEVEL_ICON[r.ratings.get("visa", "mixed")],
        "Vehicle": LEVEL_ICON[r.ratings.get("vehicle", "mixed")],
        "Why here": r.country.hub_note,
    } for r in recs])
    st.dataframe(table, hide_index=True, width="stretch")
    if st.button("Add the top 3 to my locations"):
        for r in recs[:3]:
            label = f"{r.country.name} (anywhere)"
            if label not in profile.locations:
                profile.locations.append(label)
        db.save_profile(profile)
        st.rerun()

    st.subheader("My locations")
    options = geo.location_options()
    options += [l for l in profile.locations if l not in options]
    profile.locations = st.multiselect(
        "Search in", options, default=profile.locations,
        help="Pick countries (anywhere) or specific cities. Each location is a separate search per role, "
             "so fewer locations means faster, cheaper runs.")
    with st.form("custom_loc", clear_on_submit=True):
        custom_loc = st.text_input("Add a place not in the list", placeholder="e.g. Graz, Austria")
        if st.form_submit_button("Add place") and custom_loc.strip():
            profile.locations.append(custom_loc.strip())
            db.save_profile(profile)
            st.rerun()

    with st.expander("Adjust country ratings"):
        base = pd.DataFrame([{"code": c.code, "Country": f"{c.flag} {c.name}",
                              **(geo.effective_ratings(c.code, profile.geo_overrides) or {})}
                             for c in geo.CATALOG.values()])
        level = st.column_config.SelectboxColumn(options=list(geo.LEVEL), required=True)
        edited = st.data_editor(
            base, hide_index=True, disabled=["code", "Country"], width="stretch",
            column_config={"code": None, "dl": level, "visa": level, "vehicle": level})
        overrides = {}
        for _, row in edited.iterrows():
            defaults = geo.CATALOG[row["code"]].ratings
            diff = {k: row[k] for k in geo.CRITERIA if row[k] != defaults[k]}
            if diff:
                overrides[row["code"]] = diff
        profile.geo_overrides = overrides
        if st.button("Reset ratings"):
            profile.geo_overrides = {}
            db.save_profile(profile)
            st.rerun()

    with st.expander("Notes per country"):
        for c in geo.CATALOG.values():
            st.markdown(f"**{c.flag} {c.name}**")
            for k in geo.CRITERIA:
                st.markdown(f"- {geo.CRITERIA_LABELS[k]}: {c.notes[k]}")

    if st.button("Save geography", type="primary"):
        db.save_profile(profile)
        st.success("Saved.")

# ================================================================ 3. find
with tabs[2]:
    st.header("Find jobs")
    selected = profile.selected_roles
    if not selected:
        st.info("Select at least one target role on the Profile tab first.")
    else:
        st.write("Roles: " + ", ".join(f"**{r.query}** ({r.track})" for r in selected))
        st.write("Locations: " + (", ".join(profile.locations) or "anywhere"))
        f1, f2, f3 = st.columns(3)
        days = f1.selectbox("Posted within", [3, 7, 14, 30], index=2, format_func=lambda d: f"{d} days")
        per_query = f2.slider("Max results per search", 10, 50, 20, step=10)
        top_n = f3.slider("Max jobs to AI-score this run", 10, 100, 40, step=10,
                          help="Caps LLM cost. Unscored jobs wait for the next run.")
        enabled = set(st.multiselect("Sources", list(SOURCE_LABELS),
                                     default=[k for k in SOURCE_LABELS if k not in UNOFFICIAL],
                                     format_func=SOURCE_LABELS.get))
        english_only = st.toggle(
            "English postings only", value=True, key="english_only",
            help="Postings written in another language are skipped and never stored, and ones already "
                 "stored are cleared (saved and applied jobs are never touched). Jobs with too little text "
                 "to tell, like title-only alert emails, are kept. English postings that require a local "
                 "language are a separate check.")
        n_searches = len(selected) * max(1, len(profile.locations))
        st.caption(f"≈ {n_searches} searches per paid source. Sources without keys are skipped.")
        jq = jsearch_quota(db)
        if cfg.jsearch_api_key and "jsearch" in enabled and jq.known:
            pages = min(3, -(-per_query // 10))  # JSearch returns 10 per page, up to 3 pages
            need = n_searches * pages
            if jq.exhausted:
                st.warning(f"⚠️ JSearch's monthly quota is used up ({jq.limit}/{jq.limit}). It will be skipped "
                           f"until {jq.resets_on:%d %b}; all other sources still run.")
            elif jq.remaining < need:
                st.info(f"JSearch has {jq.remaining} requests left until {jq.resets_on:%d %b}, but this run "
                        f"could use up to {need} ({n_searches} searches × {pages} pages). It stops cleanly "
                        f"when they run out. To stretch them: lower **Max results per search** to 10 "
                        f"(1 page each), or select fewer roles or locations.")
        if cfg.adzuna_app_id and cfg.adzuna_monthly_limit and "adzuna" in enabled:
            aq = adzuna_quota(cfg, db)
            if aq.exhausted:
                st.warning(f"⚠️ Adzuna's free calls for this month are used up ({aq.used}/{aq.limit}). "
                           f"It will be skipped until {aq.resets_on:%d %b}; all other sources still run.")
            elif aq.remaining < n_searches:
                st.info(f"Adzuna has {aq.remaining} free calls left this month, but this run needs about "
                        f"{n_searches}. It will stop at {aq.limit} and the rest of the run continues.")

        waiting = [dict(r) for r in db.jobs_needing_score(profile.fingerprint(), limit=1_000_000)]
        backlog = len(waiting)
        places = [geo.parse_location(l) for l in profile.locations]
        my_ccs = {p.country for p in places if p.country} | ({"remote"} if any(p.remote for p in places) else set())

        def bucket(r: dict) -> str:
            cc = r.get("country") or geo.infer_country(r.get("location"))
            if cc:
                return cc
            return "remote" if r.get("remote") or "remote" in (r.get("location") or "").lower() else "unknown"

        def bucket_label(k: str) -> str:
            if k in ("remote", "unknown"):
                return {"remote": "🌐 Remote", "unknown": "❔ Country unknown"}[k]
            flag = geo.CATALOG[k].flag if k in geo.CATALOG else "🏳️"
            return f"{flag} {geo.country_name(k) or k.upper()}"

        by_cc: dict[str, list[str]] = {}
        for r in waiting:
            by_cc.setdefault(bucket(r), []).append(r["id"])

        b1, b2 = st.columns(2)
        do_search = b1.button("Run search", type="primary",
                              help="Fetch new jobs from the sources above, then score up to the limit.")
        # The backlog button lives in a placeholder: greyed out while a search runs (clicking any
        # widget makes Streamlit restart and cut the search short), re-enabled when it finishes.
        score_slot = b2.empty()
        score_label = lambda n: f"Score backlog ({n} waiting)"
        score_help = "Score jobs already fetched, without searching again."
        if do_search:
            score_slot.button(score_label(backlog), key="score_backlog_busy", disabled=True, help=score_help)
            do_score = False
        else:
            do_score = score_slot.button(score_label(backlog), key="score_backlog", disabled=backlog == 0,
                                         help=score_help)

        score_ids: set[str] | None = None  # set when scoring only some countries
        if backlog and not (do_search or do_score):
            # Hidden during a run so the live progress log sits right under the buttons.
            st.caption(f"{backlog} fetched jobs are waiting to be scored. Some will be dropped by the free "
                       f"keyword filter; each click AI-scores up to {top_n}.")
            with st.expander(f"Manage backlog by country ({len(by_cc)} countries)"):
                order = sorted(by_cc, key=lambda k: (k not in my_ccs, -len(by_cc[k])))
                st.dataframe(pd.DataFrame([{"Country": bucket_label(k), "Waiting": len(by_cc[k]),
                                            "In my locations": "✅" if k in my_ccs else "—"} for k in order]),
                             hide_index=True, width="stretch")
                pick = st.multiselect("Countries", order, default=[k for k in order if k in my_ccs],
                                      format_func=bucket_label, key="backlog_pick")
                picked = [i for k in pick for i in by_cc[k]]
                not_mine = [i for k in order if k not in my_ccs for i in by_cc[k]]
                c1, c2, c3 = st.columns(3)
                if c1.button(f"Score these ({len(picked)})", key="backlog_score", disabled=not picked,
                             help=f"AI-scores up to {top_n} of the jobs in the countries picked above."):
                    score_ids = set(picked)
                if c2.button(f"Clear these ({len(picked)})", key="backlog_clear", disabled=not picked,
                             help="Drops them from the backlog without scoring. A later search won't "
                                  "bring them back."):
                    st.session_state["backlog_msg"] = f"Cleared {db.remove_jobs(picked)} jobs from the backlog."
                    st.rerun()
                if c3.button(f"Clear countries not in my locations ({len(not_mine)})", key="backlog_clear_other",
                             disabled=not not_mine,
                             help="Drops backlog jobs from countries you've since removed from your locations."):
                    st.session_state["backlog_msg"] = f"Cleared {db.remove_jobs(not_mine)} jobs from the backlog."
                    st.rerun()
        if "backlog_msg" in st.session_state:
            st.success(st.session_state.pop("backlog_msg"))

        if do_search or do_score or score_ids is not None:
            db.save_profile(profile)
            rep = None
            summary: list[str] = []  # shown under the bar when the run ends
            # A progress bar with a percentage; the step-by-step log stays folded away
            # under "Show progress" until you open it.
            bar = st.progress(0.0, text="Starting…")
            status = st.status("Show progress", expanded=False)

            def bar_to(phase: str, lo: float, hi: float):
                def update(done: int, total: int) -> None:
                    frac = lo + (hi - lo) * (done / total if total else 1.0)
                    bar.progress(min(1.0, frac), text=f"{phase}… {round(frac * 100)}%")
                return update

            if do_search:
                rep = fetch_jobs(cfg, db, profile, enabled, days, per_query, progress=status.write,
                                 english_only=english_only, on_step=bar_to("Searching", 0.0, 0.8))
                summary.append(f"Fetched {rep.fetched} listings, {rep.new} new after de-duplication.")
                if rep.non_english or rep.cleared_non_english:
                    summary.append(f"English only: skipped {rep.non_english} postings in other languages"
                                   + (f", cleared {rep.cleared_non_english} already stored."
                                      if rep.cleared_non_english else "."))
                older, removed = db.age_jobs(days)
                if older or removed:
                    summary.append(f"Older than {days} days: {older} moved to 'Older' on the Shortlist, "
                                   f"{removed} removed (they were already in 'Older').")
                archived = db.archive_old_jobs(cfg.max_job_age_days)
                if archived:
                    summary.append(f"Archived {archived} postings older than {cfg.max_job_age_days} days.")
            # A search spends 80% of the bar on fetching and the rest on scoring.
            span = (0.8, 1.0) if do_search else (0.0, 1.0)
            bar.progress(span[0], text=f"Scoring… {round(span[0] * 100)}%")
            srep = score_jobs(cfg, db, profile, top_n, progress=status.write, job_ids=score_ids,
                              on_step=bar_to("Scoring", *span))
            left = len(db.jobs_needing_score(profile.fingerprint(), limit=1_000_000))
            summary.append(f"Dropped {srep.dropped} by keyword filter, AI-scored {srep.scored}. "
                           f"{left} still waiting" + (" (press Score backlog to continue)." if left else "."))
            for line in summary:
                status.write(line)  # keep the full record in the log too
            bar.progress(1.0, text="Done: 100%. See the Shortlist tab.")
            status.update(label="Show progress", state="complete", expanded=False)
            st.caption("  \n".join(summary))
            for n in (rep.notices if rep else []):
                st.warning(f"⚠️ {n}")
            for e in (rep.errors if rep else []) + srep.errors:
                st.warning(e)
            if do_search:  # search over: make the backlog button clickable again, with the new count
                score_slot.button(score_label(left), key="score_backlog", disabled=left == 0, help=score_help)

# ================================================================ 4. shortlist
with tabs[3]:
    st.header("Shortlist")
    fp = profile.fingerprint()
    s1, s2, s3, s4 = st.columns(4)
    min_overall = s1.slider("Minimum AI fit", 0, 100, 60, step=5)
    track = s2.selectbox("Track", ["all", "fulltime", "consulting"])
    show = s3.multiselect("Status", ["new", "saved", "applied", "hidden"], default=["new", "saved"])
    countries = ["any"] + [c.code for c in geo.CATALOG.values()] + list(geo.EXTRA_COUNTRIES)
    only_cc = s4.selectbox("Country", countries,
                           format_func=lambda k: "Any" if k == "any" else geo.country_name(k))

    rows = db.shortlist(fp, 0, tuple(show) or ("new",), None if track == "all" else track)
    enriched = []
    for r in rows:
        g, cc = geo_for(r)
        total = geo.overall(r["score"], g, profile.geo_share)
        if total is None or total < min_overall or (only_cc != "any" and cc != only_cc):
            continue
        enriched.append((total, g, cc, r))
    # Fresh postings first, then "Older" (past the search window; removed on the next search).
    enriched.sort(key=lambda x: (bool(x[3].get("aged")), -x[0]))
    n_older = sum(1 for x in enriched if x[3].get("aged"))
    st.caption(f"{len(enriched) - n_older} jobs, ranked by AI fit. Geo fit is shown on each job as a note only.")

    shown_older_header = False
    for total, g, cc, r in enriched:
        if r.get("aged") and not shown_older_header:
            shown_older_header = True
            st.subheader(f"Older ({n_older})")
            st.caption("Posted before your search window. They'll be removed on the next search unless you "
                       "Save them.")
        flag = geo.CATALOG[cc].flag if cc in geo.CATALOG else "🌐"
        head = f"{BADGE.get(r['verdict'], '⚪')} **{total}** · {r['title']} · {r['company']} · {flag}"
        with st.expander(head):
            st.caption(" · ".join(x for x in (r["location"], r["employment_type"], r["publisher"],
                                               (r["posted_at"] or "")[:10], r.get("scored_track")) if x))
            m = st.columns(5)
            m[0].metric("AI fit", r["score"])
            m[1].metric("Role", r.get("role") if r.get("role") is not None else "?")
            m[2].metric("Skills", r.get("skills") if r.get("skills") is not None else "?")
            m[3].metric("Seniority", r.get("seniority") if r.get("seniority") is not None else "?")
            m[4].metric("Geo fit (note)", pct(g))
            geo_caption(cc)
            c1, c2 = st.columns(2)
            with c1:
                st.markdown("**Why it fits**")
                for x in r["reasons"]:
                    st.markdown(f"- {x}")
            with c2:
                st.markdown("**Gaps**")
                for x in r["gaps"]:
                    st.markdown(f"- {x}")
            if r["url"]:
                st.link_button("Open posting", r["url"], key=f"open-{r['id']}", on_click=track_open,
                               args=(r["id"], snapshot(r, g, total)),
                               help="Opens the posting and adds it to Applications as 'in progress'.")
            b = st.columns(5)
            for col, label, value in zip(b, ["Save", "Applied", "Hide", "Reset"], ["saved", "applied", "hidden", "new"]):
                if col.button(label, key=f"{value}-{r['id']}"):
                    db.set_status(r["id"], value, snapshot=snapshot(r, g, total) if value == "applied" else None)
                    st.rerun()
            if b[4].button("Deep review", key=f"rev-{r['id']}", help="Prefills the Check a job link tab"):
                st.session_state["review_url"] = r["url"]
                st.session_state["review_text"] = r["description"] or ""
                st.info("Open the **Check a job link** tab and press Review.")
            notes = st.text_input("Notes", r.get("notes") or "", key=f"n-{r['id']}")
            if notes != (r.get("notes") or ""):
                db.set_status(r["id"], r["status"], notes)
            with st.popover("Description"):
                st.write(r["description"] or "_Not available. Open the posting._")


# ================================================================ 5. check a link
def render_review(res: dict, g: float | None, details, total: int | None) -> None:
    st.subheader(f"{BADGE.get(res.get('verdict'), '⚪')} {res.get('title', '')} · {res.get('company', '')}")
    st.write(res.get("summary", ""))
    m = st.columns(6)
    m[0].metric("Overall", total if total is not None else "?")
    m[1].metric("AI fit", res.get("fit_score", "?"))
    m[2].metric("Role", res.get("role_score", "?"))
    m[3].metric("Skills", res.get("skills_score", "?"))
    m[4].metric("Seniority", res.get("seniority_score", "?"))
    m[5].metric("Geo fit", pct(g))
    if details:
        st.markdown("**Geo fit for you**")
        for label, rating, note in details:
            st.markdown(f"- {LEVEL_ICON.get(rating, '⚪')} **{label}**: {note}")
    if res.get("must_haves"):
        st.markdown("**Must-haves**")
        icon = {"met": "✅", "partly": "🟡", "missing": "❌"}
        st.dataframe(pd.DataFrame([{"": icon.get(x.get("status"), "?"), "Requirement": x.get("requirement"),
                                    "Evidence": x.get("evidence")} for x in res["must_haves"]]),
                     hide_index=True, width="stretch")
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Strengths**")
        for x in res.get("strengths", []):
            st.markdown(f"- {x}")
    with c2:
        st.markdown("**Gaps**")
        sev = {"blocker": "⛔", "major": "🔴", "minor": "🟡"}
        for x in res.get("gaps", []):
            st.markdown(f"- {sev.get(x.get('severity'), '•')} **{x.get('gap')}**: {x.get('how_to_close', '')}")
    if res.get("cv_changes"):
        st.markdown("**CV changes**")
        for x in res["cv_changes"]:
            st.markdown(f"- **{x.get('section')}**: {x.get('change')}")
            if x.get("example"):
                st.caption(f"Example: {x['example']}")
    if res.get("keywords"):
        st.markdown("**Keywords to include (only where true):** " + ", ".join(res["keywords"]))
    if res.get("projects"):
        st.markdown("**Projects that would close the gaps**")
        for p in res["projects"]:
            with st.container(border=True):
                st.markdown(f"**{p.get('title')}** · ~{p.get('weeks', '?')} weeks")
                st.write(p.get("why", ""))
                st.markdown(f"*Build:* {p.get('what_to_build', '')}")
                if p.get("deliverables"):
                    st.markdown("*Deliverables:* " + "; ".join(p["deliverables"]))
                if p.get("skills_shown"):
                    st.caption("Shows: " + ", ".join(p["skills_shown"]))
    if res.get("application_angle"):
        st.markdown(f"**Lead with:** {res['application_angle']}")
    if res.get("questions_for_recruiter"):
        st.markdown("**Ask the recruiter**")
        for q in res["questions_for_recruiter"]:
            st.markdown(f"- {q}")


with tabs[4]:
    st.header("Check a job / JD")
    st.write("Score any role you find, including LinkedIn ones: paste the link, the job description, or both. "
             "**Quick fit score** is cheap and takes seconds. **Full review** adds gaps, CV changes and projects.")
    url = st.text_input("Job link (optional)", st.session_state.get("review_url", ""),
                        placeholder="https://www.linkedin.com/jobs/view/4012345678/")
    if url and is_login_walled(url) and not st.session_state.get("review_text"):
        st.caption("This site needs a login, so the app can't read it. Copy the job description from the page "
                   "and paste it below. The link is still saved so you can open it later.")
    k1, k2, k3 = st.columns(3)
    company_in = k1.text_input("Company", placeholder="e.g. Mercedes-AMG Petronas F1")
    title_in = k2.text_input("Job title (optional)", placeholder="taken from the JD if empty")
    loc_hint = k3.text_input("Location (helps geo fit)", placeholder="e.g. Brackley, UK")
    pasted = st.text_area("Job description", st.session_state.get("review_text", ""), height=200,
                          placeholder="Paste the full JD here (select all on the job page, copy, paste).")
    has_cv = bool(db.load_redacted_cv())
    st.caption("✅ Full review uses your redacted CV for CV suggestions." if has_cv else
               "⚪ No stored CV: full-review suggestions will be general. Re-analyse your CV with 'keep' ticked.")

    def build_job():
        if pasted.strip():
            return job_from_text(pasted, url=url, title=title_in.strip(), company=company_in.strip(),
                                 location=loc_hint)
        if url and is_login_walled(url):
            st.warning("Paste the job description: this site can't be read without your login.")
            return None
        try:
            with st.spinner("Reading the page…"):
                j = fetch_job(url)
        except FetchError as e:
            st.warning(str(e))
            return None
        j.url = normalize_job_url(j.url or url)
        j.company = company_in.strip() or j.company
        j.title = title_in.strip() or j.title
        if loc_hint and not j.location:
            j.location, j.country = loc_hint, geo.infer_country(loc_hint) or ""
        return j

    ready = bool(cfg.llm_api_key and (url or pasted.strip()))
    qb, fb, _ = st.columns([1, 1, 3])
    do_quick = qb.button("Quick fit score", disabled=not ready)
    do_full = fb.button("Full review", type="primary", disabled=not ready)
    if not cfg.llm_api_key:
        st.warning("Set ANTHROPIC_API_KEY or OPENAI_API_KEY in .env to score jobs.")

    if do_quick:
        job = build_job()
        if job:
            with st.spinner("Scoring…"):
                try:
                    sc = LLMScorer(LLM(cfg.llm_api_key, cfg.llm_provider), cfg.scoring_model).score(
                        [{**job.to_dict(), "id": job.id}], profile,
                        recent_apps=db.applications_for_scoring(cfg.applied_signal_rounds))
                except Exception as e:
                    st.error(f"Scoring failed: {e}")
                    sc = []
            if sc:
                db.upsert_jobs([job], track="", query="pasted JD")
                jid = db.job_id_for(job)
                s0 = sc[0]
                s0.job_id = jid
                db.save_score(s0, profile.fingerprint())
                row = {**(db.get_job(jid) or {}), "score": s0.score}
                g, cc = geo_for(row)
                st.session_state["last_quick"] = {"jid": jid, "s": s0, "geo": g, "cc": cc,
                                                  "overall": geo.overall(s0.score, g, profile.geo_share),
                                                  "title": job.title, "company": job.company}
                st.session_state.pop("last_review", None)

    quick = st.session_state.get("last_quick")
    if quick and not do_full:
        s0 = quick["s"]
        st.subheader(f"{BADGE.get(s0.verdict, '⚪')} {quick['title']} · {quick['company']}")
        m = st.columns(6)
        m[0].metric("Overall", quick["overall"] if quick["overall"] is not None else "?")
        m[1].metric("AI fit", s0.score)
        m[2].metric("Role", s0.role if s0.role is not None else "?")
        m[3].metric("Skills", s0.skills if s0.skills is not None else "?")
        m[4].metric("Seniority", s0.seniority if s0.seniority is not None else "?")
        m[5].metric("Geo fit", pct(quick["geo"]))
        geo_caption(quick["cc"])
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**Why it fits**")
            for x in s0.reasons:
                st.markdown(f"- {x}")
        with c2:
            st.markdown("**Gaps**")
            for x in s0.gaps:
                st.markdown(f"- {x}")
        a1, a2, _ = st.columns([1, 1, 3])
        if a1.button("Save to shortlist", key="q-save"):
            db.set_status(quick["jid"], "saved")
            st.success("Saved. It's on the Shortlist tab.")
        if a2.button("Mark applied", key="q-applied"):
            db.set_status(quick["jid"], "applied", snapshot={
                "overall": quick["overall"], "fit": s0.score, "role": s0.role, "skills": s0.skills,
                "seniority": s0.seniority, "geo": None if quick["geo"] is None else round(quick["geo"] * 100),
                "country": quick["cc"], "verdict": s0.verdict, "reasons": s0.reasons, "gaps": s0.gaps})
            st.success("Marked applied. It's on the Applications tab.")

    if do_full:
        st.session_state.pop("last_quick", None)
        job = build_job()
        if job:
            with st.spinner("Reviewing…"):
                try:
                    rv = review_job(LLM(cfg.llm_api_key, cfg.llm_provider), cfg.profile_model, job, profile,
                                    db.load_redacted_cv())
                except Exception as e:
                    st.error(f"Review failed: {e}")
                    rv = None
            if rv:
                db.upsert_jobs([rv.job], track="", query="link review")
                jid = db.job_id_for(rv.job)
                res = rv.result
                db.save_evaluation(jid, {**res, "_geo": rv.geo, "_overall": rv.overall,
                                         "_geo_details": rv.geo_details}, rv.model)
                fit = res.get("fit_score")
                if isinstance(fit, (int, float)):
                    db.save_score(Score(jid, int(fit), res.get("verdict", ""),
                                        reasons=res.get("strengths", [])[:3],
                                        gaps=[g.get("gap", "") for g in res.get("gaps", [])][:3],
                                        model=rv.model, role=res.get("role_score"),
                                        skills=res.get("skills_score"), seniority=res.get("seniority_score")),
                                  profile.fingerprint())
                st.session_state["last_review"] = {
                    "jid": jid, "res": res, "geo": rv.geo, "details": rv.geo_details,
                    "overall": rv.overall, "country": rv.job.country}
                st.session_state.pop("review_url", None)
                st.session_state.pop("review_text", None)

    last = st.session_state.get("last_review")
    if last:
        res = last["res"]
        render_review(res, last["geo"], last["details"], last["overall"])
        a, b, _ = st.columns([1, 1, 3])
        if a.button("Save to shortlist", key="rv-save"):
            db.set_status(last["jid"], "saved")
            st.success("Saved.")
        if b.button("Mark applied", key="rv-applied"):
            db.set_status(last["jid"], "applied", snapshot={
                "overall": last["overall"], "fit": res.get("fit_score"), "role": res.get("role_score"),
                "skills": res.get("skills_score"), "seniority": res.get("seniority_score"),
                "geo": None if last["geo"] is None else round(last["geo"] * 100), "country": last["country"],
                "verdict": res.get("verdict"), "reasons": res.get("strengths", [])[:3],
                "gaps": [g.get("gap", "") for g in res.get("gaps", [])][:3]})
            st.success("Marked applied. It's on the Applications tab.")

    st.divider()
    st.subheader("Past reviews")
    for ev in db.evaluations():
        res = ev["result"]
        with st.expander(f"{BADGE.get(res.get('verdict'), '⚪')} {res.get('_overall', '?')} · "
                         f"{ev['title']} · {ev['company']} · {ev['created_at'][:10]} · {ev['status']}"):
            render_review(res, res.get("_geo"), res.get("_geo_details") or [], res.get("_overall"))
            if ev["url"]:
                st.link_button("Open posting", ev["url"], key=f"ev-open-{ev['eval_id']}", on_click=track_open,
                               args=(ev["id"], {
                                   "overall": res.get("_overall"), "fit": res.get("fit_score"),
                                   "role": res.get("role_score"), "skills": res.get("skills_score"),
                                   "seniority": res.get("seniority_score"),
                                   "geo": None if res.get("_geo") is None else round(res["_geo"] * 100),
                                   "country": ev.get("country"), "verdict": res.get("verdict")}),
                               help="Opens the posting and adds it to Applications as 'in progress'.")
            if ev["status"] != "applied" and st.button("Mark applied", key=f"ev-app-{ev['eval_id']}"):
                db.set_status(ev["id"], "applied", snapshot={
                    "overall": res.get("_overall"), "fit": res.get("fit_score"), "role": res.get("role_score"),
                    "skills": res.get("skills_score"), "seniority": res.get("seniority_score"),
                    "geo": None if res.get("_geo") is None else round(res["_geo"] * 100),
                    "country": ev.get("country"), "verdict": res.get("verdict")})
                st.rerun()

# ================================================================ 6. applications
STAGE_ICON = {"in progress": "⏳", "applied": "📨", "callback": "📞", "interview": "🗣️", "offer": "🎉", "rejected": "❌",
              "no response": "🕳️", "withdrawn": "↩️"}


def render_applications(items: list[dict], q: str) -> None:
    """Table plus one expander per application."""
    table = pd.DataFrame([{k: r[k] for k in ("Applied on", "Company", "Title", "Country", "Stage", "Overall",
                                              "AI fit", "Geo fit", "CV version", "Follow up", "Link")}
                          for r in application_rows(items)])
    if not table.empty:
        st.dataframe(table, hide_index=True, width="stretch",
                     column_config={"Link": st.column_config.LinkColumn("Link", display_text="open")})
    for a in items:
        snap = a.get("snapshot") or {}
        jid = a["id"]
        opened = a["stage"] == "in progress"
        when = (a.get("updated_at") if opened else a.get("applied_at")) or ""
        with st.expander(f"{STAGE_ICON.get(a['stage'], '•')} {a['company']} · {a['title']} · "
                         f"{'opened' if opened else 'applied'} {when[:10]} · {a['stage']}",
                         expanded=bool(q) and len(items) == 1):
            if opened:
                st.info("You opened this posting from JobBot. Once you've sent the application, confirm it.")
                if st.button("Mark applied ✓", key=f"done-{jid}", type="primary"):
                    db.set_stage(jid, "applied")
                    st.rerun()
            m = st.columns(6)
            for col, label, key in zip(m, ["Overall", "AI fit", "Role", "Skills", "Seniority", "Geo fit"],
                                       ["overall", "fit", "role", "skills", "seniority", "geo"]):
                col.metric(label, snap.get(key) if snap.get(key) is not None else "?")
            c1, c2 = st.columns(2)
            with c1:
                st.markdown("**Why it fit**")
                for x in snap.get("reasons") or []:
                    st.markdown(f"- {x}")
            with c2:
                st.markdown("**Gaps flagged**")
                for x in snap.get("gaps") or []:
                    st.markdown(f"- {x}")

            st.markdown("**Update**")
            u1, u2, u3 = st.columns([1, 2, 1])
            new_stage = u1.selectbox("Stage", STAGES, index=STAGES.index(a["stage"]), key=f"stg-{jid}")
            stage_note = u2.text_input("What happened", key=f"stn-{jid}",
                                       placeholder="e.g. HR call with Anna, tech round on 3 Dec")
            if u3.button("Save update", key=f"stb-{jid}"):
                if new_stage != a["stage"] or stage_note.strip():
                    db.set_stage(jid, new_stage, stage_note.strip())
                st.rerun()
            d1, d2 = st.columns([1, 3])
            fu = d1.date_input("Follow up on", value=(date.fromisoformat(a["follow_up"])
                                                      if a.get("follow_up") else None), key=f"fu-{jid}")
            if (fu.isoformat() if fu else None) != a.get("follow_up"):
                db.set_follow_up(jid, fu.isoformat() if fu else None)
            notes = d2.text_input("Notes", a.get("notes") or "", key=f"an-{jid}",
                                  placeholder="recruiter name, salary discussed, referral…")
            if notes != (a.get("notes") or ""):
                db.set_status(jid, "applied", notes)

            if a.get("stage_history"):
                st.caption("History: " + " → ".join(
                    f"{h['stage']} {h['at'][:10]}" + (f" ({h['note']})" if h.get("note") else "")
                    for h in a["stage_history"]))

            cvl = a.get("cv_label")
            st.markdown(f"**CV version used:** {cvl or 'not recorded (applied before CV versions existed)'}"
                        + (f" · analysed {a['cv_created'][:10]}" if a.get("cv_created") else ""))
            if a.get("cv_version"):
                cv = db.cv_version(a["cv_version"])
                if cv and cv.get("text"):
                    with st.popover("View that CV (redacted)"):
                        st.text(cv["text"][:20000])

            st.markdown("**JD as applied**")
            if a.get("jd"):
                st.text_area("JD", a["jd"], height=220, disabled=True, key=f"jd-{jid}",
                             label_visibility="collapsed")
            else:
                jd_new = st.text_area("No JD saved for this one. Paste it here so it's kept:", key=f"jdn-{jid}")
                if st.button("Save JD", key=f"jds-{jid}") and jd_new.strip():
                    db.set_jd_snapshot(jid, jd_new.strip())
                    st.rerun()
            if a.get("url"):
                st.link_button("Open posting", a["url"])
            ev = db.latest_evaluation(jid)
            if ev:
                with st.popover("Full review from when you checked it"):
                    render_review(ev, ev.get("_geo"), ev.get("_geo_details") or [], ev.get("_overall"))


with tabs[5]:
    st.header("Applications")
    st.caption("Everything here is frozen at the moment you applied: the scores, the JD as it read then, and "
               "the CV version you were using. It doesn't change when you edit your profile or the posting "
               "disappears.")
    apps = db.applications()
    if not apps:
        st.info("Nothing marked applied yet. Use **Applied** on the Shortlist or the Check a job / JD tab.")
    else:
        counts = {k: sum(1 for a in apps if a["stage"] == k) for k in STAGES}
        cols = st.columns(len(STAGES))
        for col, k in zip(cols, STAGES):
            col.metric(f"{STAGE_ICON[k]} {k.title()}", counts[k])

        f1, f2 = st.columns([2, 1])
        query = f1.text_input("Find an application", placeholder="Who's calling? Type the company or role…")
        active_stages = [k for k in STAGES if k != "withdrawn"]
        stage_filter = f2.multiselect("Stage", active_stages, default=[])
        q = query.strip().lower()
        found = [a for a in apps if not q or q in f"{a['company']} {a['title']} {a.get('notes') or ''}".lower()]
        active = [a for a in found if a["stage"] != "withdrawn" and (not stage_filter or a["stage"] in stage_filter)]
        withdrawn = [a for a in found if a["stage"] == "withdrawn"]

        # Withdrawn ones (postings you opened and decided against) pile up with every search,
        # so they live in their own sub-tab.
        t_active, t_withdrawn = st.tabs([f"Active ({len(active)})",
                                         f"{STAGE_ICON['withdrawn']} Withdrawn ({len(withdrawn)})"])
        with t_active:
            if active:
                render_applications(active, q)
            else:
                st.caption("No active applications match." if (q or stage_filter) else "No active applications.")
        with t_withdrawn:
            st.caption("Postings you decided not to pursue. Change the stage on any of them to move it back.")
            if withdrawn:
                render_applications(withdrawn, q)

    st.divider()
    st.subheader("Backup and export")
    st.caption(f"Your data lives in one file on this computer: `{cfg.db_path}`. Download a backup now and then, "
               "or point JOBBOT_DB in .env at a folder that Google Drive or OneDrive syncs.")
    e1, e2 = st.columns(2)
    if apps:
        e1.download_button("Download tracker (Excel, with JDs)", to_xlsx(apps),
                           f"applications_{date.today():%Y-%m-%d}.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    e2.download_button("Download full backup (.db)", db.backup_bytes(), f"jobbot_backup_{date.today():%Y-%m-%d}.db",
                       "application/octet-stream",
                       help="Everything: jobs, scores, applications, reviews, profile. Restore by replacing "
                            "data/jobbot.db with this file while the app is closed.")
