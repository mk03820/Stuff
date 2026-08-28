import pytest

from job_agent.config import load_settings
from job_agent.geo import GeoResolver, distance_to_segment_miles, haversine_miles


@pytest.fixture(scope="module")
def resolver():
    settings = load_settings()
    return GeoResolver(settings.gazetteer, settings.config["travel"])


def test_haversine_portland_to_boston():
    portland, boston = (43.6591, -70.2568), (42.3601, -71.0589)
    assert 90 < haversine_miles(portland, boston) < 110


def test_distance_to_segment_is_zero_on_the_line():
    a, b = (43.0, -71.0), (42.0, -71.0)
    assert distance_to_segment_miles((42.5, -71.0), a, b) < 1


@pytest.mark.parametrize("location,expected", [
    ("Portland, ME", "commute"),
    ("Boston, MA", "commute"),
    ("Portsmouth, NH", "commute"),
    ("Manchester, NH", "commute"),
    ("Worcester, MA", "commute"),
    ("Hartford, CT", "drive_overnight"),
    ("Springfield, MA", "drive_overnight"),
    ("Providence, RI", "drive_overnight"),
    ("New Haven, CT", "drive_overnight"),
    ("New York, NY", "fly"),
    ("Philadelphia, PA", "fly"),
    ("Charlotte, NC", "fly"),
    ("Jacksonville, FL", "fly"),
    ("Chicago, IL", "out_of_scope"),
    ("Columbus, OH", "out_of_scope"),
    ("Des Moines, IA", "out_of_scope"),
    ("San Francisco, CA", "out_of_scope"),
])
def test_tiering(resolver, location, expected):
    assert resolver.resolve(location).tier == expected


@pytest.mark.parametrize("raw", [
    "Hartford, Connecticut, United States",
    "USA - CT - Hartford",
    "US-CT-Hartford",
    "Hartford, CT (Hybrid)",
])
def test_location_string_shapes(resolver, raw):
    geo = resolver.resolve(raw)
    assert (geo.city, geo.state) == ("Hartford", "CT")
    assert geo.tier == "drive_overnight"


def test_tier_one_requires_a_real_day_trip_not_just_boston_proximity(resolver):
    """Lincoln RI is 37 miles from Boston but three hours from Portland."""
    near_boston_far_from_home = resolver.resolve("Lincoln, RI")
    assert near_boston_far_from_home.tier == "drive_overnight"
    assert resolver.resolve("Worcester, MA").tier == "commute"


def test_multi_location_takes_the_closest(resolver):
    geo = resolver.resolve("New York, NY; Boston, MA")
    assert geo.tier == "commute"
    assert geo.city == "Boston"


def test_remote_without_a_place_is_flagged_for_review(resolver):
    geo = resolver.resolve("Remote - United States")
    assert geo.tier == "remote"
    assert geo.remote is True
    assert geo.confidence == "low"


def test_remote_falls_back_to_the_employer_hq(resolver):
    from job_agent.models import Company

    east = Company(name="X", slug="x", hq_city="Hartford", hq_state="ct")
    west = Company(name="Y", slug="y", hq_city="Seattle", hq_state="wa")
    assert resolver.resolve("Remote", east).tier == "remote"
    assert resolver.resolve("Remote", west).tier == "out_of_scope"


def test_unresolvable_location_is_unknown_not_dropped(resolver):
    geo = resolver.resolve("Multiple Locations")
    assert geo.tier == "unknown"


def test_drive_estimates_are_sane(resolver):
    geo = resolver.resolve("Boston, MA")
    # Portland -> Boston is a real ~2 hour drive.
    assert 100 <= geo.drive_minutes_portland <= 180
    assert geo.drive_minutes_boston == 0
