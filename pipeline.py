"""
validate, publish and alert commands (registered into scan.py's CLI).
"""

import re
from datetime import date, datetime

from common import ROOT, env, iso_day, local_now, read_json, write_json
import donors
import geo
import rules
from settings import CFG, sources_in
from sources import DAY_LABELS, LABELS, grantsgov, label_of

TIERS = ["Strong fit", "Possible fit", "Low relevance"]
CLAUDE_FLAGS = {"Individuals only"} | set(CFG["scoring"]["language_flags"])
# Dropped silently if Claude returns it, so it never fails a run. Eligibility counts in the tier;
# as a separate flag it was inconsistent from one run to the next.
RETIRED_FLAGS = {"Eligibility unclear"}
STATE_PATH = ROOT / "state.json"


def _run_dir(args):
    from scan import run_dir, today_local
    return run_dir(args.run_date or today_local())


def _norm(text):
    """Normalise for verbatim-quote checks: lower case, collapse whitespace and quotes."""
    text = (text or "").lower()
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return " ".join(text.split())


def _money(amount, currency):
    symbol = "$" if currency == "USD" else f"{currency} "
    return f"{symbol}{amount:,.0f}"


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------

def validate_scores(cand_doc, scores_doc, run_date):
    """Return (records, errors, warnings). Records are candidates merged with scores."""
    errors, warnings = [], []
    cands = {c["key"]: c for c in cand_doc["candidates"]}
    scores = scores_doc.get("scores") if isinstance(scores_doc, dict) else None
    if not isinstance(scores, list):
        return [], ['scores.json must be an object with a "scores" list'], []

    by_key = {}
    for s in scores:
        key = s.get("key") if isinstance(s, dict) else None
        if key not in cands:
            errors.append(f"Score for unknown key {key!r}")
        elif key in by_key:
            errors.append(f"Duplicate score for {key}")
        else:
            by_key[key] = s
    for key in cands:
        if key not in by_key:
            errors.append(f"Missing score for {key}")

    records = []
    for key, c in cands.items():
        s = by_key.get(key)
        if not s:
            continue
        where = f"{key}:"
        tier = s.get("tier")
        if tier not in TIERS:
            errors.append(f"{where} tier {tier!r} is not one of {TIERS}")
        claude_rules = s.get("rules_fired") or []
        bad_rules = [r for r in claude_rules if r not in rules.ALL_RULES]
        if bad_rules:
            errors.append(f"{where} unknown rule name(s) {bad_rules}")
        flags = [f for f in (s.get("flags") or []) if f not in RETIRED_FLAGS]
        bad_flags = [f for f in flags if f not in CLAUDE_FLAGS]
        if bad_flags:
            errors.append(f"{where} unknown flag(s) {bad_flags}")
        rationale = (s.get("rationale") or "").strip()
        words = len(rationale.split())
        if not rationale:
            errors.append(f"{where} empty rationale")
        elif words > 40:
            errors.append(f"{where} rationale is {words} words (limit 25)")
        elif words > 25:
            warnings.append(f"{where} rationale is {words} words (target 25)")
        countries = s.get("countries")
        if not isinstance(countries, list) or not all(isinstance(x, str) for x in countries):
            errors.append(f"{where} countries must be a list of names")
            countries = []

        source_text = _norm(f"{c['title']}\n{c.get('text', '')}\n{c.get('eligibility') or ''}")

        # Max funding: structured value wins; otherwise Claude's must quote the listing verbatim.
        mf = s.get("max_funding")
        display = None
        if c.get("max_funding"):
            display = f"{_money(c['max_funding'], 'USD')} (award ceiling)"
            if mf:
                warnings.append(f"{where} ignored extracted funding; Grants.gov ceiling used")
        elif mf is not None:
            if not isinstance(mf, dict) or not isinstance(mf.get("amount"), (int, float)) or mf["amount"] <= 0:
                errors.append(f"{where} max_funding must be null or {{amount, currency, quote}}")
            elif not mf.get("quote") or _norm(mf["quote"]) not in source_text:
                errors.append(f"{where} max_funding quote not found verbatim in the listing: {mf.get('quote')!r}")
            else:
                display = _money(mf["amount"], (mf.get("currency") or "USD").upper())
                if not re.search(r"\d", mf["quote"]):
                    warnings.append(f"{where} funding quote has no digits; check the amount")

        donor = (s.get("donor") or "Not stated").strip()
        # Contracting organisation: whoever would sign the contract. On Grants.gov the agency is
        # both donor and contracting organisation; on ReliefWeb it is the posting organisation.
        if c.get("source_type") == "Grants.gov":
            donor = grantsgov.funder_name(c.get("agency_code"), c.get("issuing_org")) or donor
            contracting = donor
        else:
            contracting = c.get("issuing_org") or "Not stated"
        if donor != "Not stated" and c.get("source_type") != "Grants.gov":
            if not donors.found(donor, c["title"], c.get("text"), c.get("eligibility"), c.get("issuing_org")):
                warnings.append(f"{where} donor {donor!r} not found in listing text; verify")

        # Rule checks: union of code and Claude, forced to Strong fit.
        fired = [r for r in rules.ALL_RULES if r in set(c.get("rules_code", [])) | set(claude_rules)]
        final_tier = tier
        overridden = None
        if fired and tier != "Strong fit":
            overridden, final_tier = tier, "Strong fit"
        # Individual-only consultancies are capped at Possible fit unless a rule fired.
        capped = None
        if not fired and final_tier == "Strong fit" and "Individuals only" in flags:
            capped, final_tier = final_tier, "Possible fit"
        for hint in c.get("hints", []):
            if hint not in fired:
                warnings.append(f"{where} has wording linked to the rule {hint!r}, but the rule did not fire")

        # Flags the code computes.
        all_flags = list(flags)
        if c.get("deadline"):
            days = (date.fromisoformat(c["deadline"]) - date.fromisoformat(run_date)).days
            if 0 <= days <= 7:
                all_flags.append("Closing within 7 days")
        if c.get("possible_duplicate_of"):
            all_flags.append("Possible duplicate")
        if c.get("update_of_existing"):
            all_flags.append("Now posted")
        if c.get("text_truncated"):
            all_flags.append("Text cut")

        rec = dict(c)
        rec.update({
            "tier": final_tier,
            "tier_claude": tier,
            "tier_overridden_from": overridden,
            "tier_capped_from": capped,
            "rules_fired": fired,
            "rationale": rationale,
            "flags": all_flags,
            "donor": donor,
            "contracting_org": contracting,
            "countries": countries or c.get("countries") or [],
            "max_funding_display": display,
            "max_funding_extracted": mf if not c.get("max_funding") else None,
            "deadline_note": s.get("deadline_note"),
            # Untagged listing whose work Claude places outside the focus area.
            "geo_dropped": geo.post_score_reason(c, countries, fired),
        })
        records.append(rec)

    order = {t: i for i, t in enumerate(TIERS)}
    records.sort(key=lambda r: (order.get(r["tier"], 9), r.get("deadline") or "9999"))
    return records, errors, warnings


def source_flags(rec):
    """Flags taken from the source's own data (only UNDP and SAM.gov listings carry these fields)."""
    extra = []
    if rec.get("title_only"):
        extra.append("Title only")
    if rec.get("set_aside"):
        extra.append("Small-business set-aside")
    return extra


def cmd_validate(args):
    rd = _run_dir(args)
    cand_doc = read_json(rd / "candidates.json")
    if cand_doc is None:
        return f"FAIL validate: {rd / 'candidates.json'} not found"
    scores_path = rd / "scores.json"
    try:
        scores_doc = read_json(scores_path)
    except ValueError as exc:
        return f"FAIL validate: scores.json is not valid JSON ({exc})"
    if scores_doc is None:
        return f"FAIL validate: {scores_path} not found"

    records, errors, warnings = validate_scores(cand_doc, scores_doc, cand_doc["run_date"])
    write_json(rd / "validation.json", {"errors": errors, "warnings": warnings})
    for w in warnings:
        print(f"  warning: {w}")
    if errors:
        for e in errors:
            print(f"  ERROR: {e}")
        return f"FAIL validate: {len(errors)} error(s); fix scores.json and re-run validate"
    for r in records:
        r["flags"] = r["flags"] + source_flags(r)
    dropped = [r for r in records if r.get("geo_dropped")]
    records = [r for r in records if not r.get("geo_dropped")]
    write_json(rd / "final.json", {
        "run_date": cand_doc["run_date"],
        "window": cand_doc["window"],
        "fetched_until_utc": cand_doc["fetched_until_utc"],
        "capabilities_sha256": cand_doc.get("capabilities_sha256"),
        "source_notes": cand_doc.get("source_notes", []),
        "pending_state": cand_doc.get("pending_state", {}),
        "warnings": warnings,
        "records": records,
        # Scored, but left out of SharePoint and the email (geo.post_score_reason).
        "excluded_after_scoring": [{k: r.get(k) for k in ("key", "source_type", "title", "url", "issuing_org",
                                                          "countries", "tier", "geo_dropped")}
                                   for r in dropped],
    })
    counts = {t: sum(r["tier"] == t for r in records) for t in TIERS}
    return (f"OK {len(records)} record(s): {counts['Strong fit']} strong, {counts['Possible fit']} possible, "
            f"{counts['Low relevance']} low; {len(dropped)} left out after scoring (work outside "
            f"{geo.LABEL}); {len(warnings)} warning(s)")


# ---------------------------------------------------------------------------
# publish
# ---------------------------------------------------------------------------

def _sp_fields(rec, run_date, is_new):
    def dt(iso):
        return f"{iso}T12:00:00Z" if iso else None

    fields = {
        "Title": rec["title"][:255],
        "Tier": rec["tier"],
        "Rationale": rec["rationale"],
        "RulesFired": "; ".join(rec["rules_fired"])[:255],
        "Flags": "; ".join(rec["flags"])[:255],
        "Donor": (rec.get("donor") or "Not stated")[:255],
        # Internal name kept; the column is shown as "Contracting organisation".
        "IssuingOrg": (rec.get("contracting_org") or rec.get("issuing_org") or "Not stated")[:255],
        "Countries": (", ".join(rec.get("countries") or []) or "Not specified")[:255],
        "MaxFunding": rec.get("max_funding_display") or "Not stated",
        "DeadlineNote": ((("Estimated. " if rec.get("deadline_estimated") else "")
                          + (rec.get("deadline_note") or "")) or "")[:255],
        "Source": rec["source_type"],
        "SourceLink": rec["url"],
        "SourceKey": rec["key"],
        "LastUpdated": dt(run_date),
        "ScanDate": dt(run_date),
    }
    if rec.get("deadline"):
        fields["Deadline"] = dt(rec["deadline"])
    if is_new:
        fields["FirstSeen"] = dt(run_date)
    return {k: v for k, v in fields.items() if v is not None}


def secret_expiry_warning():
    raw = env("AZURE_SECRET_EXPIRES", "")
    try:
        expires = date.fromisoformat(raw)
    except ValueError:
        return None
    days = (expires - local_now().date()).days
    if days <= 30:
        return (f"The Graph client secret expires on {expires.isoformat()} ({days} days). Create a new secret in "
                f"Entra ID and update .env, and anywhere else the same secret is used.")
    return None


def cmd_publish(args):
    import graph
    import render
    from scan import load_state

    rd = _run_dir(args)
    if (rd / "published.json").exists() and not args.force:
        return f"SKIP already published for {rd.name}"
    final = read_json(rd / "final.json")
    if final is None:
        return "FAIL publish: final.json not found; run validate first"
    run_date = final["run_date"]
    records = final["records"]
    # Trial listings never reach colleagues, even if a command or a setting changed since the fetch.
    live = {LABELS[s] for s in sources_in("live")}
    not_live = sorted({label_of(r["source_type"]) for r in records} - live)
    if final.get("trial") or not_live:
        return f"FAIL publish: not set to live in settings.toml: {', '.join(not_live) or 'this is a trial run'}"
    pilot = env("PILOT", "1") == "1"

    checks = []
    expiry = secret_expiry_warning()
    if expiry:
        checks.append(expiry)
    checks += final.get("source_notes", [])
    if pilot:
        checks += final.get("warnings", [])
        checks += [f"{r['key']}: tier raised to Strong fit by rule ({', '.join(r['rules_fired'])}); "
                   f"Claude said {r['tier_overridden_from']}" for r in records if r.get("tier_overridden_from")]
        checks += [f"{r['key']}: Claude said Strong fit; capped at Possible fit because it is individual-only"
                   for r in records if r.get("tier_capped_from")]

    state = load_state()
    seen = state.setdefault("seen", {})
    list_url = None

    if not args.dry_run:
        for rec in records:
            prior = seen.get(rec["key"], {})
            item_id = prior.get("sp_item_id") or graph.find_item_by_key(rec["key"])
            if item_id:
                graph.update_item(item_id, _sp_fields(rec, run_date, is_new=False))
            else:
                item_id = graph.create_item(_sp_fields(rec, run_date, is_new=True))
            rec["sharepoint_url"] = graph.item_link(item_id)
            # Save after every item so a failure part-way never creates duplicates on re-run. Until the
            # email is sent, a new item is marked pending and an earlier one keeps its old status, so
            # the next fetch picks both up again.
            if not prior or prior.get("email_pending"):
                seen[rec["key"]] = {
                    "first_seen": prior.get("first_seen", run_date),
                    "opp_status": rec.get("opp_status"),
                    "sp_item_id": item_id,
                    "email_pending": True,
                }
            write_json(STATE_PATH, state)
        list_url = graph.list_info()["web_url"]

    since = final["window"]["since_utc"][:10]
    cand_counts = (read_json(rd / "candidates.json") or {}).get("counts", {})
    subject, html_body, counts = render.build(
        run_date, records, list_url=list_url, checks=checks,
        window_text=f", posted since {since}", sources=[LABELS[s] for s in sources_in("live")],
        excluded_count=cand_counts.get("excluded_by_geography", 0)
        + len(final.get("excluded_after_scoring", [])))
    (rd / "email.html").write_text(html_body, encoding="utf-8")

    if args.dry_run:
        if args.send_test:
            graph.send_mail(f"[TEST] {subject}", html_body, [env("ALERT_EMAIL", required=True)])
            return f"OK dry run; test email sent to ALERT_EMAIL; preview at {rd.name}/email.html"
        return f"OK dry run; no SharePoint writes or email; preview at runs/{rd.name}/email.html"

    recipients = [r.strip() for r in env("RECIPIENTS", required=True).split(",") if r.strip()]
    graph.send_mail(subject, html_body, recipients)
    for rec in records:
        seen[rec["key"]]["opp_status"] = rec.get("opp_status")
        seen[rec["key"]].pop("email_pending", None)

    # World Bank, UNDP and SAM.gov windows overlap by a day: remember what was left out, so the
    # next run neither scores it nor counts it again.
    left_out = final.get("excluded_after_scoring", []) + (read_json(rd / "excluded.json") or {}).get("excluded", [])
    for c in left_out:
        if c["source_type"] in DAY_LABELS:
            seen.setdefault(c["key"], {"first_seen": run_date, "left_out": True})
    sam_day = final.get("pending_state", {}).get("samgov_last_day")
    if sam_day:
        state["samgov_last_day"] = max(filter(None, [state.get("samgov_last_day"), sam_day]))
    state.setdefault("covered", {}).update(final.get("pending_state", {}).get("covered", {}))
    write_json(STATE_PATH, state)
    write_json(rd / "published.json", {
        "published_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "recipients": len(recipients),
        "counts": counts,
    })
    return f"OK published {len(records)} item(s) and emailed {len(recipients)} recipient(s): {subject}"


# ---------------------------------------------------------------------------
# alert
# ---------------------------------------------------------------------------

def cmd_alert(args):
    import graph
    from html import escape
    rd = _run_dir(args)
    msg = args.message or "The opportunity scanner did not complete."
    body = (f"<p>The funding opportunity scanner failed on {escape(rd.name)}.</p>"
            f"<p><strong>Message:</strong> {escape(msg)}</p>"
            f"<p>Run folder: {escape(str(rd))}. Re-run the scheduled task, or run the steps by hand "
            f"(see README).</p>")
    graph.send_mail(f"Opportunity scanner FAILED, {rd.name}", body, [env("ALERT_EMAIL", required=True)])
    return "OK alert sent"


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

def register(sub):
    p = sub.add_parser("validate", help="Check scores.json and write final.json")
    p.add_argument("--run-date", type=iso_day)
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("publish", help="Write SharePoint items and send the email")
    p.add_argument("--run-date", type=iso_day)
    p.add_argument("--dry-run", action="store_true", help="No SharePoint writes, no email; write email.html")
    p.add_argument("--send-test", action="store_true", help="With --dry-run: email the preview to ALERT_EMAIL")
    p.add_argument("--force", action="store_true", help="Publish again even if already published today")
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("alert", help="Email ALERT_EMAIL that today's run failed")
    p.add_argument("--run-date", type=iso_day)
    p.add_argument("--message")
    p.set_defaults(func=cmd_alert)

    try:
        import evaluate
        evaluate.register(sub)
    except ImportError:
        pass
