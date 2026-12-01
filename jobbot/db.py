"""SQLite storage. One file, no server.

Holds: jobs seen, LLM fit scores (with sub-scores), your status and notes per
job, a snapshot of the scores at the moment you mark a job applied, job-link
reviews, your derived profile, and (optionally) your *redacted* CV.
Never holds the raw CV or any API keys.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import Job, Profile, Score

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    dedupe_key TEXT,
    source TEXT, title TEXT, company TEXT, location TEXT, url TEXT,
    description TEXT, posted_at TEXT, employment_type TEXT, publisher TEXT,
    remote INTEGER, track TEXT, query TEXT,
    first_seen TEXT
);
CREATE INDEX IF NOT EXISTS jobs_dedupe ON jobs(dedupe_key);
CREATE INDEX IF NOT EXISTS jobs_url ON jobs(url);

CREATE TABLE IF NOT EXISTS scores (
    job_id TEXT, profile_fp TEXT,
    score INTEGER, verdict TEXT, reasons TEXT, gaps TEXT, track TEXT, model TEXT,
    scored_at TEXT,
    PRIMARY KEY (job_id, profile_fp)
);

CREATE TABLE IF NOT EXISTS status (
    job_id TEXT PRIMARY KEY,
    status TEXT,          -- new | saved | applied | hidden
    notes TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT, created_at TEXT, model TEXT, result TEXT
);

CREATE TABLE IF NOT EXISTS cv_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT, label TEXT, hash TEXT UNIQUE,
    text TEXT             -- redacted text, only if you chose to keep it
);

CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""

# "in progress": you opened the posting from the app but haven't confirmed you applied yet.
STAGES = ["in progress", "applied", "callback", "interview", "offer", "rejected", "no response", "withdrawn"]

# Columns added after v0.1; created on startup if missing (simple migration).
MIGRATIONS = {
    # aged: 0/NULL fresh, 1 older than the search window (shown under "Older"), 2 removed,
    # 3 archived (past the max age: text and scores dropped, row kept so it isn't re-added).
    "jobs": {"country": "TEXT", "aged": "INTEGER", "language": "TEXT"},
    "scores": {"role": "INTEGER", "skills": "INTEGER", "seniority": "INTEGER"},
    "status": {"snapshot": "TEXT", "applied_at": "TEXT", "stage": "TEXT", "stage_history": "TEXT",
               "follow_up": "TEXT", "jd_snapshot": "TEXT", "cv_version": "INTEGER"},
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_when(s: str | None) -> datetime | None:
    """Posting dates as sources give them: '2026-11-20', '...T13:45:08.123+09:00', '...000Z'."""
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


class DB:
    def __init__(self, path: str | Path):
        path = Path(path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        with self.conn:
            for table, cols in MIGRATIONS.items():
                have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
                for col, typ in cols.items():
                    if col not in have:
                        self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")

    # --- key/value -----------------------------------------------------
    def _kv_set(self, k: str, v: str | None) -> None:
        with self.conn:
            if v is None:
                self.conn.execute("DELETE FROM kv WHERE key=?", (k,))
            else:
                self.conn.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (k, v))

    def _kv_get(self, k: str) -> str | None:
        row = self.conn.execute("SELECT value FROM kv WHERE key=?", (k,)).fetchone()
        return row[0] if row else None

    def save_profile(self, p: Profile) -> None:
        self._kv_set("profile", p.to_json())

    def load_profile(self) -> Profile | None:
        raw = self._kv_get("profile")
        return Profile.from_json(raw) if raw else None

    def save_redacted_cv(self, text: str | None) -> None:
        """Only ever called with redacted text. None deletes it."""
        self._kv_set("redacted_cv", text)

    def load_redacted_cv(self) -> str | None:
        return self._kv_get("redacted_cv")

    # --- jobs ----------------------------------------------------------
    def upsert_jobs(self, jobs: list[Job], track: str = "", query: str = "") -> int:
        """Insert new jobs, skipping duplicates by id and by dedupe key. Returns # new."""
        new = 0
        with self.conn:
            for j in jobs:
                match = "(id=? OR dedupe_key=? OR (url != '' AND url=?))"
                keys = (j.id, j.dedupe_key, j.url or "\0")
                exists = self.conn.execute(f"SELECT 1 FROM jobs WHERE {match}", keys).fetchone()
                if exists:
                    # Prefer the longer description if a duplicate has more text (e.g. a pasted
                    # JD for a LinkedIn job first seen title-only in an alert email).
                    self.conn.execute(
                        f"UPDATE jobs SET description=? WHERE {match} AND COALESCE(aged, 0) < 3 "
                        f"AND length(COALESCE(description,'')) < ?",
                        (j.description, *keys, len(j.description)))
                    for col in ("company", "location"):
                        if getattr(j, col):
                            self.conn.execute(f"UPDATE jobs SET {col}=? WHERE {match} AND COALESCE({col},'')=''",
                                              (getattr(j, col), *keys))
                    if j.country:
                        self.conn.execute(
                            f"UPDATE jobs SET country=? WHERE {match} AND COALESCE(country,'')=''",
                            (j.country, *keys))
                    continue
                self.conn.execute(
                    """INSERT INTO jobs (id, dedupe_key, source, title, company, location, url, description,
                       posted_at, employment_type, publisher, remote, track, query, first_seen, country, language)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (j.id, j.dedupe_key, j.source, j.title, j.company, j.location, j.url,
                     j.description, j.posted_at, j.employment_type, j.publisher,
                     None if j.remote is None else int(j.remote), track, query, _now(), j.country,
                     j.language or None))
                new += 1
        return new

    def job_id_for(self, job: Job) -> str:
        """The stored id for a job (may differ if it was saved earlier from another source)."""
        row = self.conn.execute("SELECT id FROM jobs WHERE id=? OR dedupe_key=? OR (url != '' AND url=?)",
                                (job.id, job.dedupe_key, job.url)).fetchone()
        return row[0] if row else job.id

    def has_url(self, url: str) -> bool:
        return self.conn.execute("SELECT 1 FROM jobs WHERE url=?", (url,)).fetchone() is not None

    def get_job(self, job_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(r) if r else None

    def jobs_needing_score(self, profile_fp: str, limit: int = 500) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT j.* FROM jobs j
               LEFT JOIN scores s ON s.job_id = j.id AND s.profile_fp = ?
               LEFT JOIN status st ON st.job_id = j.id
               WHERE s.job_id IS NULL AND COALESCE(st.status, 'new') != 'hidden'
                 AND COALESCE(j.aged, 0) < 2
               ORDER BY j.first_seen DESC LIMIT ?""", (profile_fp, limit)).fetchall()

    def remove_jobs(self, job_ids: list[str]) -> int:
        """Take jobs out of the backlog and Shortlist for good (same 'removed' state that
        expiry uses). Saved/applied jobs are never removed. They stay in the DB, so a later
        search won't bring them back as new."""
        with self.conn:
            cur = self.conn.executemany(
                """UPDATE jobs SET aged=2 WHERE id=? AND COALESCE(aged, 0) < 2 AND id NOT IN
                   (SELECT job_id FROM status WHERE status IN ('saved', 'applied'))""",
                [(i,) for i in job_ids])
        return cur.rowcount

    def age_jobs(self, days: int) -> tuple[int, int]:
        """Run once per search. Postings older than `days` move fresh -> older on the first
        search, and older -> removed on the next. Saved/applied jobs never age out.
        Returns (moved_to_older, removed)."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        rows = self.conn.execute(
            """SELECT j.id, j.posted_at, j.first_seen, COALESCE(j.aged, 0) AS aged FROM jobs j
               LEFT JOIN status st ON st.job_id = j.id
               WHERE COALESCE(j.aged, 0) < 2 AND COALESCE(st.status, 'new') NOT IN ('saved', 'applied')""").fetchall()
        older, removed = [], []
        for r in rows:
            when = _parse_when(r["posted_at"]) or _parse_when(r["first_seen"])
            if when is None or when >= cutoff:
                continue
            (removed if r["aged"] == 1 else older).append(r["id"])
        with self.conn:
            self.conn.executemany("UPDATE jobs SET aged=1 WHERE id=?", [(i,) for i in older])
            self.conn.executemany("UPDATE jobs SET aged=2 WHERE id=?", [(i,) for i in removed])
        return len(older), len(removed)

    def archive_old_jobs(self, max_days: int = 30) -> int:
        """Retire postings past `max_days` (by posting date, else first seen) for good: their
        description and scores are dropped and they leave every list. A small row (id, link,
        title, company) is kept so a later search can't bring them back as new.
        Saved/applied jobs are never archived. Returns # archived."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_days)
        rows = self.conn.execute(
            """SELECT j.id, j.posted_at, j.first_seen FROM jobs j
               LEFT JOIN status st ON st.job_id = j.id
               WHERE COALESCE(j.aged, 0) < 3 AND COALESCE(st.status, 'new') NOT IN ('saved', 'applied')""").fetchall()
        old = [(r["id"],) for r in rows
               if (when := _parse_when(r["posted_at"]) or _parse_when(r["first_seen"])) and when < cutoff]
        with self.conn:
            self.conn.executemany("UPDATE jobs SET aged=3, description='' WHERE id=?", old)
            self.conn.executemany("DELETE FROM scores WHERE job_id=?", old)
        return len(old)

    # --- search rounds (for the applied-jobs signal) ---------------------
    def record_search_round(self) -> None:
        """Called at the start of every search run."""
        runs = json.loads(self._kv_get("search_rounds") or "[]")
        self._kv_set("search_rounds", json.dumps((runs + [_now()])[-20:]))

    def applications_for_scoring(self, rounds: int = 2, limit: int = 8) -> list[dict]:
        """Jobs you actually applied to recently, as a preference signal for the scorer.
        An application counts for the `rounds` search runs that follow it, then drops out.
        Opened-but-unconfirmed ('in progress') and withdrawn ones are left out."""
        if rounds <= 0:
            return []
        runs = json.loads(self._kv_get("search_rounds") or "[]")
        # The current round is runs[-1]; anything applied after runs[-(rounds+1)] is still in window.
        since = runs[-(rounds + 1)] if len(runs) > rounds else ""
        rows = self.conn.execute(
            """SELECT j.title, j.company, COALESCE(st.stage, 'applied') AS stage, st.snapshot,
                      COALESCE(NULLIF(st.jd_snapshot, ''), j.description) AS jd
               FROM status st JOIN jobs j ON j.id = st.job_id
               WHERE st.status = 'applied' AND st.applied_at IS NOT NULL AND st.applied_at > ?
                 AND COALESCE(st.stage, 'applied') NOT IN ('in progress', 'withdrawn')
               ORDER BY st.applied_at DESC LIMIT ?""", (since, limit)).fetchall()
        out = []
        for r in rows:
            snap = json.loads(r["snapshot"]) if r["snapshot"] else {}
            out.append({"title": r["title"], "company": r["company"], "stage": r["stage"],
                        "why_it_fit": (snap.get("reasons") or [])[:3],
                        "jd_excerpt": " ".join((r["jd"] or "").split())[:600]})
        return out

    # --- scores --------------------------------------------------------
    def save_score(self, s: Score, profile_fp: str) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT OR REPLACE INTO scores (job_id, profile_fp, score, verdict, reasons, gaps, track,
                   model, scored_at, role, skills, seniority) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (s.job_id, profile_fp, s.score, s.verdict, json.dumps(s.reasons), json.dumps(s.gaps),
                 s.track, s.model, _now(), s.role, s.skills, s.seniority))

    def shortlist(self, profile_fp: str, min_score: int = 0, statuses: tuple[str, ...] = ("new", "saved"),
                  track: str | None = None) -> list[dict]:
        """Jobs scored for this profile. min_score filters the LLM fit; the app
        then applies geo fit and the overall score on top."""
        sql = f"""SELECT j.*, s.score, s.verdict, s.reasons, s.gaps, s.track AS scored_track,
                         s.role, s.skills, s.seniority,
                         COALESCE(st.status, 'new') AS status, st.notes, st.snapshot, st.applied_at
                  FROM jobs j JOIN scores s ON s.job_id = j.id AND s.profile_fp = ?
                  LEFT JOIN status st ON st.job_id = j.id
                  WHERE s.score >= ? AND s.verdict != 'filtered' AND COALESCE(j.aged, 0) < 2
                    AND COALESCE(st.status, 'new') IN ({','.join('?' * len(statuses))})"""
        args: list = [profile_fp, min_score, *statuses]
        if track:
            sql += " AND COALESCE(s.track, j.track) = ?"
            args.append(track)
        sql += " ORDER BY s.score DESC, j.first_seen DESC"
        return [self._decode(r) for r in self.conn.execute(sql, args).fetchall()]

    @staticmethod
    def _decode(r) -> dict:
        d = dict(r)
        for k in ("reasons", "gaps"):
            if k in d:
                d[k] = json.loads(d[k] or "[]")
        if d.get("snapshot"):
            d["snapshot"] = json.loads(d["snapshot"])
        return d

    # --- status --------------------------------------------------------
    def set_status(self, job_id: str, status: str, notes: str | None = None,
                   snapshot: dict | None = None, stage: str = "applied") -> None:
        """snapshot: the scores as they were when you applied, so they survive profile edits.
        Marking applied also freezes the JD text and records which CV version was current.
        stage="in progress" records a job you opened but haven't confirmed; an existing
        stage (e.g. interview) is never reset."""
        if stage not in STAGES:
            raise ValueError(f"Unknown stage {stage}")
        applied_at = _now() if status == "applied" and stage != "in progress" else None
        with self.conn:
            self.conn.execute(
                """INSERT INTO status (job_id, status, notes, updated_at, snapshot, applied_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET status=excluded.status,
                   notes=COALESCE(excluded.notes, status.notes), updated_at=excluded.updated_at,
                   snapshot=COALESCE(excluded.snapshot, status.snapshot),
                   applied_at=COALESCE(status.applied_at, excluded.applied_at)""",
                (job_id, status, notes, _now(), json.dumps(snapshot) if snapshot else None, applied_at))
            if status == "applied":
                row = self.conn.execute("SELECT stage, jd_snapshot FROM status WHERE job_id=?", (job_id,)).fetchone()
                if not row["stage"]:
                    jd = (self.get_job(job_id) or {}).get("description") or ""
                    self.conn.execute(
                        """UPDATE status SET stage=?, stage_history=?, jd_snapshot=COALESCE(jd_snapshot, ?),
                           cv_version=COALESCE(cv_version, ?) WHERE job_id=?""",
                        (stage, json.dumps([{"stage": stage, "at": _now(), "note": ""}]), jd,
                         self.current_cv_version(), job_id))
                elif row["stage"] == "in progress" and stage == "applied":
                    self.set_stage(job_id, "applied")  # "Applied" pressed on an opened job confirms it

    def set_stage(self, job_id: str, stage: str, note: str = "") -> None:
        """Move an application along: callback, interview, offer, rejected, withdrawn."""
        if stage not in STAGES:
            raise ValueError(f"Unknown stage {stage}")
        row = self.conn.execute("SELECT stage_history FROM status WHERE job_id=?", (job_id,)).fetchone()
        hist = json.loads(row["stage_history"] or "[]") if row else []
        hist.append({"stage": stage, "at": _now(), "note": note})
        with self.conn:
            self.conn.execute("UPDATE status SET stage=?, stage_history=?, updated_at=? WHERE job_id=?",
                              (stage, json.dumps(hist), _now(), job_id))
            if stage != "in progress":  # confirming an opened job sets the real applied date
                self.conn.execute("UPDATE status SET applied_at=COALESCE(applied_at, ?) WHERE job_id=?",
                                  (_now(), job_id))

    def set_follow_up(self, job_id: str, when: str | None) -> None:
        with self.conn:
            self.conn.execute("UPDATE status SET follow_up=? WHERE job_id=?", (when, job_id))

    def set_jd_snapshot(self, job_id: str, text: str) -> None:
        """For applications where you paste the JD later."""
        with self.conn:
            self.conn.execute("UPDATE status SET jd_snapshot=? WHERE job_id=?", (text, job_id))

    def applications(self) -> list[dict]:
        """Everything you've marked applied, with scores, JD and CV version frozen at that moment."""
        rows = self.conn.execute(
            """SELECT j.*, st.status, st.notes, st.snapshot, st.applied_at, st.updated_at,
                      COALESCE(st.stage, 'applied') AS stage, st.stage_history, st.follow_up,
                      COALESCE(NULLIF(st.jd_snapshot, ''), j.description) AS jd,
                      st.cv_version, cv.label AS cv_label, cv.created_at AS cv_created
               FROM status st JOIN jobs j ON j.id = st.job_id
               LEFT JOIN cv_versions cv ON cv.id = st.cv_version
               WHERE st.status = 'applied' ORDER BY COALESCE(st.applied_at, st.updated_at) DESC""").fetchall()
        out = []
        for r in rows:
            d = self._decode(r)
            d["stage_history"] = json.loads(d.get("stage_history") or "[]")
            out.append(d)
        return out

    def latest_evaluation(self, job_id: str) -> dict | None:
        r = self.conn.execute("SELECT result, created_at FROM evaluations WHERE job_id=? ORDER BY id DESC LIMIT 1",
                              (job_id,)).fetchone()
        return {**json.loads(r["result"]), "_created_at": r["created_at"]} if r else None

    # --- CV versions ---------------------------------------------------
    def save_cv_version(self, redacted_text: str, label: str = "", keep_text: bool = True) -> int:
        """Record a CV version (by hash). Text is stored only if keep_text. Returns its id."""
        import hashlib
        h = hashlib.sha1(redacted_text.encode()).hexdigest()
        with self.conn:
            row = self.conn.execute("SELECT id FROM cv_versions WHERE hash=?", (h,)).fetchone()
            if row:
                if label:
                    self.conn.execute("UPDATE cv_versions SET label=? WHERE id=?", (label, row["id"]))
                vid = row["id"]
            else:
                n = self.conn.execute("SELECT COUNT(*) FROM cv_versions").fetchone()[0] + 1
                cur = self.conn.execute(
                    "INSERT INTO cv_versions (created_at, label, hash, text) VALUES (?,?,?,?)",
                    (_now(), label or f"CV v{n}", h, redacted_text if keep_text else None))
                vid = cur.lastrowid
        self._kv_set("current_cv_version", str(vid))
        return vid

    def current_cv_version(self) -> int | None:
        v = self._kv_get("current_cv_version")
        return int(v) if v else None

    def cv_version(self, vid: int) -> dict | None:
        r = self.conn.execute("SELECT * FROM cv_versions WHERE id=?", (vid,)).fetchone()
        return dict(r) if r else None

    def cv_versions(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT id, created_at, label, text IS NOT NULL AS has_text "
                                                   "FROM cv_versions ORDER BY id DESC")]

    def delete_cv_texts(self) -> None:
        """Called when you untick 'keep redacted CV': keeps labels/dates, drops text."""
        with self.conn:
            self.conn.execute("UPDATE cv_versions SET text=NULL")

    # --- job-link reviews ---------------------------------------------
    def save_evaluation(self, job_id: str, result: dict, model: str) -> None:
        with self.conn:
            self.conn.execute("INSERT INTO evaluations (job_id, created_at, model, result) VALUES (?,?,?,?)",
                              (job_id, _now(), model, json.dumps(result)))

    def evaluations(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            """SELECT e.id AS eval_id, e.created_at, e.result, j.*, COALESCE(st.status,'new') AS status
               FROM evaluations e JOIN jobs j ON j.id = e.job_id
               LEFT JOIN status st ON st.job_id = j.id
               ORDER BY e.id DESC LIMIT ?""", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["result"] = json.loads(d["result"])
            out.append(d)
        return out

    # --- backup ----------------------------------------------------------
    def backup_bytes(self) -> bytes:
        """A consistent copy of the whole database (safe while the app is running)."""
        import os
        import tempfile
        fd, tmp = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            dst = sqlite3.connect(tmp)
            with dst:
                self.conn.backup(dst)
            dst.close()
            return Path(tmp).read_bytes()
        finally:
            os.unlink(tmp)

    def follow_ups_due(self, today: str) -> list[dict]:
        rows = self.conn.execute(
            """SELECT j.id, j.title, j.company, st.follow_up FROM status st JOIN jobs j ON j.id = st.job_id
               WHERE st.status='applied' AND st.follow_up IS NOT NULL AND st.follow_up <= ?
                 AND COALESCE(st.stage,'applied') NOT IN ('offer','rejected','withdrawn')
               ORDER BY st.follow_up""", (today,)).fetchall()
        return [dict(r) for r in rows]

    def counts(self) -> dict[str, int]:
        q = lambda sql: self.conn.execute(sql).fetchone()[0]
        return {
            "jobs": q("SELECT COUNT(*) FROM jobs"),
            "active": q("SELECT COUNT(*) FROM jobs WHERE COALESCE(aged, 0) < 2"),
            "archived": q("SELECT COUNT(*) FROM jobs WHERE aged = 3"),
            "scored": q("SELECT COUNT(DISTINCT job_id) FROM scores"),
            "applied": q("SELECT COUNT(*) FROM status WHERE status='applied'"),
            "reviews": q("SELECT COUNT(*) FROM evaluations"),
        }
