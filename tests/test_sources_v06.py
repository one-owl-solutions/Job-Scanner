"""Offline tests for the v0.6 free sources and the English-only rule.

Samples mirror the field names seen in live responses on 30 Nov 2026; values are made up.
"""
from __future__ import annotations

import pytest

from jobbot.db import DB
from jobbot.geo import infer_country, location_options, parse_location
from jobbot.lang import guess_language
from jobbot.models import Job, Profile, TargetRole
from jobbot.sources.ats import (PersonioSource, RecruiteeSource, TeamtailorSource, WorkableSource, detect,
                                source_for)
from jobbot.sources.base import PoliteSource, SearchQuery
from jobbot.sources.jobtech import JobTechSource
from jobbot.sources.remote_boards import HimalayasSource, JobicySource, RemotiveSource, open_to_me

EN = ("We are looking for a data scientist to join our team. You will work with the platform team and "
      "build models that our customers use every day. Your experience with Python and Spark will be key, "
      "and we would like you to have strong knowledge of statistics.")
DE = ("Wir suchen eine:n Data Scientist für unser Team in München. Du arbeitest mit unseren Kunden und "
      "bist für die Weiterentwicklung der Modelle verantwortlich. Deine Aufgaben sind vielfältig, und wir "
      "bieten dir eine moderne Umgebung mit flexiblen Arbeitszeiten sowie Kenntnisse in Python.")


@pytest.fixture(autouse=True)
def _no_polite_wait(monkeypatch):
    monkeypatch.setattr(PoliteSource, "min_interval", 0)


class Resp:
    def __init__(self, payload=None, content=b"", status=200):
        self.payload, self.content, self.status_code, self.headers = payload, content, status, {}

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class Session:
    """Answers each GET with respond(url, params) and records the calls."""

    def __init__(self, respond):
        self.respond, self.calls, self.headers = respond, [], {}

    def get(self, url, params=None, **kw):
        self.calls.append((url, dict(params or {})))
        return self.respond(url, params or {})


def q(text="data scientist", where="Sweden (anywhere)", **kw):
    return SearchQuery.for_place(text, parse_location(where), **kw)


# ------------------------------------------------------------------ language + countries
def test_guess_language():
    assert guess_language(EN) == "en"
    assert guess_language(DE) == "other"
    assert guess_language("データエンジニア 仕事内容 雇用形態 " * 40) == "other"
    assert guess_language("Data Scientist") == ""  # too little text: unknown, so it's kept
    assert guess_language(DE + " " + EN + " " + EN) == "en"  # bilingual with a full English version


def test_new_target_countries_are_searchable():
    assert infer_country("Tallinn, Estonia") == "ee" and infer_country("Vilnius") == "lt"
    opts = location_options()
    for label in ("Finland (anywhere)", "Estonia (anywhere)", "Lithuania (anywhere)", "Ireland (anywhere)",
                  "Austria (anywhere)", "Australia (anywhere)", "Tallinn, Estonia", "Remote"):
        assert label in opts
    assert parse_location("Estonia (anywhere)").country == "ee"
    assert parse_location("Germany (anywhere)").country == "de"  # existing options unchanged


# ------------------------------------------------------------------ JobTech (Sweden)
JOBTECH_HIT = {
    "id": "31787481", "headline": "Data Scientist", "webpage_url": "https://arbetsformedlingen.se/x/31787481",
    "description": {"text": EN}, "employer": {"name": "Truck Co AB"},
    "employment_type": {"label": "Vanlig anställning"}, "publication_date": "2099-01-01T10:00:00",
    "workplace_model": {"label": "Arbete på plats"},
    "workplace_address": {"city": "Södertälje", "region": "Stockholms län", "country": "Sverige"},
    "must_have": {"languages": [{"label": "Svenska"}]},
}


def test_jobtech_parse_pagination_and_country_gate():
    s = Session(lambda url, p: Resp({"hits": [JOBTECH_HIT]}))
    jobs = JobTechSource(session=s).search(q(max_results=20))
    assert len(s.calls) == 1  # fewer hits than the page size: stop
    assert s.calls[0][1] == {"q": "data scientist", "offset": 0, "limit": 20}
    j = jobs[0]
    assert (j.title, j.company, j.country, j.publisher) == ("Data Scientist", "Truck Co AB", "se",
                                                           "Platsbanken (JobTech)")
    assert "Södertälje" in j.location and j.description.endswith("Languages required: Svenska")

    s2 = Session(lambda url, p: Resp({"hits": [JOBTECH_HIT]}))
    assert JobTechSource(session=s2).search(q(where="Germany (anywhere)")) == [] and s2.calls == []
    assert JobTechSource(session=s2).search(q(where="Remote")) == [] and s2.calls == []

    empty = Session(lambda url, p: Resp({"hits": []}))
    assert JobTechSource(session=empty).search(q()) == []


# ------------------------------------------------------------------ company feeds
def test_detect_new_feeds_and_old_ones_unchanged():
    assert detect("https://acme.jobs.personio.de/").kind == "personio"
    assert detect("https://acme.jobs.personio.com/?language=en").ident == "acme.jobs.personio.com"
    assert detect("https://apply.workable.com/huggingface/").ident == "huggingface"
    assert detect("https://apply.workable.com/j/81B46579FE").kind == "watch"  # a single job, not a board
    assert detect("https://acme.teamtailor.com/jobs").kind == "teamtailor"
    assert detect("https://acme.recruitee.com/").ident == "acme"
    assert detect("https://jobs.lever.co/woven-by-toyota").kind == "lever"
    assert detect("https://job-boards.greenhouse.io/rivian").kind == "greenhouse"
    assert detect("https://example.com/careers").kind == "watch"
    assert isinstance(source_for("https://acme.teamtailor.com"), TeamtailorSource)


PERSONIO_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<workzag-jobs><position><id>2908898</id><subcompany>Acme GmbH</subcompany><office>Munich</office>
<additionalOffices><office>Berlin</office></additionalOffices><name>Data Engineer</name>
<jobDescriptions><jobDescription><name>The role</name><value><![CDATA[<p>Build pipelines.</p>]]></value>
</jobDescription></jobDescriptions><employmentType>permanent</employmentType><schedule>full-time</schedule>
<createdAt>2099-01-01T10:00:00+00:00</createdAt></position></workzag-jobs>"""
EMPTY_PERSONIO = b'<?xml version="1.0"?><workzag-jobs></workzag-jobs>'


def test_personio_parse_and_german_fallback():
    s = Session(lambda url, p: Resp(content=PERSONIO_XML))
    j = PersonioSource("acme.jobs.personio.de", session=s).fetch_all()[0]
    assert (j.title, j.company, j.location, j.country) == ("Data Engineer", "Acme GmbH", "Munich / Berlin", "de")
    assert j.url == "https://acme.jobs.personio.de/job/2908898" and "Build pipelines." in j.description
    assert s.calls == [("https://acme.jobs.personio.de/xml", {"language": "en"})]

    s2 = Session(lambda url, p: Resp(content=EMPTY_PERSONIO if p["language"] == "en" else PERSONIO_XML))
    assert len(PersonioSource("acme.jobs.personio.de", session=s2).fetch_all()) == 1
    assert [c[1]["language"] for c in s2.calls] == ["en", "de"]


WORKABLE = {"name": "Hugging Face", "jobs": [{
    "title": "Machine Learning Engineer", "shortcode": "81B46579FE", "employment_type": "Full-time",
    "telecommuting": True, "url": "https://apply.workable.com/j/81B46579FE", "published_on": "2099-01-01",
    "country": "France", "city": "Paris", "description": "<p>Train models.</p>",
    "locations": [{"country": "France", "countryCode": "FR", "city": "Paris"}]}]}


def test_workable_parse():
    j = WorkableSource("huggingface", session=Session(lambda u, p: Resp(WORKABLE))).fetch_all()[0]
    assert (j.company, j.country, j.remote, j.location) == ("Hugging Face", "fr", True, "Paris, France")
    assert j.description == "Train models." and j.source_id == "81B46579FE"


TEAMTAILOR_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel><title>Acme</title>
<item><title>Data Analyst</title><description>&lt;p&gt;Analyse data.&lt;/p&gt;</description>
<pubDate>Wed, 25 Nov 2099 16:33:05 +0100</pubDate><link>https://acme.teamtailor.com/jobs/1-data-analyst</link>
<remoteStatus>hybrid</remoteStatus><guid>ec7d54b0</guid>
<tt:locations><tt:location><tt:name>Stockholm</tt:name><tt:city>Stockholm</tt:city><tt:country>Sweden</tt:country>
</tt:location></tt:locations></item></channel></rss>"""


def test_teamtailor_parse():
    j = TeamtailorSource("acme.teamtailor.com", session=Session(lambda u, p: Resp(content=TEAMTAILOR_RSS))).fetch_all()[0]
    assert (j.title, j.company, j.location, j.country) == ("Data Analyst", "Acme", "Stockholm, Sweden", "se")
    assert j.posted_at.startswith("2099-11-25") and j.description == "Analyse data." and j.remote is None


def test_recruitee_parse_and_empty_board():
    offer = {"id": 7, "title": "BI Developer", "company_name": "Acme", "careers_url": "https://acme.recruitee.com/o/bi",
             "description": "<p>Dashboards.</p>", "requirements": "<p>SQL.</p>", "city": "Amsterdam",
             "country": "Netherlands", "country_code": "NL", "remote": False, "published_at": "2099-01-01 10:00:00 UTC"}
    j = RecruiteeSource("acme", session=Session(lambda u, p: Resp({"offers": [offer]}))).fetch_all()[0]
    assert (j.country, j.location, j.remote) == ("nl", "Amsterdam, Netherlands", False)
    assert j.description == "Dashboards.\n\nSQL."
    assert RecruiteeSource("acme", session=Session(lambda u, p: Resp({"offers": []}))).fetch_all() == []


# ------------------------------------------------------------------ remote boards
def test_open_to_me():
    assert open_to_me([]) and open_to_me(None) and open_to_me("Worldwide")
    assert open_to_me(["India"]) and open_to_me("Europe, EMEA, Germany, European timezones")
    assert open_to_me(["Germany", "Brazil"]) and open_to_me("UK")
    assert not open_to_me("USA") and not open_to_me(["United States", "Canada"])
    assert not open_to_me("Americas, LATAM, Canada, USA timezones")


def test_himalayas_keeps_only_jobs_open_to_me_and_stops_paging():
    def job(title, where):
        return {"title": title, "companyName": "Co", "locationRestrictions": where, "description": "<p>x</p>",
                "pubDate": 4070908800, "applicationLink": f"https://himalayas.app/{title}", "guid": title,
                "employmentType": "Full Time", "minSalary": 90000, "maxSalary": None, "currency": "EUR"}
    page = {"limit": 20, "jobs": [job("Data Scientist EU", ["Germany", "France"]),
                                  job("Data Scientist US", ["United States"]),
                                  job("Data Scientist Anywhere", [])]}
    s = Session(lambda u, p: Resp(page))
    jobs = HimalayasSource(session=s).search(q(where="Remote"))
    assert [j.title for j in jobs] == ["Data Scientist EU", "Data Scientist Anywhere"]
    assert len(s.calls) == 1  # 3 < 20 per page: no second page
    j = jobs[0]
    assert (j.location, j.country, j.remote) == ("Remote", "", True)
    assert j.description.startswith("Remote, open to: Germany, France\n\nSalary: 90000-? EUR")
    assert HimalayasSource(session=s).search(q(where="Germany (anywhere)")) == [] and len(s.calls) == 1


def test_jobicy_throttles_each_keyword_to_once_an_hour():
    store = {}
    kv = (store.get, store.__setitem__)
    data = {"jobs": [{"id": 1, "jobTitle": "Data Scientist", "companyName": "Co", "url": "https://jobicy.com/j/1",
                      "jobGeo": "EMEA", "jobType": ["full-time"], "jobDescription": "<p>x</p>",
                      "pubDate": "2099-01-01T10:00:00+00:00"},
                     {"id": 2, "jobTitle": "Data Scientist", "companyName": "Co2", "url": "https://jobicy.com/j/2",
                      "jobGeo": "USA", "jobDescription": "", "pubDate": "2099-01-01T10:00:00+00:00"}]}
    s = Session(lambda u, p: Resp(data))
    src = JobicySource(kv=kv, session=s)
    assert [j.company for j in src.search(q(where="Remote"))] == ["Co"]
    assert s.calls[0] == ("https://jobicy.com/api/jobs", {"count": 50, "tag": "data scientist"})
    assert src.search(q(where="Remote")) == [] and len(s.calls) == 1  # within the hour: skipped


def test_remotive_parse():
    data = {"jobs": [{"id": 9, "url": "https://remotive.com/j/9", "title": "Senior Data Scientist",
                      "company_name": "Co", "job_type": "full_time", "publication_date": "2099-01-01T10:00:00",
                      "candidate_required_location": "Europe", "salary": "€80k", "description": "<p>x</p>"}]}
    j = RemotiveSource(session=Session(lambda u, p: Resp(data))).search(q(where="Remote"))[0]
    assert j.employment_type == "full time"
    assert j.description == "Remote, open to: Europe\n\nSalary: €80k\n\nx"


# ------------------------------------------------------------------ pipeline: English only
def _profile():
    return Profile(suggested_roles=[TargetRole("Data Scientist", "data scientist", "fulltime", selected=True)],
                   locations=["Sweden (anywhere)"], career_pages=[])


def test_english_only_drops_before_storing_and_clears_old_but_keeps_applied(monkeypatch):
    from jobbot import pipeline
    from jobbot.config import Config

    db = DB(":memory:")
    db.upsert_jobs([Job("old", "de1", "Data Scientist", "A", description=DE),
                    Job("old", "de2", "Data Scientist", "B", description=DE)])
    db.set_status("old:de2", "applied")
    hits = [dict(JOBTECH_HIT, id="1"), dict(JOBTECH_HIT, id="2", description={"text": DE})]
    session = Session(lambda u, p: Resp({"hits": hits}))
    monkeypatch.setattr(pipeline, "build_sources", lambda *a, **k: [JobTechSource(session=session)])

    rep = pipeline.fetch_jobs(Config(), db, _profile(), english_only=True)
    assert (rep.fetched, rep.non_english, rep.new, rep.cleared_non_english) == (2, 1, 1, 1)
    assert db.get_job("jobtech:1")["language"] == "en" and db.get_job("jobtech:2") is None
    assert db.get_job("old:de1")["aged"] == 2           # cleared from the lists
    assert not db.get_job("old:de2")["aged"]            # applied: never touched


def test_english_only_off_keeps_old_behaviour_and_source_errors_are_reported(monkeypatch):
    from jobbot import pipeline
    from jobbot.config import Config

    db = DB(":memory:")
    hits = [dict(JOBTECH_HIT, id="2", description={"text": DE})]
    ok = JobTechSource(session=Session(lambda u, p: Resp({"hits": hits})))

    class Broken(JobTechSource):
        name = "broken"

    bad = Broken(session=Session(lambda u, p: Resp({}, status=503)))
    monkeypatch.setattr(pipeline, "build_sources", lambda *a, **k: [ok, bad])
    rep = pipeline.fetch_jobs(Config(), db, _profile())  # default: rule off, as before v0.6
    assert rep.new == 1 and rep.non_english == 0
    assert db.get_job("jobtech:2")["language"] == "other"
    assert any(e.startswith("broken") and "503" in e for e in rep.errors)


def test_progress_steps_cover_every_search_and_end_at_100(monkeypatch):
    from jobbot import pipeline
    from jobbot.config import Config

    calls = []
    src = JobTechSource(session=Session(lambda u, p: Resp({"hits": []})))
    monkeypatch.setattr(pipeline, "build_sources", lambda *a, **k: [src])
    prof = Profile(suggested_roles=[TargetRole("A", "data scientist", selected=True),
                                    TargetRole("B", "data engineer", selected=True)],
                   locations=["Sweden (anywhere)", "India (anywhere)", "Remote"])
    pipeline.fetch_jobs(Config(), DB(":memory:"), prof, on_step=lambda d, t: calls.append((d, t)))
    assert calls[0] == (0, 6) and calls[-1] == (6, 6)        # 1 source x 2 roles x 3 places
    assert [d for d, _ in calls] == sorted(d for d, _ in calls)  # never goes backwards


# ------------------------------------------------------------------ EURES (unofficial)
from jobbot.sources.eures import API as EURES_API, EuresSource  # noqa: E402


def _jv(i, title, langs, created_ms=4070908800000, cc="SE", en=None):
    d = {"id": f"id{i}", "title": title, "description": DE if langs == ["de"] else EN,
         "creationDate": created_ms, "locationMap": {cc: [f"{cc}224"]}, "employer": {"name": f"Co{i}"},
         "positionScheduleCodes": ["fulltime"], "positionOfferingCode": "directhire", "availableLanguages": langs,
         "translations": {}}
    if en:
        d["translations"]["en"] = {"title": en, "description": EN}
    return d


class PostSession(Session):
    def __init__(self, pages):
        super().__init__(lambda u, p: Resp({}))
        self.pages, self.posts = list(pages), []

    def post(self, url, json=None, **kw):
        self.posts.append((url, json))
        return Resp(self.pages.pop(0) if self.pages else {"jvs": []})


@pytest.fixture
def no_eures_wait(monkeypatch):
    monkeypatch.setattr(EuresSource, "min_interval", 0)


def test_eures_parse_prefers_english_version_and_tags_language(no_eures_wait):
    j = EuresSource.parse(_jv(1, "Dataforskare", ["sv", "en"], en="Data Scientist"))
    assert (j.title, j.language, j.country, j.location) == ("Data Scientist", "en", "se", "Sweden")
    assert j.url == "https://europa.eu/eures/portal/jv-se/jv-details/id1?lang=en"
    assert j.posted_at.startswith("2099") and j.employment_type == "fulltime, directhire"
    assert EuresSource.parse(_jv(2, "Data Scientist (m/w/d)", ["de"], cc="DE")).language == "other"
    assert EuresSource.parse({"id": 3, "title": "x"}).language == ""  # no language info: unknown


def test_eures_request_paging_and_country_gate(no_eures_wait):
    full = {"jvs": [_jv(i, "Data Scientist", ["en"]) for i in range(50)]}
    s = PostSession([full, {"jvs": [_jv(99, "Data Scientist", ["en"])]}])
    jobs = EuresSource(session=s).search(q(where="Sweden (anywhere)", max_results=100))
    assert len(s.posts) == 2 and len(jobs) == 51           # a full page, then a short one: stop
    url, body = s.posts[0]
    assert url == EURES_API and body["locationCodes"] == ["se"] and body["sortSearch"] == "BEST_MATCH"
    assert body["keywords"] == [{"keyword": "data scientist", "specificSearchCode": "EVERYWHERE"}]

    s2 = PostSession([full])
    for where in ("India (anywhere)", "United Kingdom (anywhere)", "Remote", ""):
        assert EuresSource(session=s2).search(q(where=where)) == []
    assert s2.posts == []                                   # not covered: no request at all


def test_eures_drops_old_and_unrelated_postings(no_eures_wait):
    page = {"jvs": [_jv(1, "Data Scientist", ["en"]), _jv(2, "Psychologist", ["en"]),
                    _jv(3, "Data Scientist", ["en"], created_ms=1_700_000_000_000)]}  # Nov 2023
    jobs = EuresSource(session=PostSession([page])).search(q(where="Sweden (anywhere)", days=14))
    assert [j.source_id for j in jobs] == ["id1"]


def test_english_only_filters_a_german_eures_sample(no_eures_wait, monkeypatch):
    from jobbot import pipeline
    from jobbot.config import Config

    page = {"jvs": [_jv(1, "Data Scientist (m/w/d)", ["de"], cc="DE"),
                    _jv(2, "Data Scientist", ["en"], cc="DE")]}
    src = EuresSource(session=PostSession([page]))
    monkeypatch.setattr(pipeline, "build_sources", lambda *a, **k: [src])
    prof = Profile(suggested_roles=[TargetRole("DS", "data scientist", selected=True)],
                   locations=["Germany (anywhere)"])
    db = DB(":memory:")
    rep = pipeline.fetch_jobs(Config(), db, prof, english_only=True)
    assert (rep.fetched, rep.non_english, rep.new) == (2, 1, 1)
    assert db.get_job("eures:id1") is None and db.get_job("eures:id2")["language"] == "en"


def test_unofficial_sources_are_opt_in():
    from jobbot.config import Config
    from jobbot.sources import build_sources
    names = lambda enabled: {s.name for s in build_sources(Config(), Profile(career_pages=[]), enabled)}
    assert "eures" not in names(None)          # callers that don't choose get no unofficial source
    assert "eures" in names({"eures"})
