"""Find a company's real job-board endpoint instead of guessing at one.

Guessed ATS endpoints fail silently - they return zero postings and the run
looks healthy. So discovery works from evidence: fetch the careers page the
registry already records, look for the fingerprints ATS vendors leave in the
markup, then prove the candidate endpoint by calling it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import yaml

from .models import Company, Recruiter
from .sources import HttpClient, build_source

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("greenhouse", re.compile(r"(?:job-)?boards(?:-api)?\.greenhouse\.io/(?:embed/job_board\?for=)?([a-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([a-z0-9_-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([a-z0-9_.-]+)", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)", re.I)),
    ("workday", re.compile(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)", re.I)),
]

FEED_LINK = re.compile(
    r'<link[^>]+type=["\']application/(?:rss|atom)\+xml["\'][^>]*href=["\']([^"\']+)',
    re.I,
)
FEED_HREF = re.compile(r'href=["\']([^"\']*(?:/feed/?|/rss/?|\.rss|jobs?\.xml)[^"\']*)', re.I)
JSONLD_JOBPOSTING = re.compile(r'"@type"\s*:\s*"JobPosting"', re.I)
JOBS_LINK = re.compile(
    r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(?:(?!</a>).){0,120}?'
    r'(job|career|opportunit|opening|position|current search)',
    re.I | re.S,
)

UNSUPPORTED = {
    "icims": re.compile(r"\.icims\.com", re.I),
    "taleo": re.compile(r"\.taleo\.net", re.I),
    "successfactors": re.compile(r"\.successfactors\.com", re.I),
    "phenom": re.compile(r"phenompeople\.com", re.I),
    "eightfold": re.compile(r"eightfold\.ai", re.I),
}


@dataclass
class Discovery:
    slug: str
    company: str
    checked: list[str] = field(default_factory=list)
    ats: dict[str, Any] = field(default_factory=dict)
    verified: bool = False
    postings: int = 0
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.verified


def _candidates_from(text: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for ats_type, pattern in PATTERNS:
        for match in pattern.finditer(text):
            if ats_type == "workday":
                tenant, host_id, site = match.group(1), match.group(2), match.group(3)
                candidate = {
                    "type": "workday",
                    "host": f"{tenant}.{host_id}.myworkdayjobs.com",
                    "tenant": tenant,
                    "site": site,
                }
            elif ats_type == "smartrecruiters":
                candidate = {"type": ats_type, "company_id": match.group(1)}
            else:
                candidate = {"type": ats_type, "token": match.group(1)}
            if candidate not in found:
                found.append(candidate)
    return found


class Discoverer:
    def __init__(self, client: HttpClient, sources_config: dict[str, Any]):
        self.client = client
        self.sources_config = sources_config

    # ------------------------------------------------------------- probing

    def _page_candidates(self, url: str, body: str) -> list[dict[str, Any]]:
        """Everything machine-readable this page offers, best format first."""
        candidates = _candidates_from(url) + _candidates_from(body)
        if JSONLD_JOBPOSTING.search(body):
            candidates.append({"type": "jsonld", "url": url})
        for pattern in (FEED_LINK, FEED_HREF):
            for href in pattern.findall(body):
                feed = urljoin(url, href)
                entry = {"type": "rss", "url": feed}
                if entry not in candidates:
                    candidates.append(entry)
        return candidates

    def _jobs_pages(self, url: str, body: str, limit: int = 4) -> list[str]:
        """Links that look like they lead to the openings page."""
        base = urlparse(url)
        found: list[str] = []
        for href, _ in JOBS_LINK.findall(body):
            absolute = urljoin(url, href.strip())
            parsed = urlparse(absolute)
            if parsed.scheme not in ("http", "https"):
                continue
            if parsed.netloc and base.netloc and parsed.netloc != base.netloc:
                continue
            absolute = absolute.split("#")[0]
            if absolute.rstrip("/") == url.rstrip("/") or absolute in found:
                continue
            found.append(absolute)
            if len(found) >= limit:
                break
        return found

    def _verify(self, owner: Company, candidate: dict[str, Any]) -> int | None:
        """Call the endpoint. Returns a posting count, or None if it did not work."""
        probe = Company(name=owner.name, slug=owner.slug, ats=candidate,
                        hq_city=owner.hq_city, hq_state=owner.hq_state,
                        careers_url=owner.careers_url)
        source = build_source(candidate["type"], self.client, self.sources_config)
        if source is None:
            return None
        try:
            return len(source.fetch(probe))
        except Exception:
            return None

    # ----------------------------------------------------------- entrypoints

    def discover_firm(self, firm: Recruiter) -> Discovery:
        """Search firms publish an openings page, not an ATS. Follow the site."""
        result = Discovery(slug=firm.slug, company=firm.name)
        start = firm.jobs_url or firm.url
        if not start:
            result.note = "no url in the registry"
            return result
        owner = firm.as_board_owner()

        pages = [start]
        visited: set[str] = set()
        while pages:
            page = pages.pop(0)
            if page in visited or len(visited) > 5:
                continue
            visited.add(page)
            try:
                final_url, body = self.client.get_text(page)
            except Exception as exc:
                result.note = f"could not read {page}: {type(exc).__name__}"
                continue
            result.checked.append(final_url)
            for candidate in self._page_candidates(final_url, body):
                count = self._verify(owner, candidate)
                if count:
                    result.ats = candidate
                    result.verified = True
                    result.postings = count
                    return result
                if count == 0 and not result.ats:
                    result.ats = candidate
                    result.note = "endpoint answered but returned no postings"
            if page == start:
                pages.extend(self._jobs_pages(final_url, body))

        if not result.ats and not result.note:
            result.note = (
                "nothing machine-readable found - the firm posts in HTML only, or "
                "does not post at all (typical for retained search)"
            )
        return result

    def discover(self, company: Company) -> Discovery:
        result = Discovery(slug=company.slug, company=company.name)
        if not company.careers_url:
            result.note = "no careers_url in the registry - add one first"
            return result
        try:
            final_url, body = self.client.get_text(company.careers_url)
        except Exception as exc:
            result.note = f"could not read {company.careers_url}: {type(exc).__name__}: {exc}"
            return result
        result.checked.append(final_url)

        candidates = self._page_candidates(final_url, body)
        if not candidates:
            for name, pattern in UNSUPPORTED.items():
                if pattern.search(final_url) or pattern.search(body):
                    result.note = (
                        f"careers site runs on {name}, which has no public JSON board. "
                        "Track this employer through data/manual_postings.json."
                    )
                    return result
            result.note = "no known ATS fingerprint on the careers page"
            return result

        for candidate in candidates:
            probe = Company(
                name=company.name, slug=company.slug, ats=candidate,
                hq_city=company.hq_city, hq_state=company.hq_state,
            )
            source = build_source(candidate["type"], self.client, self.sources_config)
            if source is None:
                continue
            try:
                jobs = source.fetch(probe)
            except Exception:
                continue
            if jobs:
                result.ats = candidate
                result.verified = True
                result.postings = len(jobs)
                return result
            result.ats = result.ats or candidate
            result.note = "endpoint answered but returned no postings"
        if not result.ats:
            result.ats = candidates[0]
            result.note = result.note or "candidate found but could not be verified"
        return result

    def verify(self, company: Company) -> Discovery:
        """Check an endpoint the registry already claims."""
        result = Discovery(slug=company.slug, company=company.name, ats=company.ats)
        source = build_source(company.ats_type, self.client, self.sources_config)
        if source is None:
            result.note = f"no adapter for ats type '{company.ats_type}'"
            return result
        try:
            jobs = source.fetch(company)
        except Exception as exc:
            result.note = f"{type(exc).__name__}: {exc}"
            return result
        result.verified = True
        result.postings = len(jobs)
        if not jobs:
            result.note = "reachable but empty - confirm the site name"
        return result


OVERRIDES_HEADER = """# Machine-written ATS endpoints, produced by
#   python -m job_agent discover --write
# Merged over data/companies.yaml at load time so the hand-maintained registry
# keeps its comments and ordering. Safe to delete and regenerate.
"""


def load_overrides(path: str | Path) -> dict[str, dict[str, Any]]:
    path = Path(path)
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        return (yaml.safe_load(handle) or {}).get("ats", {}) or {}


def save_overrides(path: str | Path, overrides: dict[str, dict[str, Any]]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump({"ats": overrides}, sort_keys=True, default_flow_style=False)
    path.write_text(OVERRIDES_HEADER + body, encoding="utf-8")
