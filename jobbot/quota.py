"""Monthly call counters for metered free tiers (e.g. Adzuna's 25 calls/month).

Counts are kept in the local database per calendar month, so they survive
restarts. If a provider's month runs on a different cycle, the counter is an
approximation: set the limit a little lower for safety.
"""
from __future__ import annotations

from datetime import date


class QuotaExhausted(RuntimeError):
    pass


def _month(today: date | None = None) -> str:
    return (today or date.today()).strftime("%Y-%m")


def next_reset(today: date | None = None) -> date:
    t = today or date.today()
    return date(t.year + (t.month == 12), t.month % 12 + 1, 1)


class MonthlyQuota:
    def __init__(self, db, name: str, limit: int, today: date | None = None):
        self.db, self.name, self.limit = db, name, max(0, int(limit))
        self.key = f"quota:{name}:{_month(today)}"
        self.today = today

    @property
    def used(self) -> int:
        return int(self.db._kv_get(self.key) or 0)

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    @property
    def exhausted(self) -> bool:
        return self.limit > 0 and self.used >= self.limit

    def spend(self, n: int = 1) -> None:
        """Call just before each request. Raises QuotaExhausted instead of going over."""
        if self.limit and self.used + n > self.limit:
            raise QuotaExhausted(f"{self.name}: free calls used up for this month "
                                 f"({self.used}/{self.limit}); resets {next_reset(self.today):%d %b}")
        self.db._kv_set(self.key, str(self.used + n))

    @property
    def resets_on(self) -> date:
        return next_reset(self.today)


class ReportedQuota:
    """A quota as the provider itself reports it in response headers (RapidAPI sends
    X-RateLimit-Requests-Limit / -Remaining / -Reset on every reply). Authoritative,
    unlike a local count, and it knows the provider's own reset date."""

    def __init__(self, db, name: str):
        self.db, self.name, self.key = db, name, f"quota:{name}:reported"

    def _load(self) -> dict:
        import json
        raw = self.db._kv_get(self.key)
        return json.loads(raw) if raw else {}

    def update_from_headers(self, headers) -> None:
        import json
        from datetime import datetime, timedelta, timezone
        h = {k.lower(): v for k, v in headers.items()}
        try:
            limit = int(h["x-ratelimit-requests-limit"])
            remaining = int(h["x-ratelimit-requests-remaining"])
            reset_s = int(h.get("x-ratelimit-requests-reset", 0))
        except (KeyError, ValueError):
            return  # provider didn't send them: keep what we knew
        resets_at = (datetime.now(timezone.utc) + timedelta(seconds=reset_s)).isoformat(timespec="seconds")
        self.db._kv_set(self.key, json.dumps({"limit": limit, "remaining": remaining, "resets_at": resets_at}))

    def mark_exhausted(self) -> None:
        d = self._load()
        if d:
            d["remaining"] = 0
            import json
            self.db._kv_set(self.key, json.dumps(d))

    @property
    def known(self) -> bool:
        return bool(self._load())

    @property
    def limit(self) -> int | None:
        return self._load().get("limit")

    @property
    def remaining(self) -> int | None:
        d = self._load()
        if not d:
            return None
        return d["limit"] if self._reset_passed(d) else d["remaining"]

    @property
    def resets_on(self) -> date | None:
        from datetime import datetime
        d = self._load()
        return datetime.fromisoformat(d["resets_at"]).date() if d.get("resets_at") else None

    @staticmethod
    def _reset_passed(d: dict) -> bool:
        from datetime import datetime, timezone
        return bool(d.get("resets_at")) and datetime.fromisoformat(d["resets_at"]) <= datetime.now(timezone.utc)

    @property
    def exhausted(self) -> bool:
        return self.remaining == 0

    def message(self) -> str:
        when = f"; resets {self.resets_on:%d %b}" if self.resets_on else ""
        return f"{self.name}: monthly request quota used up ({self.limit}/{self.limit}){when}"

    def check(self) -> None:
        """Call before a request: raises instead of spending a call we know will be refused."""
        if self.exhausted:
            raise QuotaExhausted(self.message())
