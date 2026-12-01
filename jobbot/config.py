"""Settings loaded from environment (.env). Secrets never live in code or the DB."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # dotenv is optional
    pass


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Config:
    db_path: Path = field(default_factory=lambda: Path(_env("JOBBOT_DB", "data/jobbot.db")))

    # LLM
    anthropic_api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    profile_model: str = field(default_factory=lambda: _env("JOBBOT_PROFILE_MODEL", "claude-sonnet-5-5"))
    scoring_model: str = field(default_factory=lambda: _env("JOBBOT_SCORING_MODEL", "claude-haiku-5-5"))

    # Housekeeping: postings older than this are archived (text and scores dropped).
    max_job_age_days: int = field(default_factory=lambda: int(_env("JOBBOT_MAX_AGE_DAYS", "30") or 30))
    # How many search runs a new application keeps steering the scorer for (0 = off).
    applied_signal_rounds: int = field(default_factory=lambda: int(_env("JOBBOT_APPLIED_SIGNAL_ROUNDS", "2") or 0))

    # Sources
    jsearch_api_key: str = field(default_factory=lambda: _env("JSEARCH_API_KEY"))
    # Older .env files set JSEARCH_HOST=jsearch.p.rapidapi.com instead of JSEARCH_PROVIDER.
    jsearch_provider: str = field(default_factory=lambda: _env(
        "JSEARCH_PROVIDER", "rapidapi" if "rapidapi" in _env("JSEARCH_HOST") else "openwebninja"))
    jsearch_base_url: str = field(default_factory=lambda: _env("JSEARCH_BASE_URL"))  # override if the URL changes
    adzuna_app_id: str = field(default_factory=lambda: _env("ADZUNA_APP_ID"))
    adzuna_app_key: str = field(default_factory=lambda: _env("ADZUNA_APP_KEY"))
    # Free-tier cap tracked locally; 0 = no cap.
    adzuna_monthly_limit: int = field(default_factory=lambda: int(_env("ADZUNA_MONTHLY_LIMIT", "25") or 0))
    country: str = field(default_factory=lambda: _env("JOBBOT_COUNTRY", "in"))  # ISO code for JSearch + Adzuna

    imap_host: str = field(default_factory=lambda: _env("IMAP_HOST", "imap.gmail.com"))
    imap_user: str = field(default_factory=lambda: _env("IMAP_USER"))
    imap_password: str = field(default_factory=lambda: _env("IMAP_APP_PASSWORD"))

    def status(self) -> dict[str, bool]:
        """Which integrations are configured (never returns the secrets)."""
        return {
            "Anthropic (LLM)": bool(self.anthropic_api_key),
            "JSearch (LinkedIn/Naukri/Indeed via Google Jobs)": bool(self.jsearch_api_key),
            "Adzuna": bool(self.adzuna_app_id and self.adzuna_app_key),
            "Email alerts (IMAP)": bool(self.imap_user and self.imap_password),
            "Greenhouse/Lever boards": True,  # public, no key
        }


def get_config() -> Config:
    return Config()
