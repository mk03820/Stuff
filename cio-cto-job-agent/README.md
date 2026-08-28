# CIO / CTO insurance job agent

Finds open **Chief Information Officer** and **Chief Technology Officer** seats at
insurance-industry employers on the east coast, and ranks them by the thing that
actually decides whether a job is workable: **how you would get there every week**
from Dover, New Hampshire.

It pulls from four channels - executive search firms, insurance industry job
boards, your own LinkedIn/recruiter email alerts, and company career sites -
scores everything the same way, remembers what it has already shown you, and
tells you what is new since last time.

---

## The travel model

The whole search is organized around three tiers. They are not vague labels -
each one is a rule the code applies and can explain for any location:

Home is **Dover, NH**, which sits in the middle of the Portland–Boston corridor:
Portland is ~55 minutes north, Boston ~75 minutes south.

| Tier | Meaning | Rule |
| --- | --- | --- |
| **Tier 1 - daily drive** | Sleep at home. | Within **40 miles** of the Portland–Dover–Boston line **and** an estimated drive from Dover of **≤ 90 minutes**. Both tests must pass. |
| **Tier 2 - drive + hotel** | Drive down, stay over, drive back. Boston ⇄ Hartford band. | Within **55 miles** of the Boston–Providence–Hartford line, **or** within **175 miles** of Dover or Boston. |
| **Tier 3 - fly + hotel** | Hybrid cadence, flight and hotel each trip. | Anywhere else in the in-scope east-coast states (ME, NH, VT, MA, RI, CT, NY, NJ, PA, DE, MD, DC, VA, NC, SC, GA, FL). |
| *Out of scope* | Dropped, scored zero. | Everything west of that. Chicago, Columbus, Des Moines and friends never reach the report. |

Tier 1 from Dover covers Portsmouth (13 min), Manchester (40), Portland (55),
Boston (73) and the whole corridor between them. The 90-minute cap is what keeps
Worcester (99 min) and Providence (123 min) in Tier 2 despite both being close to
Boston - proximity to Boston is not the test, a real day trip from Dover is.
Change `travel.commute_max_drive_minutes` in `config/config.yaml` to move that
line.

Check any location yourself:

```console
$ python -m job_agent where "Windsor, CT"
'Windsor, CT'
  tier       drive_overnight - Tier 2 - drive + hotel (Boston/Hartford band)
  resolved   Windsor, CT (confidence: high)
  distance   130 mi from Dover (~161 min drive), 88 mi from Boston (~110 min)
  corridor   6 mi off the nearest scoped corridor
```

Remote postings are not taken at face value. A posting that names no location is
anchored to the employer's headquarters, so "Remote" from a west-coast carrier is
still out of scope, while "Remote" from Hartford lands in the report flagged
*confirm the office cadence*.

---

## What counts as a match

A posting has to clear four bars, weighted into one score (0–1):

- **Title (35%)** - `Chief Information Officer`, `Chief Technology Officer`, `CIO`,
  `CTO`, `CDIO` and the combined variants score full. Adjacent seats
  (`Chief Digital Officer`, `SVP Technology`, `Head of Technology`) score 0.55 so
  they appear without crowding out the real thing. Recruiter noise - CIO *advisory*
  consultants, executive assistants *to* the CIO, interns - is rejected outright.
- **Geography (30%)** - the tier above.
- **Industry (20%)** - employers in the registry are insurance by definition.
  Anyone else has to earn it from the posting text (underwriting, claims,
  actuarial, policyholder, P&C, annuity, reinsurance...). A CTO job at a robotics
  startup in Portland scores zero, not "close enough".
- **Employer (15%)** - Fortune band. `top100` through `top1000` score 1.00 down to
  0.80; registry employers outside the Fortune 1000 score 0.45; unknown employers
  0.20.

Plus a small bonus when the role sits at a known office of the employer, and a
penalty when the title reads *divisional*, *regional*, *deputy* or *interim* -
those are flagged as "not clearly the enterprise-level seat" rather than dropped.

Anything scoring ≥ `0.55` lands in the report; `0.40`–`0.55` goes to a watchlist
table at the bottom. Both thresholds live in `config/config.yaml`.

To restrict the search to confirmed Fortune 1000 employers only, set
`scoring.require_fortune_1000: true`.

---

## Where the roles come from

Company career sites are the *worst* channel for this search, and it is worth
being blunt about why: a Fortune 500 insurance CIO seat is almost never posted
on the company's own board. It goes to a retained search firm, and most of those
searches are never published anywhere. So the agent works four channels, and the
report tells you which one each match came from.

| Channel | What it is | Reality |
| --- | --- | --- |
| **Search firms** | Retained and specialist firms' "current opportunities" pages | The best public channel. Firms publish a fraction of their book, but what they publish is the right seniority. |
| **Industry boards** | GreatInsuranceJobs, iHire Insurance | Carriers post executive roles here that never reach their own site. |
| **Inbox alerts** | Your LinkedIn job alerts and recruiter mail, read over IMAP | The highest-volume channel, and the only legitimate way to cover LinkedIn. |
| **Company boards** | The 68-employer registry from before | Still worth running - it is the ground truth for the minority that *is* posted. |

Turn channels on and off in `config/config.yaml` under `channels:`, or per run:

```bash
python -m job_agent run --channel search_firms industry_boards email
```

### The search-firm registry

`data/recruiters.yaml` holds 36 firms, boards and networks, each tagged by kind
(`retained-generalist`, `retained-tech-exec`, `insurance-specialist`,
`industry-board`, `network`, `intel`) and by whether it publishes at all.

```bash
python -m job_agent firms                              # everything, with wiring status
python -m job_agent firms --kind insurance-specialist  # Jacobson, Capstone, Oliver James...
python -m job_agent discover --firms-only --write      # probe them all for feeds
```

Discovery for a firm is a small crawl rather than a guess: fetch the site, follow
up to four links that look like an openings page, and on each page look for an
RSS/Atom feed, embedded `schema.org/JobPosting` markup, or a hosted ATS - then
*prove* the candidate by calling it and counting postings. Nothing is written to
`data/ats_overrides.yaml` unless it returned real roles.

### The firms that never post - use the phone

Roughly a sixth of the registry publishes nothing. Egon Zehnder, BlueSteps, the
SIM Boston chapter and Hunt Scanlon are not scraping targets; they are the
relationship channel, and for retained work that is where the market actually
is. The agent says so rather than pretending, and prints the call list:

```console
$ python -m job_agent firms --outreach --priority high

  The Jacobson Group  [insurance-specialist, high priority]
    https://jacobsononline.com
    The largest insurance-only talent firm in the US, executive search plus
    interim. The single highest-value relationship for an insurance CIO search.

  Heller Search Associates  [retained-tech-exec, high priority]
    https://www.hellersearch.com
    Retained search exclusively for CIO, CTO, CISO and technology executive seats.

  The Bowdoin Group  [retained-tech-exec, high priority]
    https://www.bowdoingroup.com
    Boston-based; regionally the right firm to know for a Tier 1 seat.
```

One entry is not a job source at all: **Hunt Scanlon** is trade press that reports
which firm won which search. A story naming the firm retained for an insurance
CIO search tells you exactly who to call, days before anything is posted.

### Confidential postings

Retained roles are usually posted without the client's name - "our client, a
Fortune 500 property and casualty carrier". Scoring those like an unknown
employer would bury exactly the roles worth having, so a confidential posting
that arrived through a search firm gets a company-score floor (0.55), a bump if
the text names a Fortune band, and a flag reading *employer not disclosed -
confirm before spending time on it*.

## LinkedIn, honestly

LinkedIn publishes no job-search API, and its terms prohibit scraping. Anything
that claims otherwise is either using an unofficial endpoint that will break and
may get the account restricted, or a paid Talent Solutions partnership.

What does work is the channel LinkedIn already gives you: **email alerts**. Set
up saved searches ("Chief Information Officer", insurance, New England), have
them delivered to a dedicated folder, and let the agent read that folder over
IMAP. It is your own mail, on your own machine, with your own credentials.

```bash
export JOB_AGENT_IMAP_HOST=imap.gmail.com
export JOB_AGENT_IMAP_USER=you@example.com
export JOB_AGENT_IMAP_PASSWORD='app-password-not-your-real-one'
```

Then set `email.enabled: true` and point `email.folder` at the folder. Check it
end to end before wiring it into a run:

```console
$ python -m job_agent inbox
Connecting to folder 'Job Alerts', last 14 days...
12 message(s) read, 27 posting(s) parsed, 1 unparsed.
  Chief Information Officer  |  Liberty Mutual Insurance  |  Boston, MA
  Chief Technology Officer   |  The Hartford              |  Hartford, CT
```

Credentials are read from environment variables only - never the config file,
never the database, never a log line. Use an app password, not your account
password.

Two parsers run: one for LinkedIn's alert format, and a deliberately
conservative one for recruiter mail that only lifts lines reading like an
executive technology title. Alert layouts change without notice, so anything
that cannot be parsed is **counted and saved** to `state/unparsed/` rather than
silently dropped - if a recruiter's format matters to you, that file is what a
new parser gets written from.

## Quickstart

```bash
cd cio-cto-job-agent
pip install -r requirements.txt

python -m job_agent firms --outreach            # the call list, no setup needed
python -m job_agent discover --firms-only --write   # wire up what publishes
python -m job_agent run                         # scan, score, write the report
open reports/latest.md
```

The first `run` marks everything as new. From then on the "NEW" entries are the
only part worth reading.

## Wiring up a company's job board

The company registry ships with `ats: { type: unknown }` for almost every
employer, on purpose. A **guessed** endpoint is worse than none: it returns zero
postings and the run still looks healthy. So endpoints are discovered from
evidence and verified before use.

```bash
python -m job_agent discover --only-unconfigured --write
python -m job_agent verify        # re-check everything already configured
```

`discover` reads each employer's careers page, looks for the fingerprints ATS
vendors leave behind (Greenhouse, Lever, Ashby, SmartRecruiters, Workday), then
*proves* the candidate endpoint by calling it and counting postings. Verified
endpoints are written to `data/ats_overrides.yaml`, which is merged over
`data/companies.yaml` at load time - so the hand-maintained registry keeps its
comments and ordering.

To fill one in by hand, read it off the careers URL:

```
https://acme.wd5.myworkdayjobs.com/External_Careers
        └tenant┘ └host─────────────┘ └site────────┘

ats: { type: workday, host: acme.wd5.myworkdayjobs.com, tenant: acme, site: External_Careers }
```

**Boards with no public API.** Several large carriers run iCIMS, Taleo,
SuccessFactors or Phenom, which expose no JSON board. `discover` says so
explicitly instead of failing quietly. Track those employers through the manual
file below - `run` reports every unconfigured employer and firm at the bottom of
each digest, with its URL, so nothing goes silently unwatched.

### Postings you find yourself

Copy `data/manual_postings.example.json` to `data/manual_postings.json` and paste
in anything from a recruiter, LinkedIn or a careers page you check by hand. Set
`"via"` and `"channel"` on an entry and it is tracked as a search-firm role.
Everything gets the same scoring, tiering, dedupe and new-since-last-run
tracking as the automated channels.

## Commands

| Command | What it does |
| --- | --- |
| `run` | Scan every configured source, score, write reports. `--channel search_firms email` limits the channels, `--slug` limits to named employers/firms, `--dry-run` prints instead of writing, `--manual-only` skips the network. |
| `discover` | Find and verify endpoints from careers and openings pages. `--firms` adds the search firms, `--firms-only` does just them, `--write` saves what verified. |
| `verify` | Re-check the endpoints already configured. Exits non-zero on failures. |
| `companies` | List target employers with their Fortune band, travel tier and wiring status. Tier is the employer's *nearest office*, not its HQ. |
| `firms` | List search firms, industry boards and networks. `--outreach` prints the call list, `--kind` filters by type. |
| `inbox` | Test the LinkedIn/recruiter email channel over IMAP and show what it parses. |
| `where` | Explain the travel tier for any location string. |
| `pipeline` | Everything currently tracked, with status. |
| `mark <fingerprint> applied` | Update a posting's status (`new`, `seen`, `applied`, `interviewing`, `ignored`, `closed`). Ignored postings never come back. |

---

## Tuning

Everything the agent decides comes from three files:

- **`config/config.yaml`** - title patterns, exclusions, industry vocabulary,
  the travel geometry and thresholds, scoring weights, channels, IMAP settings,
  output formats.
- **`data/companies.yaml`** - the 68 target employers: Fortune band, segment, HQ,
  major sites, careers URL, ATS endpoint.
- **`data/recruiters.yaml`** - the 36 search firms, industry boards and networks,
  with whether each publishes and whether it is worth a direct relationship.

`data/cities.yaml` is an offline gazetteer (230 cities) so location resolution
needs no geocoding service. Add rows freely; unknown cities fall back to state
centroids at lower confidence, and anything unresolvable is reported as
`location unclear - review` rather than dropped.

### About the Fortune bands

`fortune_band` is deliberately a band (`top100`, `top250`, `top500`, `top1000`),
not a rank. Ranks move every year and precision buys nothing here - the scorer
only reads the band. Employers whose Fortune listing depends on domicile
(Bermuda, Irish and Canadian parents such as Arch, Aon, WTW, Sun Life, John
Hancock) or on nonprofit status are marked `unverified` and scored like unranked
registry employers until you confirm them. **Verify the bands annually** against
fortune.com - they are a snapshot, not a live feed.

---

## Running it on a schedule

Weekly is the right cadence for executive postings. Locally:

```cron
0 7 * * 1 cd /path/to/cio-cto-job-agent && /usr/bin/python3 -m job_agent run
```

Or use the included GitHub Actions workflow (`.github/workflows/job-scan.yml`),
which runs every Monday morning and uploads the digest as a build artifact.

---

## Limits worth knowing

- **It reads public, machine-readable sources only** - the JSON endpoints
  Greenhouse, Lever, Ashby, SmartRecruiters and Workday publish for their
  customers' boards; RSS/Atom feeds; and `schema.org/JobPosting` markup, which
  sites publish specifically so machines can read it. It does not scrape
  LinkedIn, Indeed or Glassdoor, all of which prohibit it.
- **Most retained searches are never posted at all.** No tool fixes that. The
  outreach list and the inbox channel exist because the relationship *is* the
  channel for this level of role - treat the scan as a systematic floor under
  the search, not the search itself.
- **Email parsing is best-effort.** Alert layouts change without notice.
  Unparsed messages are counted and saved rather than dropped, but check
  `state/unparsed/` occasionally.
- **Distances are straight-line estimates** scaled to road miles (×1.20 at
  58 mph), not routed drive times. They are calibrated for tier bucketing -
  Portland→Boston comes out at ~2h - not for planning a specific morning.
- **Fortune bands and the registry are a maintained snapshot**, not live data.

## Tests

```bash
pip install pytest && python -m pytest tests -q
```

65 tests covering the tier geometry, the location parser's real-world string
shapes (`USA - CT - Hartford`, `Hartford, Connecticut, United States`), title
matching and rejection, the scoring gates (including confidential retained
searches), every board and feed adapter against recorded payloads, the LinkedIn
and recruiter email parsers against real MIME messages, and end-to-end runs for
both the company and search-firm channels. No test touches the network or a
mailbox.
