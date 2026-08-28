import pytest

from job_agent.config import load_settings
from job_agent.geo import GeoResolver
from job_agent.models import Job
from job_agent.scoring import Scorer


@pytest.fixture(scope="module")
def parts():
    settings = load_settings()
    resolver = GeoResolver(settings.gazetteer, settings.config["travel"])
    scorer = Scorer(settings.config, settings.companies)
    return settings, resolver, scorer


def build(parts, title, company, location, description="", slug=""):
    settings, resolver, scorer = parts
    job = Job(title=title, company=company, location_raw=location, url="https://x",
              source="test", description=description, company_slug=slug)
    return scorer.score(job, resolver.resolve(location, scorer.match_company(job)))


@pytest.mark.parametrize("title", [
    "Chief Information Officer",
    "Chief Technology Officer",
    "Chief Information & Technology Officer",
    "CIO",
    "SVP & Chief Information Officer",
])
def test_target_titles_score_full(parts, title):
    assert build(parts, title, "Unum Group", "Portland, ME").title_score == 1.0


@pytest.mark.parametrize("title", [
    "Software Engineer",
    "CIO Advisory Consultant",
    "Executive Assistant to the Chief Information Officer",
    "Technology Intern",
    "Director of Claims",
])
def test_non_target_titles_are_rejected(parts, title):
    scored = build(parts, title, "Unum Group", "Portland, ME")
    assert scored.score == 0.0


def test_adjacent_title_scores_lower_than_target(parts):
    target = build(parts, "Chief Information Officer", "Unum Group", "Portland, ME")
    adjacent = build(parts, "Head of Technology", "Unum Group", "Portland, ME")
    assert 0 < adjacent.score < target.score


def test_tier_one_outranks_tier_three_all_else_equal(parts):
    near = build(parts, "Chief Information Officer", "Liberty Mutual", "Boston, MA")
    far = build(parts, "Chief Information Officer", "Aflac", "Columbus, GA")
    assert near.score > far.score


def test_out_of_region_is_zeroed(parts):
    scored = build(parts, "Chief Information Officer", "Allstate", "Northbrook, IL")
    assert scored.score == 0.0
    assert any("east coast" in flag for flag in scored.flags)


def test_unknown_employer_still_scores_on_insurance_signal(parts):
    scored = build(
        parts,
        "Chief Information Officer",
        "Pine Tree Mutual Insurance",
        "Portland, ME",
        description="Lead technology for our property and casualty underwriting and claims teams.",
    )
    assert scored.company is None
    assert scored.industry_score >= 0.9
    assert scored.score > 0.55


def test_non_insurance_employer_scores_below_the_cutoff(parts):
    settings, _, _ = parts
    scored = build(parts, "Chief Technology Officer", "Seacoast Robotics", "Portland, ME",
                   description="Robotics startup building warehouse automation.")
    assert scored.industry_score == 0.0
    assert scored.score < settings.config["search"]["min_score"]


def test_divisional_seat_is_penalised_and_flagged(parts):
    top = build(parts, "Chief Information Officer", "The Hartford", "Hartford, CT")
    divisional = build(parts, "Divisional Chief Information Officer", "The Hartford", "Hartford, CT")
    assert divisional.score < top.score
    assert divisional.flags


def test_registry_match_by_alias(parts):
    scored = build(parts, "Chief Information Officer", "Hartford Financial Services Group",
                   "Hartford, CT")
    assert scored.company is not None
    assert scored.company.slug == "the-hartford"


def test_stale_postings_are_dropped(parts):
    settings, resolver, scorer = parts
    job = Job(title="Chief Information Officer", company="Unum Group",
              location_raw="Portland, ME", url="https://x", source="test",
              posted_at="2019-01-01T00:00:00+00:00")
    scored = scorer.score(job, resolver.resolve(job.location_raw))
    assert scored.score == 0.0
    assert any("older than" in flag for flag in scored.flags)


# --------------------------------------------------------------------------
# Search-firm channel: retained postings usually do not name the client.
# --------------------------------------------------------------------------

def build_via_firm(parts, title, company, location, description="", channel="search_firm"):
    settings, resolver, scorer = parts
    job = Job(title=title, company=company, location_raw=location, url="https://x",
              source="rss", description=description, via="Example Search Partners",
              channel=channel)
    return scorer.score(job, resolver.resolve(location, scorer.match_company(job)))


def test_confidential_retained_search_is_not_buried(parts):
    settings, _, _ = parts
    confidential = build_via_firm(
        parts, "Chief Information Officer", "Confidential",
        "Boston, MA",
        "Our client, a leading property and casualty carrier, seeks a CIO.",
    )
    anonymous_company_board = build(
        parts, "Chief Information Officer", "Confidential", "Boston, MA",
        "Our client, a leading property and casualty carrier, seeks a CIO.",
    )
    assert confidential.score >= settings.config["search"]["min_score"]
    assert confidential.score > anonymous_company_board.score
    assert any("confidential client" in reason for reason in confidential.reasons)


def test_undisclosed_employer_is_flagged_for_verification(parts):
    scored = build_via_firm(
        parts, "Chief Technology Officer", "Confidential", "Portsmouth, NH",
        "Retained search for a specialty insurance carrier.",
    )
    assert any("not disclosed" in flag for flag in scored.flags)


def test_fortune_mention_in_the_posting_counts_for_the_employer_score(parts):
    named = build_via_firm(
        parts, "Chief Information Officer", "Confidential", "Boston, MA",
        "Our client is a Fortune 500 insurance carrier with a large claims platform.",
    )
    vague = build_via_firm(
        parts, "Chief Information Officer", "Confidential", "Boston, MA",
        "Our client is an insurance carrier with a large claims platform.",
    )
    assert named.company_score > vague.company_score
    assert any("Fortune 500" in reason for reason in named.reasons)


def test_email_sourced_postings_are_flagged_for_verification(parts):
    scored = build_via_firm(
        parts, "Chief Information Officer", "Liberty Mutual Insurance", "Boston, MA",
        "Insurance technology leadership.", channel="email",
    )
    assert any("email alert" in flag for flag in scored.flags)
    assert scored.company is not None       # a named employer still matches the registry


def test_a_search_firm_posting_outside_the_region_is_still_dropped(parts):
    scored = build_via_firm(
        parts, "Chief Information Officer", "Confidential", "Chicago, IL",
        "Our client, a Fortune 100 insurance carrier.",
    )
    assert scored.score == 0.0
