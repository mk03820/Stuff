"""The run loop: fetch every configured board, score, dedupe, remember."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from .config import Settings
from .geo import GeoResolver
from .models import Company, Job, Recruiter, ScoredJob
from .scoring import Scorer
from .sources import FetchError, HttpClient, ManualSource, build_source
from .sources.inbox import InboxError, InboxSource
from .store import Store

log = logging.getLogger(__name__)


@dataclass
class SourceReport:
    company: str
    slug: str
    ats: str
    fetched: int = 0
    error: str = ""
    channel: str = "company_board"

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
    unconfigured_firms: list[Recruiter] = field(default_factory=list)
    relationship_only: list[Recruiter] = field(default_factory=list)
    fetched: int = 0

    @property
    def new_matches(self) -> list[ScoredJob]:
        return [m for m in self.matches if m.is_new]

    @property
    def errors(self) -> list[SourceReport]:
        return [s for s in self.sources if not s.ok]

    def by_channel(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for match in self.matches:
            counts[match.job.channel] = counts.get(match.job.channel, 0) + 1
        return counts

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

    def fetch_company(
        self, company: Company, channel: str = "company_board"
    ) -> tuple[list[Job], SourceReport]:
        report = SourceReport(company=company.name, slug=company.slug,
                              ats=company.ats_type, channel=channel)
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
        only_channels: Iterable[str] | None = None,
    ) -> RunResult:
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        result = RunResult(started_at=started)
        run_id = self.store.start_run()
        wanted = set(only) if only else None

        all_jobs: list[tuple[Job, Company | None]] = []
        channels = dict(self.config.get("channels", {}))
        if only_channels:
            channels = {name: (name in only_channels) for name in
                        ("company_boards", "search_firms", "industry_boards",
                         "email", "manual")}

        # Accounting for what is and is not wired up happens either way -
        # include_boards only governs whether we go to the network.
        if channels.get("company_boards", True):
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

        all_jobs.extend(self._fetch_firms(result, wanted, channels, include_boards))

        if include_manual and channels.get("manual", True):
            manual = ManualSource.load(str(self.settings.manual_path))
            if manual:
                for job in manual:
                    job.channel = job.channel or "manual"
                result.sources.append(
                    SourceReport(company="Manual entries", slug="manual",
                                 ats="manual", fetched=len(manual), channel="manual")
                )
                all_jobs.extend((job, None) for job in manual)

        if channels.get("email", True) and self.config.get("email", {}).get("enabled"):
            all_jobs.extend(self._fetch_inbox(result))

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

    def _fetch_firms(
        self,
        result: RunResult,
        wanted: set[str] | None,
        channels: dict[str, Any],
        include_boards: bool = True,
    ) -> list[tuple[Job, Company | None]]:
        """Search firms and industry boards - where retained work surfaces."""
        collected: list[tuple[Job, Company | None]] = []
        for firm in self.settings.recruiters:
            if wanted and firm.slug not in wanted:
                continue
            enabled = (channels.get("industry_boards", True)
                       if firm.channel == "industry_board"
                       else channels.get("search_firms", True))
            if not enabled:
                continue
            if not firm.worth_scraping:
                # Firms that never post publicly are a relationship, not a fetch.
                result.relationship_only.append(firm)
                continue
            if firm.source_type in ("unknown", "", "manual"):
                result.unconfigured_firms.append(firm)
                continue
            if not include_boards:
                continue
            jobs, report = self.fetch_company(firm.as_board_owner(), firm.channel)
            for job in jobs:
                job.via = job.via or firm.name
                job.channel = firm.channel
            result.sources.append(report)
            collected.extend((job, None) for job in jobs)
        return collected

    def _fetch_inbox(self, result: RunResult) -> list[tuple[Job, Company | None]]:
        """LinkedIn alerts and recruiter mail, read from your own mailbox."""
        inbox = InboxSource(self.config["email"], state_dir=self.settings.state_dir)
        report = SourceReport(company="Inbox (LinkedIn + recruiters)", slug="inbox",
                              ats="imap", channel="email")
        try:
            jobs = inbox.fetch()
        except InboxError as exc:
            report.error = str(exc)
            result.sources.append(report)
            return []
        except Exception as exc:
            report.error = f"{type(exc).__name__}: {exc}"
            result.sources.append(report)
            return []
        report.fetched = len(jobs)
        if inbox.unparsed:
            report.error = (f"{inbox.unparsed} of {inbox.messages} message(s) could not "
                            f"be parsed - see state/unparsed/")
        result.sources.append(report)
        return [(job, None) for job in jobs]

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
