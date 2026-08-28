import pytest

from job_agent.cli import best_location, build_parser, main
from job_agent.config import load_settings
from job_agent.geo import GeoResolver


@pytest.fixture(scope="module")
def resolver():
    settings = load_settings()
    return GeoResolver(settings.gazetteer, settings.config["travel"])


@pytest.fixture(scope="module")
def settings():
    return load_settings()


def test_employer_is_ranked_by_its_nearest_office_not_its_hq(resolver, settings):
    """Unum is headquartered in Tennessee but its tech campus is in Portland."""
    unum = settings.company("unum")
    geo, where = best_location(resolver, unum)
    assert geo.tier == "commute"
    assert where == "Portland, ME"


def test_out_of_region_employer_stays_out_of_region(resolver, settings):
    geo, _ = best_location(resolver, settings.company("allstate"))
    assert geo.tier == "out_of_scope"


def test_where_command_runs(capsys):
    assert main(["where", "Hartford, CT"]) == 0
    out = capsys.readouterr().out
    assert "drive_overnight" in out


def test_run_requires_a_subcommand():
    with pytest.raises(SystemExit):
        build_parser().parse_args([])
