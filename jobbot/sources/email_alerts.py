"""Read the job-alert emails LinkedIn and Naukri already send you (IMAP, read-only).

This gets LinkedIn/Naukri listings without touching their sites: you set up
alerts there, and the bot reads your inbox. Use a Gmail *app password*
(Google account > Security > App passwords), never your real password.

Only alert emails from the senders below are opened; the mailbox is opened
read-only so nothing is marked as read.
"""
from __future__ import annotations

import email
import imaplib
import re
from datetime import datetime, timedelta
from html.parser import HTMLParser

from ..models import Job
from .base import SearchQuery, Source

# IMAP "FROM" matches substrings, so a domain catches all of that site's senders.
DEFAULT_SENDERS = ["linkedin.com", "naukri.com"]
# Suggested extras for niche boards' alert emails / newsletters.
SUGGESTED_SENDERS = ["motorsportjobs.com", "tokyodev.com", "japan-dev.com", "relocate.me"]

LINK_RULES = [
    ("LinkedIn", re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)")),
    ("Naukri", re.compile(r"naukri\.com/job-listings-[^?\s\"']*?-(\d{9,})")),
]


class _Links(HTMLParser):
    """Collect (href, visible text) for every anchor."""

    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


def _rules(extra_domains: list[str]):
    rules = list(LINK_RULES)
    for dom in extra_domains:
        if dom in ("linkedin.com", "naukri.com"):
            continue
        rules.append((dom, re.compile(rf"https?://(?:[\w-]+\.)*{re.escape(dom)}(?:/[^\s\"'?]*?)?"
                                      rf"/(?:jobs?|vacanc\w*|positions?)/([\w-]{{4,}})", re.I)))
    return rules


def _unwrap(href: str) -> str:
    """Newsletters often wrap links in a click tracker (?url=https%3A...)."""
    from urllib.parse import parse_qs, unquote, urlparse
    q = parse_qs(urlparse(href).query)
    for k in ("url", "u", "redirect", "target", "r"):
        if k in q and q[k][0].startswith("http"):
            return unquote(q[k][0])
    return href


def parse_alert_html(body: str, received: str = "", extra_domains: list[str] | None = None) -> list[Job]:
    """Extract job links from an alert email. Exposed for testing."""
    p = _Links()
    p.feed(body)
    jobs: dict[str, Job] = {}
    rules = _rules(extra_domains or [])
    for href, text in p.links:
        href = _unwrap(href)
        for publisher, rule in rules:
            m = rule.search(href)
            if not m:
                continue
            jid = m.group(1)
            if publisher not in ("LinkedIn", "Naukri"):
                import hashlib
                jid = hashlib.sha1(href.split("?")[0].encode()).hexdigest()[:12]
            key = f"{publisher.lower()}-{jid}"
            job = jobs.get(key)
            if job is None:
                url = (f"https://www.linkedin.com/jobs/view/{jid}/" if publisher == "LinkedIn"
                       else href.split("?")[0])
                job = jobs[key] = Job(source="email", source_id=key, title="", company="",
                                      url=url, posted_at=received, publisher=publisher)
            # Alerts repeat the link on title, company and logo; keep the
            # first meaningful text as title, the next as company/location.
            if text and len(text) > 2 and text.lower() not in ("view job", "apply", "see all jobs"):
                if not job.title:
                    job.title = text
                elif not job.company and text != job.title:
                    job.company = text
    return [j for j in jobs.values() if j.title]


class EmailAlertSource(Source):
    name = "email"

    def __init__(self, host: str, user: str, password: str, extra_senders: list[str] | None = None, **kw):
        super().__init__(**kw)
        self.host, self.user, self.password = host, user, password
        self.senders = DEFAULT_SENDERS + [s.strip().lower() for s in (extra_senders or []) if s.strip()]

    def fetch(self, days: int = 7) -> list[Job]:
        since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
        out: dict[str, Job] = {}
        with imaplib.IMAP4_SSL(self.host) as m:
            m.login(self.user, self.password)
            m.select("INBOX", readonly=True)
            for sender in self.senders:
                typ, data = m.search(None, f'(FROM "{sender}" SINCE {since})')
                if typ != "OK":
                    continue
                for num in data[0].split()[-50:]:
                    typ, msg_data = m.fetch(num, "(BODY.PEEK[])")
                    if typ != "OK":
                        continue
                    msg = email.message_from_bytes(msg_data[0][1])
                    received = msg.get("Date", "")
                    for part in msg.walk():
                        if part.get_content_type() == "text/html":
                            body = part.get_payload(decode=True).decode(
                                part.get_content_charset() or "utf-8", errors="replace")
                            for j in parse_alert_html(body, received, self.senders):
                                out.setdefault(j.id, j)
        return list(out.values())

    def search(self, q: SearchQuery) -> list[Job]:
        # Alerts are already filtered by the searches you saved on LinkedIn/Naukri.
        return self.fetch(days=q.days)
