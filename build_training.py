"""Build the Foxtrot Training Pulse page.

Reproduces the "Training Compliance.pbix" dashboard from its four raw sources
(the pbix itself is never read) and renders index.html from template.html with
the data embedded. Run with no env vars to read the synced Data Hub folder;
set TRAIN_DATA_DIR to a folder holding the four CSVs to mimic CI.

Owner model (Aug 2026): every item is Completed, Overdue, or Incomplete.
  LMS: Completed / Overdue from the transcript; Not Started + In Progress are
       "Incomplete".
  Safety101: Comp? = 1 is Completed; anything less is Overdue — unless the
       employee was hired within the last NEW_HIRE_GRACE_DAYS (hire dates from
       Paylocity Basic Employee Info.csv), in which case it is Incomplete.
  Every percentage = Completed / (Completed + Overdue) — Incomplete items count
  nowhere, like walks in a batting average.
  Benchmark = 0.85 (pbix [Compliance Benchmark]).
"""

import csv
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path, PureWindowsPath

NEW_HIRE_GRACE_DAYS = 10
BADGE_SOON_DAYS = 30      # badge "Expiring" window

HERE = Path(__file__).parent
# Synced Data Hub for local runs — resolves for any user's synced copy;
# override with LOCAL_DATA_HUB if yours lives elsewhere.
DATA_HUB = Path(os.environ.get("LOCAL_DATA_HUB")
                or Path.home() / "Foxtrot Aviation Services" / "Data Hub - Documents")

SOURCES = {
    "mgmt": r"Power BI Data Sources\Location Management.csv",
    "lms": r"Flow Dumps\dashboard-transcript\learner_transcript.csv",
    "s101": r"Safety101\S101 Compliance\Safety101 Data.csv",
    "expiring": r"Safety101\S101 Compliance\Foxtrot Aviation Services Entire Organization Expiring Training.csv",
    "emp": r"Safety101\S101 Compliance\Safety101 Emp Import.csv",
    "empinfo": r"Paylocity Reports\Basic Employee Info.csv",
    "badges": r"Definitive Lists\Badges.csv",
    "roster": r"Definitive Lists\Roster.csv",
    "current": r"Definitive Lists\Current Employees.csv",
    "termedcsv": r"Definitive Lists\Terminated Employees.csv",
    "specs": r"Definitive Lists\Badge Specifications.csv",
    # External credentials (NOT badges): airport-issued credentials like
    # Y numbers; which locations require which type is owner-editable in
    # the Requirements file, mirroring the Badge Specifications pattern.
    "externals": r"Definitive Lists\External Credentials.csv",
    "extreqs": r"Definitive Lists\External Credential Requirements.csv",
    # Early terminations (core repo's roster job): people termed via the
    # Termination Form whom Paylocity still shows Active until the pay
    # cycle closes — excluded from every count so leavers stop dinging
    # compliance (Sam, 2026-08-27). The badge join treats them as
    # terminated too (their badges move to Deactivated and can alert).
    "earlyterm": r"Definitive Lists\Early Terminations.csv",
    # AA LMS tab: American Airlines cabin-appearance training for our
    # contractors with AA accounts (overdue/incomplete assignments), and the
    # match from AA IDs to our roster so each line reads as our employee.
    "aadetail": r"Power Flows\AA Cabin\AA LMS Detail.csv",
    "aamatch": r"Power Flows\AA Cabin\AA LMS Employee Match.csv",
}

# Locations the pbix Management query filters out of Location Management.csv
EXCLUDE_LOCS = {"DFW AA", "MQY", "OFFCAK Akron-Canton Office", "SPMZ"}

# Home-office locations dropped from the whole dashboard — ops people only.
# Applied at ingest, so HQ folks appear in no table, graph, filter, or count.
DASH_EXCLUDE = {"CAK HQ", "OFFCAK Akron-Canton Office"}


def src_path(key):
    override = os.environ.get("TRAIN_DATA_DIR")
    if override:
        return Path(override) / PureWindowsPath(SOURCES[key]).name
    return DATA_HUB / SOURCES[key]


def read_csv(key, missing_ok=False):
    try:
        with open(src_path(key), newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        if missing_ok:
            return []
        raise


def norm_name(s):
    """lowercase, letters only, collapsed — join key for LMS<->S101 names."""
    return " ".join(re.sub(r"[^a-z ]", " ", s.lower()).split())


def badge_group(name):
    """Collapse a labor dist / badge location to its BADGE GROUP — the unit the
    badge tracker groups by. Badging is an airport-level concern, so every
    distribution at an airport shares one group (its 3-letter code) with two
    exceptions confirmed from the Badge Specifications:
      - CAK is kept per distribution (CAK PRIV / CAK CABIN / CAK HQ issue
        genuinely different badge types), so its dists stay separate.
      - STL splits into STL AA (STL AA CAB / STL ULTRA / STL FAC — all
        AA-client, identical spec) and STL GJ (STL GOJET — the Green-Stripe one).
    Non-airport labels (e.g. "(no labor dist)") are returned unchanged.
    This only regroups the badge tracker's coverage/drill/spec views; it never
    rewrites Badges.csv, and External Credentials keep their own locations."""
    name = (name or "").strip()
    if not name:
        return name
    air = name[:3].upper()
    if air == "CAK":
        return name
    if air == "STL":
        return "STL GJ" if "GOJET" in name.upper() else "STL AA"
    if len(air) == 3 and air.isalpha():
        return air
    return name


def short_date(s):
    """'04/08/2026' -> '04/08/26' (leaves anything unparseable untouched)."""
    try:
        return datetime.strptime(s, "%m/%d/%Y").strftime("%m/%d/%y")
    except ValueError:
        return s


def last_first_to_display(s):
    """'Abreha, Matthew hailu' -> 'Matthew hailu Abreha'."""
    if "," in s:
        last, first = s.split(",", 1)
        return f"{first.strip()} {last.strip()}"
    return s.strip()


def build_aa_lms():
    """AA LMS compliance for the AA LMS tab — American Airlines cabin-appearance
    training for our contractors with AA accounts, joined to our roster by AA ID
    (Power Flows/AA Cabin/{AA LMS Detail, AA LMS Employee Match}.csv). Returns
    {rows, people, stats} or None when the source isn't present.

    `rows` are the NON-complete assignments only (the actionable set); `people`
    is {AA ID: [assigned, complete]} for the per-person Completion column; `stats`
    is {station: {t, c}} (+ "ALL") total/complete for the compliance %. Overdue vs
    incomplete is NOT split here: the page recomputes it client-side, because an
    assignment past its due date reads as Overdue regardless of AA's own label,
    and "days overdue" should track the viewer's date, not the build date."""
    det = read_csv("aadetail", missing_ok=True)
    if not det:
        return None
    match = {(m.get("AAID", "") or "").strip(): m
             for m in read_csv("aamatch", missing_ok=True)}

    def niso(s):
        s = (s or "").strip()
        for f in ("%m/%d/%Y", "%m/%d/%y"):
            try:
                return datetime.strptime(s, f).date().isoformat()
            except ValueError:
                pass
        return ""

    def tc(s):   # normalize only ALL-CAPS / all-lowercase names; leave proper
        s = (s or "").strip()   # casing (e.g. McDonald, O'Brien) untouched
        if s and (s == s.upper() or s == s.lower()):
            return " ".join(w[:1].upper() + w[1:].lower() if w.isalpha() else w
                            for w in s.split())
        return s

    # Terminated-on-Paylocity flag. An AA account still in the LMS whose holder
    # is Terminated in Paylocity must be pulled from AA's system — these are a
    # compliance/offboarding risk, not a training gap. AUTHORITATIVE source is
    # Basic Employee Info's Employee Status Description; the match's own Status
    # column lags reality and is deliberately NOT used for this.
    termed_emp = {}   # Paylocity employee id -> termination date (MM/DD/YYYY)
    for b in (read_csv("empinfo", missing_ok=True) or []):
        if (b.get("Employee Status Description", "") or "").strip() == "Terminated":
            termed_emp[(b.get("Employee Id", "") or "").strip()] = \
                (b.get("Termination Date", "") or "").strip()

    rows, people, stats, pinfo = [], {}, {}, {}
    for r in det:
        es = (r.get("Effective Status", "") or "").strip()
        aaid = (r.get("AAID", "") or "").strip()
        loc = (r.get("Location", "") or "").strip()
        m = match.get(aaid, {})
        if aaid not in pinfo:   # identity carried for EVERY person, incl. the
            pinfo[aaid] = {     # fully-complete ones (so termed-all-done show)
                "name": tc(m.get("Our_Name", ""))
                        or tc(f'{r.get("First Name", "")} {r.get("Last Name", "")}'),
                "dist": (m.get("Labor_Dist", "") or "").strip(),
                "loc": loc or (m.get("Station", "") or "").strip(),
            }
        people.setdefault(aaid, [0, 0])[0] += 1
        for key in (loc, "ALL"):
            stats.setdefault(key, {"t": 0, "c": 0})["t"] += 1
        if es.lower() == "complete":
            people[aaid][1] += 1
            stats[loc]["c"] += 1
            stats["ALL"]["c"] += 1
            continue
        rows.append({
            "aaid": aaid,
            "lms": tc(f'{r.get("First Name", "")} {r.get("Last Name", "")}'),
            "our": tc(m.get("Our_Name", "")),
            "dist": (m.get("Labor_Dist", "") or "").strip(),
            "loc": loc,
            "code": (r.get("Activity Code", "") or "").strip(),
            "act": (r.get("Activity Name", "") or "").strip(),
            "status": es,
            "due": niso(r.get("Due Date")),
            "atype": (r.get("Assignment Type", "") or "").strip(),
        })
    # terminated-still-in-LMS people — keyed by AA ID, with identity so the page
    # surfaces even the ones whose coursework is fully complete (nothing else
    # would flag those, yet their AA account is still live).
    termed = {}
    for aaid in people:
        eid = (match.get(aaid, {}).get("Employee_Id", "") or "").strip()
        if eid and eid in termed_emp:
            info = pinfo.get(aaid, {})
            termed[aaid] = {"date": termed_emp[eid], "name": info.get("name") or aaid,
                            "dist": info.get("dist", ""), "loc": info.get("loc", "")}
    tot = stats.get("ALL", {}).get("t", 0)
    print(f"AA LMS: {len(rows)} open of {tot} assignments, {len(people)} people, "
          f"{len([k for k in stats if k != 'ALL'])} stations, "
          f"{len(termed)} terminated still in AA")
    # pinfo = identity (name/dist/loc) for EVERY person in the dump, so the page
    # can surface fully-compliant people (who have no non-complete rows) too.
    return {"rows": rows, "people": people, "stats": stats,
            "termed": termed, "pinfo": pinfo}


def main():
    # ---- Management: manager -> locations (LMS Location = the key used everywhere)
    managers = {}
    for r in read_csv("mgmt"):
        loc, mgr, lms_loc = (r["Location"].strip(), r["Manager"].strip(),
                             r["LMS Location"].strip())
        if not mgr or not lms_loc:
            continue
        if loc in EXCLUDE_LOCS or lms_loc in EXCLUDE_LOCS or lms_loc in DASH_EXCLUDE:
            continue
        managers.setdefault(mgr, set()).add(lms_loc)
    mgmt_locs = sorted({l for locs in managers.values() for l in locs})

    # ---- Hire dates: employees hired within the grace window are "Incomplete"
    #      on Safety101 rather than Overdue
    def norm_eid(s):
        return s.strip().replace("A", "").lstrip("0")

    today = datetime.now().date()
    recent_ids = set()
    hire_by_id = {}          # norm id -> hire date (for the S101 due column)
    alias_by_eid = {}        # norm id -> {normalized "first last"} incl. preferred name
    # display names standardize to "Firstname Lastname" no matter how the
    # source file spells them ("ursula moffitt", "PENTZ, ANTHONY"); tokens
    # with internal caps (McCoy, DiGiambattista), hyphens and suffixes survive
    _SUFFIX = {"ii": "II", "iii": "III", "iv": "IV", "jr": "Jr", "sr": "Sr"}
    def fix_display_name(n):
        n = " ".join(n.split())
        if "," in n:
            last, first = n.split(",", 1)
            n = f"{first.strip()} {last.strip()}"
        def cap(seg):
            return seg[:1].upper() + seg[1:].lower() if seg else seg
        out = []
        for t in n.split():
            base = t.rstrip(".").lower()
            if base in _SUFFIX:
                out.append(_SUFFIX[base])
            elif t.isupper() or t.islower():
                out.append("-".join(cap(s) for s in t.split("-")))
            else:
                out.append(t[:1].upper() + t[1:])
        return " ".join(out)

    basic_emp = {}   # norm id -> (status, labor, position, name): badge join fallback
    for r in read_csv("empinfo"):
        nid = norm_eid(r["Employee Id"])
        if nid:
            basic_emp[nid] = (r.get("Employee Status Description", "").strip(),
                              r.get("Labor Dist Description", "").strip(),
                              r.get("Position Description", "").strip(),
                              fix_display_name(
                                  f"{(r.get('Preferred First Name', '').strip() or r.get('First Name', '').strip())} "
                                  f"{r.get('Last Name', '').strip()}".strip()))
        last = r.get("Last Name", "").strip()
        if last:
            # Both legal and preferred first names, so an LMS row filed under a
            # nickname (Tony/Antonio, Britt/Brittany) still joins to S101.
            variants = {norm_name(f"{fn} {last}")
                        for fn in (r.get("First Name", ""),
                                   r.get("Preferred First Name", "")) if fn.strip()}
            if variants:
                alias_by_eid[nid] = variants
        hd = r.get("Hire Date", "").strip()
        if not hd:
            continue
        try:
            hired = datetime.strptime(hd, "%m/%d/%Y").date()
        except ValueError:
            continue
        hire_by_id[nid] = hired
        if (today - hired).days <= NEW_HIRE_GRACE_DAYS:
            recent_ids.add(nid)
    print(f"hire dates: {len(hire_by_id)} employees; {len(recent_ids)} hired within "
          f"{NEW_HIRE_GRACE_DAYS} days (S101 gaps count Incomplete, not Overdue)")

    # ---- Early terminations: exclude leavers Paylocity still shows Active.
    #      S101/expiring rows carry ids; the LMS transcript only has names,
    #      so those are matched by normalized name (the list is ~a couple
    #      dozen people — a same-name collision with an active employee is
    #      possible but far rarer than the daily leaver noise this removes).
    et_rows = read_csv("earlyterm", missing_ok=True)
    et_ids = {norm_eid(r["Employee Id"]) for r in et_rows}
    et_names = {norm_name(f"{r.get('First Name', '')} {r.get('Last Name', '')}")
                for r in et_rows}
    print(f"early terminations excluded: {len(et_rows)} people")

    # ---- Location aggregates (shared LMS + S101 counters)
    loc_agg = {}

    def agg(loc):
        return loc_agg.setdefault(loc, {"lmsC": 0, "lmsO": 0, "lmsI": 0,
                                        "sC": 0, "sO": 0, "sI": 0, "sP": 0})

    # ---- LMS transcript: Completed / Overdue / Incomplete (= Not Started + In Progress)
    lms_detail = []          # Overdue + Incomplete rows for the on-page table
    lms_people = {}          # norm name -> {name, locs, c, o, i}
    # State from two Paylocity columns. `Status` carries Completed/Overdue/Not
    # Started (+ legacy In Progress); `Training Status` carries the enrollment
    # state incl. In Progress / Registered / **Rescinded**. Classify so that:
    #   - Rescinded (assignment removed after the fact) is exempt entirely;
    #   - In Progress / Registered are Incomplete ("walk") even when past due —
    #     the new export moved In Progress out of `Status` into `Training Status`,
    #     so reading only `Status` would wrongly count them Overdue;
    #   - otherwise Completed -> c, Overdue -> o, Not Started -> i.
    # Blank `Training Status` (older transcripts) falls back to `Status` alone,
    # reproducing the previous behavior exactly.
    def lms_state(status, tstatus):
        if tstatus == "Rescinded":
            return None                       # removed assignment — exempt
        if status == "Completed" or tstatus == "Completed":
            return "c"
        if tstatus in ("In Progress", "Registered"):
            return "i"
        if status == "Overdue":
            return "o"
        if status in ("Not Started", "In Progress") or tstatus == "Not Started":
            return "i"
        return None
    for r in read_csv("lms"):
        emp = " ".join(r["Employee"].split())
        course = " ".join(r["Course Title"].split())
        loc = r["Location"].strip()
        status = r["Status"].strip()
        tstatus = r.get("Training Status", "").strip()
        due = r.get("Due Date", "").strip()
        state = lms_state(status, tstatus)
        if not emp or state is None or loc in DASH_EXCLUDE:
            continue
        if norm_name(emp) in et_names:
            continue          # early-termed (form ahead of Paylocity)
        a = agg(loc)
        a[{"c": "lmsC", "o": "lmsO", "i": "lmsI"}[state]] += 1
        # Key LMS people by payroll id (fall back to name for blank-id / old
        # transcripts). Keying by name alone merged two different people who
        # share a name — e.g. the two distinct Levorn Smallwoods, ids 57368 &
        # 60387 — into one row with combined coursework.
        lms_id = norm_eid(r.get("Employee ID", "").strip())
        pkey = lms_id or ("name:" + norm_name(emp))
        p = lms_people.setdefault(pkey, {
            "name": emp, "locs": set(), "c": 0, "o": 0, "i": 0, "id": lms_id})
        p["locs"].add(loc)
        p[state] += 1
        if state == "o":
            lms_detail.append([emp, course, loc, short_date(due)])

    # ---- Safety101 fact table: Comp? = 1 Completed; else Overdue, or
    #      Incomplete when the employee is inside the new-hire grace window
    emp_names = {r["Employee ID"].strip(): (r["Full Name"].strip(),
                                            r["Job Title"].strip())
                 for r in read_csv("emp")}
    s101_people = {}         # emp id -> {locs, c, o, i}
    for r in read_csv("s101"):
        eid, loc = r["Emp ID"].strip(), r["Location"].strip()
        if loc in DASH_EXCLUDE or norm_eid(eid) in et_ids:
            continue
        try:
            comp = float(r["Comp?"])
        except ValueError:
            continue
        a = agg(loc)
        p = s101_people.setdefault(eid, {"locs": set(), "c": 0, "o": 0, "i": 0, "p": 0})
        p["locs"].add(loc)
        if comp == 1:
            a["sC"] += 1
            p["c"] += 1
        elif norm_eid(eid) in recent_ids:
            a["sI"] += 1
            p["i"] += 1
        else:
            a["sO"] += 1
            p["o"] += 1
            if comp == 0.5:      # Leadership I / Management Essentials partial —
                a["sP"] += 1     # still overdue, but counts half in the % (below)
                p["p"] += 1

    # ---- Overdue Safety101 qualifications (detail table): Never Granted/Expired
    #      rows, excluding new hires still in their grace window. Due date =
    #      hire date + grace days.
    exp_detail = []
    for r in read_csv("expiring"):
        exp = r["Expiration Status"].strip()
        if r["Department"].strip() in DASH_EXCLUDE:
            continue
        if not ("Never" in exp or "Expired" in exp):
            continue          # future "Expires on ..." rows are compliant
        eid = norm_eid(r["Employee ID"])
        if eid in et_ids:
            continue          # early-termed (form ahead of Paylocity)
        if eid in recent_ids:
            continue          # still in the new-hire grace window — Incomplete
        hired = hire_by_id.get(eid)
        due = ((hired + timedelta(days=NEW_HIRE_GRACE_DAYS)).strftime("%m/%d/%y")
               if hired else "")
        exp_detail.append([last_first_to_display(r["Employee"]),
                           r["Job Qualification"].strip(),
                           r["Department"].strip(), due])
    exp_detail.sort(key=lambda x: (x[2], x[0]))

    # ---- Join S101 people to LMS people for the watchlist. ID-FIRST: the LMS
    #      transcript now carries Employee ID (same Paylocity payroll id as
    #      S101's Emp ID), so match on it exactly — the authoritative key that
    #      can't be fooled by nicknames. The name / preferred-name path remains
    #      as a fallback for LMS rows whose Employee ID is blank, and a name
    #      candidate is rejected if it carries a DIFFERENT payroll id (provably
    #      a different person).
    # Index LMS people by display name for the fallback paths. lms_people is
    # keyed by payroll id (or "name:<norm>" when the id is blank), so same-named
    # people are distinct entries; a name can therefore map to several keys.
    lms_by_name, lms_by_fl = {}, {}
    for pkey, p in lms_people.items():
        nk = norm_name(p["name"])
        lms_by_name.setdefault(nk, []).append(pkey)
        toks = nk.split()
        if len(toks) >= 2:
            lms_by_fl.setdefault((toks[0], toks[-1]), []).append(pkey)

    s101_sorted = sorted(s101_people.items())
    matched, claimed = {}, set()         # s101 eid -> lms key
    id_hits = name_hits = fallback_hits = 0
    # Pass 1 (global): exact Employee ID. An id-keyed LMS entry has key == id,
    # so this is a direct lookup; done for everyone first so an id match always
    # beats a name match and the name pass can't steal an id-owned LMS person.
    for eid, sp in s101_sorted:
        nid = norm_eid(eid)
        if nid in lms_people and nid not in claimed:
            matched[eid] = nid
            claimed.add(nid)
            id_hits += 1
    # Pass 2: name / preferred-name alias, then first+last, over the leftovers
    # (blank-id LMS rows, old transcripts). A name is matched only when it
    # resolves to a SINGLE unclaimed LMS person — two same-named people that
    # pass 1 didn't disambiguate are left rather than guessed.
    for eid, sp in s101_sorted:
        if eid in matched:
            continue
        nid = norm_eid(eid)
        raw, _ = emp_names.get(eid, (f"Employee {eid}", ""))
        cand_keys = {norm_name(last_first_to_display(raw))} | alias_by_eid.get(nid, set())
        m = None
        for ck in cand_keys:
            cands = [k for k in lms_by_name.get(ck, []) if k not in claimed]
            if len(cands) == 1:
                m = cands[0]
                break
        if m:
            matched[eid] = m
            claimed.add(m)
            name_hits += 1
            continue
        for ck in cand_keys:
            toks = ck.split()
            if len(toks) < 2:
                continue
            cands = [k for k in lms_by_fl.get((toks[0], toks[-1]), []) if k not in claimed]
            if len(cands) == 1:
                matched[eid] = cands[0]
                claimed.add(cands[0])
                fallback_hits += 1
                break

    people, misses = [], 0
    for eid, sp in s101_sorted:
        raw, title = emp_names.get(eid, (f"Employee {eid}", ""))
        entry = {"n": last_first_to_display(raw), "t": title, "l": sorted(sp["locs"]),
                 "sc": sp["c"], "so": sp["o"], "si": sp["i"], "sp": sp["p"],
                 "lc": 0, "lo": 0, "li": 0}
        m = matched.get(eid)
        if m:
            lp = lms_people[m]
            entry["l"] = sorted(set(entry["l"]) | lp["locs"])
            entry["lc"], entry["lo"], entry["li"] = lp["c"], lp["o"], lp["i"]
        else:
            misses += 1
        people.append(entry)
    for key, lp in lms_people.items():
        if key in claimed:
            continue
        people.append({"n": lp["name"], "t": "", "l": sorted(lp["locs"]),
                       "sc": 0, "so": 0, "si": 0, "sp": 0,
                       "lc": lp["c"], "lo": lp["o"], "li": lp["i"]})
    print(f"S101<->LMS join: {id_hits} by id, {name_hits} by name, {fallback_hits} "
          f"by first+last; {misses}/{len(s101_people)} S101 unmatched; "
          f"{len(lms_people) - len(claimed)} LMS-only people")
    if os.environ.get("JOIN_DEBUG"):
        for eid, sp in s101_sorted:
            if eid not in matched:
                raw, _ = emp_names.get(eid, (f"Employee {eid}", ""))
                print(f"  UNMATCHED S101 {eid} ({raw}) norm={norm_name(last_first_to_display(raw))!r}")
        for key, lp in lms_people.items():
            if key not in claimed:
                print(f"  LMS-only {lp['name']!r} id={lp.get('id')!r} key={key!r}")

    # ---- Badges (the Credentials tab): one row per badge from the
    #      consolidated Badges.csv. Time-based statuses are recomputed at
    #      build time so the page tracks today's date; lifecycle statuses
    #      (Termed / Not Badged / Deactivated) are kept as stored.
    KEEP_STATUS = {"Termed", "Not Badged", "Deactivated"}
    TERM_GROUP = {"Terminated", "Retired", "Deceased"}
    # labor dist -> managers (from Location Management) = who gets contacted
    loc_mgrs = {}
    for mgr, locs in managers.items():
        for l in locs:
            loc_mgrs.setdefault(l, []).append(mgr)
    # badge-group -> managers: the badge tracker groups by airport, so a group's
    # contacts are every manager of its member distributions (External
    # Credentials still use loc_mgrs, keyed by the ungrouped labor dist)
    grp_mgrs = {}
    for l, mgs in loc_mgrs.items():
        gg = grp_mgrs.setdefault(badge_group(l), [])
        for m in mgs:
            if m not in gg:
                gg.append(m)
    # Active employees: Current Employees.csv (id, status, Home Labor
    # Assignment). Terminated employees: Terminated Employees.csv - the
    # source of truth for the terminated list, including Employee IDs.
    cur_emp = {}
    for r in read_csv("current"):
        cid = norm_eid(r.get("Employee Id", ""))
        if cid:
            cur_emp[cid] = (r.get("Status", "").strip() or "Active",
                            r.get("Home Labor Assignment", "").strip(),
                            r.get("Position", "").strip(),
                            fix_display_name(
                                f"{r.get('First Name', '').strip()} "
                                f"{r.get('Last Name', '').strip()}".strip()))
    term_emp, term_names = {}, {}
    for r in read_csv("termedcsv"):
        tid = norm_eid(r.get("Employee Id", ""))
        if not tid:
            continue
        term_emp[tid] = (r.get("Labor Dist Description", "").strip(),
                         (r.get("Position Description", "").strip()
                          or r.get("Job Title", "").strip()),
                         fix_display_name(
                             f"{(r.get('Preferred First Name', '').strip() or r.get('First Name', '').strip())} "
                             f"{r.get('Last Name', '').strip()}".strip()))
        tlast = r.get("Last Name", "").strip()
        for fn in (r.get("First Name", ""), r.get("Preferred First Name", "")):
            if fn.strip() and tlast:
                key = norm_name(f"{fn} {tlast}")
                term_names[key] = (None if key in term_names
                                   and term_names[key] != tid else tid)
    badge_rows, badge_locs, badge_alerts = [], set(), []
    # per-location "last record activity". The platform records every
    # create/renew/edit/deactivate as a dated audit line in the NOTES column
    # ("YYYY-MM-DD Actor Name (id): what", "; "-joined — engine/badges.py
    # _stamp_note / credentials.py). Clara's column first read dedicated
    # "Last Updated At/By" columns, but the save never writes those, so every
    # platform edit read as "never updated" (CAK HQ, MLB...). Parse the newest
    # Notes line instead; the stored employee id is stripped for display.
    # Where no platform note exists yet, the newest Deactivated Date is a
    # weaker, labeled fallback.
    badge_stamp, badge_fallback = {}, {}
    _note_re = re.compile(r"\s*(\d{4}-\d{2}-\d{2})\s+(.+?):\s")

    def note_activity(stamp_d, fb_d, loc, row):
        if not loc:
            return
        for part in (row.get("Notes") or "").split(";"):
            m = _note_re.match(part)
            if not m:
                continue
            dt = m.group(1)
            who = re.sub(r"\s*\(\d+\)\s*$", "", m.group(2).strip())
            if loc not in stamp_d or dt > stamp_d[loc][1]:
                stamp_d[loc] = [who, dt]
        dd = row.get("Deactivated Date", "").strip()
        if dd and (loc not in fb_d or dd > fb_d[loc]):
            fb_d[loc] = dd
    for r in read_csv("badges"):
        bname = fix_display_name(r.get("Employee Name", "").strip())
        if not bname:
            continue
        # badge tracker groups by airport: file this badge under its group
        # (BNA MRO -> BNA, STL AA CAB -> STL AA; CAK stays per-dist). The raw
        # Location in Badges.csv is left untouched — this is display only.
        bloc = badge_group(r.get("Location", "").strip())
        stored = r.get("Status", "").strip()
        bexp = r.get("Expiration Date", "").strip()
        if stored in KEEP_STATUS:
            status = stored
        elif not bexp and r.get("Badge Type", "").strip() == "Customer Badge":
            # Customer Badges never require an expiration (optional - some
            # carry one, many don't; Clara, 2026-11-10): no date = Active,
            # not Unknown, and nothing to expire or alert on
            status = "Active"
        else:
            try:
                d = datetime.strptime(bexp, "%Y-%m-%d").date()
                status = ("Expired" if d < today else
                          "Expiring" if (d - today).days <= BADGE_SOON_DAYS
                          else "Active")
            except ValueError:
                status = "Unknown"
        if bloc:
            badge_locs.add(bloc)
        # employee join, by normalized Employee ID: Current Employees first
        # (active list), then Terminated Employees. A badge with no usable ID
        # gets one last chance against the terminated list BY UNIQUE NAME -
        # that list is authoritative incl. IDs, so the match also supplies
        # the displayed ID. Everything else stays Unmatched for Clara's
        # manual fix in Badges.csv - never guessed, never dropped.
        nid = norm_eid(r.get("Employee ID", ""))
        shown_eid = r.get("Employee ID", "").strip()
        # position is standardized from the employee files for matched
        # employees (auto-updates on promotion); the badge tracker's
        # hand-typed value survives only for unmatched records
        # matched employees display their official name from the employee
        # files ("First Last", normal case) - the old tabs' spellings
        # ("PENTS, ANTHONY") stay in Badges.csv as history, never on screen
        cname = ""
        if nid and nid in et_ids and nid in cur_emp:
            # early-terminated: termed via the Termination Form but still
            # Active in Paylocity - the badge side treats them as terminated
            # (badges move to Deactivated; unreturned ones alert)
            _st, labor, position, cname = cur_emp[nid]
            es = "Terminated"
        elif nid and nid in cur_emp:
            es, labor, position, cname = cur_emp[nid]
        elif nid and nid in term_emp:
            es = "Terminated"
            labor, position, cname = term_emp[nid]
        elif nid and nid in basic_emp:
            # fallback: Basic Employee Info covers employees the Current /
            # Terminated extracts miss (gap flagged to Sam 2026-08-27)
            es, labor, position, cname = basic_emp[nid]
        else:
            tmatch = term_names.get(norm_name(bname))
            if tmatch:
                es = "Terminated"
                labor, position, cname = term_emp[tmatch]
                shown_eid = shown_eid or tmatch
            else:
                es, labor, position = "Unmatched", "", ""
        # the holder's labor dist is shown grouped too, so "Based at" compares
        # like with like (a regional holder still flags as a visitor by group)
        labor = badge_group(labor)
        bid = r.get("Badge ID", "").strip()
        num = r.get("Badge Number", "").strip()
        returned = r.get("Returned", "").strip()
        # a row whose Badge Number has no digit is not a real badge - blank,
        # "N", "N/A", "pending", "in process" are all placeholders, so the
        # person is Not Badged rather than a junk value rendering as a badge
        # (unless it is a closed-out/termed record). EXCEPTION: Customer
        # Badges at some locations (the EMB facilities) carry no number at
        # all - a numberless Customer Badge is still a real, live badge
        # (Clara, 2026-11-10); it renders with N/A as its number.
        if (not re.search(r"\d", num) and status not in (
                "Termed", "Deactivated") and es not in TERM_GROUP
                and r.get("Badge Type", "").strip() != "Customer Badge"):
            status = "Not Badged"
        def ynorm(v):
            v = v.strip()
            return ("Yes" if v[:1].upper() == "Y"
                    else "No" if v[:1].upper() == "N" else v)
        badge_rows.append([
            bid, shown_eid, cname or bname,
            position or r.get("Position", "").strip(),
            num, r.get("Badge Type", "").strip(),
            bexp, status, returned, bloc, labor, es,
            r.get("Deactivation Reason", "").strip(),
            # per-badge specification answers (blank = never recorded)
            ynorm(r.get("Escort", "")),
            ynorm(r.get("CBP Access", "")),
            ynorm(r.get("AOA Driving Privileges", "")),
            r.get("Additional Access", "").strip(),
            r.get("Received By", "").strip(),   # [17] returned-badge tooltip
            r.get("Deactivated Date", "").strip(),   # [18] Deactivated column
            ynorm(r.get("Tool Access", "")),    # [19] per-badge answer
            r.get("Customs Number", "").strip(),   # [20] shown when Customs=Yes
            # [21] ASO: Internal/Customer, entered going forward via the badge
            # forms. The column's legacy Y/N answers predate the scheme and
            # are deliberately ignored (Clara, 2026-12-15): stations re-enter
            # ASO data fresh rather than reconciling old records.
            ("Internal" if r.get("ASO", "").strip()[:1].upper() == "I"
             else "Customer" if r.get("ASO", "").strip()[:1].upper() == "C"
             else ""),
        ])
        note_activity(badge_stamp, badge_fallback, bloc, r)
        # alert: terminated employee whose badge has not been closed out.
        # Cleared by the close-out flow (which requires the return for
        # terminations going forward); legacy records were bulk-closed at
        # process start (2026-08-27) with prior return status unknown.
        if (es in TERM_GROUP and returned != "Yes"
                and re.search(r"\d", num)
                and status not in ("Deactivated", "Termed", "Not Badged")):
            badge_alerts.append([bid, bname, num, bloc, labor,
                                 "; ".join(grp_mgrs.get(labor, [])), es])
    border = {"Expired": 0, "Expiring": 1, "Unknown": 2, "Active": 3,
              "Not Badged": 4, "Termed": 5}
    badge_rows.sort(key=lambda b: (border.get(b[7], 9), b[9], b[2]))
    n_unmatched = sum(1 for b in badge_rows if b[11] == "Unmatched")
    n_termed = sum(1 for b in badge_rows if b[11] in TERM_GROUP or b[7] == "Termed")
    print(f"badges: {len(badge_rows)} rows across {len(badge_locs)} locations; "
          f"{n_termed} on the Terminated tab, {n_unmatched} unmatched IDs, "
          f"{len(badge_alerts)} unreturned-badge alerts")

    # ---- Platform alerts feed: everything the platform's inbox needs to
    #      notify the right people, published in training_data.json. Kinds:
    #      expiring (within ALERT_SOON_DAYS), expired (every currently-
    #      expired badge - a standing compliance state, deduped by the
    #      platform's alert tags), unreturned (terminated employee whose
    #      badge is not closed out). The page shows Expiring at
    #      BADGE_SOON_DAYS for visibility; alerts fire at ALERT_SOON_DAYS
    #      ("see it coming at 30, get alerted at 7" - Clara, 2026-09-02).
    ALERT_SOON_DAYS = 7
    PAGES_URL = ("https://foxtrot-aviation-services.github.io/"
                 "foxtrot-training-pulse-7fd5c381/")
    alerts_feed = []
    for b in badge_rows:
        if (not b[4] or b[8] == "Yes" or b[11] in TERM_GROUP
                or b[7] in ("Termed", "Deactivated", "Not Badged")):
            continue
        try:
            bdd = datetime.strptime(b[6], "%Y-%m-%d").date()
        except ValueError:
            continue
        days = (bdd - today).days
        kind = ("expired" if days < 0
                else "expiring" if days <= ALERT_SOON_DAYS else None)
        if not kind:
            continue
        alerts_feed.append({
            "kind": kind, "badgeId": b[0], "employee": b[2],
            "employeeId": b[1], "badgeNumber": b[4], "badgeType": b[5],
            "location": b[9], "laborDist": b[10], "expiration": b[6],
            "daysLeft": days, "contacts": grp_mgrs.get(b[9], []),
            "link": f"{PAGES_URL}#renew/{b[0]}",
        })
    for a in badge_alerts:
        alerts_feed.append({
            "kind": "unreturned", "badgeId": a[0], "employee": a[1],
            "badgeNumber": a[2], "location": a[3], "laborDist": a[4],
            "contacts": a[5].split("; ") if a[5] else [], "empStatus": a[6],
            "link": f"{PAGES_URL}#badge/{a[0]}",
        })
    kc = {}
    for a in alerts_feed:
        kc[a["kind"]] = kc.get(a["kind"], 0) + 1
    print(f"alerts feed: {kc or 'empty'}")

    # ---- Coverage: employed vs badged, grouped by BADGE GROUP (airport).
    #      "Badged" = holds at least one live badge with a real number filed in
    #      THIS group (not deactivated/termed/returned) — so a badge only counts
    #      for the airport it belongs to. Employee counts come from Current
    #      Employees.csv, each employee placed in their labor dist's group.
    live_by_group = {}   # group -> set of employee ids with a live badge here
    for b in badge_rows:
        if (b[4] and b[7] in ("Active", "Expiring", "Expired", "Unknown")
                and b[8] != "Yes" and b[9] and b[11] != "Unmatched"):
            bnid = norm_eid(b[1])
            if bnid:
                live_by_group.setdefault(b[9], set()).add(bnid)
    cov_agg = {}
    for cid, (_st, clabor, _pos, _cn) in cur_emp.items():
        g = badge_group(clabor) or "(no labor dist)"
        c = cov_agg.setdefault(g, [0, 0])
        c[0] += 1
        if cid in live_by_group.get(g, ()):
            c[1] += 1
    # folders = every group with employees PLUS every group that has live badges
    # filed to it (e.g. a badge-only airport with no matching labor dist) PLUS
    # every CONFIGURED group (a Badge Specifications row): the New Badge form
    # is location-fixed, so a brand-new location with no employees or badges
    # yet needs a Coverage row to open its page from — otherwise its first
    # badge can never be created (the GRR gap, Clara 2026-11-13)
    spec_groups = set()
    for r in read_csv("specs", missing_ok=True):
        sloc = r.get("Location", "").strip()
        if sloc:
            spec_groups.add(badge_group(sloc))
    folders = sorted(set(cov_agg) | set(live_by_group) | spec_groups)
    coverage = [[g, *cov_agg.get(g, [0, 0])] for g in folders]
    # per-employee list for the coverage drill-down (one row per current
    # employee: id, name, badge group, position)
    employees = sorted(
        ([cid, cn, badge_group(clabor) or "(no labor dist)", cpos]
         for cid, (_cs, clabor, cpos, cn) in cur_emp.items()),
        key=lambda e: (e[2], e[1].lower()))
    print(f"coverage: {sum(v[1] for v in cov_agg.values())} of "
          f"{sum(v[0] for v in cov_agg.values())} current employees hold a live "
          f"badge for their airport, across {len(coverage)} badge groups")

    # ---- Badge Specifications by Location: owner-editable control table
    #      (Definitive Lists/Badge Specifications.csv). Drives the New Badge
    #      form defaults; adding a location = adding a row, no code change.
    badge_specs = {}
    try:
        for r in read_csv("specs"):
            sloc = r.get("Location", "").strip()
            if sloc:
                # every non-blank field is an OPEN Yes/No question at that
                # location (never pre-answered); blank = the question does not
                # exist there. CBP value "Leadership only" changes its label to
                # "CBP (Leadership Only)". Extra Question = location-exclusive
                # (e.g. BNA's Ramp Access, GoJet's Green Stripe).
                badge_specs[sloc] = [
                    r.get("Badge Required", "").strip() or "Yes",
                    r.get("Badge Type", "").strip(),
                    r.get("Escort", "").strip(),
                    r.get("CBP Access", "").strip(),
                    r.get("AOA Driving Privileges", "").strip(),
                    r.get("Tool Access", "").strip(),
                    r.get("Extra Question", "").strip(),
                    r.get("Display Note", "").strip(),   # shown on the breakdown
                    r.get("Number Optional", "").strip(),   # [8] access-keys locations
                    # [9] Customer ASO designation (meeting decision tree,
                    # Anthony 2026-12-22): Yes = the customer is the ASO, no
                    # internal needed; No = internal required, minimum 2 on
                    # station; blank = not designated yet
                    r.get("Customer ASO", "").strip(),
                ]
    except FileNotFoundError:
        print("badge specs: Badge Specifications.csv not found - form defaults off")
    # re-key specs by badge group — the tracker resolves a spec per group now.
    # Member dists of a group share one spec by design (CAK/STL were split out
    # precisely because theirs differ); flag it loudly if two ever disagree.
    grouped_specs = {}
    # compare the OPERATIONAL fields only (every index except [7] Display Note,
    # which is free text and legitimately varies between member dists)
    op = lambda s: s[:7] + s[8:]
    for sloc, spec in badge_specs.items():
        g = badge_group(sloc)
        if g in grouped_specs and op(grouped_specs[g]) != op(spec):
            print(f"  WARNING: badge spec conflict within group {g!r} "
                  f"(from {sloc!r}) - keeping the first; split the group if real")
            continue
        grouped_specs.setdefault(g, spec)
    badge_specs = grouped_specs
    print(f"badge specs: {len(badge_specs)} groups configured "
          f"({sum(1 for v in badge_specs.values() if v[0].lower() == 'no')} no-badge)")

    # ---- Active roster, minimal fields, for the New Badge employee picker
    roster_min = []
    for r in read_csv("roster"):
        eid = r.get("Employee Id", "").strip()
        first = (r.get("Preferred First Name", "").strip()
                 or r.get("First Name", "").strip())
        last = r.get("Last Name", "").strip()
        if eid and (first or last):
            roster_min.append([eid, fix_display_name(f"{first} {last}".strip()),
                               r.get("Labor Dist", "").strip(),
                               r.get("Job Title", "").strip()])
    roster_min.sort(key=lambda x: x[1].lower())
    print(f"roster picker: {len(roster_min)} active employees")

    # ---- External Credentials (the External Credentials tab): credentials
    #      issued by airports/authorities that are NOT badges and are not
    #      linked to badges (Y numbers today; designed for more types later,
    #      e.g. Respirator Certification). One row per credential in External
    #      Credentials.csv; WHICH locations require WHICH credential type is
    #      the owner-editable External Credential Requirements.csv (adding a
    #      location or a whole new credential type = adding rows, no code).
    ext_reqs = []          # [location, type, required, expires, notes]
    for r in read_csv("extreqs", missing_ok=True):
        eloc = r.get("Location", "").strip()
        ety = r.get("Credential Type", "").strip()
        if eloc and ety:
            ext_reqs.append([eloc, ety,
                             r.get("Required", "").strip() or "Yes",
                             r.get("Expires", "").strip() or "Yes",
                             r.get("Notes", "").strip()])
    # expires flag per (location, type): "No" = the credential never expires
    # there (status is simply Active) and the form hides the date field
    ext_expires = {(l, t): (ex or "Yes") for l, t, _rq, ex, _n in ext_reqs}

    ext_rows, ext_alerts = [], []
    ext_stamp, ext_fallback = {}, {}
    for r in read_csv("externals", missing_ok=True):
        xname = fix_display_name(r.get("Employee Name", "").strip())
        xnum = r.get("Credential Number", "").strip()
        if not (xname or xnum):
            continue
        xloc = r.get("Location", "").strip()
        xtype = r.get("Credential Type", "").strip()
        stored = r.get("Status", "").strip()
        xexp = r.get("Expiration Date", "").strip()
        # same employee join as badges: canonical name / labor dist /
        # position by normalized Employee ID; unmatched is kept and labeled
        nid = norm_eid(r.get("Employee ID", ""))
        shown_eid = r.get("Employee ID", "").strip()
        es, labor, position, cname = "Unmatched", "", "", ""
        if nid and nid in et_ids and nid in cur_emp:
            _st, labor, position, cname = cur_emp[nid]
            es = "Terminated"          # early-termed: treat as terminated
        elif nid and nid in cur_emp:
            es, labor, position, cname = cur_emp[nid]
        elif nid and nid in term_emp:
            es = "Terminated"
            labor, position, cname = term_emp[nid]
        elif nid and nid in basic_emp:
            es, labor, position, cname = basic_emp[nid]
        if stored == "Deactivated":
            status = "Deactivated"
        elif (xloc, xtype) not in ext_expires:
            # no requirement row configured for this location+type yet — we
            # don't track expiration until the owner adds the row, so treat
            # as Active rather than parsing a blank date into a spurious
            # "Unknown" (e.g. a credential loaded before its Requirements row)
            status = "Active"
        elif ext_expires[(xloc, xtype)].lower() == "no":
            status = "Active"          # non-expiring credential type here
        else:
            try:
                d = datetime.strptime(xexp, "%Y-%m-%d").date()
                status = ("Expired" if d < today else
                          "Expiring" if (d - today).days <= BADGE_SOON_DAYS
                          else "Active")
            except ValueError:
                status = "Unknown"
        ext_rows.append([
            r.get("Credential ID", "").strip(),     # [0]
            shown_eid,                               # [1]
            cname or xname,                          # [2]
            position,                                # [3]
            xtype,                                   # [4]
            xnum,                                    # [5]
            xexp,                                    # [6]
            status,                                  # [7]
            xloc,                                    # [8]
            labor,                                   # [9] holder's labor dist
            es,                                      # [10] employee status
            r.get("Deactivated Date", "").strip(),   # [11]
            r.get("Deactivation Reason", "").strip(),  # [12]
        ])
        note_activity(ext_stamp, ext_fallback, xloc, r)
        # a terminated holder's still-open credential needs cancelling with
        # the issuer - surfaced in the tab's needs-attention box (not yet in
        # the email alertsFeed; digest integration is a follow-up with Sam)
        if es in TERM_GROUP and status != "Deactivated":
            ext_alerts.append([ext_rows[-1][0], cname or xname, xnum, xtype,
                               xloc, labor,
                               "; ".join(loc_mgrs.get(labor, [])), es])
    # type list drives the tab's type selector; Y Number exists from day one
    ext_types = sorted({t for _l, t, *_ in ext_reqs}
                       | {x[4] for x in ext_rows if x[4]} | {"Y Number"})
    print(f"external credentials: {len(ext_rows)} rows, "
          f"{len(ext_reqs)} location requirements, types: {ext_types}; "
          f"{len(ext_alerts)} terminated-holder alerts")

    # per-location last record activity, both tabs: a real stamp wins; the
    # newest deactivation date fills in (labeled weaker) until stamps exist
    def last_activity(stamp_d, fb_d):
        out = {loc: ["", d, "deact"] for loc, d in fb_d.items()}
        out.update({loc: [v[0], v[1], "stamp"] for loc, v in stamp_d.items()})
        return out
    badge_last_upd = last_activity(badge_stamp, badge_fallback)
    ext_last_upd = last_activity(ext_stamp, ext_fallback)
    print(f"last-activity: badges {len(badge_stamp)} stamped / "
          f"{len(badge_fallback)} fallback locations; externals "
          f"{len(ext_stamp)} stamped / {len(ext_fallback)} fallback")

    # ---- Freshness: per-source last-refresh times. The header "Data as of"
    #      shows the OLDEST of the data sources — nothing on the page is staler
    #      than that. In CI, sources_meta.json carries SharePoint's true
    #      lastModifiedDateTime (file mtimes there are just download times).
    meta = {}
    override = os.environ.get("TRAIN_DATA_DIR")
    if override and (Path(override) / "sources_meta.json").exists():
        raw = json.loads((Path(override) / "sources_meta.json").read_text())
        for name, iso in raw.items():
            if iso:
                meta[name] = datetime.fromisoformat(
                    iso.replace("Z", "+00:00")).astimezone()
    times = {}
    for k in SOURCES:
        name = PureWindowsPath(SOURCES[k]).name
        if name in meta:
            times[k] = meta[name]
        else:
            try:
                times[k] = datetime.fromtimestamp(
                    src_path(k).stat().st_mtime).astimezone()
            except OSError:
                times[k] = None
    fresh = {k: (t.strftime("%b %d %I:%M %p") if t else "?")
             for k, t in times.items()}
    # badges are excluded from asof on purpose: the file updates on badge
    # events, not daily, so it would drag the training "Data as of" backward.
    # The Badges tab shows its own freshness stamp instead.
    data_times = [times[k] for k in ("lms", "s101", "expiring", "empinfo") if times[k]]
    asof = min(data_times) if data_times else datetime.now().astimezone()
    print(f"data as of (oldest source): {asof.strftime('%b %d %I:%M %p')}")

    aa_lms = build_aa_lms()

    data = {
        "generated": datetime.now().strftime("%b %d, %Y %I:%M %p"),
        "asof": asof.strftime("%b %d, %Y %I:%M %p"),
        "benchmark": 0.85,
        "managers": {m: sorted(v) for m, v in sorted(managers.items())},
        "mgmtLocs": mgmt_locs,
        "locations": sorted(loc_agg),
        "locAgg": loc_agg,
        "lmsRows": lms_detail,
        "expRows": exp_detail,
        "people": people,
        "badges": badge_rows,
        "alerts": badge_alerts,
        "alertsFeed": alerts_feed,
        "alertSoonDays": ALERT_SOON_DAYS,
        "coverage": coverage,
        "employees": employees,
        "folders": folders,
        # employees with a termination FORM on file while Paylocity still
        # shows them Active: the page marks them un-badgeable instead of
        # offering a New-badge button that the roster will reject (the
        # Greene/Itterley dead-end, 2026-11-19)
        "etIds": sorted(et_ids & set(cur_emp)),
        "badgeSpecs": badge_specs,
        "roster": roster_min,
        "badgeLocs": sorted(badge_locs),
        "badgeSoonDays": BADGE_SOON_DAYS,
        "badgesAsof": fresh["badges"],
        "badgeLastUpd": badge_last_upd,
        "extLastUpd": ext_last_upd,
        "externals": ext_rows,
        "extReqs": ext_reqs,
        "extTypes": ext_types,
        "extAlerts": ext_alerts,
        "externalsAsof": fresh.get("externals", "?"),
        "aaLms": aa_lms,
        "fresh": {"LMS transcript": fresh["lms"],
                  "Safety101 data": fresh["s101"],
                  "S101 qualifications report": fresh["expiring"],
                  "Hire dates": fresh["empinfo"],
                  "Badge records": fresh["badges"],
                  "External credentials": fresh.get("externals", "?")},
    }

    payload = json.dumps(data, separators=(",", ":"))
    html = (HERE / "template.html").read_text(encoding="utf-8")
    (HERE / "index.html").write_text(
        html.replace("/*__DATA__*/", payload), encoding="utf-8")
    (HERE / "training_data.json").write_text(payload, encoding="utf-8")
    # tiny marker the published page polls to notice a new build without
    # refetching the whole data file (self-updating page, 2026-12-23)
    (HERE / "version.json").write_text(
        json.dumps({"generated": data["generated"]}), encoding="utf-8")
    print(f"index.html written — {len(payload):,} bytes of data, "
          f"{len(lms_detail)} LMS detail rows, {len(exp_detail)} S101 detail "
          f"rows, {len(people)} people")


if __name__ == "__main__":
    main()
