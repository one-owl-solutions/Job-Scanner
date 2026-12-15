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


DEFAULT_MODELS = {
    "anthropic": {"profile": "claude-sonnet-5-5", "scoring": "claude-haiku-5-5"},
    "openai": {"profile": "gpt-5", "scoring": "gpt-5-mini"},
}


def _model_for(provider: str, configured: str, kind: str) -> str:
    """Use the configured model if it belongs to the active provider, else the default."""
    is_claude = configured.lower().startswith("claude")
    if configured and is_claude == (provider == "anthropic"):
        return configured
    return DEFAULT_MODELS[provider][kind]


@dataclass(frozen=True)
class Config:
    db_path: Path = field(default_factory=lambda: Path(_env("JOBBOT_DB", "data/jobbot.db")))

    # LLM: Anthropic or OpenAI, picked by LLM_PROVIDER or by whichever key is set
    # (Anthropic wins if both are set and LLM_PROVIDER is blank).
    anthropic_api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    openai_api_key: str = field(default_factory=lambda: _env("OPENAI_API_KEY"))
    llm_provider_setting: str = field(default_factory=lambda: _env("LLM_PROVIDER").lower())
    # Blank = the active provider's default. A model name for the other provider is
    # ignored (e.g. a leftover claude-* name when only an OpenAI key is set).
    profile_model: str = field(default_factory=lambda: _env("JOBBOT_PROFILE_MODEL"))
    scoring_model: str = field(default_factory=lambda: _env("JOBBOT_SCORING_MODEL"))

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

    def __post_init__(self):
        # Frozen dataclass: fill in provider-appropriate model names once.
        p = self.llm_provider
        for attr, kind in (("profile_model", "profile"), ("scoring_model", "scoring")):
            object.__setattr__(self, attr, _model_for(p, getattr(self, attr), kind))

    @property
    def llm_provider(self) -> str:
        """'anthropic' or 'openai'. Defaults to anthropic when no key is set at all."""
        if self.llm_provider_setting in DEFAULT_MODELS:
            return self.llm_provider_setting
        if self.anthropic_api_key:
            return "anthropic"
        if self.openai_api_key:
            return "openai"
        return "anthropic"

    @property
    def llm_api_key(self) -> str:
        return self.openai_api_key if self.llm_provider == "openai" else self.anthropic_api_key

    @property
    def llm_label(self) -> str:
        return "OpenAI" if self.llm_provider == "openai" else "Anthropic"

    def status(self) -> dict[str, bool]:
        """Which integrations are configured (never returns the secrets)."""
        llm_name = (f"AI scoring: {self.llm_label}" if self.llm_api_key
                    else "AI scoring (set ANTHROPIC_API_KEY or OPENAI_API_KEY)")
        return {
            llm_name: bool(self.llm_api_key),
            "JSearch (LinkedIn/Naukri/Indeed via Google Jobs)": bool(self.jsearch_api_key),
            "Adzuna": bool(self.adzuna_app_id and self.adzuna_app_key),
            "Email alerts (IMAP)": bool(self.imap_user and self.imap_password),
            "Greenhouse/Lever boards": True,  # public, no key
        }


def get_config() -> Config:
    return Config()
