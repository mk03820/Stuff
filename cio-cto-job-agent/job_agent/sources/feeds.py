"""Adapters for the shapes search-firm and industry-board sites actually publish.

Company career sites run on a handful of ATS platforms with clean JSON APIs.
Search firms do not - they publish an "current opportunities" page built on
whatever their marketing site uses. Two formats cover most of them:

  RSS / Atom          niche job boards almost always expose a feed
  schema.org JobPosting  embedded as JSON-LD so search engines can read the
                      page. It is a published, machine-readable contract, which
                      makes it far more stable than parsing someone's markup.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable
from xml.etree import ElementTree

from ..models import Company, Job
from .base import FetchError, Source, parse_posted, strip_html

# A city is one to three capitalised words - "Boston", "New York",
# "Winston-Salem", "St. Petersburg" - so the match cannot run backwards through
# a sentence and swallow "Based in Portsmouth" or "Officer - Boston".
_CITY = r"[A-Z][A-Za-z.'\-]+(?:\s[A-Z][A-Za-z.'\-]+){0,2}"
_STATE = (r"AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|"
          r"MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|"
          r"WA|WV|WI|WY|DC")
LOCATION_RE = re.compile(rf"\b({_CITY}),\s*({_STATE})\b")
LABELLED_LOCATION_RE = re.compile(r"location[:\s]+([^\n<|]{3,60})", re.I)
# Words that are never the start of a city name. Without this, "Chief
# Information Officer Portsmouth, NH" resolves to the city "Information
# Officer Portsmouth".
CITY_STOPWORDS = {
    "a", "an", "and", "at", "based", "chief", "client", "company", "data",
    "digital", "director", "executive", "for", "group", "head", "in",
    "information", "insurance", "location", "manager", "officer", "opportunity",
    "our", "position", "president", "role", "search", "senior", "technology",
    "the", "vice", "vp", "svp", "evp", "with",
}
REMOTE_RE = re.compile(r"\b(remote|hybrid|work from home)\b", re.I)


def extract_location(*texts: str) -> str:
    """Pull a location out of free text, preferring an explicit label.

    A labelled hit is only trusted when it actually looks like a place -
    otherwise "the location of this role is flexible" would become a location.
    """
    for text in texts:
        if not text:
            continue
        labelled = LABELLED_LOCATION_RE.search(text)
        if labelled:
            candidate = labelled.group(1).strip(" .-|")
            inner = LOCATION_RE.search(candidate)
            if inner:
                city = _clean_city(inner.group(1).strip())
                if city:
                    return f"{city}, {inner.group(2)}"
            if REMOTE_RE.fullmatch(candidate.strip()):
                return candidate.strip()
        for match in LOCATION_RE.finditer(text):
            city = _clean_city(match.group(1).strip())
            if city:
                return f"{city}, {match.group(2)}"
    for text in texts:
        if text and REMOTE_RE.search(text):
            return REMOTE_RE.search(text).group(0)
    return ""


def _clean_city(city: str) -> str:
    """Trim leading title words the regex may have swept into the city."""
    words = city.split()
    while words and words[0].strip(".,'-").lower() in CITY_STOPWORDS:
        words.pop(0)
    return " ".join(words)


def _text(element: Any) -> str:
    return (element.text or "").strip() if element is not None else ""


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


class RssSource(Source):
    """RSS 2.0 or Atom feed of postings. `source: {type: rss, url: ...}`"""

    ats_type = "rss"

    def fetch(self, company: Company) -> list[Job]:
        url = company.ats.get("url")
        if not url:
            raise FetchError(f"{company.slug}: rss url missing")
        _, body = self.client.get_text(url)
        return self.parse(company, body)

    def parse(self, company: Company, body: str) -> list[Job]:
        try:
            root = ElementTree.fromstring(body.strip())
        except ElementTree.ParseError as exc:
            raise FetchError(f"{company.slug}: feed is not valid XML ({exc})") from exc

        jobs: list[Job] = []
        entries = [e for e in root.iter() if _strip_ns(e.tag) in ("item", "entry")]
        for entry in entries:
            fields: dict[str, Any] = {}
            link = ""
            for child in entry:
                tag = _strip_ns(child.tag)
                if tag == "link":
                    link = child.get("href") or _text(child) or link
                else:
                    fields.setdefault(tag, _text(child))
            title = fields.get("title", "")
            if not title:
                continue
            description = strip_html(
                fields.get("description") or fields.get("summary") or fields.get("content")
            )
            location = (
                fields.get("location")
                or extract_location(title, description)
            )
            jobs.append(Job(
                title=title,
                company=fields.get("company") or company.name,
                company_slug="",
                location_raw=location,
                url=link,
                source="rss",
                posted_at=parse_posted(fields.get("pubDate") or fields.get("published")
                                       or fields.get("updated")),
                description=description,
                via=company.name,
                channel="search_firm",
            ))
        return jobs


class JsonLdSource(Source):
    """schema.org JobPosting blocks embedded in a page.

    `source: {type: jsonld, url: https://firm.example/opportunities}`
    """

    ats_type = "jsonld"

    SCRIPT_RE = re.compile(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        re.I | re.S,
    )

    def fetch(self, company: Company) -> list[Job]:
        url = company.ats.get("url") or company.careers_url
        if not url:
            raise FetchError(f"{company.slug}: jsonld url missing")
        _, body = self.client.get_text(url)
        return self.parse(company, body)

    def parse(self, company: Company, body: str) -> list[Job]:
        jobs: list[Job] = []
        for block in self.SCRIPT_RE.findall(body):
            try:
                payload = json.loads(block.strip())
            except json.JSONDecodeError:
                continue
            for posting in self._walk(payload):
                job = self._to_job(company, posting)
                if job:
                    jobs.append(job)
        return jobs

    def _walk(self, node: Any) -> Iterable[dict]:
        """JobPostings hide inside @graph, ItemList and plain arrays."""
        if isinstance(node, list):
            for item in node:
                yield from self._walk(item)
        elif isinstance(node, dict):
            types = node.get("@type") or node.get("type") or ""
            types = types if isinstance(types, list) else [types]
            if any(str(t).lower() == "jobposting" for t in types):
                yield node
            for key in ("@graph", "itemListElement", "item", "mainEntity"):
                if key in node:
                    yield from self._walk(node[key])

    def _to_job(self, company: Company, posting: dict) -> Job | None:
        title = posting.get("title") or posting.get("name") or ""
        if not title:
            return None
        organization = posting.get("hiringOrganization") or {}
        if isinstance(organization, str):
            employer = organization
        else:
            employer = organization.get("name", "")
        return Job(
            title=strip_html(title, 200),
            company=employer or company.name,
            location_raw=self._location(posting),
            url=posting.get("url") or posting.get("sameAs") or "",
            source="jsonld",
            posted_at=parse_posted(posting.get("datePosted")),
            description=strip_html(posting.get("description")),
            department=strip_html(posting.get("occupationalCategory") or "", 120),
            remote=str(posting.get("jobLocationType", "")).lower().startswith("telecommute"),
            via=company.name,
            channel="search_firm",
        )

    @staticmethod
    def _location(posting: dict) -> str:
        locations = posting.get("jobLocation") or []
        if isinstance(locations, dict):
            locations = [locations]
        parts: list[str] = []
        for location in locations:
            if isinstance(location, str):
                parts.append(location)
                continue
            address = location.get("address") or {}
            if isinstance(address, str):
                parts.append(address)
                continue
            city = address.get("addressLocality", "")
            region = address.get("addressRegion", "")
            joined = ", ".join(p for p in (city, region) if p)
            if joined:
                parts.append(joined)
        if not parts and str(posting.get("jobLocationType", "")).lower().startswith("telecommute"):
            return "Remote"
        return "; ".join(dict.fromkeys(parts))
