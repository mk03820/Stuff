"""Command line entry point: python -m job_agent <command>"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import load_settings
from .discover import Discoverer, load_overrides, save_overrides
from .geo import GeoResolver
from .pipeline import Agent
from .report import render_markdown, write_reports
from .sources import HttpClient
from .store import VALID_STATUSES, Store


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )


def cmd_run(args: argparse.Namespace) -> int:
    settings = load_settings(**_paths(args))
    agent = Agent(settings)
    result = agent.run(
        only=args.slug or None,
        include_manual=not args.no_manual,
        include_boards=not args.manual_only,
    )

    if args.dry_run:
        print(render_markdown(result, settings.config))
        return 0

    written = write_reports(result, settings.config, settings.output_dir)
    print(f"Scanned {result.fetched} postings across "
          f"{len([s for s in result.sources if s.ok])} boards.")
    print(f"{len(result.matches)} matches ({len(result.new_matches)} new), "
          f"{len(result.watchlist)} on the watchlist, "
          f"{len(result.errors)} board error(s), "
          f"{len(result.unconfigured)} employer(s) not wired up.")
    for path in written:
        print(f"  wrote {path}")
    for item in result.new_matches[:10]:
        where = ", ".join(p for p in [item.geo.city, item.geo.state] if p)
        print(f"  NEW {item.score:.2f} [{item.geo.tier}] {item.job.title} - "
              f"{item.job.company} ({where})")
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    settings = load_settings(**_paths(args))
    client = HttpClient(settings.config["sources"])
    finder = Discoverer(client, settings.config["sources"])
    targets = [c for c in settings.companies
               if not args.slug or c.slug in args.slug]
    if args.only_unconfigured:
        targets = [c for c in targets if c.ats_type in ("unknown", "", "manual")]
    if args.priority:
        targets = [c for c in targets if c.priority in args.priority]

    overrides = load_overrides(settings.overrides_path)
    found = 0
    for company in targets:
        result = finder.discover(company)
        if result.ok:
            found += 1
            overrides[company.slug] = result.ats
            print(f"[ok]   {company.name}: {result.ats['type']} "
                  f"({result.postings} postings)")
        else:
            detail = result.note or "not found"
            hint = f" candidate={result.ats}" if result.ats else ""
            print(f"[--]   {company.name}: {detail}{hint}")

    if args.write and found:
        save_overrides(settings.overrides_path, overrides)
        print(f"\nWrote {found} verified endpoint(s) to {settings.overrides_path}")
    elif found and not args.write:
        print("\nRe-run with --write to save these endpoints.")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    settings = load_settings(**_paths(args))
    client = HttpClient(settings.config["sources"])
    finder = Discoverer(client, settings.config["sources"])
    configured = [c for c in settings.companies
                  if c.ats_type not in ("unknown", "", "manual")
                  and (not args.slug or c.slug in args.slug)]
    if not configured:
        print("No companies have a job-board endpoint configured yet. "
              "Try: python -m job_agent discover --priority high --write")
        return 0
    failures = 0
    for company in configured:
        result = finder.verify(company)
        if result.ok and not result.note:
            print(f"[ok]   {company.name} ({company.ats_type}): {result.postings} postings")
        elif result.ok:
            print(f"[warn] {company.name} ({company.ats_type}): {result.note}")
        else:
            failures += 1
            print(f"[FAIL] {company.name} ({company.ats_type}): {result.note}")
    return 1 if failures else 0


def cmd_companies(args: argparse.Namespace) -> int:
    settings = load_settings(**_paths(args))
    resolver = GeoResolver(settings.gazetteer, settings.config["travel"])
    rows = []
    for company in settings.companies:
        if args.priority and company.priority not in args.priority:
            continue
        # An employer is as close as its nearest office, not its headquarters:
        # Unum is run out of Chattanooga but its technology campus is in Portland.
        geo, where = best_location(resolver, company)
        if args.tier and geo.tier not in args.tier:
            continue
        rows.append((company, geo, where))
    width = max((len(c.name) for c, _, _ in rows), default=10)
    print(f"{'EMPLOYER'.ljust(width)}  {'BAND':<10} {'TIER':<16} {'ATS':<16} NEAREST OFFICE")
    for company, geo, where in rows:
        print(f"{company.name.ljust(width)}  {company.fortune_band:<10} "
              f"{geo.tier:<16} {company.ats_type:<16} {where}")
    print(f"\n{len(rows)} employer(s). "
          f"{sum(1 for c, _, _ in rows if c.ats_type not in ('unknown', ''))} wired up.")
    return 0


def best_location(resolver: GeoResolver, company) -> tuple:
    """The closest office this employer is known to have, and its tier."""
    from .geo import TIER_ORDER

    places = [(company.hq_city, company.hq_state)]
    places += [(s["city"], s["state"]) for s in company.sites]
    best = None
    for city, state in places:
        if not (city or state):
            continue
        label = f"{city}, {state.upper()}"
        geo = resolver.resolve(label, company)
        if best is None or TIER_ORDER.index(geo.tier) < TIER_ORDER.index(best[0].tier):
            best = (geo, label)
    if best is None:
        return resolver.resolve(""), "unknown"
    return best


def cmd_where(args: argparse.Namespace) -> int:
    """Explain how a location string is classified - the tiering, debuggable."""
    settings = load_settings(**_paths(args))
    resolver = GeoResolver(settings.gazetteer, settings.config["travel"])
    for location in args.location:
        geo = resolver.resolve(location)
        print(f"{location!r}")
        print(f"  tier       {geo.tier} - {geo.label}")
        print(f"  resolved   {geo.city or '?'}, {geo.state or '?'} "
              f"(confidence: {geo.confidence})")
        if geo.miles_from_portland is not None:
            print(f"  distance   {geo.miles_from_portland:.0f} mi from Portland "
                  f"(~{geo.drive_minutes_portland} min drive), "
                  f"{geo.miles_from_boston:.0f} mi from Boston "
                  f"(~{geo.drive_minutes_boston} min)")
            print(f"  corridor   {geo.corridor_miles:.0f} mi off the nearest scoped corridor")
    return 0


def cmd_pipeline(args: argparse.Namespace) -> int:
    settings = load_settings(**_paths(args))
    store = Store(settings.db_path)
    rows = store.pipeline()
    if not rows:
        print("Nothing tracked yet. Run: python -m job_agent run")
        return 0
    print(f"{'SCORE':<6} {'STATUS':<13} {'TIER':<16} ROLE")
    for row in rows:
        print(f"{row['score']:<6.2f} {row['status']:<13} {row['tier'] or '?':<16} "
              f"{row['title']} - {row['company']}")
        print(f"       {row['fingerprint']}  {row['url']}")
    store.close()
    return 0


def cmd_mark(args: argparse.Namespace) -> int:
    settings = load_settings(**_paths(args))
    store = Store(settings.db_path)
    if store.set_status(args.fingerprint, args.status, args.note or ""):
        print(f"{args.fingerprint} -> {args.status}")
        code = 0
    else:
        print(f"No posting with fingerprint {args.fingerprint}")
        code = 1
    store.close()
    return code


def _paths(args: argparse.Namespace) -> dict[str, Path]:
    paths = {}
    if getattr(args, "config", None):
        paths["config_path"] = Path(args.config)
    if getattr(args, "companies", None):
        paths["companies_path"] = Path(args.companies)
    return paths


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="job_agent",
        description="Find CIO/CTO openings at east-coast insurance employers, "
                    "ranked by how driveable they are from Portland, Maine.",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--config", help="path to config.yaml")
    parser.add_argument("--companies", help="path to companies.yaml")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="scan every configured board and write a report")
    run.add_argument("--slug", nargs="*", help="limit the run to these company slugs")
    run.add_argument("--dry-run", action="store_true",
                     help="print the report instead of writing files")
    run.add_argument("--no-manual", action="store_true",
                     help="skip data/manual_postings.json")
    run.add_argument("--manual-only", action="store_true",
                     help="score only the manual postings, no network calls")
    run.set_defaults(func=cmd_run)

    discover = subparsers.add_parser(
        "discover", help="find and verify job-board endpoints from careers pages")
    discover.add_argument("--slug", nargs="*")
    discover.add_argument("--priority", nargs="*", choices=["high", "medium", "low"])
    discover.add_argument("--only-unconfigured", action="store_true")
    discover.add_argument("--write", action="store_true",
                          help="save verified endpoints to data/ats_overrides.yaml")
    discover.set_defaults(func=cmd_discover)

    verify = subparsers.add_parser("verify", help="check the endpoints already configured")
    verify.add_argument("--slug", nargs="*")
    verify.set_defaults(func=cmd_verify)

    companies = subparsers.add_parser("companies", help="list the target employers")
    companies.add_argument("--priority", nargs="*", choices=["high", "medium", "low"])
    companies.add_argument("--tier", nargs="*")
    companies.set_defaults(func=cmd_companies)

    where = subparsers.add_parser("where", help="explain the travel tier for a location")
    where.add_argument("location", nargs="+")
    where.set_defaults(func=cmd_where)

    pipeline = subparsers.add_parser("pipeline", help="show everything being tracked")
    pipeline.set_defaults(func=cmd_pipeline)

    mark = subparsers.add_parser("mark", help="update the status of a tracked posting")
    mark.add_argument("fingerprint")
    mark.add_argument("status", choices=VALID_STATUSES)
    mark.add_argument("--note", default="")
    mark.set_defaults(func=cmd_mark)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
