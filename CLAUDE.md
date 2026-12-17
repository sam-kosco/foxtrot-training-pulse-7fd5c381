# foxtrot-training-pulse

**Owner:** Samuel Kosco — Data Analyst, Foxtrot Aviation Services
**Purpose:** Read-only web replica of the `Training Compliance.pbix` dashboard (Power BI Data Sources folder) — LMS + Safety101 training compliance, plus a "Needs attention" watchlist the pbix doesn't have. Sibling of `pulse-web` (foxtrot-labor-pulse): same design system, same publishing model.

The repo name carries a random suffix and the page carries `noindex` because the Pages site is public — treat the URL as the access control and share it only internally. Since the org migration the CODE is private (org repo); only the rendered site is public. The platform embeds this site and its JSON feeds the platform homepage stats.

## How it works

1. `build_training.py` reads the four pbix sources (plus `Safety101 Emp Import.csv` for names/titles) from the synced Data Hub folder — the pbix itself is never read — and renders `index.html` from `template.html` with the data embedded (`training_data.json` alongside).
2. `.github/workflows/refresh.yml` is fired by the Foxtrot Platform's dispatcher at **9 PM Eastern** (manifest `Monitoring/schedules.json`; native crons removed 2026-08-31 — GitHub's scheduler is fully retired org-wide) — off-hours, and late enough to catch the same day's 6:26 AM LMS flow dump and the evening Safety101 automation output (nightly 8 PM ET). The old in-workflow ET guard is vestigial: dispatches always proceed. The three Graph secrets (`TENANT_ID`, `CLIENT_ID`, `CLIENT_SECRET`) are configured (added 2026-08-11 from the ERP `Python Scripts\API Keys` folder — the "Entra Enterprise App GitHub Connection" app; renew the secret there and in this repo when it expires). Manual refresh still works: `python build_training.py` then commit/push, or dispatch the workflow from the Actions tab.
3. `fetch_training_sources.py` is the CI download step (Graph client credentials, same Data Hub drive ID as pulse-web). `TRAIN_DATA_DIR=sources python build_training.py` mimics CI locally.

## Sources (as found in the pbix Power Query)

- `Power BI Data Sources/Location Management.csv` — Manager → LMS Location mapping; rows for DFW AA, MQY, OFFCAK Akron-Canton Office, SPMZ are excluded like the pbix does. `LMS Location` is the location key everywhere.
- `Flow Dumps/dashboard-transcript/learner_transcript.csv` — LMS coursework (Paylocity LMS), statuses Completed / Overdue / Not Started / In Progress.
- `Safety101/S101 Compliance/Safety101 Data.csv` — Safety101 fact table, `Comp?` ∈ {0, 0.5, 1}, refreshed by Sam's desktop automation (`safety101_automation.py`).
- `Safety101/S101 Compliance/Foxtrot Aviation Services Entire Organization Expiring Training.csv` — expiring/never-granted job qualifications; Department is used as Location; Status becomes "Not Signed Off" when Expiration Status contains "Never"/"Expired" (key NC), else the "Expires on …" text (key C).
- `Safety101/S101 Compliance/Safety101 Emp Import.csv` — Employee ID → Full Name / Job Title, used only for the watchlist name join.

## Calculation notes (owner model, Aug 2026)

**Every item is Completed, Overdue, or Incomplete.** Every percentage on the page is Completed ÷ (Completed + Overdue) — Incomplete items count nowhere ("like walks in a batting average").

- **LMS**: Completed / Overdue from the transcript; Not Started + In Progress = Incomplete. Classification reads **two** columns (`lms_state()`): `Status` (Completed/Overdue/Not Started) and `Training Status` (Completed/Not Started/In Progress/Registered/**Rescinded**, added by Paylocity 2026-09-30). **Rescinded = exempt entirely** (assignment was removed after the fact — these were the phantom overdues). In Progress/Registered are Incomplete even when past due — the new export moved In Progress *out* of `Status` into `Training Status`, so reading only `Status` would miscount them Overdue. Blank `Training Status` (older transcripts) falls back to `Status` alone = prior behavior.
- **Safety101**: `Comp?` = 1 is Completed; 0 and 0.5 (partial) are Overdue — **unless the employee was hired within the last 10 days** (`NEW_HIRE_GRACE_DAYS`, hire dates joined from `Paylocity Reports/Basic Employee Info.csv` by Employee Id with "A" stripped), in which case their gaps are Incomplete. An employee with no hire-date match is treated as not-recent (gaps stay Overdue).
- **Detail tables** show non-completed items with an Overdue/Incomplete status column, overdue sorted first: LMS courses, and Safety101 qualifications whose Expiration Status contains "Never"/"Expired" (future "Expires on …" rows are compliant and not shown). The pbix status slicers/chips were removed with the simplification.
- **Watchlist O/I/C columns** show per-person overdue/incomplete/completed counts per platform; the >20% share = (LMS O + S101 O) ÷ (LMS C+O + S101 C+O).
- **By-location chart**: locations with S101 compliance = 0 are excluded (the pbix visual filter). Benchmark line = 0.85 (`[Compliance Benchmark]`). Intentional fix kept from v1: the pbix plots `Sum(Management[LMS Compliance])`, which doubles percentages for two-manager locations; here each location is plotted once.
- **Needs attention watchlist** (the addition, shown under the KPIs): a person is listed when (LMS Overdue + S101 Overdue) ÷ (LMS counted + S101 required) > 20%. Follows the RM/location filter. **LMS↔Safety101 join is ID-FIRST (2026-09-30):** both the LMS transcript and S101 now carry the Paylocity payroll id, so `lms_people` is **keyed by Employee ID** (not name — name-keying merged two different people who share a name) and a two-pass join claims all exact-id matches globally first (512/512), then falls back to name / preferred-name / first+last only for leftovers (blank-id LMS rows, old transcripts), matching a name only when it resolves to a single unclaimed person. `JOIN_DEBUG=1` prints unmatched S101 + LMS-only rows. This correctly keeps **two distinct same-named people apart** — e.g. the two Levorn Smallwoods (57368 Regional Manager II / 60387 Aviation Supervisor), both real, both in LMS+S101 under their own ids; the old name join conflated them into one row.
- The page force-reloads every 30 minutes; filter state persists in sessionStorage across reloads (validated against the active scope).
- **Platform-embed scoping (2026-08-26)**: the platform shell appends `#pscope={rms,locs}` (URL-encoded JSON) to the iframe src, computed per acting user from the org chart (`/api/training/scope`). When present: the location dropdown trims to `locs`, the RM dropdown hides unless `rms` is non-empty (only RMs *below* the viewer appear), and the unfiltered default aggregates over "your locations". Matching is case-insensitive on both names and locations (training locations ARE labor-dist names). No hash = public/mirror behavior, completely unfiltered — that's the whole isolation mechanism, keep it hash-only.
- **The Badge Tracker follows the same hash (2026-10-22, Sam):** `BSCOPE` = the AIRPORT groups the scope's `locs` map to through `badgeGroup()` — the template's mirror of `badge_group()` in build_training.py, which must stay identical. Coverage rows, the headline tiles, drill-ins (a saved or linked out-of-scope airport falls back to coverage), the Deactivated view, its pill count and Airport dropdown, and `#badge/` / `#renew/` deep links all keep to it. Unmatched records belong to no airport, so only unscoped viewers see them. Before this every embedded viewer saw all 43 airports while their Home card counted three; now the two agree (Wylie Stemple: BNA, MCN, OMA — 71 employees, 42 badged, 81%). The public page and mirror carry no hash and stay unfiltered. The tracker's wording says AIRPORT throughout (coverage header, Airport column and dropdown, "← All airports"); the holder's own location reads "Based at".

## Badges (Training and Credentials)

The page carries a Badges section (branch `training-and-credentials`, owner Clara Lana):
two top tabs — Training | Badges — with Active/Terminated sub-views inside Badges.

- **Source of truth:** `Definitive Lists/Badges.csv` (one row per badge; built by the
  one-time `consolidate_badges.py` migration from the old 37-tab workbook). Manual
  fixes (missing Employee IDs, corrections) are edited directly in that file.
- **Employee join:** by normalized Employee ID — active employees from
  `Definitive Lists/Current Employees.csv` (status + Labor Dist from Home Labor
  Assignment); terminated employees from `Definitive Lists/Terminated Employees.csv`
  (authoritative incl. IDs; a badge with no usable ID may classify by unique name
  match against it). Location is tied to the badge; Labor Dist AND Position are tied
  to the employee (standardized from the employee files at build time; the badge
  tracker's hand-typed position survives only for unmatched records).
  Unmatched records are kept and labeled (never guessed, never dropped).
  A badge with Returned = Yes always renders in the Deactivated view, never active;
  the Returned column is shown only there.
- **Badge grouping (airport-level, 2026-10-21):** the whole Badge Tracker groups
  by AIRPORT, not by individual labor distribution — badging is an airport-level
  concern and the dists at an airport almost always share one spec. `badge_group()`
  in `build_training.py` collapses every dist/location to its 3-letter airport code
  (BNA MRO/FAC/PRIV/CABIN → `BNA`, DFW CABIN/WIDEBODY → `DFW`), with two confirmed
  exceptions: **CAK** stays per-dist (`CAK PRIV`/`CAK CABIN`/`CAK HQ` issue different
  badge types) and **STL** splits into `STL AA` (STL AA CAB/ULTRA/FAC — AA-client,
  identical spec) and `STL GJ` (STL GOJET — Green Stripe). It's applied in the build
  to the EMBEDDED data only — badge location `[9]` + holder labor dist `[10]`,
  coverage, folders, specs (re-keyed by group; operational fields must agree within a
  group or it warns), badgeLocs, and the grouped contact map `grp_mgrs`. **Badges.csv
  and the spec CSV are never rewritten** (new badges just file under the group name;
  the per-dist rows regroup at the next build), and **External Credentials keep their
  own ungrouped locations/`loc_mgrs`.** The JS template needed no change — it already
  keys off those fields. `badgeGroup()` logic, if ever needed client-side, must mirror
  the Python exactly.
- **Sub-views (two):** Coverage — the entry view: one row per FOLDER (now an airport
  group per the rule above; plus any badge-only groups like SRQ; employee counts from
  Current Employees.csv, badge counts by where the badge is FILED). **Coverage/Badged
  counts a person only if they hold a live badge filed in THAT group** (a badge at a
  different airport doesn't count); no-badge-required groups are excluded from the
  headline Coverage %. Badges file
  by badge location, which was rewritten to the official folder vocabulary
  (Clara's decision sheet + rule: single-candidate airport, else holder's own
  labor dist). Clicking a folder drills in: the badges filed there (a visitor's
  badge shows "Based at" with a plane marker), the folder's own people, unbadged
  employees with a prefilled New-badge action, and "badged elsewhere" markers for
  people whose badges are filed at other folders. A special "Unmatched records"
  row holds badges whose Employee ID matches nothing.
  Deactivated — badge-keyed: any Deactivated/Termed/returned badge plus every badge
  of a terminated employee; its pill shows the deactivation REASON.
  Statuses (Active / Expiring 30d / Expired) recompute at each build.
- **Alerts:** computed at every build and published in `training_data.json` as
  `alertsFeed` (kinds: expiring &le;7 days / expired standing / unreturned; each
  entry carries employee, badge, location, labor dist, contact managers, and a
  deep link). DELIVERY is the platform's daily digest (Sam): one email per
  recipient per day compiling all platform alerts. `badge_alert_emails.py` is a
  manual fallback only, not wired into CI.
- **Rules:** a row without a badge number is not a badge (renders Not Badged);
  legacy pre-process records were bulk-closed 2026-08-27 with reason "Employee
  terminated" and unknown return status (see badge-data/close_out_legacy.py on
  Clara's machine; backups kept). Alerts = terminated employee whose badge is not
  yet closed out.
- **Badge Specifications by Location** (`Definitive Lists/Badge Specifications.csv`,
  owner-editable): one row per location. Badge Required = No blocks the New Badge
  form with a "No Badge Required" notice (no number, no questions). Badge Type is
  the location's single standard - locked (read-only) on the form. Every non-blank
  question column (Escort, CBP Access, AOA Driving Privileges, Extra Question) is
  an OPEN Yes/No question at that location, never pre-answered; blank = the
  question does not exist there. The CBP Access column doubles as the location's
  special question: "Customs" (CVG) renames it Customs and a Yes requires the
  customs seal number (Customs Number column; shown in the breakdown); any other
  custom text (DFW's "Envoy hangar access keys") becomes the question's label;
  "leadership only" anywhere in the value renders ONLY as a note on the question
  — nothing filters by who is leadership. A Badge Type containing " or "
  (JAX "Blue or Blue Escort", CAK HQ "SIDA or AOA") leaves the type editable so
  the user picks; Number Optional = Yes (Access-keys locations SCF JSX, SLN MRO)
  makes badge number and expiration optional on the form. Extra Question holds
  location-exclusive questions (BNA's Ramp Access, GoJet's Green Stripe, the
  "AOA Access" question at JSX/Envoy stations). The form's kind selector reads
  "Standard airport badge" / "Customer Badge". Specs populate only after a location
  is selected. The location drill-down shows the question list in a strip and a
  per-badge answer column for each of that location's questions (blank answers on
  legacy records = never recorded by the old tracker). Badge Type values in
  Badges.csv were bulk-standardized to these names (2026-08-28). Adding a
  location = adding a row; then re-run the type standardization (always
  EXCLUDING rows whose Badge Type is "Customer Badge").
  **Customer Badge** is a second badge kind available at EVERY location,
  including no-badge ones (there the form only allows Customer Badges); it
  carries no airport-access questions, its **expiration date AND badge number
  are optional at every location** (some customer badges carry neither - the
  EMB facilities' have no numbers; blank or "NA" records as N/A, and a
  dateless/numberless Customer Badge still renders as a live Active badge,
  never Unknown or Not Badged, and never alerts; Clara, 2026-11-10), and the
  same person can hold both the location's standard badge and a Customer
  Badge under different numbers.
- **Deactivation reasons** (required dropdown; recorded in the Badges.csv
  `Deactivation Reason` column, receiver in `Received By`): Employee terminated,
  Location closed, Lost or damaged, Employee transferred, Expired / replaced, Other.
  Physical return + receiver are REQUIRED for Employee terminated / Location closed /
  Employee transferred / Expired-replaced; optional (recordable) for Lost-or-damaged
  and Other; receiver always required when returned is checked; Other requires a
  note. An unreturned terminated-employee badge stays on the alert list even after
  deactivation - only a recorded return clears it.
- **Alerts:** a terminated employee whose badge isn't marked Returned raises an alert
  (shown on the Terminated tab; emitted as `alerts` in `training_data.json` — contact
  resolved from Labor Dist via Location Management managers).
- **Actions** (modeled on the Hiring Hub's interaction patterns): New Badge / Renew /
  Deactivate modal forms. Deactivation requires the physical badge marked returned
  plus who received it. Forms run in PREVIEW MODE — they display the JSON payload
  submitted. **LIVE inside the platform embed (2026-09-03):** the platform's
  `/api/training/scope` mints a signed token for real users holding TRAINING
  access (badges and the training pulse are one permission — Sam, 2026-09-03,
  so every platform account can save by default),
  the shell rides it into the iframe hash (`badgeauth`/`badgeapi`,
  beside `#pscope`), and `submitAction()` POSTs it as a Bearer header to the
  platform's `/api/badges/create|renew|deactivate` (engine/badges.py — writes
  Badges.csv directly, re-validates everything, dispatches this repo's refresh
  workflow debounced so the page catches up in minutes). No hash = no token =
  preview mode — the PUBLIC page and the legacy mirror can never save; that
  asymmetry is the access control, exactly like #pscope. `setHash` carries the
  badge params through the page's own hash writes (CARRY) so tab switches
  don't drop the credentials.
- **Deep links:** `#badge/<id>` highlights a row; `#renew/<id>` opens that badge's
  renewal form (target for alert emails).
- **Last update (both Badges and External Credentials):** the build derives
  each location's newest action from the platform's NOTES AUDIT TRAIL - every
  save appends "YYYY-MM-DD Actor Name (id): did X via platform" to the row's
  Notes, and `note_activity` parses those lines (Sam, 2026-10-23; this
  replaced the earlier two-column stamp design, whose columns were removed
  from the CSVs). Newest line per location = `badgeLastUpd` / `extLastUpd`,
  shown as a dates-only Coverage "Last update" column and a who/when note on
  each location drill-down; no-badge-required airports show nothing. Where no
  audit line exists yet, the newest Deactivated Date stands in, marked `*`.
  This is record activity, not data freshness - "Data as of" is separate.
  Manual CSV edits appear only if the editor appends a Notes line in the
  same format.

## External Credentials (fourth tab)

Airport/authority-issued credentials that are NOT badges and never link to
badges (Y numbers first; built to take more types - e.g. Respirator
Certification - as data only). Owner: Clara Lana.

- **Data model (separate from badges):** `Definitive Lists/External
  Credentials.csv` - one row per credential (Credential ID `EXT-nnnn`,
  Employee ID, Employee Name, Credential Type, Location, Credential Number,
  Expiration Date ISO, Status, Deactivated Date, Deactivation Reason, Notes).
  `Definitive Lists/External Credential Requirements.csv` - the owner-editable
  control table: one row per (Location, Credential Type) with Required,
  Expires (No = no expiration tracking there; the form hides the date),
  Notes (shown on the drill-down strip). Adding a location OR an entirely
  new credential type = adding rows, no code changes; a type with no rows
  renders an onboarding message explaining exactly that.
- **Employee join, names, statuses:** identical rules to badges (ID join
  Current -> Terminated -> Basic, early-terms treated as terminated,
  display-name standardization, Active/Expiring(30d)/Expired recomputed
  nightly, stored `Deactivated` kept). Credentials file by credential
  LOCATION; a holder based elsewhere gets the plane marker.
- **Views:** Coverage (per-location: employees / have it / missing /
  credential status counts; drill-down lists holders with Edit + Deact.
  and missing employees with a prefilled New credential action; the
  Expires column renders only where the requirement row tracks one) and
  Deactivated (closed ledger, reason-as-pill; terminated holders' still-open
  credentials appear ONLY in the needs-attention box above it, with a
  Deactivate action - they must be cancelled with the issuer).
- **Forms/saves:** same conventions as badges (typed MM/DD/YYYY, X-only
  close, strict validation). There is NO renewal action - Edit (action
  `update`) corrects a mistyped number (and the expiration where tracked),
  always carrying previousNumber/previousExpiration for the audit trail;
  Y numbers themselves never expire (Requirements rows say Expires: No).
  Payloads carry `kind: "external-credential"`
  and POST to `${BADGEAPI}/api/credentials/<action>` with the same
  platform-minted token; until the platform enables those endpoints the
  forms fall back to preview (a 404/405 shows the would-be record, saves
  nothing). PLATFORM FOLLOW-UPS: `/api/credentials/*` endpoints +
  permission entry, feeds.json rows for the two CSVs, digest integration
  (credential alerts are computed as `extAlerts` but not yet added to
  `alertsFeed`).
- Hash routes: `#credentials` (Coverage) and `#credentials-deactivated`.

## AA LMS (third tab, 2026-12-11)

American Airlines cabin-appearance LMS compliance for our contractors with AA
accounts — overdue/incomplete assignments across the 10 AA stations we staff.
The tab sits THIRD, between Badge Tracker and External Credentials (hash
`#aalms`; platform navy tab `#training/aalms`; not gated — anyone with Training
access sees it, unlike External Credentials).

- **Sources:** `Power Flows/AA Cabin/{AA LMS Detail.csv, AA LMS Employee
  Match.csv}` plus `Paylocity Reports/Basic Employee Info.csv` (BEI, for
  authoritative termination). `build_aa_lms()` reads the Detail (one row per
  person × course), drops Complete rows, and joins to the Match (AA ID → our
  `Our_Name` / `Labor_Dist`) so every line reads as the employee we know.
  `read_csv(..., missing_ok=True)` → the whole tab is OPTIONAL: no Detail/Match
  file ⇒ `DATA.aaLms` is null, the tab hides itself, and the rest of the build
  is unaffected (BEI missing just means no termination flags).
- **`DATA.aaLms` shape:** `{rows, people, stats, termed, pinfo}`. `pinfo` =
  `{aaid: {name, dist, loc}}` identity for EVERY person in the dump (captured
  from the first Detail row), so the page can surface fully-complete people who
  have no `rows` entry (both the termed-and-complete and the plain compliant).
  `rows` = non-complete
  assignments only (`{aaid, lms, our, dist, loc, code, act, status, due,
  atype}`). `people` = `{aaid: [assigned, complete]}` (the per-person
  Completed count comes from here). `stats` = `{station: {t, c}}` + `"ALL"`
  (total/complete for the compliance %). `termed` = `{aaid: {date, name, dist,
  loc}}` for people whose AA account is still live but who are **Terminated in
  Paylocity** — keyed off BEI's `Employee Status Description`, joined by
  `Employee_Id`, NOT the Match file's stale `Status` column. Captured for ALL
  people in the Detail (via a per-aaid `pinfo` identity map), so even someone
  whose coursework is fully complete still appears. Overdue vs incomplete is NOT
  split in the build. Names are normalized in the build by `tc()`, which only
  re-cases ALL-CAPS / all-lowercase values and leaves proper casing (McDonald,
  O'Brien) alone — applied to BOTH `our` (Match `Our_Name`, which arrives
  inconsistently cased) and `lms` (the AA first/last, always caps).
- **Overdue is a DISPLAY override, client-side:** a `Not Started` / `In
  Progress` course past its due date reads **Overdue**, regardless of AA's own
  Effective Status, computed against the VIEWER's date (`adstat`) so "N days
  overdue" stays right between nightly rebuilds. KPIs (Overdue / Incomplete)
  and the per-station overdue count recompute from `rows`; only compliance
  (`c/t`) comes straight from `stats`. **An `Expired` credential counts as
  Overdue (2026-12-16):** the person no longer holds it, so it's a present gap,
  not a warning — `acounts` buckets Expired into overdue. The drill-in keeps the
  distinct `Expired` pill (red) for context, but the Overdue column/KPI include
  it. **Lapsing = `Expiring Soon` only** (still valid, about to expire).
- **Compliance KPI breaks down (2026-12-16):** the Compliance tile is a span-2
  card showing `% complete` with a stacked bar (`.alcompbar`, ordered green →
  yellow → red → grey = complete / incomplete / overdue / lapsing) and the split
  spelled out underneath (`X% overdue · Y% incomplete · Z% lapsing · of N
  assigned`). The old STL "fine risk" card and its KPI tile were removed (Sam,
  2026-12-16). Per-station button filters whose counts are PEOPLE with open
  coursework OR a termination flag, and search.
- **Every KPI scopes to the selected station (2026-12-16):** `alKpis()` reads
  `ASTATS[alStation]` and filters `AROWS`/`APERSON` by `p.loc`, so Compliance,
  Overdue, Incomplete, Lapsing and Termed-in-AA all follow the station button
  (ALL = all stations), matching the table header's per-station compliance.
  Compliance is `c/t` over ALL that station's **assignments**; the station-scoped
  Lapsing KPI explains any gap that isn't overdue/incomplete (e.g. CVG 96% =
  65/68, the 3 being 1 Expired + 2 Expiring Soon). Lapsing holders now surface
  in the table too (see the Lapsing drill-down below), so this reconciles visibly.
- **Terminated-still-in-AA flag (2026-12-16):** anyone in `DATA.aaLms.termed`
  (terminated in Paylocity, AA account still live) renders as a **red row** with
  a `TERMED <date>` badge, sorts to the TOP, and is counted by a "Termed in AA"
  KPI tile. These people are the action item — reach out to AA to remove them.
  The template synthesizes an `APERSON` entry for each so the **fully-complete
  terminated people appear too** (they'd never show in an open-coursework-only
  table); expanding one with no open courses shows a red "all AA courses
  complete, but the account is still active" note. The red is `#view-aalms`-scoped
  so it wins over the even-row tint and the open/hover highlight.
- **Table = one row per PERSON (2026-12-11, grouped-and-expandable):** the
  main table groups `rows` by AA ID into `APERSON` — name · labor dist (AA
  name when it differs), station, AA ID, and counts of **Overdue / Incomplete
  / Lapsing / Completed** (Lapsing column added 2026-12-16). Click a row to
  expand ALL their non-complete courses (overdue + incomplete + lapsing), one
  per line with course name/code, status pill, and due date / days-overdue.
  `alOpen` (a Set of AA IDs) holds which rows are expanded across re-renders.
  The old per-course table and the Show/segment filter were removed.
- **Three tiers in the table (2026-12-16):** rows partition into (1) **terminated**
  (red, top), (2) **attention** — anyone with a gap, overdue / incomplete / **or
  lapsing** (previously lapsing-only people were invisible), and (3) **compliant**
  — everyone with all coursework complete, synthesized from `pinfo`/`people` with
  `compliant:true`, de-emphasized and collapsed under a clickable "`N` compliant
  employees" divider at the bottom (`alShowComp`; a search query auto-reveals
  matches). Compliant rows don't expand. This keeps a station from looking like it
  holds only terminated/non-compliant people. The `#al-count` and the per-station
  button badges count the ATTENTION set only (gap or termed), not compliant people.
- **Lapsing drill-down (2026-12-16):** Lapsing (`Expiring Soon`) now has a
  column, surfaces its holders in the attention tier, and shows the actual courses
  in the per-person expansion — resolving the earlier confusion where a station
  read <100% compliant with 0 overdue / 0 incomplete in every visible row.
  (`Expired` courses count as Overdue, per the Overdue bullet above.)
- All markup/CSS is `al*`-namespaced (the HTML `<table class="altab">` avoids
  the page's CSS-grid `.grid`); `alRender()` drives it.

## Local development

`python build_training.py` reads the synced Data Hub folder directly. Open `index.html` — no server needed.

## Org migration (2026-08-19)

Canonical repo: **Foxtrot-Aviation-Services/foxtrot-training-pulse-7fd5c381** (private; the Pages
site is public at `foxtrot-aviation-services.github.io/foxtrot-training-pulse-7fd5c381/`). The old
`sam-kosco.github.io/foxtrot-training-pulse-7fd5c381/` URL stays live via a same-named mirror repo
on Sam's personal account, force-synced by this repo's "Mirror to legacy
URL" workflow (deploy key in `MIRROR_DEPLOY_KEY`). The mirror has Actions
DISABLED — never push to it or run anything there. Retire the legacy URL
(delete the mirror repo + mirror.yml) once the Foxtrot Platform rollout
replaces old links.
