"""The run loop: fetch every configured board, score, dedupe, remember."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from .config import Settings
from .geo import GeoResolver
from .models import Company, Job, ScoredJob
from .scoring import Scorer
from .sources import FetchError, HttpClient, ManualSource, build_source
from .store import Store

log = logging.getLogger(__name__)


@dataclass
class SourceReport:
    company: str
    slug: str
    ats: str
    fetched: int = 0
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


@dataclass
class RunResult:
    started_at: str
    matches: list[ScoredJob] = field(default_factory=list)
    watchlist: list[ScoredJob] = field(default_factory=list)
    sources: list[SourceReport] = field(default_factory=list)
    unconfigured: list[Company] = field(default_factory=list)
    fetched: int = 0

    @property
    def new_matches(self) -> list[ScoredJob]:
        return [m for m in self.matches if m.is_new]

    @property
    def errors(self) -> list[SourceReport]:
        return [s for s in self.sources if not s.ok]

    def by_tier(self) -> dict[str, list[ScoredJob]]:
        buckets: dict[str, list[ScoredJob]] = {}
        for match in self.matches:
            buckets.setdefault(match.geo.tier, []).append(match)
        return buckets


class Agent:
    def __init__(self, settings: Settings, store: Store | None = None):
        self.settings = settings
        self.config = settings.config
        self.resolver = GeoResolver(settings.gazetteer, self.config["travel"])
        self.scorer = Scorer(self.config, settings.companies)
        self.client = HttpClient(self.config["sources"])
        self.store = store if store is not None else Store(settings.db_path)

    # ------------------------------------------------------------------ fetch

    def fetch_company(self, company: Company) -> tuple[list[Job], SourceReport]:
        report = SourceReport(company=company.name, slug=company.slug, ats=company.ats_type)
        source = build_source(company.ats_type, self.client, self.config["sources"])
        if source is None:
            report.error = f"no adapter for ats type '{company.ats_type}'"
            return [], report
        try:
            jobs = source.fetch(company)
        except FetchError as exc:
            report.error = str(exc)
            return [], report
        except Exception as exc:  # never let one board kill the run
            report.error = f"{type(exc).__name__}: {exc}"
            return [], report
        report.fetched = len(jobs)
        return jobs, report

    # ------------------------------------------------------------------- run

    def run(
        self,
        only: Iterable[str] | None = None,
        include_manual: bool = True,
        include_boards: bool = True,
    ) -> RunResult:
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        result = RunResult(started_at=started)
        run_id = self.store.start_run()
        wanted = set(only) if only else None

        all_jobs: list[tuple[Job, Company | None]] = []
        for company in self.settings.companies:
            if wanted and company.slug not in wanted:
                continue
            if company.ats_type in ("unknown", "", "manual"):
                result.unconfigured.append(company)
                continue
            if not include_boards:
                continue
            jobs, report = self.fetch_company(company)
            result.sources.append(report)
            all_jobs.extend((job, company) for job in jobs)

        if include_manual:
            manual = ManualSource.load(str(self.settings.manual_path))
            if manual:
                result.sources.append(
                    SourceReport(company="Manual entries", slug="manual",
                                 ats="manual", fetched=len(manual))
                )
                all_jobs.extend((job, None) for job in manual)

        result.fetched = len(all_jobs)
        scored = self._score_all(all_jobs)
        self._split(result, scored)

        self.store.finish_run(
            run_id,
            fetched=result.fetched,
            matched=len(result.matches),
            new_matches=len(result.new_matches),
            errors=len(result.errors),
        )
        return result

    def _score_all(self, jobs: list[tuple[Job, Company | None]]) -> list[ScoredJob]:
        best: dict[str, ScoredJob] = {}
        for job, company in jobs:
            if not job.title:
                continue
            resolved = company or self.scorer.match_company(job)
            geo = self.resolver.resolve(job.location_raw, resolved)
            scored = self.scorer.score(job, geo, resolved)
            existing = best.get(job.fingerprint)
            if existing is None or scored.score > existing.score:
                best[job.fingerprint] = scored
        return sorted(best.values(), key=lambda s: s.score, reverse=True)

    def _split(self, result: RunResult, scored: list[ScoredJob]) -> None:
        search = self.config["search"]
        min_score = float(search["min_score"])
        watch_score = float(search["watchlist_score"])
        ignored = self.store.ignored_fingerprints()

        for item in scored:
            if item.job.fingerprint in ignored:
                continue
            if item.score >= min_score:
                result.matches.append(self.store.record(item))
            elif item.score >= watch_score:
                result.watchlist.append(item)
