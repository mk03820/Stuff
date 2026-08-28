"""Adapter tests. No network: a stub client returns recorded board payloads."""

from job_agent.models import Company
from job_agent.sources.base import parse_posted, strip_html
from job_agent.sources.boards import (
    AshbySource,
    GreenhouseSource,
    LeverSource,
    SmartRecruitersSource,
    WorkdaySource,
)


class StubClient:
    def __init__(self, payloads):
        self.payloads = payloads
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url))
        return self.payloads.pop(0)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs.get("json")))
        return self.payloads.pop(0)


def company(**kwargs):
    return Company(name="Test Insurance", slug="test", **kwargs)


def test_greenhouse_adapter():
    client = StubClient([{"jobs": [{
        "title": "Chief Information Officer",
        "location": {"name": "Boston, MA"},
        "absolute_url": "https://boards.greenhouse.io/test/jobs/1",
        "updated_at": "2026-08-01T12:00:00-04:00",
        # Greenhouse serves job content HTML-escaped
        "content": "&lt;p&gt;Lead our &lt;b&gt;claims&lt;/b&gt; platform&lt;/p&gt;",
        "departments": [{"name": "Technology"}],
    }]}])
    jobs = GreenhouseSource(client, {}).fetch(company(ats={"type": "greenhouse", "token": "test"}))
    assert len(jobs) == 1
    job = jobs[0]
    assert job.title == "Chief Information Officer"
    assert job.location_raw == "Boston, MA"
    assert job.source == "greenhouse"
    assert job.posted_at.startswith("2026-08-01")
    assert job.company_slug == "test"
    assert job.description == "Lead our claims platform"


def test_lever_adapter_parses_epoch_millis():
    client = StubClient([[{
        "text": "Chief Technology Officer",
        "categories": {"location": "Portland, ME", "team": "Engineering"},
        "hostedUrl": "https://jobs.lever.co/test/1",
        "createdAt": 1754006400000,
        "descriptionPlain": "Insurance technology leadership.",
    }]])
    jobs = LeverSource(client, {}).fetch(company(ats={"type": "lever", "token": "test"}))
    assert jobs[0].posted_at.startswith("2025-") or jobs[0].posted_at.startswith("2026-")
    assert jobs[0].department == "Engineering"


def test_ashby_adapter():
    client = StubClient([{"jobs": [{
        "title": "CIO", "location": "Hartford, CT",
        "jobUrl": "https://jobs.ashbyhq.com/test/1",
        "publishedAt": "2026-08-10T00:00:00Z", "isRemote": False,
    }]}])
    jobs = AshbySource(client, {}).fetch(company(ats={"type": "ashby", "token": "test"}))
    assert jobs[0].location_raw == "Hartford, CT"


def test_smartrecruiters_adapter_paginates():
    page = {"content": [{"id": "abc", "name": "Chief Information Officer",
                         "location": {"city": "Boston", "region": "MA"},
                         "releasedDate": "2026-08-05T00:00:00.000Z"}],
            "totalFound": 1}
    client = StubClient([page])
    jobs = SmartRecruitersSource(client, {}).fetch(
        company(ats={"type": "smartrecruiters", "company_id": "TestCo"}))
    assert jobs[0].url.endswith("/TestCo/abc")
    assert jobs[0].location_raw == "Boston, MA"


def test_workday_adapter_builds_urls_and_dedupes_across_queries():
    posting = {"title": "Chief Information Officer",
               "locationsText": "Hartford, CT",
               "externalPath": "/job/Hartford/CIO_R1",
               "postedOn": "Posted 3 Days Ago"}
    # two keyword queries, same posting returned by both
    client = StubClient([
        {"total": 1, "jobPostings": [posting]},
        {"total": 1, "jobPostings": [posting]},
    ])
    source = WorkdaySource(client, {"keyword_queries": ["CIO", "CTO"]})
    jobs = source.fetch(company(ats={
        "type": "workday", "host": "test.wd5.myworkdayjobs.com",
        "tenant": "test", "site": "Careers",
    }))
    assert len(jobs) == 1
    assert jobs[0].url == "https://test.wd5.myworkdayjobs.com/en-US/Careers/job/Hartford/CIO_R1"
    assert jobs[0].posted_at is not None


def test_relative_dates():
    assert parse_posted("Posted Today") is not None
    assert parse_posted("Posted 30+ Days Ago") is not None
    assert parse_posted("nonsense") is None
    assert parse_posted(None) is None


def test_strip_html():
    assert strip_html("<p>Hello &amp; welcome</p>") == "Hello & welcome"
    assert strip_html("&lt;p&gt;Escaped&lt;/p&gt;") == "Escaped"
