"""
Trial sources: fetched and scored like the live ones, but NEVER written to SharePoint or emailed.

Set a source to "trial" in settings.toml to measure how many relevant listings it adds, and how
well Claude tiers them, before your colleagues see any of it. Run these after the live run:

    py scan.py trial-fetch      -> runs/<date>/trial/candidates.json
    (Claude scores)             -> runs/<date>/trial/scores.json (rubric.md)
    py scan.py trial-validate   -> runs/<date>/trial/final.json; updates trial_state.json
    py scan.py trial-review     -> eval/trial_review.xlsx, about 20 listings for blind labelling
    py scan.py trial-report     -> eval/trial_report.xlsx, volume per source and agreement

Kept apart from the live run on purpose: its own state file (trial_state.json), its own run
folder (runs/<date>/trial/), and no Graph calls anywhere in this module. A failing source is
recorded and the others carry on; a failing trial step never affects the live run.
"""

import difflib
import random
from datetime import date, timedelta

from common import ROOT, env, iso_day, read_json, write_json
import geo
import rules
import settings
from sources import covered_until, LABELS, fetch_by_day, label_of, sam_key_warning, sam_progress, window_start

TRIAL_STATE = ROOT / "trial_state.json"
DUP_LOOKBACK_DAYS = 14          # live-run listings compared for cross-source duplicates


def trial_dir(run_date):
    from scan import run_dir
    return run_dir(run_date) / "trial"


def load_trial_state():
    return read_json(TRIAL_STATE, default={"seen": {}, "covered": {}, "samgov_last_day": None})


def _day(iso):
    return date.fromisoformat(iso)


def _norm_title(t):
    return " ".join("".join(ch.lower() if ch.isalnum() else " " for ch in t or "").split())


def recent_main_listings(run_date):
    """(key, normalised title) of live-run candidates from the last DUP_LOOKBACK_DAYS run folders."""
    from scan import RUNS
    rd = _day(run_date)
    out = []
    for folder in sorted(RUNS.glob("????-??-??")):
        try:
            d = _day(folder.name)
        except ValueError:
            continue
        if not (rd - timedelta(days=DUP_LOOKBACK_DAYS) <= d <= rd):
            continue
        doc = read_json(folder / "candidates.json") or {}
        out += [(c["key"], _norm_title(c.get("title"))) for c in doc.get("candidates", [])]
    return out


def flag_against_main(cands, main):
    """Flag trial listings whose title nearly matches a recent live-run listing."""
    for c in cands:
        t = _norm_title(c.get("title"))
        for key, mt in main:
            sm = difflib.SequenceMatcher(None, t, mt)
            if sm.real_quick_ratio() >= 0.9 and sm.quick_ratio() >= 0.9 and sm.ratio() >= 0.9:
                c.setdefault("possible_duplicate_of", []).append(key)
                c["duplicate_of_main"] = True


# ---------------------------------------------------------------------------
# trial-fetch
# ---------------------------------------------------------------------------

def cmd_trial_fetch(args):
    from scan import capabilities_snapshot, rubric_problem, skip_day_reason, today_local

    wanted = args.sources or settings.sources_in("trial")
    if not wanted:
        return "SKIP no source is set to trial in settings.toml"
    problem = rubric_problem()
    if problem:
        return f"FAIL trial-fetch: {problem}"
    run_date = args.run_date or today_local()
    out_dir = trial_dir(run_date)
    if not args.force and not args.since:
        reason = skip_day_reason()
        if reason:
            return f"SKIP {reason}"
        if (out_dir / "final.json").exists():
            return f"SKIP trial run already validated for {run_date}"

    state = load_trial_state()
    found, status, pending, sam_day = [], {}, {}, None
    for name in wanted:
        st = status.setdefault(name, {})
        try:
            if name == "samgov" and not env("SAM_API_KEY"):
                st["note"], items = "skipped: SAM_API_KEY is not set in .env", []
            else:
                items = fetch_by_day(name, state, run_date, args.since, sam_max_calls=args.sam_max_calls, status=st)
                # Only a source that worked moves its own progress on.
                if name == "samgov":
                    sam_day = sam_progress(state, run_date, st, args.since)
                else:
                    pending[name] = covered_until(state.get("covered", {}).get(name), args.since, run_date, run_date)
            st.setdefault("status", "ok")
            st["fetched_new_window"] = len(items)
            print(f"  {LABELS[name]}: {len(items)} listing(s)" + (f" ({st['note']})" if st.get("note") else ""))
            found += items
        # SystemExit too: a source whose key is missing from .env must not stop the others.
        except (Exception, SystemExit) as exc:  # noqa: BLE001
            st["status"] = f"failed: {exc}"
            print(f"  {LABELS[name]}: FAILED ({exc})")

    warnings = []
    if "samgov" in wanted and env("SAM_API_KEY"):
        w = sam_key_warning(_day(run_date))
        if w:
            warnings.append(w)

    seen = {} if args.no_state else state.get("seen", {})
    candidates, keys = [], set()
    for c in found:
        if c["key"] in keys or c["key"] in seen:
            continue
        keys.add(c["key"])
        c["rules_code"] = rules.deterministic_rules(c)
        c["hints"] = rules.hints(c)
        candidates.append(c)

    candidates, excluded = geo.split(candidates)
    from scan import flag_possible_duplicates
    flag_possible_duplicates(candidates)
    flag_against_main(candidates, recent_main_listings(run_date))

    out_dir.mkdir(parents=True, exist_ok=True)
    cap_hash = capabilities_snapshot(out_dir)
    write_json(out_dir / "excluded.json", {
        "run_date": run_date,
        "note": "Trial listings left out by the geography filter (geo.py). Not scored.",
        "excluded": [{k: c.get(k) for k in ("key", "source_type", "title", "url", "issuing_org", "countries",
                                            "posted", "deadline", "exclusion_reason")} for c in excluded],
    })
    by_source = {}
    for c in candidates:
        by_source[c["source_type"]] = by_source.get(c["source_type"], 0) + 1
    write_json(out_dir / "candidates.json", {
        "run_date": run_date,
        "trial": True,
        "window": {"since": min(window_start(state, n, run_date, args.since) for n in wanted)},
        "fetched_until_utc": None,
        "capabilities_sha256": cap_hash,
        "source_status": status,
        "warnings": warnings,
        # Applied to trial_state.json only when trial-validate succeeds.
        "pending_state": {"covered": pending, "samgov_last_day": sam_day},
        "counts": {"fetched": len(found), "excluded_by_geography": len(excluded),
                   "to_score": len(candidates), "to_score_by_source": by_source},
        "top_tier_rules": rules.for_scoring(),
        "candidates": candidates,
    })
    for w in warnings:
        print(f"  warning: {w}")
    failed = [n for n in wanted if status[n].get("status", "").startswith("failed")]
    if failed and len(failed) == len(wanted):
        return f"FAIL trial-fetch: every source failed ({', '.join(failed)})"
    note = f"; failed: {', '.join(LABELS[n] for n in failed)}" if failed else ""
    return (f"OK {len(candidates)} trial candidate(s) "
            f"({', '.join(f'{k} {v}' for k, v in sorted(by_source.items())) or 'none'}), "
            f"{len(excluded)} left out by geography{note} -> {out_dir / 'candidates.json'}")


# ---------------------------------------------------------------------------
# trial-validate
# ---------------------------------------------------------------------------

def cmd_trial_validate(args):
    from pipeline import TIERS, source_flags, validate_scores
    from scan import today_local

    run_date = args.run_date or today_local()
    rd = trial_dir(run_date)
    cand_doc = read_json(rd / "candidates.json")
    if cand_doc is None:
        return f"FAIL trial-validate: {rd / 'candidates.json'} not found"
    try:
        scores_doc = read_json(rd / "scores.json")
    except ValueError as exc:
        return f"FAIL trial-validate: scores.json is not valid JSON ({exc})"
    if scores_doc is None:
        return f"FAIL trial-validate: {rd / 'scores.json'} not found"

    records, errors, warnings = validate_scores(cand_doc, scores_doc, cand_doc["run_date"])
    write_json(rd / "validation.json", {"errors": errors, "warnings": warnings})
    for w in warnings:
        print(f"  warning: {w}")
    if errors:
        for e in errors:
            print(f"  ERROR: {e}")
        return f"FAIL trial-validate: {len(errors)} error(s); fix trial/scores.json and re-run trial-validate"
    for r in records:
        r["flags"] = r["flags"] + source_flags(r)
    dropped = [r for r in records if r.get("geo_dropped")]
    records = [r for r in records if not r.get("geo_dropped")]
    write_json(rd / "final.json", {
        "run_date": cand_doc["run_date"],
        "trial": True,
        "capabilities_sha256": cand_doc.get("capabilities_sha256"),
        "source_status": cand_doc.get("source_status"),
        "counts": cand_doc.get("counts"),
        "warnings": cand_doc.get("warnings", []) + warnings,
        "records": records,
        "excluded_after_scoring": [{k: r.get(k) for k in ("key", "source_type", "title", "url", "countries",
                                                          "tier", "geo_dropped")} for r in dropped],
    })

    if not args.no_state:
        state = load_trial_state()
        seen = state.setdefault("seen", {})
        for r in records + dropped:
            seen.setdefault(r["key"], {"first_seen": run_date, "source": r["source_type"]})
        pending = cand_doc.get("pending_state") or {}
        state.setdefault("covered", {}).update(pending.get("covered") or {})
        sam_day = pending.get("samgov_last_day")
        if sam_day:
            state["samgov_last_day"] = max(filter(None, [state.get("samgov_last_day"), sam_day]))
        write_json(TRIAL_STATE, state)

    counts = {t: sum(r["tier"] == t for r in records) for t in TIERS}
    return (f"OK trial: {len(records)} record(s): {counts['Strong fit']} strong, {counts['Possible fit']} possible, "
            f"{counts['Low relevance']} low; {len(dropped)} left out after scoring; nothing published")


# ---------------------------------------------------------------------------
# trial-review and trial-report (run by hand at the end of a trial; need openpyxl)
# ---------------------------------------------------------------------------

def all_trial_records(date_from=None, date_to=None):
    """Every validated trial record across run folders, newest run first, one per key."""
    from scan import RUNS
    out, keys = [], set()
    for path in sorted(RUNS.glob("????-??-??/trial/final.json"), reverse=True):
        run = path.parent.parent.name
        if (date_from and run < date_from) or (date_to and run > date_to):
            continue
        for r in (read_json(path) or {}).get("records", []):
            if r["key"] not in keys:
                keys.add(r["key"])
                out.append(dict(r, run_date=run))
    return out


def pick_review_sample(records, n=20, seed=42):
    """About n listings spread across tiers and sources: Strong and Possible over-sampled.

    Low relevance is most of the volume, but the question before a source goes live is whether
    the listings staff would see are right, and whether real fits hide in Low. Target split
    is 7 Strong, 7 Possible, 6 Low, filled from other tiers when one runs short.
    """
    rng = random.Random(seed)
    targets = {"Strong fit": round(n * 0.35), "Possible fit": round(n * 0.35)}
    targets["Low relevance"] = n - sum(targets.values())
    chosen = []
    for tier, want in targets.items():
        pool = [r for r in records if r["tier"] == tier]
        by_src = {}
        for r in pool:
            by_src.setdefault(r["source_type"], []).append(r)
        for lst in by_src.values():
            rng.shuffle(lst)
        # Round-robin across sources so one busy source does not fill the sample.
        while want and any(by_src.values()):
            for src in sorted(by_src):
                if want and by_src[src]:
                    chosen.append(by_src[src].pop())
                    want -= 1
    rest = [r for r in records if r not in chosen]
    rng.shuffle(rest)
    chosen += rest[: max(0, n - len(chosen))]
    rng.shuffle(chosen)
    return chosen


def cmd_trial_review(args):
    from openpyxl import Workbook
    from evaluate import _style, _tier_dropdown

    out = ROOT / args.out
    if out.exists() and not args.force:
        return f"FAIL trial-review: {args.out} exists and may hold your labels. Use --force to overwrite."
    records = all_trial_records(args.date_from, args.date_to)
    if not records:
        return "FAIL trial-review: no validated trial runs found under runs/<date>/trial/"
    sample = pick_review_sample(records, args.n, args.seed)

    wb = Workbook()
    ws = wb.active
    ws.title = "Label"
    # No Claude tier, rationale or flags here: the labels must be blind.
    ws.append(["Key", "Source", "Title", "Link", "Organisation", "Countries", "Deadline",
               "Your tier (S/P/L)", "Notes (optional)"])
    for r in sample:
        ws.append([r["key"], r["source_type"], r["title"], r["url"], r.get("issuing_org") or "Not stated",
                   ", ".join(r.get("countries") or []) or "Not specified", r.get("deadline") or "Not stated",
                   None, None])
    _tier_dropdown(ws, "H", len(sample))
    _style(ws, (22, 12, 50, 30, 30, 18, 12, 12, 30))
    ins = wb.create_sheet("Instructions")
    for line in [
        "Trial sources review: listings that were scored during the trial but never sent to staff.",
        "Open each link, read the listing, and give the tier you would give it: S = Strong fit, P = Possible fit,",
        "L = Low relevance, using the same rules as the gold set (rubric.md). Claude's tiers are not in this file",
        "on purpose. When done, save and run: py scan.py trial-report",
        f"Sample: {len(sample)} of {len(records)} validated trial listings, Strong and Possible over-sampled.",
    ]:
        ins.append([line])
    ins.column_dimensions["A"].width = 110
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return f"OK {len(sample)} listing(s) to label -> {args.out}"


def _read_labels(path):
    from openpyxl import load_workbook
    from evaluate import _tier
    if not path.exists():
        return {}
    wb = load_workbook(path, read_only=True, data_only=True)
    labels = {}
    for row in wb["Label"].iter_rows(min_row=2, values_only=True):
        if row and row[0]:
            labels[row[0]] = _tier(row[7])
    wb.close()
    return labels


def source_volume(date_from=None, date_to=None):
    """Per source: runs, listings fetched, left out by geography, scored, tiers, duplicates of main sources."""
    from scan import RUNS
    vol = {}
    for path in sorted(RUNS.glob("????-??-??/trial/final.json")):
        run = path.parent.parent.name
        if (date_from and run < date_from) or (date_to and run > date_to):
            continue
        doc = read_json(path) or {}
        excl = (read_json(path.parent / "excluded.json") or {}).get("excluded", [])
        for name, st in (doc.get("source_status") or {}).items():
            v = vol.setdefault(LABELS.get(name, name), {"runs": 0, "failed_runs": 0, "geo_out": 0, "scored": 0,
                                                      "Strong fit": 0, "Possible fit": 0, "Low relevance": 0,
                                                      "dup_of_main": 0})
            v["runs"] += 1
            v["failed_runs"] += str(st.get("status", "")).startswith("failed")
        for c in excl:
            if label_of(c["source_type"]) in vol:
                vol[label_of(c["source_type"])]["geo_out"] += 1
        for r in doc.get("records", []):
            v = vol.get(label_of(r["source_type"]))
            if v is None:
                continue
            v["scored"] += 1
            v[r["tier"]] += 1
            v["dup_of_main"] += bool(r.get("duplicate_of_main"))
    return vol


def agreement(pairs):
    """pairs: [(human_tier, claude_tier)]. Returns the gate numbers used for the gold set."""
    from evaluate import weighted_kappa
    n = len(pairs)
    if not n:
        return None
    human, claude = zip(*pairs)
    return {
        "n": n,
        "exact": sum(h == c for h, c in pairs) / n,
        "kappa": weighted_kappa(list(human), list(claude)),
        "critical_misses": sum(h == "Strong fit" and c == "Low relevance" for h, c in pairs),
        "over_inclusion": sum(h == "Low relevance" and c == "Strong fit" for h, c in pairs),
    }


def cmd_trial_report(args):
    from openpyxl import Workbook
    from evaluate import _style

    vol = source_volume(args.date_from, args.date_to)
    if not vol:
        return "FAIL trial-report: no validated trial runs found"
    records = {r["key"]: r for r in all_trial_records(args.date_from, args.date_to)}
    labels = _read_labels(ROOT / args.labels)
    pairs = [(h, records[k]["tier"]) for k, h in labels.items() if h and k in records]
    agr = agreement(pairs)

    wb = Workbook()
    ws = wb.active
    ws.title = "By source"
    ws.append(["Source", "Runs", "Failed runs", "Left out by geography", "Scored", "Strong", "Possible", "Low",
               "Strong + Possible per run", "Also seen on the live sources (title match)"])
    for src, v in sorted(vol.items()):
        sp = v["Strong fit"] + v["Possible fit"]
        ws.append([src, v["runs"], v["failed_runs"], v["geo_out"], v["scored"], v["Strong fit"], v["Possible fit"],
                   v["Low relevance"], round(sp / v["runs"], 1) if v["runs"] else None, v["dup_of_main"]])
    _style(ws, (14, 8, 10, 14, 10, 10, 10, 10, 14, 22))

    ws2 = wb.create_sheet("Agreement")
    ws2.append(["Measure", "Value", "Gold-set gate"])
    if agr:
        ws2.append(["Listings labelled", agr["n"], "about 20"])
        ws2.append(["Exact tier agreement", f"{agr['exact']:.0%}", ">= 80%"])
        ws2.append(["Weighted kappa", round(agr["kappa"], 2) if agr["kappa"] is not None else "n/a",
                    "within 0.10 of the two raters"])
        ws2.append(["Your Strong scored Low (critical miss)", agr["critical_misses"], "0"])
        ws2.append(["Your Low scored Strong (over-inclusion)", agr["over_inclusion"], "<= 10% of your Lows"])
    else:
        ws2.append(["No labels yet", f"fill in {args.labels} (py scan.py trial-review)", ""])
    _style(ws2, (40, 40, 30))

    ws3 = wb.create_sheet("Strong and Possible")
    ws3.append(["Run date", "Source", "Tier", "Title", "Link", "Countries", "Deadline", "Rationale", "Flags"])
    for r in sorted(records.values(), key=lambda r: (r["tier"] != "Strong fit", r["run_date"])):
        if r["tier"] in ("Strong fit", "Possible fit"):
            ws3.append([r["run_date"], r["source_type"], r["tier"], r["title"], r["url"],
                        ", ".join(r.get("countries") or []), r.get("deadline") or "", r.get("rationale"),
                        "; ".join(r.get("flags") or [])])
    _style(ws3, (11, 11, 12, 45, 30, 16, 11, 50, 25))

    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    for src, v in sorted(vol.items()):
        print(f"  {src}: {v['runs']} run(s), {v['scored']} scored, {v['Strong fit']} strong, "
              f"{v['Possible fit']} possible, {v['dup_of_main']} also on the live sources")
    if agr:
        print(f"  Agreement on {agr['n']} labelled: exact {agr['exact']:.0%}, critical misses {agr['critical_misses']}")
    return f"OK trial report -> {args.out}"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def register(sub):
    p = sub.add_parser("trial-fetch", help="Fetch the sources set to trial (never published)")
    p.add_argument("--since", type=iso_day, help="First posting date YYYY-MM-DD; ignores trial_state.json for the window")
    p.add_argument("--sources", nargs="+", choices=settings.SOURCE_NAMES,
                   help="Default: every source set to trial")
    p.add_argument("--sam-max-calls", type=int, help="SAM.gov request cap for this run (default SAM_MAX_CALLS or 8)")
    p.add_argument("--no-state", action="store_true", help="Do not de-duplicate against trial_state.json")
    p.add_argument("--run-date", type=iso_day, help="Override the run date folder (YYYY-MM-DD)")
    p.add_argument("--force", action="store_true", help="Run on weekends, holidays, or after a validated run")
    p.set_defaults(func=cmd_trial_fetch)

    p = sub.add_parser("trial-validate", help="Check trial/scores.json and write trial/final.json")
    p.add_argument("--run-date", type=iso_day, help="Run date folder (YYYY-MM-DD)")
    p.add_argument("--no-state", action="store_true", help="Do not update trial_state.json (tests, back-fills)")
    p.set_defaults(func=cmd_trial_validate)

    p = sub.add_parser("trial-review", help="Build eval/trial_review.xlsx for blind labelling")
    p.add_argument("--n", type=int, default=20)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--from", dest="date_from", help="First run date to include (YYYY-MM-DD)")
    p.add_argument("--to", dest="date_to", help="Last run date to include (YYYY-MM-DD)")
    p.add_argument("--out", default="eval/trial_review.xlsx")
    p.add_argument("--force", action="store_true", help="Overwrite an existing review file")
    p.set_defaults(func=cmd_trial_review)

    p = sub.add_parser("trial-report", help="Volume per source and agreement with your labels")
    p.add_argument("--from", dest="date_from")
    p.add_argument("--to", dest="date_to")
    p.add_argument("--labels", default="eval/trial_review.xlsx")
    p.add_argument("--out", default="eval/trial_report.xlsx")
    p.set_defaults(func=cmd_trial_report)
