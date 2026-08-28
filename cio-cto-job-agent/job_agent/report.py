"""Human-facing output: markdown digest, HTML page, JSON feed."""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import ScoredJob
from .pipeline import RunResult

TIER_SEQUENCE = ["commute", "drive_overnight", "fly", "remote", "unknown"]


def _fmt_minutes(minutes: int | None) -> str:
    if minutes is None:
        return "?"
    hours, mins = divmod(int(minutes), 60)
    return f"{hours}h{mins:02d}" if hours else f"{mins}m"


def _travel_line(item: ScoredJob) -> str:
    geo = item.geo
    where = ", ".join(p for p in [geo.city, geo.state] if p) or item.job.location_raw or "?"
    if geo.miles_from_portland is None:
        return where
    return (
        f"{where} - {geo.miles_from_portland:.0f} mi from Portland "
        f"(~{_fmt_minutes(geo.drive_minutes_portland)} drive), "
        f"{geo.miles_from_boston:.0f} mi from Boston "
        f"(~{_fmt_minutes(geo.drive_minutes_boston)})"
    )


def _posted(item: ScoredJob) -> str:
    return (item.job.posted_at or "")[:10] or "date not given"


def render_markdown(result: RunResult, config: dict[str, Any]) -> str:
    labels = config["travel"]["tier_labels"]
    today = datetime.now().strftime("%Y-%m-%d")
    lines: list[str] = [
        f"# CIO / CTO insurance search - {today}",
        "",
        f"**{len(result.matches)} matches** "
        f"({len(result.new_matches)} new) from {result.fetched} postings across "
        f"{len([s for s in result.sources if s.ok])} boards"
        + (f" - {len(result.errors)} board error(s)" if result.errors else ""),
        "",
    ]

    buckets = result.by_tier()
    for tier in TIER_SEQUENCE:
        items = buckets.get(tier)
        if not items:
            continue
        lines += [f"## {labels.get(tier, tier)}", ""]
        for item in items:
            marker = "**NEW** - " if item.is_new else ""
            company = item.company.name if item.company else item.job.company
            band = item.company.fortune_band if item.company else "not in registry"
            lines += [
                f"### {marker}{item.job.title} - {company}",
                "",
                f"- {_travel_line(item)}",
                f"- score **{item.score:.2f}** - Fortune band: {band} - "
                f"posted {_posted(item)} - via {item.job.source}",
            ]
            if item.job.url:
                lines.append(f"- [Open posting]({item.job.url})")
            if item.reasons:
                lines.append(f"- why: {'; '.join(item.reasons)}")
            if item.flags:
                lines.append(f"- check: {'; '.join(item.flags)}")
            lines += [f"- track: `python -m job_agent mark {item.job.fingerprint} applied`", ""]

    if result.watchlist and config["output"].get("include_watchlist", True):
        lines += ["## Watchlist (below the cutoff, still worth a look)", "",
                  "| score | title | company | where | tier |",
                  "| --- | --- | --- | --- | --- |"]
        for item in result.watchlist[:25]:
            where = ", ".join(p for p in [item.geo.city, item.geo.state] if p) or item.job.location_raw
            title = f"[{item.job.title}]({item.job.url})" if item.job.url else item.job.title
            lines.append(
                f"| {item.score:.2f} | {title} | {item.job.company} | {where} | {item.geo.tier} |"
            )
        lines.append("")

    lines += ["## Board coverage", "", "| employer | ats | postings | status |",
              "| --- | --- | --- | --- |"]
    for source in result.sources:
        status = "ok" if source.ok else f"FAILED - {source.error}"
        lines.append(f"| {source.company} | {source.ats} | {source.fetched} | {status} |")
    lines.append("")

    if result.unconfigured:
        lines += [
            f"## Not wired up yet ({len(result.unconfigured)})",
            "",
            "These employers are in the registry but have no job-board endpoint, so "
            "nothing was fetched for them. Run `python -m job_agent discover --slug "
            "<slug>` or paste the careers URL into `data/companies.yaml`.",
            "",
        ]
        for company in sorted(result.unconfigured, key=lambda c: (c.priority != "high", c.name)):
            flag = " (high priority)" if company.priority == "high" else ""
            lines.append(f"- **{company.name}**{flag} - {company.careers_url}")
        lines.append("")

    return "\n".join(lines)


def render_json(result: RunResult) -> str:
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "started_at": result.started_at,
        "counts": {
            "postings_fetched": result.fetched,
            "matches": len(result.matches),
            "new_matches": len(result.new_matches),
            "watchlist": len(result.watchlist),
            "board_errors": len(result.errors),
        },
        "matches": [m.to_dict() for m in result.matches],
        "watchlist": [w.to_dict() for w in result.watchlist],
        "sources": [
            {"company": s.company, "slug": s.slug, "ats": s.ats,
             "fetched": s.fetched, "error": s.error}
            for s in result.sources
        ],
        "unconfigured": [
            {"name": c.name, "slug": c.slug, "careers_url": c.careers_url,
             "priority": c.priority}
            for c in result.unconfigured
        ],
    }
    return json.dumps(payload, indent=2)


_HTML_HEAD = """<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CIO / CTO insurance search</title>
<style>
  :root { color-scheme: light dark; --bg:#fbfaf8; --fg:#1a1a19; --muted:#6b6b66;
          --card:#ffffff; --line:#e5e3dd; --accent:#8a5a2b; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#161615; --fg:#f0efec; --muted:#a3a29d; --card:#1f1f1e;
            --line:#33322f; --accent:#d99a5b; }
  }
  body { margin:0; background:var(--bg); color:var(--fg);
         font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; }
  main { max-width: 820px; margin: 0 auto; padding: 32px 20px 64px; }
  h1 { font-size: 26px; margin: 0 0 4px; letter-spacing:-0.01em; }
  h2 { font-size: 15px; text-transform: uppercase; letter-spacing: .08em;
       color: var(--muted); margin: 36px 0 12px; }
  .summary { color: var(--muted); margin-bottom: 8px; }
  .job { background: var(--card); border: 1px solid var(--line); border-radius: 10px;
         padding: 14px 16px; margin-bottom: 10px; }
  .job h3 { margin: 0 0 4px; font-size: 17px; }
  .job a { color: var(--accent); text-decoration: none; }
  .job a:hover { text-decoration: underline; }
  .meta { color: var(--muted); font-size: 13px; }
  .new { display:inline-block; background: var(--accent); color: #fff; font-size: 11px;
         padding: 1px 7px; border-radius: 999px; vertical-align: middle; margin-right: 6px; }
  .score { float: right; font-variant-numeric: tabular-nums; color: var(--muted); }
  table { width:100%; border-collapse: collapse; font-size: 14px; }
  th, td { text-align:left; padding: 7px 8px; border-bottom: 1px solid var(--line); }
  th { color: var(--muted); font-weight: 600; }
  .flag { color:#b4541e; font-size:13px; }
</style>
<main>
"""


def render_html(result: RunResult, config: dict[str, Any]) -> str:
    labels = config["travel"]["tier_labels"]
    esc = html.escape
    parts = [_HTML_HEAD,
             f"<h1>CIO / CTO insurance search</h1>",
             f"<p class='summary'>{datetime.now().strftime('%A, %B %d %Y')} &middot; "
             f"{len(result.matches)} matches, {len(result.new_matches)} new &middot; "
             f"{result.fetched} postings scanned</p>"]

    buckets = result.by_tier()
    for tier in TIER_SEQUENCE:
        items = buckets.get(tier)
        if not items:
            continue
        parts.append(f"<h2>{esc(labels.get(tier, tier))}</h2>")
        for item in items:
            company = item.company.name if item.company else item.job.company
            title = esc(item.job.title)
            link = (f"<a href='{esc(item.job.url)}' target='_blank' rel='noopener'>{title}</a>"
                    if item.job.url else title)
            badge = "<span class='new'>NEW</span>" if item.is_new else ""
            flags = (f"<div class='flag'>check: {esc('; '.join(item.flags))}</div>"
                     if item.flags else "")
            parts.append(
                f"<div class='job'><span class='score'>{item.score:.2f}</span>"
                f"<h3>{badge}{link}</h3>"
                f"<div class='meta'>{esc(company)} &middot; {esc(_travel_line(item))}</div>"
                f"<div class='meta'>posted {esc(_posted(item))} &middot; via {esc(item.job.source)}"
                f" &middot; {esc('; '.join(item.reasons))}</div>{flags}</div>"
            )

    if result.watchlist:
        parts.append("<h2>Watchlist</h2><table><tr><th>Score</th><th>Role</th>"
                     "<th>Employer</th><th>Where</th></tr>")
        for item in result.watchlist[:25]:
            where = ", ".join(p for p in [item.geo.city, item.geo.state] if p) or item.job.location_raw
            title = esc(item.job.title)
            link = (f"<a href='{esc(item.job.url)}' target='_blank' rel='noopener'>{title}</a>"
                    if item.job.url else title)
            parts.append(f"<tr><td>{item.score:.2f}</td><td>{link}</td>"
                         f"<td>{esc(item.job.company)}</td><td>{esc(where)}</td></tr>")
        parts.append("</table>")

    parts.append("<h2>Board coverage</h2><table><tr><th>Employer</th><th>ATS</th>"
                 "<th>Postings</th><th>Status</th></tr>")
    for source in result.sources:
        status = "ok" if source.ok else f"failed: {esc(source.error)}"
        parts.append(f"<tr><td>{esc(source.company)}</td><td>{esc(source.ats)}</td>"
                     f"<td>{source.fetched}</td><td>{status}</td></tr>")
    parts.append("</table></main>")
    return "\n".join(parts)


def write_reports(result: RunResult, config: dict[str, Any], directory: Path) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d")
    formats = config["output"].get("formats", ["markdown"])
    written: list[Path] = []

    renderers = {
        "markdown": (f"{stamp}-cio-cto.md", lambda: render_markdown(result, config)),
        "json": (f"{stamp}-cio-cto.json", lambda: render_json(result)),
        "html": (f"{stamp}-cio-cto.html", lambda: render_html(result, config)),
    }
    for fmt in formats:
        if fmt not in renderers:
            continue
        filename, render = renderers[fmt]
        path = directory / filename
        path.write_text(render(), encoding="utf-8")
        written.append(path)
        if fmt == "markdown":
            latest = directory / "latest.md"
            latest.write_text(render(), encoding="utf-8")
            written.append(latest)
    return written
