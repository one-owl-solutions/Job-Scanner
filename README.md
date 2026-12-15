# JobBot

A small web app that reads your CV, suggests roles (full-time and consulting),
pulls listings from many sources across the countries you pick, and ranks them
by **AI fit**, with **geo fit** shown beside each job as a note. It can also review any single job link in depth:
gaps, CV changes and projects to close them. You apply yourself.

## What's new

**Works with an Anthropic or an OpenAI key**
- Put either `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` in `.env`. The app uses whichever one is set.
  If both are set it uses Anthropic, unless you add `LLM_PROVIDER=openai`.
- Model names follow the provider: Claude Sonnet/Haiku for Anthropic, `gpt-5`/`gpt-5-mini` for OpenAI.
  Override them with `JOBBOT_PROFILE_MODEL` and `JOBBOT_SCORING_MODEL`.
- The sidebar shows which provider is active.

**More countries and sources**
- New search locations: Austria, Ireland, Finland, Estonia, Lithuania, Luxembourg, Poland,
  Australia, Norway and Denmark (plus their main cities). They don't have geo-fit ratings yet.
- **JobTech**: Sweden's official public job ads (Platsbanken). No key needed.
- **More company career feeds**: Personio, Workable, Teamtailor and Recruitee, detected
  automatically when you paste a careers URL.
- **Remote boards**: Himalayas, Jobicy and Remotive. They run when "Remote" is one of your
  locations, and jobs that aren't open to India, Europe or your target countries are dropped.
- **EURES**, the EU/EEA job mobility portal. It's unofficial and slow (10 s between requests, as the
  site's `robots.txt` asks), so it's off until you tick it.
- New sources send at most one request per second to each site.

**English postings only**
- A toggle on Find jobs (on by default) drops postings that aren't written in English *before* they're
  stored. Turning it on also clears non-English jobs already stored; saved and applied jobs are kept.
- Language is guessed locally, with no AI call. Bilingual postings that include a full English version
  count as English. Postings whose language can't be guessed are kept.

**Applications and housekeeping**
- The Applications tab is split into **Active** and **Withdrawn**, so withdrawn jobs stay out of the way.
- Postings older than 30 days are archived: text and scores are dropped, and a small record is kept so
  a later search can't add them again. Saved and applied jobs are never archived (`JOBBOT_MAX_AGE_DAYS`).
- The sidebar shows **Active jobs** instead of the raw row count.
- **Your recent applications steer scoring.** Jobs you applied to in the last 2 search runs are shown to
  the AI scorer as examples of what you go for, which can lift a similar job's role score a little
  (`JOBBOT_APPLIED_SIGNAL_ROUNDS`, 0 turns it off). Quick fit score uses them too.

**Search progress**
- Searching and scoring show a progress bar with a percentage. The step-by-step log is folded under
  "Show progress", with the summary and any warnings below the bar.

Tests: 87 offline tests, up from 55.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # add your keys
pytest -q                   # 87 offline tests, no keys needed
streamlit run app.py
```

Upgrading from an earlier version? Replace the files. Your `data/jobbot.db` upgrades itself on start.
Restart Streamlit after updating (Ctrl+C, then `streamlit run app.py` again): a browser refresh keeps
the old code loaded.

## Tabs

1. **Profile**: upload your CV (redacted before the AI sees it), tick roles, and set filters and extra sources.
2. **Where**: weight your geo rules, see recommended countries, multi-select countries and cities, and override ratings.
3. **Find jobs**: pick sources, choose whether to keep English postings only, and run. A progress bar shows how far along it is.
4. **Shortlist**: jobs ranked by AI fit (with role, skills and seniority sub-scores), filtered by a minimum AI fit (default 60), with geo fit as a note. Save, Applied, Hide and Deep review.
5. **Check a job / JD**: paste a link and/or the JD text plus company. **Quick fit score** (cheap, seconds) or **Full review** (gaps, CV changes, projects). Pasted LinkedIn jobs merge with the same job from alert emails.
6. **Applications**: your tracker, in two parts: **Active** and **Withdrawn**. For every job you mark applied it
   freezes the scores, the JD as it read that day, and the CV version you were using. You can then log stages
   (applied → callback → interview → offer / rejected / no response / withdrawn) with notes and dates, set
   follow-up reminders (shown in the sidebar when due), and search by company when someone calls back.
   Exports to Excel (JDs included) and downloads a full backup.

## How jobs are scored

**1. Keyword prefilter (local, free).** Each new job gets a quick score from how many words of
your target role titles appear in its title (55%) and how many of your skills and domains appear
in the posting (45%). A job is dropped if it contains one of your exclude keywords, or if its
title matches no role word and fewer than 2 skills appear. Jobs from alert emails have no
description yet, so they're judged on the title alone and get the benefit of the doubt.
Dropped jobs aren't checked again until you change your profile.

**2. AI scoring (Claude or OpenAI, in batches of 5).** The highest prefilter scores go to the AI, up to the
"Max jobs to AI-score this run" slider on Find jobs (default 40). It gets your derived profile, not
your CV, and gives three sub-scores from 0 to 100:

- **Role**: is this the kind of work you're targeting and credible for? It's judged against your
  target roles, not your past industry.
- **Skills**: how well you match the must-have requirements (nice-to-haves don't count).
- **Seniority**: too junior and too senior both score low.

**AI fit** ≈ 0.45 × role + 0.40 × skills + 0.15 × seniority, marked down for hard blockers such as
"native German required" or a security clearance. The verdict is **strong** (75+), **possible**
(50 to 74) or **weak** (under 50), with up to 3 reasons and 3 gaps. Location is left out of this
score on purpose.

If you applied to jobs in your last 2 search runs, the AI sees them as examples of what you go for.
They can raise a similar job's role score by up to about 10 points. They never raise skills or
seniority, and a job isn't marked down for being unlike them.

**3. Ranking.** The Shortlist is sorted by AI fit. The **Overall** score shown on each job is the
AI fit; geo fit doesn't change it.

### Geo fit

Computed locally from three rules: **driving test in English**, **visa simplicity**,
and **car/bike ownership**. Each country is rated good (1.0), mixed (0.5) or poor (0),
weighted by your sliders on the Where tab. A remote job with no country counts as a full geo fit.

Geo fit is a **note for your decision only**. It's shown next to each job but doesn't change the
ranking or hide anything. It is used for **recommended countries** on the Where tab:
60% geo fit plus 40% how strong the country's job market is in your domains.

Ratings were researched in Nov 2026 (see `jobbot/geo.py`, where unverified notes are
marked). Override any rating you know better, for example if you already hold an EU licence.
The newly added countries are searchable but not rated yet, so jobs there show no geo fit.
Rules change: confirm with official sources before deciding.

## Sources

| Source | Covers | Key |
|---|---|---|
| JSearch v2 (`/search-v2`) | Google for Jobs: LinkedIn, Naukri, Indeed, company sites, any country | app.openwebninja.com (free tier) |
| Adzuna | 19 countries incl. IN, UK, DE, NL, ES, IT. Optional, overlaps with JSearch. Calls are counted per month and stop at `ADZUNA_MONTHLY_LIMIT` (default 25); the app shows a warning when they're used up | Free (small quota) |
| Arbeitnow | Germany/EU + UK, visa-sponsored roles only | None |
| Bundesagentur für Arbeit | Germany's federal job board (title-only results) | None |
| JobTech | Sweden's public job ads (Platsbanken), official API | None |
| Career pages | Paste any company careers URL. Lever, Greenhouse, Ashby, SmartRecruiters, Personio, Workable, Teamtailor and Recruitee are read through their public feeds, and Workday through the JSON its own page uses (unofficial). Anything else goes to the page watcher. Woven by Toyota (Lever) is preloaded | None |
| Remote boards | Himalayas, Jobicy, Remotive (Remotive lists jobs with a 24 h delay). Only run when "Remote" is in your locations | None |
| EURES (unofficial, off by default) | EU/EEA job mobility portal. Takes the English version of a posting when there is one. Slow: 10 s between requests | None |
| Niche board watcher | Motorsport Jobs (3 pages), TokyoDev, Japan Dev, Wantedly, Relocate.me, or any listing URL | None |
| Email alerts | LinkedIn, Naukri, plus niche-board alerts you subscribe to | Gmail app password |

Sources skip countries they don't cover without making any requests.

**About EURES:** it has no public API. JobBot uses the search endpoint the EURES site itself calls,
which can change without notice. Expect few results for Germany, where most postings are German-only.
Ireland, the Nordics, the Netherlands and the Baltics are likely to return more English postings.

**About the niche board watcher:** these sites have no API. The watcher reads
the job data they embed for Google, respects `robots.txt`, waits a second
between pages, and never re-fetches a job it has already stored. Check each
site's terms before turning it on. The most reliable route is usually
subscribing to the board's email alerts and letting the email source read them.
Presets are starting points; if one returns nothing, paste the board's search
URL for your role.

## Settings

All settings live in `.env` (see `.env.example`). Besides the API keys:

| Setting | Default | What it does |
|---|---|---|
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | (none) | AI scoring key. Set either one |
| `LLM_PROVIDER` | (blank) | `anthropic` or `openai`. Blank picks whichever key is set, Anthropic if both |
| `JOBBOT_PROFILE_MODEL` | `claude-sonnet-5-5` / `gpt-5` | Model for CV analysis and full reviews. A name for the other provider is ignored |
| `JOBBOT_SCORING_MODEL` | `claude-haiku-5-5` / `gpt-5-mini` | Model for bulk scoring |
| `JOBBOT_DB` | `data/jobbot.db` | Where the database file lives |
| `JOBBOT_MAX_AGE_DAYS` | 30 | Archive postings older than this. Saved and applied jobs are never archived |
| `JOBBOT_APPLIED_SIGNAL_ROUNDS` | 2 | How many search runs your recent applications steer scoring for. 0 turns it off |
| `ADZUNA_MONTHLY_LIMIT` | 25 | Monthly cap on Adzuna calls |

## Where your data lives

Everything is in one local SQLite file, `data/jobbot.db` (set `JOBBOT_DB` in `.env` to move it).

- **Backups:** use the buttons at the bottom of the Applications tab: Excel for reading, `.db` for a full restore.
  To restore, close the app and replace the file.
- **Automatic off-machine copy:** point `JOBBOT_DB` at a folder synced by Google Drive or OneDrive, for example
  `JOBBOT_DB=C:/Users/you/Google Drive/JobBot/jobbot.db`. Only run the app on one computer at a time,
  because sync tools can corrupt a database that two machines write to at once.

## Privacy

- The raw CV is never written to disk. Only the **redacted** text goes to the AI, and the app shows you a preview.
- You can choose to keep the redacted CV locally so link reviews can suggest CV edits. Untick to delete it.
- Bulk scoring sends only the derived profile (skills, summary, roles), not the CV. When application
  steering is on, it also sends short excerpts of jobs you recently applied to.
- Keys live in `.env` (git-ignored), never in the database.

## Known gaps

- Finland and Australia have no dedicated source yet; they're covered only through JSearch and email alerts.
- English postings that still *require* a local language (for example "fluent German") pass the
  English-only filter.
- Wantedly, Workday and Recruitee parsing haven't been checked against live postings.

## Layout

```
app.py                  Streamlit UI (6 tabs)
jobbot/
  geo.py                country catalog, location parsing, geo fit, recommendations
  lang.py               local English / other language guess
  evaluate.py           job-link reader + in-depth review
  pii.py, cv.py         redaction, CV text extraction
  profile.py            redacted CV -> profile + suggested roles
  ranking.py            keyword prefilter + batched AI scoring with sub-scores
  pipeline.py           fetch -> dedupe -> language filter -> prefilter -> score
  db.py                 SQLite with auto-migration, archiving
  quota.py, export.py   monthly call counters, Excel export
  sources/              jsearch, adzuna, arbeitnow, bundesagentur, jobtech, boards, ats,
                        remote_boards, eures, pagewatch (+ jsonld), email_alerts
tests/                  offline tests: sample payloads, fake HTTP, fake LLM
```
