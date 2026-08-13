"""Optional web fetching for company context.

Disabled by default (ENABLE_WEB_RESEARCH=false). The Excel "Company
Description" column is the authoritative source; this only supplements it when
a URL is supplied, so bulk runs don't fire hundreds of HTTP requests.

Failures are always soft — a failed fetch returns empty text, never an error.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

from app.config import settings

logger = logging.getLogger(__name__)

MAX_CHARS = 6000
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; AIJobAgent/1.0; personal job-application assistant)"
    )
}


def _valid_url(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url)
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)
    except Exception:
        return False


def fetch_page_text(url: str, timeout: int | None = None) -> tuple[str, str]:
    """Return (text, error). Never raises."""
    if not _valid_url(url):
        return "", "Invalid URL"

    try:
        import requests
        from bs4 import BeautifulSoup
    except ImportError:
        return "", "requests/beautifulsoup4 not installed"

    try:
        resp = requests.get(
            url, headers=HEADERS, timeout=timeout or settings.web_research_timeout
        )
        if resp.status_code >= 400:
            return "", f"HTTP {resp.status_code}"
        ctype = resp.headers.get("content-type", "")
        if "html" not in ctype and "text" not in ctype:
            return "", f"Unsupported content type: {ctype or 'unknown'}"

        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "svg"]):
            tag.decompose()

        text = soup.get_text(separator="\n")
        text = re.sub(r"\n{2,}", "\n", text)
        text = re.sub(r"[ \t]{2,}", " ", text).strip()
        if not text:
            return "", "No readable text found"
        return text[:MAX_CHARS], ""
    except Exception as exc:  # network errors, TLS, DNS, timeouts...
        logger.info("Web research failed for %s: %s", url, exc)
        return "", f"Could not fetch page: {type(exc).__name__}"


def gather_web_context(company_url: str = "", job_url: str = "") -> tuple[str, list[str], list[str]]:
    """Fetch supplied URLs. Returns (combined_text, sources, errors)."""
    if not settings.enable_web_research:
        return "", [], []

    chunks: list[str] = []
    sources: list[str] = []
    errors: list[str] = []

    for url in [u for u in (company_url, job_url) if u]:
        text, err = fetch_page_text(url)
        if text:
            chunks.append(f"--- CONTENT FETCHED FROM {url} ---\n{text}")
            sources.append(url)
        elif err:
            errors.append(f"{url}: {err}")

    return "\n\n".join(chunks), sources, errors
