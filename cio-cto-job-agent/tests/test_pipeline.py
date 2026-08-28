"""End-to-end: fixture postings in, ranked report out. No network."""

import json

import pytest

from job_agent.config import load_settings
from job_agent.pipeline import Agent
from job_agent.report import render_html, render_json, render_markdown
from job_agent.store import Store

FIXTURES = "tests/fixtures/manual_postings.json"


@pytest.fixture()
def agent(tmp_path):
    settings = load_settings()
    settings.manual_path = FIXTURES
    settings.db_path = tmp_path / "postings.sqlite3"
    return Agent(settings, store=Store(settings.db_path))


def test_run_ranks_by_tier_then_drops_out_of_region(agent):
    result = agent.run(include_boards=False)
    titles = {m.job.company: m for m in result.matches}

    assert "Unum Group" in titles          # Tier 1, Portland
    assert "The Hartford" in titles        # Tier 2, Hartford
    assert "Aflac" in titles               # Tier 3, east coast
    assert "Allstate" not in titles        # Illinois - outside the envelope
    assert "Liberty Mutual" not in titles  # engineer, not a CIO/CTO seat

    assert titles["Unum Group"].score > titles["The Hartford"].score
    assert titles["The Hartford"].score > titles["Aflac"].score


def test_tiers_are_assigned(agent):
    result = agent.run(include_boards=False)
    tiers = {m.job.company: m.geo.tier for m in result.matches}
    assert tiers["Unum Group"] == "commute"
    assert tiers["The Hartford"] == "drive_overnight"
    assert tiers["Aflac"] == "fly"


def test_second_run_reports_nothing_new(agent):
    first = agent.run(include_boards=False)
    assert len(first.new_matches) == len(first.matches) > 0
    second = agent.run(include_boards=False)
    assert second.matches and not second.new_matches


def test_ignored_postings_stay_ignored(agent):
    first = agent.run(include_boards=False)
    victim = first.matches[0]
    agent.store.set_status(victim.job.fingerprint, "ignored")
    second = agent.run(include_boards=False)
    assert victim.job.fingerprint not in {m.job.fingerprint for m in second.matches}


def test_unconfigured_employers_are_reported_not_silently_skipped(agent):
    result = agent.run(include_boards=False)
    assert result.unconfigured
    assert any(c.priority == "high" for c in result.unconfigured)


def test_reports_render(agent, tmp_path):
    result = agent.run(include_boards=False)
    config = agent.settings.config

    markdown = render_markdown(result, config)
    assert "Tier 1 - daily drive" in markdown
    assert "Unum Group" in markdown
    # The Illinois posting is rejected; Allstate only appears under "not wired up".
    assert "allstate-cio" not in markdown

    payload = json.loads(render_json(result))
    assert payload["counts"]["matches"] == len(result.matches)
    assert payload["matches"][0]["tier"] == "commute"
    assert payload["matches"][0]["drive_minutes_home"] is not None

    html = render_html(result, config)
    assert "<title>" in html and "Unum Group" in html


def test_watchlist_catches_borderline_roles(agent):
    result = agent.run(include_boards=False)
    everything = {m.job.company for m in result.matches} | {
        w.job.company for w in result.watchlist
    }
    # Adjacent title at a non-Fortune carrier in Tier 2: kept, but not promoted.
    assert "Amica Mutual Insurance" in everything


# --------------------------------------------------------------------------
# The search-firm channel, end to end with a stubbed feed.
# --------------------------------------------------------------------------

FIRM_FEED = """<?xml version="1.0"?>
<rss version="2.0"><channel>
  <item>
    <title>Chief Information Officer - Portsmouth, NH</title>
    <link>https://firm.example/searches/cio</link>
    <pubDate>Mon, 24 Aug 2026 09:00:00 GMT</pubDate>
    <description>Our client, a Fortune 500 insurance carrier, seeks a CIO to lead
    claims and underwriting technology.</description>
  </item>
  <item>
    <title>Chief Financial Officer - Boston, MA</title>
    <link>https://firm.example/searches/cfo</link>
    <description>Our client, an insurance carrier.</description>
  </item>
</channel></rss>"""


@pytest.fixture()
def firm_agent(tmp_path, monkeypatch):
    settings = load_settings()
    settings.manual_path = tmp_path / "none.json"
    settings.db_path = tmp_path / "postings.sqlite3"
    # Wire one real firm from the registry to a stubbed feed.
    firm = settings.recruiter("heller-search")
    firm.source = {"type": "rss", "url": "https://firm.example/feed"}

    class StubClient:
        def get_text(self, url, **kwargs):
            return url, FIRM_FEED

    agent = Agent(settings, store=Store(settings.db_path))
    agent.client = StubClient()
    return agent


def test_search_firm_feed_flows_through_the_pipeline(firm_agent):
    result = firm_agent.run(only=["heller-search"])
    assert len(result.matches) == 1                    # the CFO role is not our seat
    match = result.matches[0]
    assert match.job.title.startswith("Chief Information Officer")
    assert match.job.channel == "search_firm"
    assert match.job.via == "Heller Search Associates"
    assert match.geo.tier == "commute"                 # Portsmouth is 13 minutes away
    assert result.by_channel() == {"search_firm": 1}
    assert any("Fortune 500" in reason for reason in match.reasons)


def test_firms_that_never_post_are_listed_as_a_relationship_channel(firm_agent):
    result = firm_agent.run(include_boards=False)
    names = {f.name for f in result.relationship_only}
    assert "Egon Zehnder" in names          # publishes: no
    assert "Hunt Scanlon Media" in names    # kind: intel
    assert all(f.publishes != "yes" or f.kind == "intel" for f in result.relationship_only)


def test_channel_filter_limits_the_run(firm_agent):
    result = firm_agent.run(only_channels=["company_boards"])
    assert result.by_channel() == {}
    assert not result.unconfigured_firms   # firms were not considered at all
