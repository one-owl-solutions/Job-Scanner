# JobBot v0.4

A small web app that reads your CV, suggests roles (full-time and consulting),
pulls listings from many sources across the countries you pick, and ranks them
by **AI fit** and **geo fit**. It can also review any single job link in depth:
gaps, CV changes and projects to close them. You apply yourself.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # add your keys
pytest -q                   # 46 offline tests, no keys needed
streamlit run app.py
```

Already ran v0.1? Just replace the files. Your `data/jobbot.db` upgrades itself on start.

## Tabs

1. **Profile**: upload your CV (redacted before the AI sees it), tick roles, and set filters and extra sources.
2. **Where**: weight your geo rules, see recommended countries, multi-select countries and cities, and override ratings.
3. **Find jobs**: pick sources and run.
4. **Shortlist**: Overall, AI fit (role, skills, seniority) and geo fit, with Save, Applied, Hide and Deep review.
5. **Check a job / JD**: paste a link and/or the JD text plus company. **Quick fit score** (cheap, seconds) or **Full review** (gaps, CV changes, projects). Pasted LinkedIn jobs merge with the same job from alert emails.
6. **Applications**: your tracker. For every job you mark applied it freezes the scores, the JD as it read
   that day, and the CV version you were using. You can then log stages (applied → callback → interview →
   offer / rejected / no response / withdrawn) with notes and dates, set follow-up reminders (shown in the
   sidebar when due), and search by company when someone calls back. Exports to Excel (JDs included) and
   downloads a full backup.

## Geo fit

Computed locally from three rules: **driving test in English**, **visa simplicity**,
and **car/bike ownership**. Each country is rated good, mixed or poor, weighted by your sliders.

`Overall = AI fit × (1 − share) + geo fit × share` (share defaults to 20%).

Ratings were researched in Nov 2026 (see `jobbot/geo.py`, where unverified notes are
marked). Override any rating you know better, for example if you already hold an EU licence.
Rules change: confirm with official sources before deciding.

## Sources

| Source | Covers | Key |
|---|---|---|
| JSearch v2 (`/search-v2`) | Google for Jobs: LinkedIn, Naukri, Indeed, company sites, any country | app.openwebninja.com (free tier) |
| Adzuna | 19 countries incl. IN, UK, DE, NL, ES, IT. Optional, overlaps with JSearch. Calls are counted per month and stop at `ADZUNA_MONTHLY_LIMIT` (default 25); the app shows a warning when they're used up | Free (small quota) |
| Arbeitnow | Germany/EU + UK, visa-sponsored roles only | None |
| Bundesagentur für Arbeit | Germany's federal job board (title-only results) | None |
| Career pages | Paste any company careers URL. Lever, Greenhouse, Ashby and SmartRecruiters are read through their public APIs, and Workday through the JSON its own page uses (unofficial). Anything else goes to the page watcher. Woven by Toyota (Lever) is preloaded | None |
| Niche board watcher | Motorsport Jobs (3 pages), TokyoDev, Japan Dev, Wantedly, Relocate.me, or any listing URL | None |
| Email alerts | LinkedIn, Naukri, plus niche-board alerts you subscribe to | Gmail app password |

**About the niche board watcher:** these sites have no API. The watcher reads
the job data they embed for Google, respects `robots.txt`, waits a second
between pages, and never re-fetches a job it has already stored. Check each
site's terms before turning it on. The most reliable route is usually
subscribing to the board's email alerts and letting the email source read them.
Presets are starting points; if one returns nothing, paste the board's search
URL for your role.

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
- Bulk scoring sends only the derived profile (skills, summary, roles), not the CV.
- Keys live in `.env` (git-ignored), never in the database.

## Layout

```
app.py                  Streamlit UI (6 tabs)
jobbot/
  geo.py                country catalog, location parsing, geo fit, recommendations
  evaluate.py           job-link reader + in-depth review
  pii.py, cv.py         redaction, CV text extraction
  profile.py            redacted CV -> profile + suggested roles
  ranking.py            keyword prefilter + batched AI scoring with sub-scores
  pipeline.py           fetch -> dedupe -> prefilter -> score
  db.py                 SQLite with auto-migration
  sources/              jsearch, adzuna, arbeitnow, bundesagentur, boards,
                        pagewatch (+ jsonld), email_alerts
tests/                  offline tests: sample payloads, fake HTTP, fake LLM
```
