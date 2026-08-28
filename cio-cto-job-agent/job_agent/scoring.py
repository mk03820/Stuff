"""Turn a raw posting into a ranked, explained match."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .models import Company, GeoMatch, Job, ScoredJob

FORTUNE_MENTION = re.compile(r"\bfortune\s*(100|250|500|1000)\b", re.I)
CONFIDENTIAL_HINTS = re.compile(
    r"\b(our client|confidential (?:client|search)|client is a|a leading|"
    r"top-?\s?\d+|retained search|undisclosed)\b", re.I
)
RECRUITER_CHANNELS = {"search_firm", "industry_board", "email"}

DIVISIONAL_HINTS = re.compile(
    r"\b(divisional|regional|deputy|associate|assistant|business unit|segment|"
    r"field|interim|acting)\b",
    re.I,
)
HQ_HINTS = re.compile(r"\b(enterprise|corporate|group|global)\b", re.I)


def _compile(patterns: Iterable[str]) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in patterns]


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    for candidate in (text, text[:19], text[:10]):
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


class Scorer:
    def __init__(self, config: dict[str, Any], companies: list[Company]):
        search = config["search"]
        self.config = config
        self.companies = companies
        self.by_slug = {c.slug: c for c in companies}
        self.target = _compile(search["target_titles"])
        self.adjacent = _compile(search["adjacent_titles"])
        self.excluded = _compile(search["exclude_titles"])
        self.industry_terms = _compile(rf"\b{t}\b" for t in search["industry_terms"])
        self.exclude_terms = _compile(rf"\b{t}\b" for t in search["exclude_terms"])
        self.scoring = config["scoring"]
        self.max_age_days = int(search.get("max_age_days") or 0)
        self.min_industry_score = float(search.get("min_industry_score") or 0)

    # ------------------------------------------------------------- components

    def match_company(self, job: Job) -> Company | None:
        if job.company_slug and job.company_slug in self.by_slug:
            return self.by_slug[job.company_slug]
        for company in self.companies:
            if company.matches_name(job.company):
                return company
        return None

    def score_title(self, title: str) -> tuple[float, str, list[str]]:
        flags: list[str] = []
        for pattern in self.excluded:
            if pattern.search(title):
                return 0.0, "excluded", [f"title excluded by /{pattern.pattern}/"]
        for pattern in self.target:
            if pattern.search(title):
                return self.scoring["title_scores"]["target"], "target", flags
        for pattern in self.adjacent:
            if pattern.search(title):
                return self.scoring["title_scores"]["adjacent"], "adjacent", ["adjacent seat"]
        return 0.0, "none", []

    def score_industry(self, job: Job, company: Company | None) -> tuple[float, list[str]]:
        if company is not None:
            return 1.0, [f"registry employer ({company.segment or 'insurance'})"]
        haystack = " ".join([job.company, job.title, job.department, job.description[:4000]])
        hits = {p.pattern for p in self.industry_terms if p.search(haystack)}
        if re.search(r"\b(insurance|assurance|mutual|underwriters|indemnity|casualty)\b",
                     job.company, re.I):
            return 0.9, ["insurance in the employer name"]
        if len(hits) >= 3:
            return 0.75, [f"{len(hits)} insurance terms in the posting"]
        if len(hits) == 2:
            return 0.55, ["2 insurance terms in the posting"]
        if len(hits) == 1:
            return 0.30, ["1 insurance term in the posting"]
        return 0.0, []

    def score_company(self, company: Company | None, job: Job | None = None) -> tuple[float, list[str]]:
        if company is None:
            return self._score_undisclosed_employer(job)
        band_scores = self.scoring["company_scores"]
        if company.fortune_band in band_scores:
            return band_scores[company.fortune_band], [f"Fortune {company.fortune_band}"]
        band = company.fortune_band or "unknown"
        return (
            self.scoring["unranked_registry_score"],
            [f"Fortune band '{band}' - not a confirmed Fortune 1000 employer"],
        )

    def _score_undisclosed_employer(self, job: Job | None) -> tuple[float, list[str]]:
        """An unnamed employer means something different from a search firm.

        A retained search posted as "our client, a Fortune 500 carrier" is the
        target of this search, not noise - so it gets a floor rather than the
        unknown-employer score, and the report flags it as undisclosed.
        """
        if job is None:
            return self.scoring["unknown_company_score"], ["employer not in the registry"]
        haystack = f"{job.company} {job.title} {job.description[:4000]}"
        if FORTUNE_MENTION.search(haystack):
            return (
                self.scoring.get("fortune_mention_score", 0.85),
                [f"posting names a {FORTUNE_MENTION.search(haystack).group(0)} employer"],
            )
        if job.channel in RECRUITER_CHANNELS and CONFIDENTIAL_HINTS.search(haystack):
            return (
                self.scoring.get("confidential_client_score", 0.55),
                [f"confidential client via {job.via or 'a search firm'}"],
            )
        if job.channel in RECRUITER_CHANNELS:
            return (
                self.scoring.get("confidential_client_score", 0.55) * 0.8,
                [f"employer not named in the {job.channel.replace('_', ' ')} listing"],
            )
        return self.scoring["unknown_company_score"], ["employer not in the registry"]

    # ------------------------------------------------------------------ score

    def score(self, job: Job, geo: GeoMatch, company: Company | None = None) -> ScoredJob:
        company = company if company is not None else self.match_company(job)
        reasons: list[str] = []
        flags: list[str] = []

        title_score, title_kind, title_notes = self.score_title(job.title)
        reasons.extend(title_notes)
        industry_score, industry_notes = self.score_industry(job, company)
        reasons.extend(industry_notes)
        company_score, company_notes = self.score_company(company, job)
        reasons.extend(company_notes)
        geo_score = self.scoring["geo_scores"].get(geo.tier, 0.0)
        reasons.append(geo.label)

        weights = self.scoring["weights"]
        total = (
            weights["title"] * title_score
            + weights["geo"] * geo_score
            + weights["industry"] * industry_score
            + weights["company"] * company_score
        )

        bonuses = self.scoring.get("bonuses", {})
        if company and geo.city:
            local = {(s["city"].lower(), s["state"]) for s in company.sites}
            local.add((company.hq_city.lower(), company.hq_state))
            if (geo.city.lower(), geo.state.lower()) in local:
                total += bonuses.get("hq_role", 0.0)
                reasons.append("posted at a known office of the employer")
        if DIVISIONAL_HINTS.search(job.title):
            total += bonuses.get("divisional_penalty", 0.0)
            flags.append("not clearly the enterprise-level seat")
        if HQ_HINTS.search(job.title):
            reasons.append("enterprise-scope title")
        if job.via:
            reasons.append(f"surfaced via {job.via}")
        if company is None and job.channel in RECRUITER_CHANNELS:
            flags.append("employer not disclosed - confirm before spending time on it")
        if job.channel == "email":
            flags.append("parsed from an email alert - verify the details on the posting")

        # Hard disqualifiers
        if title_kind in {"excluded", "none"}:
            total = 0.0
            flags.append("title is not a CIO/CTO-class seat")
        if industry_score < self.min_industry_score:
            total = 0.0
            flags.append("no insurance-industry signal in the posting")
        if geo.tier == "out_of_scope":
            total = 0.0
            flags.append("outside the east coast travel envelope")
        haystack = f"{job.title} {job.company} {job.description[:4000]}"
        for pattern in self.exclude_terms:
            if pattern.search(haystack):
                total = 0.0
                flags.append(f"excluded term /{pattern.pattern}/")
        if self.scoring.get("require_fortune_1000") and not (company and company.is_fortune_1000):
            total = 0.0
            flags.append("not a confirmed Fortune 1000 employer")
        if self.max_age_days:
            posted = _parse_date(job.posted_at)
            if posted and posted < datetime.now(timezone.utc) - timedelta(days=self.max_age_days):
                total = 0.0
                flags.append(f"posting older than {self.max_age_days} days")
        if geo.tier == "unknown":
            flags.append("location could not be resolved - check the posting")

        return ScoredJob(
            job=job,
            geo=geo,
            company=company,
            score=max(0.0, min(1.0, total)),
            title_score=title_score,
            geo_score=geo_score,
            industry_score=industry_score,
            company_score=company_score,
            reasons=list(dict.fromkeys(reasons)),
            flags=flags,
        )
