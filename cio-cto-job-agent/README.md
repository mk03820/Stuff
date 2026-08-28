# CIO / CTO insurance job agent

Finds open **Chief Information Officer** and **Chief Technology Officer** seats at
insurance-industry employers on the east coast, and ranks them by the thing that
actually decides whether a job is workable: **how you would get there every week**
from Portland, Maine.

Every run produces a digest (markdown, HTML and JSON), remembers what it has
already shown you, and tells you what is new since last time.

---

## The travel model

The whole search is organized around three tiers. They are not vague labels -
each one is a rule the code applies and can explain for any location:

| Tier | Meaning | Rule |
| --- | --- | --- |
| **Tier 1 - daily drive** | Sleep at home. Portland ⇄ Boston corridor. | Within **40 miles** of the Portland–Portsmouth–Boston line **and** an estimated drive from Portland of **≤ 2h45**. Both tests must pass. |
| **Tier 2 - drive + hotel** | Drive down, stay over, drive back. Boston ⇄ Hartford band. | Within **55 miles** of the Boston–Providence–Hartford line, **or** within **175 miles** of Portland or Boston. |
| **Tier 3 - fly + hotel** | Hybrid cadence, flight and hotel each trip. | Anywhere else in the in-scope east-coast states (ME, NH, VT, MA, RI, CT, NY, NJ, PA, DE, MD, DC, VA, NC, SC, GA, FL). |
| *Out of scope* | Dropped, scored zero. | Everything west of that. Chicago, Columbus, Des Moines and friends never reach the report. |

The two-part Tier 1 rule is the one that matters. Proximity to Boston alone is
not enough: Lincoln, RI sits 37 miles from Boston but three hours from Portland,
so it is Tier 2, not Tier 1. Worcester (2h34 from Portland) stays Tier 1.

Check any location yourself:

```console
$ python -m job_agent where "Windsor, CT" "Portsmouth, NH"
'Windsor, CT'
  tier       drive_overnight - Tier 2 - drive + hotel (Boston/Hartford band)
  resolved   Windsor, CT (confidence: high)
  distance   174 mi from Portland (~216 min drive), 88 mi from Boston (~110 min)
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

## Quickstart

```bash
cd cio-cto-job-agent
pip install -r requirements.txt

python -m job_agent companies --priority high   # who we are targeting
python -m job_agent discover --priority high --write   # find their job boards
python -m job_agent run                          # scan, score, write the report
open reports/latest.md
```

The first `run` marks everything as new. From then on the "NEW" entries are the
only part worth reading.

---

## Wiring up a company's job board

The registry ships with `ats: { type: unknown }` for almost every employer, on
purpose. A **guessed** endpoint is worse than none: it returns zero postings and
the run still looks healthy. So endpoints are discovered from evidence and
verified before use.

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
file below - `run` reports every unconfigured employer at the bottom of each
digest, with its careers URL, so nothing goes silently unwatched.

### Postings you find yourself

Copy `data/manual_postings.example.json` to `data/manual_postings.json` and paste
in anything from a recruiter, LinkedIn or a careers page you check by hand. They
get the same scoring, tiering, dedupe and new-since-last-run tracking as the
automated boards. This matters more than it sounds: **most executive searches are
never posted publicly**, so the highest-value roles usually arrive by email.

---

## Commands

| Command | What it does |
| --- | --- |
| `run` | Scan every configured board, score, write reports. `--dry-run` prints instead. `--manual-only` skips the network. `--slug unum the-hartford` limits the run. |
| `discover` | Find and verify job-board endpoints from careers pages. `--write` saves them. |
| `verify` | Re-check the endpoints already configured. Exits non-zero on failures. |
| `companies` | List target employers with their Fortune band, travel tier and wiring status. |
| `where` | Explain the travel tier for any location string. |
| `pipeline` | Everything currently tracked, with status. |
| `mark <fingerprint> applied` | Update a posting's status (`new`, `seen`, `applied`, `interviewing`, `ignored`, `closed`). Ignored postings never come back. |

---

## Tuning

Everything the agent decides comes from two files:

- **`config/config.yaml`** - title patterns, exclusions, industry vocabulary,
  the travel geometry and thresholds, scoring weights, output formats.
- **`data/companies.yaml`** - the 68 target employers: Fortune band, segment, HQ,
  major sites, careers URL, ATS endpoint.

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

- **It reads public job-board APIs only** - the JSON endpoints Greenhouse, Lever,
  Ashby, SmartRecruiters and Workday publish for their customers' own boards. It
  does not scrape LinkedIn, Indeed or Glassdoor, all of which prohibit it.
- **Executive roles are often unposted.** Treat this as a systematic floor under
  your search, not the whole search. The manual-postings file is there so
  recruiter conversations flow through the same ranking.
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
matching and rejection, the scoring gates, every board adapter against recorded
payloads, and an end-to-end run. No test touches the network.
