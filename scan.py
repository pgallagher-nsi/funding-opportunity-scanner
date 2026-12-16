"""
Funding opportunity scanner: command-line entry point.

Daily sequence (driven by the Claude scheduled task, see TASK_PROMPT.md):

    py scan.py fetch      new listings -> runs/<date>/candidates.json
    (Claude scores)       runs/<date>/scores.json, following rubric.md
    py scan.py validate   checks scores, applies top-tier rules -> runs/<date>/final.json
    py scan.py publish    SharePoint list items + email, marks the run complete

Every command prints a final line starting with "STATUS:" so the scheduled task
can tell success, skip and failure apart.
"""

import argparse
import difflib
import hashlib
import sys
import traceback
from datetime import date, datetime, timedelta, timezone

from common import (ROOT, docx_to_text, iso_day, load_env, local_now, read_json, utc_now,
                    write_json)
import geo
import holidays_us
import rules
import settings

STATE_PATH = ROOT / "state.json"
RUNS = ROOT / "runs"
FIRST_RUN_LOOKBACK_DAYS = 3
MAX_LOOKBACK_DAYS = 7


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def run_dir(run_date):
    return RUNS / run_date


def today_local():
    return local_now().date().isoformat()


def load_state():
    return read_json(STATE_PATH, default={"covered": {}, "seen": {}})


def skip_day_reason():
    """Why no scan runs today (weekend, holiday or a date in skip_dates), or None."""
    today = local_now().date()
    if today.weekday() >= 5:
        return "weekend (no scan on Saturday or Sunday)"
    schedule = settings.CFG["schedule"]
    if today.isoformat() in schedule["skip_dates"]:
        return f"{today.isoformat()} is in skip_dates in settings.toml"
    holiday = holidays_us.holiday_name(today) if schedule["holidays"] == "us-federal" else None
    return f"US federal holiday ({holiday})" if holiday else None


def rubric_problem():
    """Why rubric.md is not ready for scoring, or None."""
    path = ROOT / "rubric.md"
    if not path.exists():
        return "rubric.md not found; copy rubric.example.md to rubric.md and fill it in"
    left = path.read_text(encoding="utf-8").count("[FILL IN")
    return f"rubric.md still has {left} [FILL IN] place(s) to complete" if left else None


def capabilities_snapshot(out_dir):
    """Copy the capabilities text into the run folder and return its hash."""
    path = settings.capabilities_path()
    if not path.exists():
        raise RuntimeError(f"capabilities document not found: {path} (capabilities_path in settings.toml)")
    text = docx_to_text(path)
    (out_dir / "capabilities.txt").write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _norm_title(t):
    return " ".join("".join(ch.lower() if ch.isalnum() else " " for ch in t).split())


def flag_possible_duplicates(cands):
    """Flag near-identical titles from different sources (flag only, never merge)."""
    titles = [_norm_title(c["title"]) for c in cands]
    for i, a in enumerate(cands):
        for j in range(i + 1, len(cands)):
            b = cands[j]
            if a["source_type"] == b["source_type"]:
                continue
            # The two quick ratios are upper bounds, so checking them first only saves time.
            sm = difflib.SequenceMatcher(None, titles[i], titles[j])
            if sm.real_quick_ratio() >= 0.9 and sm.quick_ratio() >= 0.9 and sm.ratio() >= 0.9:
                a.setdefault("possible_duplicate_of", []).append(b["key"])
                b.setdefault("possible_duplicate_of", []).append(a["key"])


# ---------------------------------------------------------------------------
# fetch
# ---------------------------------------------------------------------------

def cmd_fetch(args):
    from sources import (DAY_SOURCES, LABELS, covered_until, fetch_by_day, grantsgov, reliefweb, sam_days,
                         sam_key_warning, sam_progress, window_start)

    run_date = args.run_date or today_local()
    out_path = args.out and (ROOT / args.out) or run_dir(run_date) / "candidates.json"
    wanted = args.sources or settings.sources_in("live")
    if not wanted:
        return "SKIP no source is set to live in settings.toml"
    if args.out and RUNS.resolve() in out_path.resolve().parents:
        return "FAIL fetch: --out is for back-fills; choose a path outside runs/, such as eval/pool.json"
    if not args.out:
        # Whatever lands in the run folder can be published, so only live sources may go there.
        not_live = [s for s in wanted if settings.CFG["sources"][s] != "live"]
        if not_live:
            return (f"FAIL fetch: not live in settings.toml: {', '.join(not_live)}. Use trial-fetch, or add "
                    f"--no-state --out eval/<file>.json for a back-fill")
        problem = rubric_problem()
        if problem:
            return f"FAIL fetch: {problem}"

    if not args.force and not args.since:
        reason = skip_day_reason()
        if reason:
            return f"SKIP {reason}; the next run picks up today's listings"
        if (run_dir(run_date) / "published.json").exists():
            return f"SKIP already published for {run_date}"

    state = load_state()
    now = utc_now()

    def stamp(moment):
        return moment.strftime("%Y-%m-%dT%H:%M:%S+00:00")

    # Window: since the source's last successful fetch, capped at 7 days; or explicit --since/--until.
    # Progress is kept per source, so one that was off or left out of a run catches up later.
    covered = state.get("covered", {})

    def window_from(name):
        if args.since:
            return datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc)
        if covered.get(name):
            return max(datetime.fromisoformat(covered[name]), now - timedelta(days=MAX_LOOKBACK_DAYS))
        return now - timedelta(days=FIRST_RUN_LOOKBACK_DAYS)

    until = datetime.fromisoformat(args.until).replace(tzinfo=timezone.utc) if args.until else now
    until_iso = stamp(until)
    starts = {}

    # A live source that fails raises here and stops the run: nothing is lost, because the next
    # run starts again from the last successful one.
    found, notes, sam_last_day = [], [], None
    pending = {}
    if "reliefweb" in wanted:
        since_iso = starts["reliefweb"] = stamp(window_from("reliefweb"))
        rw = reliefweb.fetch(since_iso, until_iso if args.until else None)
        pending["reliefweb"] = covered_until(covered.get("reliefweb"), args.since and since_iso, until_iso, stamp(now))
        print(f"  ReliefWeb: {len(rw)} listing(s)")
        found += rw
    if "grantsgov" in wanted:
        since = window_from("grantsgov")
        starts["grantsgov"] = stamp(since)
        pending["grantsgov"] = covered_until(covered.get("grantsgov"), args.since and stamp(since), until_iso,
                                             stamp(now))
        status = {}
        gg = grantsgov.fetch(since.date(), statuses=args.gg_statuses, max_pages=args.gg_max_pages, status=status)
        if status.get("note"):
            notes.append(f"{LABELS['grantsgov']}: {status['note']}")
        if args.until:
            gg = [c for c in gg if not c["posted"] or c["posted"] < until.date().isoformat()]
        print(f"  Grants.gov: {len(gg)} listing(s)")
        found += gg
    for name in DAY_SOURCES:
        if name not in wanted:
            continue
        status = {}
        items = fetch_by_day(name, state, run_date, args.since, args.until, status=status)
        if status.get("note"):
            notes.append(f"{LABELS[name]}: {status['note']}")
        if name == "samgov":
            sam_last_day = sam_progress(state, run_date, status, args.since, args.until)
            warning = sam_key_warning(date.fromisoformat(run_date))
            if warning:
                notes.append(warning)
            starts[name] = sam_days(state, run_date, args.since, args.until)[0]
        else:
            starts[name] = window_start(state, name, run_date, args.since)
            pending[name] = covered_until(covered.get(name), args.since, args.until or run_date, run_date)
        print(f"  {LABELS[name]}: {len(items)} listing(s)")
        found += items
    for n in notes:
        print(f"  note: {n}")
    since_iso = min(starts.values())
    print(f"Window: {since_iso} to {until_iso}")

    # De-duplicate within the run and against items already published.
    seen = {} if args.no_state else state.get("seen", {})
    candidates, by_key = [], {}
    for c in found:
        if c["key"] in by_key:
            continue
        prior = seen.get(c["key"])
        if prior:
            # In SharePoint but never emailed, because an earlier publish failed part-way: include it
            # again. Publishing then updates the same item.
            if prior.get("email_pending"):
                pass
            # Re-include a Grants.gov forecast that has now been posted, as an update.
            elif prior.get("opp_status") == "forecasted" and c.get("opp_status") == "posted":
                c["update_of_existing"] = True
                c["update_note"] = "Now posted (was a forecast)"
            else:
                continue
        c["rules_code"] = rules.deterministic_rules(c)
        c["hints"] = rules.hints(c)
        by_key[c["key"]] = c
        candidates.append(c)

    # Geography filter: drop listings clearly outside the focus area (geo.py).
    candidates, excluded = geo.split(candidates)
    print(f"  Outside {geo.LABEL}, left out: {len(excluded)}" if geo.ENABLED else "  Geography filter: off")
    flag_possible_duplicates(candidates)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cap_hash = capabilities_snapshot(out_path.parent)
    excluded_path = out_path.with_name(
        "excluded.json" if out_path.name == "candidates.json" else f"{out_path.stem}_excluded.json")
    write_json(excluded_path, {
        "run_date": run_date,
        "note": "Listings left out by the geography filter (geo.py). Not scored, not published.",
        "excluded": [{k: c.get(k) for k in ("key", "source_type", "title", "url", "issuing_org",
                                            "countries", "agency_code", "posted", "deadline",
                                            "exclusion_reason")} for c in excluded],
    })
    write_json(out_path, {
        "run_date": run_date,
        "window": {"since_utc": since_iso, "until_utc": until_iso},
        "fetched_until_utc": until_iso,
        "capabilities_sha256": cap_hash,
        "source_notes": notes,
        # Written to state.json only when publish succeeds.
        "pending_state": {"covered": pending, "samgov_last_day": sam_last_day},
        "counts": {
            "fetched": len(found),
            "new_or_updated": len(candidates) + len(excluded),
            "excluded_by_geography": len(excluded),
            "to_score": len(candidates),
        },
        "top_tier_rules": rules.for_scoring(),
        "candidates": candidates,
    })
    return f"OK {len(candidates)} candidate(s), {len(excluded)} left out by geography -> {out_path}"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    load_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch", help="Fetch new listings into runs/<date>/candidates.json")
    p.add_argument("--since", type=iso_day, help="Start date YYYY-MM-DD (UTC). Ignores state; for back-fills.")
    p.add_argument("--until", type=iso_day, help="End date YYYY-MM-DD (UTC), exclusive.")
    p.add_argument("--sources", nargs="+", choices=settings.SOURCE_NAMES,
                   help="Default: every source set to live. Others only with --out, for a back-fill")
    p.add_argument("--gg-statuses", default="forecasted|posted",
                   help="Grants.gov statuses, e.g. 'forecasted|posted|closed|archived' for back-fills")
    p.add_argument("--gg-max-pages", type=int, default=30,
                   help="Grants.gov search page cap (100 listings per page); raise for long back-fills")
    p.add_argument("--no-state", action="store_true", help="Do not de-duplicate against state.json")
    p.add_argument("--out", help="Output path relative to the repo (default runs/<date>/candidates.json)")
    p.add_argument("--run-date", type=iso_day, help="Override the run date folder (YYYY-MM-DD)")
    p.add_argument("--force", action="store_true", help="Run even on weekends, holidays, or if already published")
    p.set_defaults(func=cmd_fetch)

    # validate, publish, alert and the evaluation commands.
    try:
        import pipeline
        pipeline.register(sub)
    except ImportError:
        pass
    # Trial sources: scored but never published. See trial.py.
    # A broken trial module must never stop the main run, so its import failure is only reported.
    try:
        import trial
        trial.register(sub)
    except Exception as exc:  # noqa: BLE001
        print(f"  warning: trial commands unavailable ({exc})", file=sys.stderr)

    args = parser.parse_args(argv)
    if settings.ERROR and args.command != "alert":
        print(f"STATUS: FAIL settings: {settings.ERROR}")
        return 1
    try:
        status = args.func(args)
    except SystemExit as exc:              # a missing .env value (common.env)
        print(f"STATUS: FAIL {args.command}: {str(exc).removeprefix('ERROR: ')}")
        return 1
    except Exception as exc:  # noqa: BLE001 - report every failure the same way
        traceback.print_exc()
        print(f"STATUS: FAIL {args.command}: {exc}")
        return 1
    print(f"STATUS: {status}")
    return 0 if not status.startswith("FAIL") else 1


if __name__ == "__main__":
    sys.exit(main())
