"""Central configuration.

Every tunable value lives here and is sourced from environment variables so
that no secret is ever hard-coded. Import `settings` anywhere in the app.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # --- paths -------------------------------------------------------------
    base_dir: Path = BASE_DIR
    data_dir: Path = BASE_DIR / "data"
    resume_dir: Path = BASE_DIR / "data" / "resumes"
    prompt_dir: Path = BASE_DIR / "app" / "prompts"

    # --- LLM ---------------------------------------------------------------
    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", "").strip())
    openai_base_url: str = field(
        default_factory=lambda: os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()
    )
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", "gpt-4o-mini").strip())
    llm_temperature: float = field(default_factory=lambda: _float("LLM_TEMPERATURE", 0.4))
    llm_timeout: int = field(default_factory=lambda: _int("LLM_TIMEOUT", 90))
    llm_max_retries: int = field(default_factory=lambda: _int("LLM_MAX_RETRIES", 6))
    # Tokens-per-minute ceiling shared across worker threads. 0 disables the
    # throttle. Set this to slightly below your provider's TPM limit.
    llm_tokens_per_minute: int = field(
        default_factory=lambda: _int("LLM_TOKENS_PER_MINUTE", 0)
    )
    # Budget reserved for the model's reply, since it isn't known in advance.
    llm_reply_token_estimate: int = field(
        default_factory=lambda: _int("LLM_REPLY_TOKEN_ESTIMATE", 500)
    )
    # Caps on how much source text is pasted into prompts. Lower these on
    # small free tiers; it is the single biggest lever on token usage.
    resume_snippet_chars: int = field(
        default_factory=lambda: _int("RESUME_SNIPPET_CHARS", 4000)
    )
    job_description_chars: int = field(
        default_factory=lambda: _int("JOB_DESCRIPTION_CHARS", 8000)
    )

    # --- Google ------------------------------------------------------------
    google_client_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_ID", "").strip())
    google_client_secret: str = field(
        default_factory=lambda: os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    )
    google_redirect_uri: str = field(
        default_factory=lambda: os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:8501/").strip()
    )

    # --- database ----------------------------------------------------------
    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///data/app.db").strip()
    )

    # --- pipeline ----------------------------------------------------------
    max_concurrent_applications: int = field(
        default_factory=lambda: _int("MAX_CONCURRENT_APPLICATIONS", 3)
    )
    max_revisions: int = field(default_factory=lambda: _int("MAX_REVISIONS", 2))
    critic_approval_threshold: int = field(
        default_factory=lambda: _int("CRITIC_APPROVAL_THRESHOLD", 7)
    )
    email_min_words: int = field(default_factory=lambda: _int("EMAIL_MIN_WORDS", 100))
    email_max_words: int = field(default_factory=lambda: _int("EMAIL_MAX_WORDS", 400))

    # --- optional web research --------------------------------------------
    enable_web_research: bool = field(default_factory=lambda: _bool("ENABLE_WEB_RESEARCH", False))
    web_research_timeout: int = field(default_factory=lambda: _int("WEB_RESEARCH_TIMEOUT", 10))

    # --- Gmail scopes ------------------------------------------------------
    # gmail.compose is the narrowest scope that allows creating drafts.
    gmail_scopes: tuple = ("https://www.googleapis.com/auth/gmail.compose",)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.resume_dir.mkdir(parents=True, exist_ok=True)

    @property
    def sqlalchemy_url(self) -> str:
        """Resolve a relative sqlite path against the project root."""
        url = self.database_url
        prefix = "sqlite:///"
        if url.startswith(prefix):
            raw = url[len(prefix) :]
            p = Path(raw)
            if not p.is_absolute():
                p = self.base_dir / p
            p.parent.mkdir(parents=True, exist_ok=True)
            return f"{prefix}{p}"
        return url

    @property
    def llm_configured(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def google_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


settings = Settings()
settings.ensure_dirs()


def load_prompt(name: str) -> str:
    """Read a prompt template from app/prompts/<name>.txt."""
    path = settings.prompt_dir / f"{name}.txt"
    if not path.exists():
        raise FileNotFoundError(f"Prompt template not found: {path}")
    return path.read_text(encoding="utf-8")
