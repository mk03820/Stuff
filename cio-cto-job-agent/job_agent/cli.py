"""Command line entry point: python -m job_agent <command>"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

from .config import load_settings
from .discover import Discoverer, load_overrides, save_overrides
from .geo import GeoResolver
from .pipeline import Agent
from .report import render_markdown, write_reports
from .sources import HttpClient
from .sources.inbox import InboxError, InboxSource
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
        only_channels=args.channel or None,
    )

    if args.dry_run:
        print(render_markdown(result, settings.config))
        return 0

    written = write_reports(result, settings.config, settings.output_dir)
    print(f"Scanned {result.fetched} postings across "
          f"{len([s for s in result.sources if s.ok])} source(s).")
    print(f"{len(result.matches)} matches ({len(result.new_matches)} new), "
          f"{len(result.watchlist)} on the watchlist, "
          f"{len(result.errors)} source error(s).")
    print(f"Not wired up: {len(result.unconfigured)} employer(s), "
          f"{len(result.unconfigured_firms)} search firm(s); "
          f"{len(result.relationship_only)} firm(s) are a relationship channel "
          f"(python -m job_agent firms --outreach).")
    for path in written:
        print(f"  wrote {path}")
    counts = result.by_channel()
    if counts:
        print("  by channel: " + ", ".join(
            f"{name.replace('_', ' ')} {count}" for name, count in sorted(counts.items())))
    for item in result.new_matches[:10]:
        where = ", ".join(p for p in [item.geo.city, item.geo.state] if p)
        print(f"  NEW {item.score:.2f} [{item.geo.tier}] {item.job.title} - "
              f"{item.job.company} ({where})")
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    settings = load_settings(**_paths(args))
    client = HttpClient(settings.config["sources"])
    finder = Discoverer(client, settings.config["sources"])

    targets: list[tuple[Any, bool]] = []
    if not args.firms_only:
        for company in settings.companies:
            if args.slug and company.slug not in args.slug:
                continue
            if args.only_unconfigured and company.ats_type not in ("unknown", "", "manual"):
                continue
            if args.priority and company.priority not in args.priority:
                continue
            targets.append((company, False))
    if args.firms or args.firms_only:
        for firm in settings.recruiters:
            if args.slug and firm.slug not in args.slug:
                continue
            if args.only_unconfigured and firm.source_type not in ("unknown", "", "manual"):
                continue
            if args.priority and firm.priority not in args.priority:
                continue
            if not firm.worth_scraping:
                print(f"[skip] {firm.name}: {firm.publishes} - relationship channel, "
                      "nothing to fetch")
                continue
            targets.append((firm, True))

    overrides = load_overrides(settings.overrides_path)
    found = 0
    for target, is_firm in targets:
        result = finder.discover_firm(target) if is_firm else finder.discover(target)
        if result.ok:
            found += 1
            overrides[target.slug] = result.ats
            print(f"[ok]   {target.name}: {result.ats['type']} "
                  f"({result.postings} postings)")
        else:
            detail = result.note or "not found"
            hint = f" candidate={result.ats}" if result.ats else ""
            print(f"[--]   {target.name}: {detail}{hint}")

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


def cmd_firms(args: argparse.Namespace) -> int:
    settings = load_settings(**_paths(args))
    firms = settings.recruiters
    if args.kind:
        firms = [f for f in firms if f.kind in args.kind]
    if args.priority:
        firms = [f for f in firms if f.priority in args.priority]
    if args.outreach:
        firms = [f for f in firms if f.outreach]

    if args.outreach:
        print("Firms worth a direct relationship - most retained searches are "
              "never posted anywhere.\n")
        for firm in sorted(firms, key=lambda f: (f.priority != "high",
                                                 f.priority != "medium", f.name)):
            print(f"  {firm.name}  [{firm.kind}, {firm.priority} priority]")
            print(f"    {firm.url}")
            if firm.notes:
                print(f"    {firm.notes}")
            print()
        print(f"{len(firms)} firm(s).")
        return 0

    width = max((len(f.name) for f in firms), default=10)
    print(f"{'FIRM'.ljust(width)}  {'KIND':<21} {'POSTS':<13} {'SOURCE':<10} PRIORITY")
    for firm in firms:
        print(f"{firm.name.ljust(width)}  {firm.kind:<21} {firm.publishes:<13} "
              f"{firm.source_type:<10} {firm.priority}")
    scrapeable = sum(1 for f in firms if f.worth_scraping)
    wired = sum(1 for f in firms if f.source_type not in ("unknown", ""))
    print(f"\n{len(firms)} firm(s): {scrapeable} worth fetching, {wired} wired up, "
          f"{len(firms) - scrapeable} relationship-only.")
    return 0


def cmd_inbox(args: argparse.Namespace) -> int:
    """Check the mail channel end to end without running a full scan."""
    settings = load_settings(**_paths(args))
    email_config = settings.config.get("email", {})
    if not email_config.get("enabled"):
        print("The email channel is off. Set email.enabled: true in "
              "config/config.yaml once the IMAP environment variables are set.")
    source = InboxSource(email_config, state_dir=settings.state_dir)
    try:
        source.credentials()
    except InboxError as exc:
        print(f"[FAIL] {exc}")
        print("       export JOB_AGENT_IMAP_HOST / _USER / _PASSWORD "
              "(use an app password, never your account password).")
        return 1
    print(f"Connecting to folder {email_config.get('folder', 'INBOX')!r}, "
          f"last {email_config.get('lookback_days', 14)} days...")
    try:
        jobs = source.fetch()
    except InboxError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"{source.messages} message(s) read, {len(jobs)} posting(s) parsed, "
          f"{source.unparsed} unparsed.")
    for job in jobs[:15]:
        where = job.location_raw or "location not stated"
        print(f"  {job.title}  |  {job.company}  |  {where}")
    if source.unparsed and email_config.get("save_unparsed"):
        print(f"\nUnparsed messages saved to {settings.state_dir / 'unparsed'} "
              "- send me one if a recruiter's format needs a parser.")
    return 0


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
        if geo.miles_from_home is not None:
            print(f"  distance   {geo.miles_from_home:.0f} mi from {resolver.home_label} "
                  f"(~{geo.drive_minutes_home} min drive), "
                  f"{geo.miles_from_secondary:.0f} mi from {resolver.secondary_label} "
                  f"(~{geo.drive_minutes_secondary} min)")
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
                    "ranked by how driveable they are from Dover, New Hampshire.",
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
    run.add_argument("--channel", nargs="*",
                     choices=["company_boards", "search_firms", "industry_boards",
                              "email", "manual"],
                     help="limit the run to these channels")
    run.set_defaults(func=cmd_run)

    discover = subparsers.add_parser(
        "discover", help="find and verify job-board endpoints from careers pages")
    discover.add_argument("--slug", nargs="*")
    discover.add_argument("--priority", nargs="*", choices=["high", "medium", "low"])
    discover.add_argument("--only-unconfigured", action="store_true")
    discover.add_argument("--firms", action="store_true",
                          help="also probe the search firms and industry boards")
    discover.add_argument("--firms-only", action="store_true",
                          help="probe only the search firms and industry boards")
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

    firms = subparsers.add_parser(
        "firms", help="list search firms, industry boards and networks")
    firms.add_argument("--kind", nargs="*",
                       choices=["retained-generalist", "retained-tech-exec",
                                "insurance-specialist", "industry-board",
                                "network", "intel"])
    firms.add_argument("--priority", nargs="*", choices=["high", "medium", "low"])
    firms.add_argument("--outreach", action="store_true",
                       help="print the call list: firms worth a direct relationship")
    firms.set_defaults(func=cmd_firms)

    inbox = subparsers.add_parser(
        "inbox", help="test the LinkedIn/recruiter email channel over IMAP")
    inbox.set_defaults(func=cmd_inbox)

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
