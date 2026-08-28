"""Adapters for the public job-board APIs the target employers actually use."""

from __future__ import annotations

from typing import Any

from ..models import Company, Job
from .base import FetchError, Source, parse_posted, strip_html


class GreenhouseSource(Source):
    """https://boards-api.greenhouse.io/v1/boards/<token>/jobs"""

    ats_type = "greenhouse"

    def fetch(self, company: Company) -> list[Job]:
        token = company.ats.get("token")
        if not token:
            raise FetchError(f"{company.slug}: greenhouse token missing")
        payload = self.client.get(
            f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
        )
        jobs = []
        for row in payload.get("jobs", []):
            jobs.append(self._job(
                company,
                title=row.get("title", ""),
                location_raw=(row.get("location") or {}).get("name", ""),
                url=row.get("absolute_url", ""),
                source="greenhouse",
                posted_at=parse_posted(row.get("updated_at") or row.get("first_published")),
                description=strip_html(row.get("content")),
                department=", ".join(
                    d.get("name", "") for d in (row.get("departments") or [])
                ),
            ))
        return jobs


class LeverSource(Source):
    """https://api.lever.co/v0/postings/<token>?mode=json"""

    ats_type = "lever"

    def fetch(self, company: Company) -> list[Job]:
        token = company.ats.get("token")
        if not token:
            raise FetchError(f"{company.slug}: lever token missing")
        payload = self.client.get(f"https://api.lever.co/v0/postings/{token}?mode=json")
        jobs = []
        for row in payload or []:
            categories = row.get("categories") or {}
            jobs.append(self._job(
                company,
                title=row.get("text", ""),
                location_raw=categories.get("location", ""),
                url=row.get("hostedUrl", ""),
                source="lever",
                posted_at=parse_posted(row.get("createdAt")),
                description=strip_html(row.get("descriptionPlain") or row.get("description")),
                department=categories.get("team", ""),
                remote=str(categories.get("commitment", "")).lower() == "remote",
            ))
        return jobs


class AshbySource(Source):
    """https://api.ashbyhq.com/posting-api/job-board/<token>"""

    ats_type = "ashby"

    def fetch(self, company: Company) -> list[Job]:
        token = company.ats.get("token")
        if not token:
            raise FetchError(f"{company.slug}: ashby token missing")
        payload = self.client.get(
            f"https://api.ashbyhq.com/posting-api/job-board/{token}"
        )
        jobs = []
        for row in payload.get("jobs", []):
            jobs.append(self._job(
                company,
                title=row.get("title", ""),
                location_raw=row.get("location", ""),
                url=row.get("jobUrl", ""),
                source="ashby",
                posted_at=parse_posted(row.get("publishedAt")),
                description=strip_html(row.get("descriptionPlain") or row.get("descriptionHtml")),
                department=row.get("department", ""),
                remote=bool(row.get("isRemote")),
            ))
        return jobs


class SmartRecruitersSource(Source):
    """https://api.smartrecruiters.com/v1/companies/<id>/postings"""

    ats_type = "smartrecruiters"

    def fetch(self, company: Company) -> list[Job]:
        identifier = company.ats.get("company_id") or company.ats.get("token")
        if not identifier:
            raise FetchError(f"{company.slug}: smartrecruiters company_id missing")
        jobs: list[Job] = []
        offset, limit = 0, 100
        while True:
            payload = self.client.get(
                f"https://api.smartrecruiters.com/v1/companies/{identifier}/postings"
                f"?limit={limit}&offset={offset}"
            )
            rows = payload.get("content", [])
            for row in rows:
                location = row.get("location") or {}
                parts = [location.get("city"), location.get("region")]
                jobs.append(self._job(
                    company,
                    title=row.get("name", ""),
                    location_raw=", ".join(p for p in parts if p),
                    url=f"https://jobs.smartrecruiters.com/{identifier}/{row.get('id')}",
                    source="smartrecruiters",
                    posted_at=parse_posted(row.get("releasedDate")),
                    department=(row.get("department") or {}).get("label", ""),
                    remote=bool(location.get("remote")),
                ))
            offset += limit
            if len(rows) < limit or offset >= int(payload.get("totalFound", 0)):
                break
        return jobs


class WorkdaySource(Source):
    """Workday CXS board: POST https://<host>/wday/cxs/<tenant>/<site>/jobs

    Most large carriers run Workday. Read the endpoint straight off the careers
    URL: https://<tenant>.wd5.myworkdayjobs.com/<site> gives you host, tenant
    and site. `python -m job_agent discover` will probe the combinations for you.
    """

    ats_type = "workday"
    page_size = 20

    def fetch(self, company: Company) -> list[Job]:
        ats = company.ats
        host = ats.get("host")
        tenant = ats.get("tenant")
        site = ats.get("site")
        if not (host and tenant and site):
            raise FetchError(f"{company.slug}: workday host/tenant/site missing")
        queries = ats.get("queries") or self.config.get("keyword_queries") or [""]
        seen: dict[str, Job] = {}
        for query in queries:
            for job in self._search(company, host, tenant, site, query):
                seen.setdefault(job.url or job.fingerprint, job)
        return list(seen.values())

    def _search(
        self, company: Company, host: str, tenant: str, site: str, query: str
    ) -> list[Job]:
        url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
        jobs: list[Job] = []
        offset = 0
        while True:
            payload = self.client.post(url, json={
                "appliedFacets": {},
                "limit": self.page_size,
                "offset": offset,
                "searchText": query,
            }, headers={"Content-Type": "application/json"})
            rows = payload.get("jobPostings", [])
            for row in rows:
                path = row.get("externalPath", "")
                jobs.append(self._job(
                    company,
                    title=row.get("title", ""),
                    location_raw=row.get("locationsText", "") or row.get("shortLocationsText", ""),
                    url=f"https://{host}/en-US/{site}{path}" if path else "",
                    source="workday",
                    posted_at=parse_posted(row.get("postedOn")),
                    description=strip_html(row.get("jobDescription")),
                    department=row.get("jobFamily", ""),
                ))
            offset += self.page_size
            total = int(payload.get("total", 0))
            if len(rows) < self.page_size or offset >= min(total, 200):
                break
        return jobs


class ManualSource(Source):
    """Postings you paste in by hand (recruiter emails, LinkedIn, board sites).

    Reads data/manual_postings.json so anything you find yourself gets the same
    scoring, dedupe and new-since-last-run tracking as the automated boards.
    """

    ats_type = "manual"

    def fetch(self, company: Company) -> list[Job]:  # pragma: no cover - unused
        return []

    @staticmethod
    def load(path: str) -> list[Job]:
        import json
        import os

        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as handle:
            rows = json.load(handle)
        jobs = []
        for row in rows:
            jobs.append(Job(
                title=row.get("title", ""),
                company=row.get("company", ""),
                company_slug=row.get("company_slug", ""),
                location_raw=row.get("location", "") or row.get("location_raw", ""),
                url=row.get("url", ""),
                source=row.get("source", "manual"),
                posted_at=parse_posted(row.get("posted_at")),
                description=row.get("description", ""),
                department=row.get("department", ""),
                via=row.get("via", ""),
                channel=row.get("channel", "manual"),
            ))
        return jobs


from .feeds import JsonLdSource, RssSource  # noqa: E402  (registry needs them)

SOURCE_CLASSES: dict[str, type[Source]] = {
    cls.ats_type: cls
    for cls in (
        GreenhouseSource,
        LeverSource,
        AshbySource,
        SmartRecruitersSource,
        WorkdaySource,
        RssSource,
        JsonLdSource,
    )
}


def build_source(ats_type: str, client: Any, config: dict[str, Any]) -> Source | None:
    cls = SOURCE_CLASSES.get((ats_type or "").lower())
    return cls(client, config) if cls else None
