"""LLM abstraction layer.

Everything model-specific is confined to this module. It targets any
OpenAI-compatible Chat Completions endpoint (OpenAI, Groq, Together,
OpenRouter, Ollama, vLLM, ...) — swap providers by changing OPENAI_BASE_URL
and LLM_MODEL in `.env`, no code changes.

Key guarantee: `structured()` always returns a validated Pydantic object or
raises `LLMError`. Callers never parse free text.
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from typing import Type, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """Raised when the LLM cannot produce a usable, validated response."""


# ---------------------------------------------------------------------------
# Token budget
# ---------------------------------------------------------------------------
def estimate_tokens(text: str) -> int:
    """Rough token count. ~4 characters per token is close enough for budgeting."""
    return max(1, len(text) // 4)


class TokenRateLimiter:
    """Sliding-window tokens-per-minute budget shared by all worker threads.

    Free API tiers (Groq's 12k TPM, for example) are small enough that a
    single application can exceed the whole minute's allowance. Waiting for
    budget *before* sending is far better than firing requests, collecting
    429s, and burning the retry budget on guesses.

    Set tokens_per_minute to 0 to disable.
    """

    def __init__(self, tokens_per_minute: int) -> None:
        self.tpm = max(0, int(tokens_per_minute))
        self._lock = threading.Lock()
        self._entries: list[tuple[float, int, int | None]] = []
        self._next_id = 0

    def _prune(self, now: float) -> None:
        cutoff = now - 60.0
        while self._entries and self._entries[0][0] < cutoff:
            self._entries.pop(0)

    def _current_usage(self) -> int:
        return sum(actual if actual is not None else est for _ts, est, actual in self._entries)

    def acquire(self, tokens: int) -> int:
        """Block until `tokens` fit inside the trailing 60-second window.

        Returns an entry index that the caller can pass to `finalize` once
        the provider's actual token count is known.
        """
        if self.tpm <= 0:
            return -1
        tokens = max(1, min(int(tokens), self.tpm))

        while True:
            with self._lock:
                now = time.monotonic()
                self._prune(now)
                used = self._current_usage()
                if used + tokens <= self.tpm:
                    idx = self._next_id
                    self._next_id += 1
                    self._entries.append((now, tokens, None))
                    return idx
                wait = 60.0 - (now - self._entries[0][0]) + 0.1 if self._entries else 0.1
            logger.info(
                "Token budget reached (%s/%s per minute) — pausing %.1fs",
                used, self.tpm, wait,
            )
            time.sleep(max(0.1, min(wait, 60.0)))

    def record_extra(self, tokens: int) -> None:
        """Top up the window when actual usage exceeded the estimate."""
        if self.tpm <= 0 or tokens <= 0:
            return
        with self._lock:
            self._entries.append((time.monotonic(), int(tokens), None))

    def finalize(self, index: int, actual_tokens: int) -> None:
        """Replace the estimated token count for a completed request."""
        if index < 0:
            return
        with self._lock:
            if index < len(self._entries):
                ts, est, _ = self._entries[index]
                self._entries[index] = (ts, est, actual_tokens)

    def reset(self) -> None:
        with self._lock:
            self._entries.clear()
            self._next_id = 0


_rate_limiter: TokenRateLimiter | None = None
_limiter_lock = threading.Lock()


def get_rate_limiter() -> TokenRateLimiter:
    global _rate_limiter
    with _limiter_lock:
        if _rate_limiter is None:
            _rate_limiter = TokenRateLimiter(settings.llm_tokens_per_minute)
        return _rate_limiter


# ---------------------------------------------------------------------------
# JSON extraction helpers
# ---------------------------------------------------------------------------
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def extract_json(text: str) -> dict:
    """Best-effort extraction of a JSON object from a model response.

    Handles: raw JSON, ```json fenced blocks, and JSON with a prose preamble.
    """
    if not text or not text.strip():
        raise LLMError("Empty response from LLM")

    cleaned = _FENCE_RE.sub("", text.strip())

    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    # Fall back to scanning for the first balanced {...} block.
    start = cleaned.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(cleaned)):
            ch = cleaned[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = cleaned[start : i + 1]
                    try:
                        data = json.loads(candidate)
                        if isinstance(data, dict):
                            return data
                    except json.JSONDecodeError:
                        break
        start = cleaned.find("{", start + 1)

    raise LLMError("Could not parse JSON from LLM response")


def _schema_hint(model: Type[BaseModel]) -> str:
    """Compact JSON-schema hint appended to the user prompt."""
    try:
        schema = model.model_json_schema()
    except Exception:  # pragma: no cover - defensive
        return ""
    return json.dumps(schema, indent=2)[:4000]


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------
class LLMClient:
    """Thin wrapper with retry/backoff and structured-output validation."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        timeout: int | None = None,
        max_retries: int | None = None,
    ) -> None:
        self.api_key = api_key or settings.openai_api_key
        self.base_url = base_url or settings.openai_base_url
        self.model = model or settings.llm_model
        self.temperature = settings.llm_temperature if temperature is None else temperature
        self.timeout = timeout or settings.llm_timeout
        self.max_retries = max_retries or settings.llm_max_retries
        self._client = None
        self._supports_json_mode = True

        if not self.api_key:
            raise LLMError(
                "No LLM API key configured. Set OPENAI_API_KEY in your .env file."
            )

    # -- lazy client -------------------------------------------------------
    @property
    def client(self):
        if self._client is None:
            try:
                from openai import OpenAI
            except ImportError as exc:  # pragma: no cover
                raise LLMError(
                    "The `openai` package is not installed. Run: pip install -r requirements.txt"
                ) from exc
            self._client = OpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=self.timeout,
                max_retries=0,  # we handle retries ourselves
            )
        return self._client

    # -- low-level call ----------------------------------------------------
    def _call(self, messages: list[dict], json_mode: bool, temperature: float) -> str:
        kwargs: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if json_mode and self._supports_json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        # Wait for token budget before sending, rather than provoking a 429.
        prompt_tokens = sum(estimate_tokens(m.get("content", "")) for m in messages)
        limiter = get_rate_limiter()
        entry_idx = limiter.acquire(prompt_tokens + settings.llm_reply_token_estimate)

        try:
            resp = self.client.chat.completions.create(**kwargs)
        except Exception as exc:
            # Some OpenAI-compatible providers reject response_format.
            if json_mode and self._supports_json_mode and _is_bad_request(exc):
                logger.info("Provider rejected JSON mode; falling back to prompt-only JSON.")
                self._supports_json_mode = False
                kwargs.pop("response_format", None)
                resp = self.client.chat.completions.create(**kwargs)
            else:
                raise

        # Replace the estimate with the provider's actual token count.
        usage = getattr(resp, "usage", None)
        actual = getattr(usage, "total_tokens", None) if usage else None
        if isinstance(actual, int) and entry_idx >= 0:
            limiter.finalize(entry_idx, actual)

        choice = resp.choices[0] if resp.choices else None
        content = (choice.message.content if choice and choice.message else "") or ""
        return content

    def _with_backoff(self, fn, *args, **kwargs):
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                last_exc = exc
                if not _is_retryable(exc) or attempt == self.max_retries - 1:
                    break

                # Prefer the provider's own advice ("Please try again in 3.63s",
                # or a Retry-After header) over a blind exponential guess.
                suggested = _suggested_retry_delay(exc)
                if suggested is not None:
                    delay = min(suggested + 0.5, 90.0)
                else:
                    delay = min(2 ** attempt, 30) + random.uniform(0, 0.75)

                logger.warning(
                    "LLM call failed (attempt %s/%s): %s — retrying in %.1fs",
                    attempt + 1,
                    self.max_retries,
                    exc,
                    delay,
                )
                time.sleep(delay)
        raise LLMError(f"LLM request failed: {last_exc}") from last_exc

    # -- public API --------------------------------------------------------
    def text(self, system: str, user: str, temperature: float | None = None) -> str:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        temp = self.temperature if temperature is None else temperature
        return self._with_backoff(self._call, messages, False, temp)

    def structured(
        self,
        system: str,
        user: str,
        schema: Type[T],
        temperature: float | None = None,
        repair_attempts: int = 1,
    ) -> T:
        """Return a validated instance of `schema`, or raise LLMError."""
        temp = self.temperature if temperature is None else temperature
        sys_prompt = (
            f"{system}\n\n"
            "OUTPUT FORMAT (strict):\n"
            "Respond with a single valid JSON object and nothing else. "
            "No markdown fences, no commentary, no trailing text.\n"
            "Conform to this JSON Schema:\n"
            f"{_schema_hint(schema)}"
        )
        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user},
        ]

        raw = self._with_backoff(self._call, messages, True, temp)

        for attempt in range(repair_attempts + 1):
            try:
                return schema.model_validate(extract_json(raw))
            except (LLMError, ValidationError) as exc:
                if attempt >= repair_attempts:
                    raise LLMError(
                        f"LLM returned data that does not match {schema.__name__}: {exc}"
                    ) from exc
                logger.info("Repairing malformed LLM output for %s", schema.__name__)
                repair = messages + [
                    {"role": "assistant", "content": raw[:6000]},
                    {
                        "role": "user",
                        "content": (
                            "Your previous response was not valid for the required schema.\n"
                            f"Error: {exc}\n\n"
                            "Reply again with ONLY the corrected JSON object."
                        ),
                    },
                ]
                raw = self._with_backoff(self._call, repair, True, 0.0)

        raise LLMError("Unreachable")  # pragma: no cover


# ---------------------------------------------------------------------------
# Error classification (kept string-based to stay SDK-version agnostic)
# ---------------------------------------------------------------------------
# Groq and others embed the wait in the message: "Please try again in 3.63s".
_RETRY_TEXT_RE = re.compile(r"try again in\s*([\d.]+)\s*(ms|s|m)\b", re.IGNORECASE)


def _suggested_retry_delay(exc: Exception) -> float | None:
    """Extract the provider's recommended wait, in seconds, if it gave one."""
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if headers:
        for key in ("retry-after", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
            raw = None
            try:
                raw = headers.get(key)
            except Exception:
                pass
            if not raw:
                continue
            parsed = _parse_duration(str(raw))
            if parsed is not None:
                return parsed

    match = _RETRY_TEXT_RE.search(str(exc))
    if match:
        value, unit = float(match.group(1)), match.group(2).lower()
        if unit == "ms":
            return value / 1000.0
        if unit == "m":
            return value * 60.0
        return value
    return None


def _parse_duration(raw: str) -> float | None:
    raw = raw.strip().lower()
    try:
        if raw.endswith("ms"):
            return float(raw[:-2]) / 1000.0
        if raw.endswith("m"):
            return float(raw[:-1]) * 60.0
        if raw.endswith("s"):
            return float(raw[:-1])
        return float(raw)
    except ValueError:
        return None


def _status_code(exc: Exception) -> int | None:
    for attr in ("status_code", "http_status", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    resp = getattr(exc, "response", None)
    val = getattr(resp, "status_code", None)
    return val if isinstance(val, int) else None


def _is_retryable(exc: Exception) -> bool:
    code = _status_code(exc)
    if code is not None:
        return code == 408 or code == 429 or code >= 500
    text = f"{type(exc).__name__} {exc}".lower()
    return any(
        k in text
        for k in ("ratelimit", "rate limit", "timeout", "timed out", "connection", "overloaded", "503")
    )


def _is_bad_request(exc: Exception) -> bool:
    code = _status_code(exc)
    if code == 400:
        return True
    return "response_format" in str(exc).lower()


# ---------------------------------------------------------------------------
# Shared singleton (thread-safe)
# ---------------------------------------------------------------------------
_client: LLMClient | None = None
_lock = threading.Lock()


def get_llm() -> LLMClient:
    global _client
    with _lock:
        if _client is None:
            _client = LLMClient()
        return _client


def reset_llm() -> None:
    """Force re-creation, e.g. after the user changes settings."""
    global _client
    with _lock:
        _client = None
