"""RSS and schema.org adapters - the formats search-firm sites actually publish."""

import pytest

from job_agent.models import Company
from job_agent.sources.feeds import JsonLdSource, RssSource, extract_location

RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel>
  <title>Current Searches</title>
  <item>
    <title>Chief Information Officer - Boston, MA</title>
    <link>https://firm.example/searches/cio-boston</link>
    <pubDate>Mon, 17 Aug 2026 09:00:00 GMT</pubDate>
    <description>Our client, a Fortune 500 property and casualty carrier.</description>
  </item>
  <item>
    <title>VP of Marketing</title>
    <link>https://firm.example/searches/vp-marketing</link>
    <description>Location: Hartford, CT</description>
  </item>
</channel></rss>"""

ATOM = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>Chief Technology Officer, Specialty Insurance</title>
    <link href="https://firm.example/roles/cto"/>
    <updated>2026-08-20T10:00:00Z</updated>
    <summary>Portsmouth, NH based specialty carrier seeks a CTO.</summary>
  </entry>
</feed>"""

JSONLD = """<html><head>
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"JobPosting",
 "title":"Chief Information Officer",
 "datePosted":"2026-08-14",
 "hiringOrganization":{"@type":"Organization","name":"Confidential Insurance Client"},
 "jobLocation":{"@type":"Place","address":{"@type":"PostalAddress",
   "addressLocality":"Portland","addressRegion":"ME"}},
 "url":"https://firm.example/jobs/1",
 "description":"<p>Retained search for a P&amp;C carrier.</p>"}
</script>
<script type="application/ld+json">
{"@context":"https://schema.org","@graph":[
 {"@type":"WebSite","name":"Firm"},
 {"@type":"JobPosting","title":"Chief Technology Officer","url":"https://firm.example/jobs/2",
  "jobLocationType":"TELECOMMUTE","hiringOrganization":"Insurance Client"}]}
</script>
</head></html>"""


def firm(**kwargs):
    return Company(name="Example Search Partners", slug="example", **kwargs)


class Stub:
    def __init__(self, body):
        self.body = body

    def get_text(self, url, **kwargs):
        return url, self.body


def test_rss_items_become_jobs_with_locations_from_the_title():
    jobs = RssSource(Stub(RSS), {}).parse(firm(), RSS)
    assert len(jobs) == 2
    assert jobs[0].title.startswith("Chief Information Officer")
    assert jobs[0].location_raw == "Boston, MA"
    assert jobs[0].posted_at.startswith("2026-08-17")
    assert jobs[0].via == "Example Search Partners"
    assert jobs[0].channel == "search_firm"
    # second item takes the labelled location out of the description
    assert jobs[1].location_raw == "Hartford, CT"


def test_atom_feeds_parse_too():
    jobs = RssSource(Stub(ATOM), {}).parse(firm(), ATOM)
    assert len(jobs) == 1
    assert jobs[0].url == "https://firm.example/roles/cto"
    assert jobs[0].location_raw == "Portsmouth, NH"


def test_malformed_feed_raises_rather_than_returning_silence():
    from job_agent.sources.base import FetchError

    with pytest.raises(FetchError):
        RssSource(Stub("not xml"), {}).parse(firm(), "not xml")


def test_jsonld_jobpostings_including_inside_a_graph():
    jobs = JsonLdSource(Stub(JSONLD), {}).parse(firm(), JSONLD)
    assert len(jobs) == 2
    first = jobs[0]
    assert first.title == "Chief Information Officer"
    assert first.company == "Confidential Insurance Client"
    assert first.location_raw == "Portland, ME"
    assert first.description == "Retained search for a P&C carrier."
    assert jobs[1].location_raw == "Remote"
    assert jobs[1].remote is True


def test_page_without_jobposting_markup_yields_nothing():
    assert JsonLdSource(Stub("<html></html>"), {}).parse(firm(), "<html></html>") == []


@pytest.mark.parametrize("text,expected", [
    ("Chief Information Officer - Boston, MA", "Boston, MA"),
    ("Location: Hartford, CT", "Hartford, CT"),
    ("Based in Portsmouth, NH with hybrid flexibility", "Portsmouth, NH"),
    ("Fully remote role", "remote"),
    ("No place named here", ""),
])
def test_extract_location(text, expected):
    assert extract_location(text) == expected
