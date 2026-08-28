"""Core data structures shared across the pipeline."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Iterable


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


FORTUNE_BANDS = ("top100", "top250", "top500", "top1000")


@dataclass
class Company:
    """A target employer from the curated registry."""

    name: str
    slug: str
    hq_city: str = ""
    hq_state: str = ""
    segment: str = ""              # p&c, life, health, broker, reinsurance, ...
    fortune_band: str = ""         # top100 | top250 | top500 | top1000 | unverified | outside
    priority: str = ""             # high | medium | low - a human hint, not a score
    sites: list[dict[str, str]] = field(default_factory=list)
    careers_url: str = ""
    ats: dict[str, Any] = field(default_factory=dict)
    aliases: list[str] = field(default_factory=list)
    notes: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Company":
        hq = raw.get("hq") or {}
        return cls(
            name=raw["name"],
            slug=raw["slug"],
            hq_city=hq.get("city", ""),
            hq_state=(hq.get("state", "") or "").lower(),
            segment=raw.get("segment", ""),
            fortune_band=raw.get("fortune_band", ""),
            priority=raw.get("priority", ""),
            sites=[
                {"city": s.get("city", ""), "state": (s.get("state", "") or "").lower()}
                for s in (raw.get("sites") or [])
            ],
            careers_url=raw.get("careers_url", ""),
            ats=raw.get("ats") or {"type": "unknown"},
            aliases=raw.get("aliases") or [],
            notes=raw.get("notes", ""),
        )

    @property
    def is_fortune_1000(self) -> bool:
        return self.fortune_band in FORTUNE_BANDS

    @property
    def ats_type(self) -> str:
        return (self.ats or {}).get("type", "unknown")

    def has_site_in(self, states: Iterable[str]) -> bool:
        wanted = {s.lower() for s in states}
        if self.hq_state in wanted:
            return True
        return any(site.get("state", "") in wanted for site in self.sites)

    def matches_name(self, text: str) -> bool:
        haystack = _norm(text)
        for candidate in [self.name, *self.aliases]:
            needle = _norm(candidate)
            if needle and needle in haystack:
                return True
        return False


@dataclass
class Job:
    """A normalized posting, before scoring."""

    title: str
    company: str
    location_raw: str
    url: str
    source: str
    company_slug: str = ""
    posted_at: str | None = None      # ISO-8601 when the board gives us one
    description: str = ""
    department: str = ""
    remote: bool = False
    fetched_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    @property
    def fingerprint(self) -> str:
        """Stable id used to recognize the same posting across runs and boards."""
        basis = "|".join(
            [_norm(self.company), _norm(self.title), _norm(self.location_raw)]
        )
        return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["fingerprint"] = self.fingerprint
        return data


@dataclass
class GeoMatch:
    """Where a posting sits relative to the Portland/Boston home base."""

    tier: str                  # commute | drive_overnight | fly | out_of_scope | unknown
    label: str
    city: str = ""
    state: str = ""
    miles_from_portland: float | None = None
    miles_from_boston: float | None = None
    corridor_miles: float | None = None   # distance to the nearest scoped corridor
    drive_minutes_portland: int | None = None
    drive_minutes_boston: int | None = None
    remote: bool = False
    confidence: str = "high"   # high | medium | low


@dataclass
class ScoredJob:
    """A posting plus everything the ranking decided about it."""

    job: Job
    geo: GeoMatch
    company: Company | None
    score: float
    title_score: float
    geo_score: float
    industry_score: float
    company_score: float
    reasons: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    is_new: bool = True
    first_seen: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.job.to_dict(),
            "score": round(self.score, 3),
            "tier": self.geo.tier,
            "tier_label": self.geo.label,
            "geo_city": self.geo.city,
            "geo_state": self.geo.state,
            "miles_from_portland": self.geo.miles_from_portland,
            "miles_from_boston": self.geo.miles_from_boston,
            "geo_confidence": self.geo.confidence,
            "drive_minutes_portland": self.geo.drive_minutes_portland,
            "drive_minutes_boston": self.geo.drive_minutes_boston,
            "remote": self.job.remote or self.geo.remote,
            "fortune_band": self.company.fortune_band if self.company else "",
            "company_priority": self.company.priority if self.company else "",
            "segment": self.company.segment if self.company else "",
            "title_score": round(self.title_score, 3),
            "geo_score": round(self.geo_score, 3),
            "industry_score": round(self.industry_score, 3),
            "company_score": round(self.company_score, 3),
            "reasons": self.reasons,
            "flags": self.flags,
            "is_new": self.is_new,
            "first_seen": self.first_seen,
        }
