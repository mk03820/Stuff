"""Shared plumbing for the job-board adapters."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from ..models import Company, Job

log = logging.getLogger(__name__)


class FetchError(RuntimeError):
    """A board could not be read. Never fatal - one bad board must not stop a run."""


class HttpClient:
    """Small, polite HTTP wrapper: one session, bounded retries, a delay between calls."""

    def __init__(self, config: dict[str, Any]):
        self.timeout = float(config.get("request_timeout_seconds", 20))
        self.max_retries = int(config.get("max_retries", 2))
        self.backoff = float(config.get("retry_backoff_seconds", 2))
        self.delay = float(config.get("polite_delay_seconds", 0.7))
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": config.get("user_agent", "cio-cto-job-agent/0.1"),
            "Accept": "application/json",
        })
        self._last_call = 0.0

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_call
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_call = time.monotonic()

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                response = self.session.request(
                    method, url, timeout=self.timeout, **kwargs
                )
                if response.status_code == 404:
                    raise FetchError(f"404 from {url}")
                if response.status_code == 429 or response.status_code >= 500:
                    raise FetchError(f"HTTP {response.status_code} from {url}")
                response.raise_for_status()
                return response.json()
            except FetchError as exc:
                last_error = exc
                if "404" in str(exc):
                    raise
            except Exception as exc:  # network error, bad JSON, ...
                last_error = exc
            if attempt < self.max_retries:
                time.sleep(self.backoff * (attempt + 1))
        raise FetchError(f"{url}: {last_error}")

    def get(self, url: str, **kwargs: Any) -> Any:
        return self.request("GET", url, **kwargs)

    def get_text(self, url: str, **kwargs: Any) -> tuple[str, str]:
        """Fetch a page as text. Returns (final_url, body) - used by discovery."""
        self._throttle()
        response = self.session.get(
            url,
            timeout=self.timeout,
            allow_redirects=True,
            headers={"Accept": "text/html,application/xhtml+xml"},
            **kwargs,
        )
        response.raise_for_status()
        return response.url, response.text

    def post(self, url: str, **kwargs: Any) -> Any:
        return self.request("POST", url, **kwargs)


_RELATIVE = re.compile(r"posted\s+(\d+)\+?\s+days?\s+ago", re.I)


def parse_posted(value: Any) -> str | None:
    """Normalize the many date shapes boards emit into an ISO-8601 string."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):  # Lever uses epoch milliseconds
        seconds = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(timespec="seconds")
    text = str(value).strip()
    lowered = text.lower()
    today = datetime.now(timezone.utc)
    if "today" in lowered or "just posted" in lowered:
        return today.isoformat(timespec="seconds")
    if "yesterday" in lowered:
        return (today - timedelta(days=1)).isoformat(timespec="seconds")
    match = _RELATIVE.search(lowered)
    if match:
        return (today - timedelta(days=int(match.group(1)))).isoformat(timespec="seconds")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if not parsed.tzinfo:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat(timespec="seconds")
    except ValueError:
        pass
    try:  # RSS and email use RFC 822: "Mon, 17 Aug 2026 09:00:00 GMT"
        from email.utils import parsedate_to_datetime

        parsed = parsedate_to_datetime(text)
        if parsed is None:
            return None
        if not parsed.tzinfo:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return None


_TAGS = re.compile(r"<[^>]+>")


def strip_html(text: str | None, limit: int = 6000) -> str:
    if not text:
        return ""
    import html as html_module

    # Unescape first: Greenhouse serves its job content HTML-escaped, so the
    # tags only become strippable after a round of unescaping.
    plain = _TAGS.sub(" ", html_module.unescape(text))
    return re.sub(r"\s+", " ", html_module.unescape(plain)).strip()[:limit]


class Source:
    """Base adapter. Subclasses implement fetch() for one company's board."""

    ats_type = "base"

    def __init__(self, client: HttpClient, config: dict[str, Any]):
        self.client = client
        self.config = config

    def fetch(self, company: Company) -> list[Job]:  # pragma: no cover - interface
        raise NotImplementedError

    @staticmethod
    def _job(company: Company, **kwargs: Any) -> Job:
        kwargs.setdefault("company", company.name)
        kwargs.setdefault("company_slug", company.slug)
        return Job(**kwargs)
