"""Offline tests: no network, LLM mocked. Run: pytest -q"""
from __future__ import annotations

import json

import pytest

from jobbot.db import DB
from jobbot.llm import parse_json
from jobbot.models import Job, Profile, TargetRole
from jobbot.pii import name_variants, redact
from jobbot.ranking import LLMScorer, prefilter
from jobbot.sources.adzuna import AdzunaSource
from jobbot.sources.base import SearchQuery, html_to_text
from jobbot.sources.boards import GreenhouseSource, LeverSource, _matches
from jobbot.sources.email_alerts import parse_alert_html
from jobbot.sources.jsearch import JSearchSource

CV = """Ravi Kumar Sharma
Email: ravi.sharma@example.com | Phone: +91 98450 12345 | linkedin.com/in/ravisharma
Address: 12, 4th Cross, Indiranagar, Bengaluru 560038
DOB: 14 March 1994
PAN: ABCDE1234F
Experience
Bosch, Italy (2018-2022): calibration engineer, Python, CAN, MATLAB.
MiQ, Bengaluru (2023-2024): data scientist, Spark, Scala, SQL. Call office (080) 2345 6789.
"""


# ------------------------------------------------------------------ PII
def test_redact_removes_identifiers_keeps_content():
    r = redact(CV, name_variants("Ravi Kumar Sharma"))
    t = r.text
    for leaked in ["ravi.sharma@example.com", "98450", "linkedin.com/in", "560038",
                   "ABCDE1234F", "1994", "Indiranagar", "Ravi", "Sharma", "2345 6789"]:
        assert leaked not in t, leaked
    # Work history and date ranges must survive
    for kept in ["Bosch", "2018-2022", "Python", "Spark", "Scala", "calibration engineer"]:
        assert kept in t, kept
    assert r.counts["EMAIL"] == 1 and r.counts["PAN"] == 1 and r.counts["PHONE"] >= 2


def test_name_variants_skips_initials():
    assert name_variants("Bharath K. Rao") == ["Bharath K. Rao", "Bharath", "Rao"]


# ------------------------------------------------------------------ sources
JSEARCH_ITEM = {
    "job_id": "abc123", "job_title": "Data Scientist - Automotive", "employer_name": "Tata Elxsi",
    "job_publisher": "LinkedIn", "job_employment_type": "FULLTIME",
    "job_apply_link": "https://www.linkedin.com/jobs/view/123", "job_description": "Python, CAN, ML",
    "job_is_remote": False, "job_posted_at_datetime_utc": "2026-11-10T00:00:00.000Z",
    "job_city": "Bengaluru", "job_state": "Karnataka", "job_country": "IN",
}


def test_jsearch_parse():
    j = JSearchSource.parse(JSEARCH_ITEM)
    assert j.id == "jsearch:abc123" and j.publisher == "LinkedIn"
    assert j.location == "Bengaluru, Karnataka, IN" and j.url.endswith("/123")


class FakeResp:
    def __init__(self, payload, status_code=200, headers=None, text=""):
        self.payload, self.status_code, self.headers, self.text = payload, status_code, headers or {}, text

    def json(self):
        return self.payload

    def raise_for_status(self):
        pass


class FakeSession:
    def __init__(self, payload):
        self.payload, self.calls, self.headers = payload, [], {}

    def get(self, url, **kw):
        self.calls.append((url, kw))
        return FakeResp(self.payload)


def test_jsearch_search_sets_contract_filter_for_consulting():
    s = FakeSession({"data": [JSEARCH_ITEM]})
    src = JSearchSource("KEY", session=s)
    from jobbot.geo import parse_location
    q = SearchQuery.for_place("ML consultant", parse_location("Munich, Germany"), track="consulting",
                              max_results=10, days=7)
    jobs = src.search(q)
    url, kw = s.calls[0]
    assert url == "https://api.openwebninja.com/jsearch/search-v2"
    assert kw["params"]["query"] == "ML consultant contract in Munich, Germany"
    assert kw["params"]["country"] == "de" and kw["params"]["date_posted"] == "week"
    assert "employment_types" not in kw["params"]
    assert kw["headers"] == {"x-api-key": "KEY"}
    assert jobs == []  # the only result is FULLTIME, filtered out for a consulting search


def test_jsearch_v2_cursor_pagination_and_rapidapi_headers():
    pages = [{"data": [JSEARCH_ITEM], "cursor": "c2"},
             {"data": {"jobs": [{**JSEARCH_ITEM, "job_id": "z9"}]}}]

    class Pager(FakeSession):
        def get(self, url, **kw):
            self.calls.append((url, dict(kw["params"]), kw["headers"]))
            return FakeResp(pages[len(self.calls) - 1])

    s = Pager(None)
    src = JSearchSource("KEY", provider="rapidapi", session=s)
    jobs = src.search(SearchQuery("data scientist", max_results=30))
    assert [j.source_id for j in jobs] == ["abc123", "z9"]
    assert "cursor" not in s.calls[0][1] and s.calls[1][1]["cursor"] == "c2"
    assert s.calls[0][0] == "https://jsearch.p.rapidapi.com/search-v2"
    assert s.calls[0][2]["X-RapidAPI-Key"] == "KEY"


def test_adzuna_parse():
    j = AdzunaSource.parse({
        "id": 99, "title": "<strong>ADAS</strong> Engineer", "company": {"display_name": "Bosch"},
        "location": {"display_name": "Bangalore, Karnataka"}, "redirect_url": "https://adzuna/x",
        "description": "Work on &amp; ADAS", "created": "2026-11-01T00:00:00Z", "contract_type": "permanent",
    })
    assert j.title == "ADAS Engineer" and j.company == "Bosch" and "& ADAS" in j.description


def test_greenhouse_parse_and_match():
    d = {"id": 7, "title": "Senior Data Scientist, Battery Analytics", "location": {"name": "Bangalore, India"},
         "absolute_url": "https://boards.greenhouse.io/x/jobs/7", "updated_at": "2026-11-12T10:00:00-05:00",
         "content": "&lt;p&gt;Build &lt;b&gt;battery&lt;/b&gt; models in Python&lt;/p&gt;", "company_name": "Ather"}
    j = GreenhouseSource.parse(d, "ather")
    assert j.company == "Ather" and "battery models in Python" in j.description
    assert _matches(j, SearchQuery("battery data scientist"))
    assert not _matches(j, SearchQuery("frontend developer"))


def test_lever_parse():
    j = LeverSource.parse({
        "id": "u1", "text": "Analytics Consultant", "categories": {"location": "Remote", "commitment": "Contract"},
        "hostedUrl": "https://jobs.lever.co/x/u1", "createdAt": 1762000000000, "descriptionPlain": "SQL, dbt",
        "lists": [{"text": "Requirements", "content": "<li>5 yrs</li>"}],
    }, "acme")
    assert j.employment_type == "Contract" and "5 yrs" in j.description and j.posted_at.startswith("2025")


def test_email_alert_parsing():
    html = """
    <a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trk=eml"><img src="logo"></a>
    <a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trk=eml">Lead Data Engineer</a>
    <a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trk=eml">Mercedes-Benz R&amp;D India</a>
    <a href="https://www.naukri.com/job-listings-ml-engineer-acme-bengaluru-5-to-8-years-171125001234?src=alert">ML Engineer</a>
    <a href="https://www.linkedin.com/jobs/search">See all jobs</a>
    """
    jobs = {j.publisher: j for j in parse_alert_html(html)}
    li = jobs["LinkedIn"]
    assert li.title == "Lead Data Engineer" and li.company == "Mercedes-Benz R&D India"
    assert li.url == "https://www.linkedin.com/jobs/view/4012345678/"
    assert jobs["Naukri"].title == "ML Engineer"


def test_html_to_text():
    assert html_to_text("<ul><li>A</li><li>B</li></ul>") == "- A\n- B"


# ------------------------------------------------------------------ ranking
def make_profile() -> Profile:
    return Profile(
        headline="Automotive data scientist", skills=["Python", "Spark", "CAN", "MATLAB", "SQL"],
        domains=["automotive", "ADAS"], summary="x",
        suggested_roles=[TargetRole("Automotive Data Scientist", "automotive data scientist", "fulltime", selected=True),
                         TargetRole("AI Consultant", "AI consultant automotive", "consulting", selected=True)],
        exclude_keywords=["internship"],
    )


def test_prefilter():
    p = make_profile()
    good = {"title": "Data Scientist, Automotive", "description": "Python Spark SQL CAN ADAS automotive"}
    off = {"title": "Retail Store Manager", "description": "sales targets"}
    excluded = {"title": "Data Scientist Internship", "description": "Python automotive"}
    alert_only = {"title": "Automotive Data Scientist", "description": ""}
    assert prefilter(good, p) > 0.6
    assert prefilter(off, p) == 0.0
    assert prefilter(excluded, p) == 0.0
    assert prefilter(alert_only, p) > 0.3


class FakeLLM:
    def __init__(self):
        self.calls = []

    def complete_json(self, model, system, user, max_tokens=0):
        self.calls.append(user)
        jobs = json.loads(user.split("JOBS:\n", 1)[1])
        return [{"id": j["id"], "score": 80 if "Automotive" in j["title"] else 30,
                 "reasons": ["r1", "r2", "r3", "r4"], "gaps": ["g"], "track": "fulltime"} for j in jobs]


def test_llm_scorer_batches_and_clamps():
    llm = FakeLLM()
    jobs = [{"id": f"j{i}", "title": "Automotive DS" if i % 2 else "Other", "description": "x"} for i in range(7)]
    scores = LLMScorer(llm, "m", batch_size=5).score(jobs, make_profile())
    assert len(llm.calls) == 2 and len(scores) == 7
    assert scores[1].verdict == "strong" and scores[0].verdict == "weak"
    assert len(scores[1].reasons) == 3
    # The CV text itself never goes to the scorer, only the derived profile
    assert "ravi" not in llm.calls[0].lower()


def test_parse_json_tolerates_fences():
    assert parse_json('Here:\n```json\n[{"a":1}]\n```') == [{"a": 1}]
    assert parse_json('sure {"a": 2} done') == {"a": 2}


# ------------------------------------------------------------------ db + pipeline
def test_db_dedupe_score_status_roundtrip():
    db = DB(":memory:")
    a = Job("jsearch", "1", "Data Scientist", "Bosch", "Bengaluru, KA", description="short")
    b = Job("adzuna", "9", "Data  Scientist", "BOSCH", "Bengaluru", description="a much longer description")
    assert db.upsert_jobs([a, b], track="fulltime") == 1
    row = db.conn.execute("SELECT description FROM jobs").fetchone()
    assert row[0] == "a much longer description"

    p = make_profile()
    db.save_profile(p)
    assert db.load_profile().selected_roles[0].title == "Automotive Data Scientist"

    from jobbot.models import Score
    fp = p.fingerprint()
    assert len(db.jobs_needing_score(fp)) == 1
    db.save_score(Score(a.id, 82, "strong", ["fit"], ["gap"], "fulltime", "m"), fp)
    assert db.jobs_needing_score(fp) == []
    assert db.shortlist(fp, 60)[0]["reasons"] == ["fit"]
    db.set_status(a.id, "applied", "sent CV")
    assert db.shortlist(fp, 60) == []
    assert db.shortlist(fp, 60, ("applied",))[0]["notes"] == "sent CV"


def test_score_jobs_pipeline(monkeypatch):
    from jobbot import pipeline
    from jobbot.config import Config

    db = DB(":memory:")
    p = make_profile()
    db.upsert_jobs([
        Job("x", "1", "Automotive Data Scientist", "A", description="Python Spark automotive"),
        Job("x", "2", "Store Manager", "B", description="retail"),
    ])
    fake = FakeLLM()
    monkeypatch.setattr(pipeline, "LLM", lambda *a, **k: fake)
    rep = pipeline.score_jobs(Config(anthropic_api_key="k"), db, p, top_n=10)
    assert rep.dropped == 1 and rep.scored == 1
    top = db.shortlist(p.fingerprint(), 0)
    assert [r["title"] for r in top] == ["Automotive Data Scientist"]


def test_profile_fingerprint_changes_with_roles():
    p = make_profile()
    fp1 = p.fingerprint()
    p.suggested_roles[1].selected = False
    assert p.fingerprint() != fp1


# ------------------------------------------------------------------ v0.2: geo
from jobbot import geo


def test_infer_country_and_parse_location():
    assert geo.infer_country("Brackley, England, UK") == "gb"
    assert geo.infer_country("Bengaluru, Karnataka, IN") == "in"
    assert geo.infer_country("Maranello, Emilia-Romagna, Italy") == "it"
    assert geo.infer_country("Rio de Janeiro") is None          # 'de' is not Germany
    p = geo.parse_location("Germany (anywhere)")
    assert (p.city, p.country) == ("", "de")
    assert geo.parse_location("Munich, Germany").city == "Munich"
    assert geo.parse_location("Remote").remote


def test_geo_fit_weights_and_overrides():
    # Italy: dl poor, visa mixed, vehicle good -> (0 + .5 + 1)/3
    assert geo.geo_fit("it") == 0.5
    # If only the driving test matters, Italy drops to 0 and Germany stays 1
    w = {"dl": 1, "visa": 0, "vehicle": 0}
    assert geo.geo_fit("it", w) == 0.0 and geo.geo_fit("de", w) == 1.0
    # User override: "I already hold an Italian licence"
    assert geo.geo_fit("it", w, {"it": {"dl": "good"}}) == 1.0
    assert geo.geo_fit(None) is None and geo.geo_fit(None, remote=True) == 1.0
    # Geo fit is a note only: it never changes the ranking score.
    assert geo.overall(80, 0.5, 0.2) == 80 and geo.overall(80, None) == 80 and geo.overall(80, 0.0) == 80


def test_recommend_prefers_motorsport_hubs_for_motorsport_profile():
    recs = geo.recommend(["motorsport", "automotive"], ["Python"])
    names = [r.country.code for r in recs]
    assert names.index("gb") < names.index("nl")
    assert "in" not in names


def test_job_geo_uses_country_or_location():
    assert geo.job_geo({"country": "jp", "location": ""})[1] == "jp"
    assert geo.job_geo({"country": "", "location": "Gothenburg, Sweden"})[1] == "se"
    assert geo.job_geo({"country": "", "location": "Remote", "remote": 1})[0] == 1.0


# ------------------------------------------------------------------ v0.2: sources
from jobbot.sources.adzuna import AdzunaSource as _Adz
from jobbot.sources.arbeitnow import ArbeitnowSource
from jobbot.sources.bundesagentur import BundesagenturSource
from jobbot.sources.jsonld import find_postings, posting_to_job
from jobbot.sources.pagewatch import PageWatchSource, candidate_links


def test_adzuna_skips_unsupported_country():
    s = FakeSession({"results": []})
    src = _Adz("id", "key", session=s)
    assert src.search(SearchQuery.for_place("x", geo.parse_location("Japan (anywhere)"))) == []
    assert s.calls == []
    src.search(SearchQuery.for_place("x", geo.parse_location("Munich, Germany")))
    assert "/jobs/de/search/1" in s.calls[0][0] and s.calls[0][1]["params"]["where"] == "Munich"


def test_arbeitnow_parse_and_local_filter():
    payload = {"data": [
        {"slug": "a1", "company_name": "Porsche Digital", "title": "Senior Data Scientist (Vehicle Data)",
         "description": "<p>Python, Spark</p>", "remote": False, "url": "https://www.arbeitnow.com/jobs/a1",
         "tags": [], "job_types": ["full time"], "location": "Stuttgart", "created_at": int(__import__("time").time()) - 86400},
        {"slug": "a2", "company_name": "X", "title": "Sales Manager", "description": "sales", "remote": False,
         "url": "u2", "tags": [], "job_types": [], "location": "Berlin", "created_at": int(__import__("time").time()) - 86400},
    ], "links": {"next": None}}
    s = FakeSession(payload)
    src = ArbeitnowSource(session=s)
    jobs = src.search(SearchQuery.for_place("data scientist", geo.parse_location("Germany (anywhere)")))
    assert [j.title for j in jobs] == ["Senior Data Scientist (Vehicle Data)"]
    assert jobs[0].country == "de"
    assert s.calls[0][1]["params"]["visa_sponsorship"] == "true"


def test_bundesagentur_only_germany():
    payload = {"stellenangebote": [{"refnr": "10000-1", "titel": "Data Engineer (m/w/d)", "arbeitgeber": "BMW",
                                    "arbeitsort": {"ort": "München", "region": "Bayern", "land": "Deutschland"},
                                    "aktuelleVeroeffentlichungsdatum": "2026-11-10"}]}
    s = FakeSession(payload)
    src = BundesagenturSource(session=s)
    assert src.search(SearchQuery.for_place("data engineer", geo.parse_location("Tokyo, Japan"))) == []
    jobs = src.search(SearchQuery.for_place("data engineer", geo.parse_location("Munich, Germany"),
                                            track="consulting"))
    assert jobs[0].company == "BMW" and jobs[0].country == "de" and "jobdetail/10000-1" in jobs[0].url
    assert s.calls[0][1]["headers"]["X-API-Key"] == "jobboerse-jobsuche"
    assert s.calls[0][1]["params"]["angebotsart"] == 2


JOB_PAGE = """<html><head><title>Data Engineer</title>
<script type="application/ld+json">
{"@context":"https://schema.org","@graph":[{"@type":"Organization","name":"x"},
 {"@type":"JobPosting","title":"Vehicle Performance Data Engineer","datePosted":"2026-11-01",
  "description":"&lt;p&gt;Telemetry pipelines in Python&lt;/p&gt;",
  "hiringOrganization":{"@type":"Organization","name":"Alpine F1 Team"},
  "jobLocation":{"@type":"Place","address":{"addressLocality":"Enstone","addressCountry":"GB"}},
  "employmentType":["FULL_TIME"],"identifier":{"@type":"PropertyValue","value":"AL-77"}}]}
</script></head><body>...</body></html>"""


def test_jsonld_posting():
    posts = find_postings(JOB_PAGE)
    assert len(posts) == 1
    j = posting_to_job(posts[0], "https://board/jobs/77", "watch:motorsportjobs")
    assert j.company == "Alpine F1 Team" and j.country == "gb" and "Telemetry pipelines" in j.description
    assert j.source_id == "AL-77" and j.employment_type == "FULL_TIME"


def test_candidate_links_filters_by_site_path_and_words():
    listing = """<a href="/en/jobs/12345-vehicle-performance-data-engineer">Vehicle Performance Data Engineer</a>
    <a href="/en/jobs/22222-race-mechanic">Race Mechanic</a>
    <a href="https://other.com/jobs/1">Data Engineer elsewhere</a>
    <a href="/en/login">Login</a><a href="/en/jobs">All jobs</a>"""
    links = candidate_links(listing, "https://www.motorsportjobs.com/en/jobs", {"data", "engineer"})
    assert links == ["https://www.motorsportjobs.com/en/jobs/12345-vehicle-performance-data-engineer"]


class RoutedSession(FakeSession):
    def __init__(self, routes):
        super().__init__(None)
        self.routes = routes

    def get(self, url, **kw):
        self.calls.append((url, kw))
        body = next((v for k, v in self.routes.items() if url.endswith(k)), "")
        r = FakeResp(None)
        r.text, r.status_code = body, 200
        return r


def test_pagewatch_end_to_end_respects_robots_and_known_urls():
    routes = {
        "/robots.txt": "User-agent: *\nDisallow: /en/jobs/99999",
        "/en/jobs": '<a href="/en/jobs/12345-data-engineer">Data Engineer</a>'
                    '<a href="/en/jobs/99999-data-engineer-hidden">Data Engineer hidden</a>'
                    '<a href="/en/jobs/55555-data-engineer-known">Data Engineer known</a>',
        "/en/jobs/12345-data-engineer": JOB_PAGE,
    }
    s = RoutedSession(routes)
    src = PageWatchSource("motorsportjobs", session=s, delay=0,
                          skip_url=lambda u: u.endswith("55555-data-engineer-known"))
    jobs = src.search(SearchQuery("data engineer"))
    fetched = [u for u, _ in s.calls]
    assert not any("99999" in u for u in fetched) and not any("55555" in u for u in fetched)
    assert [j.company for j in jobs] == ["Alpine F1 Team"]


# ------------------------------------------------------------------ v0.2: evaluate + memory
from jobbot.evaluate import FetchError, finish_review, job_from_text, parse_job_page


def test_parse_job_page_jsonld_and_fallback():
    j = parse_job_page(JOB_PAGE, "https://x/jobs/77")
    assert j.title == "Vehicle Performance Data Engineer"
    with pytest.raises(FetchError):
        parse_job_page("<html><title>Login</title><body>Sign in</body></html>", "https://x")
    long = "<html><title>Role</title><body>" + "<p>Requirement text here.</p>" * 40 + "</body></html>"
    assert "Requirement text" in parse_job_page(long, "https://x").description


def test_finish_review_adds_geo_and_overall():
    p = make_profile()
    p.geo_weights = {"dl": 1, "visa": 1, "vehicle": 1}
    job = job_from_text("Race Data Engineer\nPython telemetry...", location="Brackley, UK")
    rv = finish_review(job, {"fit_score": 80, "verdict": "strong", "title": "Race Data Engineer"}, p, "m")
    assert job.country == "gb" and rv.geo == round((1 + 0.5 + 1) / 3, 3)
    assert rv.overall == 80  # geo is reported (rv.geo) but doesn't change the score
    assert [d[0] for d in rv.geo_details][0] == "Driving test in English"


def test_applied_snapshot_survives_profile_change_and_migration(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    # Simulate a v0.1 database without the new columns
    con = sqlite3.connect(path)
    con.executescript("""CREATE TABLE jobs (id TEXT PRIMARY KEY, dedupe_key TEXT, source TEXT, title TEXT,
        company TEXT, location TEXT, url TEXT, description TEXT, posted_at TEXT, employment_type TEXT,
        publisher TEXT, remote INTEGER, track TEXT, query TEXT, first_seen TEXT);
        CREATE TABLE status (job_id TEXT PRIMARY KEY, status TEXT, notes TEXT, updated_at TEXT);""")
    con.close()
    db = DB(path)
    j = Job("x", "1", "Data Scientist", "Bosch", "Stuttgart", url="u", country="de")
    db.upsert_jobs([j])
    db.set_status(j.id, "applied", "sent", snapshot={"overall": 77, "fit": 80, "geo": 100})
    db.set_status(j.id, "applied", "followed up")          # later update keeps snapshot + date
    a = db.applications()[0]
    assert a["snapshot"]["overall"] == 77 and a["notes"] == "followed up" and a["applied_at"]
    db.save_evaluation(j.id, {"fit_score": 80}, "m")
    assert db.evaluations()[0]["result"]["fit_score"] == 80
    db.save_redacted_cv("[NAME] cv")
    assert db.load_redacted_cv() == "[NAME] cv"
    db.save_redacted_cv(None)
    assert db.load_redacted_cv() is None


def test_scorer_reads_subscores():
    class SubLLM(FakeLLM):
        def complete_json(self, model, system, user, max_tokens=0):
            jobs = json.loads(user.split("JOBS:\n", 1)[1])
            return [{"id": j["id"], "score": 70, "role": 90, "skills": 60, "seniority": 120} for j in jobs]
    s = LLMScorer(SubLLM(), "m").score([{"id": "a", "title": "t"}], make_profile())[0]
    assert (s.role, s.skills, s.seniority) == (90, 60, 100)


def test_old_profile_json_loads_with_new_defaults():
    old = '{"headline": "x", "locations": ["Bengaluru", "Remote"], "suggested_roles": []}'
    p = Profile.from_json(old)
    assert p.geo_share == 0.2 and p.watch_pages == [] and p.keep_redacted_cv


# ------------------------------------------------------------------ v0.3: quota + career pages
from datetime import date

from jobbot.quota import MonthlyQuota, QuotaExhausted
from jobbot.sources.ats import AshbySource, SmartRecruitersSource, WorkdaySource, detect, _workday_date


def test_monthly_quota_counts_and_resets_by_month():
    db = DB(":memory:")
    q = MonthlyQuota(db, "adzuna", 2, today=date(2026, 11, 23))
    q.spend(); q.spend()
    assert q.exhausted and q.remaining == 0 and q.resets_on == date(2026, 12, 1)
    with pytest.raises(QuotaExhausted):
        q.spend()
    assert MonthlyQuota(db, "adzuna", 2, today=date(2026, 12, 1)).used == 0
    assert MonthlyQuota(db, "adzuna", 2, today=date(2026, 12, 31)).resets_on == date(2027, 1, 1)


def test_adzuna_stops_at_quota_and_pipeline_reports_it(monkeypatch):
    from jobbot import pipeline
    from jobbot.config import Config

    db = DB(":memory:")
    cfg = Config(adzuna_app_id="i", adzuna_app_key="k", adzuna_monthly_limit=2, jsearch_api_key="")
    p = make_profile()
    p.locations = ["Munich, Germany", "Berlin, Germany"]
    p.career_pages = []
    calls = []

    def fake_get(self, url, **kw):
        calls.append(url)
        return FakeResp({"results": []})

    monkeypatch.setattr(_Adz, "_get", fake_get)
    rep = pipeline.fetch_jobs(cfg, db, p, enabled={"adzuna"})
    # 2 roles x 2 places = 4 searches, but only 2 calls allowed
    assert len(calls) == 2
    assert len(rep.notices) == 1 and "used up" in rep.notices[0]
    assert pipeline.adzuna_quota(cfg, db).exhausted


def test_detect_career_pages():
    assert detect("https://jobs.lever.co/woven-by-toyota").kind == "lever"
    assert detect("https://jobs.lever.co/woven-by-toyota").ident == "woven-by-toyota"
    assert detect("https://job-boards.greenhouse.io/rivian").ident == "rivian"
    assert detect("https://jobs.ashbyhq.com/wayve").kind == "ashby"
    assert detect("https://careers.smartrecruiters.com/BoschGroup").ident == "BoschGroup"
    assert detect("https://porsche.wd3.myworkdayjobs.com/en-US/Porsche_Careers").kind == "workday"
    assert detect("https://www.motorsportjobs.com/en/jobs").kind == "watch"


def test_ats_parsers():
    a = AshbySource.parse({"id": "1", "title": "ML Engineer", "location": "London, UK",
                           "jobUrl": "https://jobs.ashbyhq.com/wayve/1", "descriptionPlain": "Driving data",
                           "publishedAt": "2026-11-20T00:00:00Z", "isRemote": False}, "wayve")
    assert a.country == "gb" and a.description == "Driving data"
    s = SmartRecruitersSource.parse({"id": "77", "name": "Data Engineer", "company": {"name": "Bosch Group"},
                                     "location": {"city": "Stuttgart", "country": "de"},
                                     "releasedDate": "2026-11-20T00:00:00Z",
                                     "typeOfEmployment": {"label": "Full-time"}}, "BoschGroup")
    assert s.url.endswith("/BoschGroup/77") and s.country == "de" and s.company == "Bosch Group"
    w = WorkdaySource.parse({"title": "Vehicle Data Analyst", "externalPath": "/job/Stuttgart/Analyst_R1",
                             "locationsText": "Stuttgart, Germany", "postedOn": "Posted 3 Days Ago"},
                            "porsche.wd3.myworkdayjobs.com", "porsche", "Porsche_Careers")
    assert w.url == "https://porsche.wd3.myworkdayjobs.com/Porsche_Careers/job/Stuttgart/Analyst_R1"
    assert w.country == "de" and w.posted_at
    assert _workday_date("Posted 30+ Days Ago") and _workday_date("Posted Today")


def test_workday_search_posts_query():
    class PostSession(FakeSession):
        def post(self, url, json=None, **kw):
            self.calls.append((url, json))
            r = FakeResp({"jobPostings": [{"title": "Data Scientist Vehicle", "externalPath": "/job/x",
                                            "locationsText": "Munich, Germany", "postedOn": "Posted Today"}]})
            return r
    s = PostSession(None)
    src = WorkdaySource("https://bmw.wd3.myworkdayjobs.com/en-US/BMW_Careers", session=s)
    jobs = src.search(SearchQuery("data scientist"))
    assert s.calls[0][0] == "https://bmw.wd3.myworkdayjobs.com/wday/cxs/bmw/BMW_Careers/jobs"
    assert s.calls[0][1]["searchText"] == "data scientist" and len(jobs) == 1


def test_wantedly_pattern_and_japanese_link_text():
    html = ('<a href="/projects/2106491">サーバーサイドエンジニア募集</a>'
            '<a href="/projects/555">Marketing Intern</a>'
            '<a href="/companies/x">Company</a>')
    links = candidate_links(html, "https://www.wantedly.com/projects", {"data", "engineer"}, r"/projects/\d+")
    assert links == ["https://www.wantedly.com/projects/2106491"]


def test_pagewatch_reads_multiple_listing_pages():
    routes = {
        "/robots.txt": "",
        "/en/jobs": '<a href="/en/jobs/1-data-engineer">Data Engineer</a>',
        "/en/jobs?page=2": '<a href="/en/jobs/2-data-engineer-two">Data Engineer two</a>',
        "/en/jobs?page=3": "",
        "/en/jobs/1-data-engineer": JOB_PAGE,
        "/en/jobs/2-data-engineer-two": JOB_PAGE.replace("AL-77", "AL-78"),
    }

    class Exact(RoutedSession):
        def get(self, url, **kw):
            self.calls.append((url, kw))
            path = url.split("motorsportjobs.com", 1)[1]
            r = FakeResp(None)
            r.text, r.status_code = self.routes.get(path, ""), 200
            return r

    src = PageWatchSource("motorsportjobs", session=Exact(routes), delay=0)
    jobs = src.fetch_all({"data", "engineer"})
    assert sorted(j.source_id for j in jobs) == ["AL-77", "AL-78"]


def test_profile_defaults_include_woven_career_page():
    p = Profile.from_json('{"headline": "x"}')
    assert p.career_pages == ["https://jobs.lever.co/woven-by-toyota"]


# ------------------------------------------------------------------ v0.3: pasted JDs
from jobbot.evaluate import is_login_walled, normalize_job_url


def test_normalize_linkedin_urls():
    canon = "https://www.linkedin.com/jobs/view/4012345678/"
    for u in ["https://www.linkedin.com/jobs/view/4012345678/?trk=share",
              "https://www.linkedin.com/jobs/view/data-scientist-at-bosch-4012345678",
              "https://www.linkedin.com/jobs/search/?currentJobId=4012345678&keywords=data",
              "https://www.linkedin.com/comm/jobs/view/4012345678"]:
        assert normalize_job_url(u) == canon, u
    assert normalize_job_url("https://x.com/job/1") == "https://x.com/job/1"
    assert is_login_walled("https://www.linkedin.com/jobs/view/1") and not is_login_walled("https://jobs.lever.co/x")


def test_pasted_jd_merges_into_alert_job():
    from jobbot.sources.email_alerts import parse_alert_html
    db = DB(":memory:")
    alert = parse_alert_html('<a href="https://www.linkedin.com/comm/jobs/view/4012345678/?x=1">'
                             'Vehicle Data Scientist</a>')
    db.upsert_jobs(alert)
    pasted = job_from_text("Vehicle Data Scientist\nWe need Python, Spark and CAN data skills...",
                           url="https://www.linkedin.com/jobs/search/?currentJobId=4012345678",
                           company="Mercedes-Benz R&D India", location="Bengaluru, India")
    assert db.upsert_jobs([pasted]) == 0                       # same job, not a new row
    assert db.job_id_for(pasted) == alert[0].id
    row = db.get_job(alert[0].id)
    assert "Spark" in row["description"] and row["company"] == "Mercedes-Benz R&D India"
    assert row["location"] == "Bengaluru, India"


# ------------------------------------------------------------------ v0.4: application tracker
def _applied_db():
    db = DB(":memory:")
    j = Job("x", "1", "Vehicle Data Scientist", "Porsche", "Stuttgart, Germany", url="https://p/1",
            description="Original JD: Python, Spark, CAN.", country="de")
    db.upsert_jobs([j])
    return db, j


def test_apply_freezes_jd_and_cv_version():
    db, j = _applied_db()
    v1 = db.save_cv_version("[NAME] cv one", label="Data/AI CV Nov")
    db.set_status(j.id, "applied", snapshot={"overall": 81, "fit": 84, "geo": 100})
    # The posting text changes later and a new CV is analysed: the application keeps the originals
    db.conn.execute("UPDATE jobs SET description='Edited JD' WHERE id=?", (j.id,))
    db.save_cv_version("[NAME] cv two")
    a = db.applications()[0]
    assert a["jd"] == "Original JD: Python, Spark, CAN."
    assert a["cv_version"] == v1 and a["cv_label"] == "Data/AI CV Nov"
    assert a["stage"] == "applied" and a["stage_history"][0]["stage"] == "applied"
    assert db.cv_version(v1)["text"] == "[NAME] cv one"


def test_stages_follow_ups_and_cv_text_deletion():
    db, j = _applied_db()
    db.save_cv_version("[NAME] cv", keep_text=True)
    db.set_status(j.id, "applied")
    db.set_stage(j.id, "callback", "HR call with recruiter")
    db.set_stage(j.id, "interview", "Tech round 3 Dec")
    db.set_follow_up(j.id, "2026-11-20")
    a = db.applications()[0]
    assert a["stage"] == "interview" and [h["stage"] for h in a["stage_history"]] == ["applied", "callback", "interview"]
    assert db.follow_ups_due("2026-11-24")[0]["company"] == "Porsche"
    db.set_stage(j.id, "rejected")
    assert db.follow_ups_due("2026-11-24") == []
    with pytest.raises(ValueError):
        db.set_stage(j.id, "ghosting")
    db.delete_cv_texts()
    assert db.cv_versions()[0]["has_text"] == 0 and db.applications()[0]["cv_label"]


def test_same_cv_reanalysed_is_one_version():
    db = DB(":memory:")
    a = db.save_cv_version("[NAME] same")
    b = db.save_cv_version("[NAME] same", label="renamed")
    assert a == b and db.cv_version(a)["label"] == "renamed" and len(db.cv_versions()) == 1


def test_paste_jd_later_and_excel_export():
    import io
    import openpyxl
    from jobbot.export import to_xlsx
    db = DB(":memory:")
    j = Job("x", "2", "Race Engineer", "Team", "Brackley, UK", url="u2")   # no description
    db.upsert_jobs([j])
    db.set_status(j.id, "applied", "referral from a friend", snapshot={"overall": 70, "reasons": ["a"], "gaps": ["b"]})
    db.set_jd_snapshot(j.id, "Pasted later JD")
    apps = db.applications()
    assert apps[0]["jd"] == "Pasted later JD"
    wb = openpyxl.load_workbook(io.BytesIO(to_xlsx(apps)))
    ws = wb["Applications"]
    header = [c.value for c in ws[1]]
    row = dict(zip(header, [c.value for c in ws[2]]))
    assert row["Company"] == "Team" and row["JD (as applied)"] == "Pasted later JD" and row["Overall"] == 70
    assert row["Country"] == "United Kingdom" and row["Notes"] == "referral from a friend"


def test_backup_bytes_is_a_working_database(tmp_path):
    import sqlite3
    db, j = _applied_db()
    db.set_status(j.id, "applied")
    out = tmp_path / "b.db"
    out.write_bytes(db.backup_bytes())
    assert sqlite3.connect(out).execute("SELECT COUNT(*) FROM status").fetchone()[0] == 1
    assert DB(out).applications()[0]["company"] == "Porsche"


def test_fingerprint_ignores_locations_but_tracks_exclusions():
    p = make_profile()
    fp = p.fingerprint()
    p.locations = ["Austria", "Remote"]
    assert p.fingerprint() == fp  # adding a country must not throw scores away
    p.exclude_keywords = ["intern"]
    assert p.fingerprint() != fp  # the keyword filter changed, so rescoring is right


def test_old_postings_move_to_older_then_are_removed():
    from datetime import datetime, timedelta, timezone
    iso = lambda d: (datetime.now(timezone.utc) - timedelta(days=d)).isoformat()
    db = DB(":memory:")
    db.upsert_jobs([Job("x", "new", "Data Scientist", "A", posted_at=iso(2)),
                    Job("x", "old", "Data Scientist", "B", posted_at=iso(20)),
                    Job("x", "kept", "Data Scientist", "C", posted_at=iso(20))])
    ids = {{"A": "new", "B": "old", "C": "kept"}[r["company"]]: r["id"] for r in db.conn.execute("SELECT id, company FROM jobs")}
    db.set_status(ids["kept"], "saved")
    aged = lambda: {s: db.conn.execute("SELECT COALESCE(aged,0) FROM jobs WHERE id=?", (i,)).fetchone()[0]
                    for s, i in ids.items()}
    assert db.age_jobs(14) == (1, 0) and aged() == {"new": 0, "old": 1, "kept": 0}
    assert db.age_jobs(14) == (0, 1) and aged() == {"new": 0, "old": 2, "kept": 0}
    assert ids["old"] not in {r["id"] for r in db.jobs_needing_score("fp")}


def test_opening_a_posting_tracks_it_in_progress_until_confirmed():
    db = DB(":memory:")
    db.upsert_jobs([Job("x", "1", "Data Scientist", "Bosch", url="u")])
    jid = db.conn.execute("SELECT id FROM jobs").fetchone()[0]
    db.set_status(jid, "applied", stage="in progress")
    a = db.applications()[0]
    assert a["stage"] == "in progress" and not a["applied_at"]
    db.set_stage(jid, "applied")
    a = db.applications()[0]
    assert a["stage"] == "applied" and a["applied_at"]
    db.set_stage(jid, "interview")
    db.set_status(jid, "applied", stage="in progress")  # opening it again later
    assert db.applications()[0]["stage"] == "interview"  # never resets real progress


def test_clearing_backlog_keeps_saved_jobs_and_survives_refetch():
    db = DB(":memory:")
    jobs = [Job("x", "1", "Data Scientist", "A", country="in"), Job("x", "2", "Data Scientist", "B", country="in")]
    db.upsert_jobs(jobs)
    ids = [r["id"] for r in db.conn.execute("SELECT id FROM jobs ORDER BY company")]
    db.set_status(ids[1], "saved")
    assert db.remove_jobs(ids) == 1  # the saved one is protected
    assert [r["id"] for r in db.jobs_needing_score("fp")] == [ids[1]]
    assert db.upsert_jobs(jobs) == 0  # a later search doesn't bring the cleared job back
    assert len(db.jobs_needing_score("fp")) == 1


def _quota_headers(remaining, limit=200):
    return {"X-RateLimit-Requests-Limit": str(limit), "X-RateLimit-Requests-Remaining": str(remaining),
            "X-RateLimit-Requests-Reset": "86400"}


class ScriptedSession:
    """Returns the given responses in order and counts calls."""
    def __init__(self, responses):
        self.responses, self.calls, self.headers = list(responses), 0, {}

    def get(self, url, **kw):
        self.calls += 1
        return self.responses.pop(0)


def test_jsearch_monthly_quota_stops_cleanly_and_is_remembered():
    from jobbot.quota import QuotaExhausted, ReportedQuota
    db = DB(":memory:")
    quota = ReportedQuota(db, "jsearch")
    page = {"data": {"jobs": [{"job_id": "a", "job_title": "Data Scientist"}], "cursor": "next"}}
    sess = ScriptedSession([
        FakeResp(page, headers=_quota_headers(1)),
        FakeResp({}, 429, _quota_headers(0), '{"message":"You have exceeded the MONTHLY quota"}'),
    ])
    src = JSearchSource("k", "rapidapi", quota=quota, session=sess)
    jobs = src.search(SearchQuery("data scientist", country="de"))
    assert [j.source_id for j in jobs] == ["a"]  # the page fetched before the 429 is kept
    assert quota.exhausted and quota.limit == 200 and src.exhausted_msg
    with pytest.raises(QuotaExhausted):  # a fresh source (next run) doesn't even call the API
        JSearchSource("k", "rapidapi", quota=quota, session=sess).search(SearchQuery("x", country="de"))
    assert sess.calls == 2


def test_jsearch_retries_a_short_rate_limit(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    ok = {"data": {"jobs": [{"job_id": "b", "job_title": "Data Engineer"}]}}
    sess = ScriptedSession([FakeResp({}, 429, {**_quota_headers(150), "Retry-After": "1"}, "Too many requests"),
                            FakeResp(ok, headers=_quota_headers(149))])
    jobs = JSearchSource("k", "rapidapi", quota=None, session=sess).search(SearchQuery("x", country="de"))
    assert [j.source_id for j in jobs] == ["b"] and sess.calls == 2


def test_jobs_past_max_age_are_archived_but_not_readded():
    from datetime import datetime, timedelta, timezone
    from jobbot.models import Score
    iso = lambda d: (datetime.now(timezone.utc) - timedelta(days=d)).isoformat()
    db = DB(":memory:")
    old = Job("x", "old", "Data Scientist", "A", posted_at=iso(40), description="long text")
    db.upsert_jobs([old, Job("x", "applied", "Data Scientist", "B", posted_at=iso(40)),
                    Job("x", "fresh", "Data Scientist", "C", posted_at=iso(5))])
    db.save_score(Score(old.id, 80, "strong"), "fp")
    db.set_status("x:applied", "applied")
    assert db.counts()["active"] == 3
    assert db.archive_old_jobs(30) == 1
    row = db.get_job(old.id)
    assert row["aged"] == 3 and row["description"] == ""
    assert db.shortlist("fp") == [] and old.id not in {r["id"] for r in db.jobs_needing_score("fp")}
    assert db.counts()["active"] == 2 and db.counts()["archived"] == 1
    assert db.upsert_jobs([old]) == 0 and db.get_job(old.id)["description"] == ""  # not revived
    assert db.archive_old_jobs(30) == 0  # applied one is never archived


def test_applications_steer_scoring_for_two_rounds_only():
    db = DB(":memory:")
    db.upsert_jobs([Job("x", str(i), f"Role {i}", "Co", description=f"JD {i}") for i in range(3)])
    db.set_status("x:0", "applied", snapshot={"reasons": ["fits"]})
    db.set_status("x:1", "applied", stage="in progress")      # opened only: not a signal
    db.set_status("x:2", "applied")
    db.set_stage("x:2", "withdrawn")                           # decided against: not a signal
    db.conn.execute("UPDATE status SET applied_at='2026-11-10T12:00:00+00:00' WHERE applied_at IS NOT NULL")
    rounds = ["2026-11-0%dT09:00:00+00:00" % d for d in (1, 5)]  # two searches before applying
    titles = lambda: [a["title"] for a in db.applications_for_scoring(2)]
    for day, expected in ((11, ["Role 0"]), (12, ["Role 0"]), (13, [])):
        rounds.append(f"2026-11-{day}T09:00:00+00:00")       # 1st, 2nd, 3rd search after applying
        db._kv_set("search_rounds", json.dumps(rounds))
        assert titles() == expected, day
    db.record_search_round()
    assert len(json.loads(db._kv_get("search_rounds"))) == 6
    assert db.applications_for_scoring(0) == []
    db._kv_set("search_rounds", json.dumps(rounds[:4]))
    assert db.applications_for_scoring(2)[0]["why_it_fit"] == ["fits"]


def test_scorer_sends_recent_applications():
    llm = FakeLLM()
    LLMScorer(llm, "m").score([{"id": "j", "title": "T", "description": "x"}], make_profile(),
                              recent_apps=[{"title": "Applied Role", "company": "Co"}])
    assert "RECENT_APPLICATIONS" in llm.calls[0] and "Applied Role" in llm.calls[0]
    LLMScorer(llm, "m").score([{"id": "j", "title": "T", "description": "x"}], make_profile())
    assert "RECENT_APPLICATIONS" not in llm.calls[1]
