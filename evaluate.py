"""
Evaluation tooling for the scoring step (see "Test the scoring" in README.md).

    py scan.py goldset --pool eval/pool.json             build eval/gold_set.xlsx for blind labelling
    py scan.py secondrater                               build eval/second_rater.xlsx (all items, shuffled)
    py scan.py reconcile                                 list disagreements in eval/reconcile.xlsx to settle
    py scan.py eval --scores eval/runs/a.json [b.json c.json]   score against the labels, print gates

Answer key: the settled tier where the two raters disagreed and settled it, otherwise
the first rater's tier. The human ceiling is the agreement between the two raters'
independent labels on every item both labelled, regardless of dev/test split (human
agreement does not depend on how the rubric was tuned).

Requires openpyxl (development dependency only; the daily pipeline does not use it).
"""

import random
from collections import Counter
from datetime import date

from common import ROOT, read_json, write_json
from pipeline import TIERS, validate_scores
import geo
import rules
from settings import CFG

SEED = 42
ORD = {"Low relevance": 0, "Possible fit": 1, "Strong fit": 2}
ABBR = {"S": "Strong fit", "P": "Possible fit", "L": "Low relevance"}

# [evaluation] in settings.toml. Used only to choose a varied sample, never to score.
_E = CFG["evaluation"]
STRONG_COUNTRIES = {c.lower() for c in _E["strong_countries"]}
OTHER_COUNTRIES = {c.lower() for c in _E["other_countries"]}
EDGE_COUNTRIES = {c.lower() for c in _E["edge_countries"]}
SECTOR_WORDS = tuple(w.lower() for w in _E["sector_words"])


def _rules_line():
    """One instruction line naming the top-tier rules, for the labelling sheets."""
    return [f"Top-tier rules: {', '.join(rules.ALL_RULES)} -> always S."] if rules.ALL_RULES else []


# ---------------------------------------------------------------------------
# Gold set
# ---------------------------------------------------------------------------

def bucket(c):
    """Heuristic stratum used only to choose a varied sample. Labels come from humans."""
    text = f"{c['title']}\n{c.get('text', '')}".lower()
    countries = {x.lower() for x in c.get("countries", [])}
    grants_gov = c.get("source_type") == "Grants.gov"
    if grants_gov and not countries:
        # Grants.gov has no country field: use the settings' countries named in the text.
        countries = {n for n in STRONG_COUNTRIES | OTHER_COUNTRIES if n in text}
    if rules.deterministic_rules(c) or rules.hints(c):
        return "rule"
    sector = any(w in text for w in SECTOR_WORDS)
    if "individual consultant" in text or countries & (OTHER_COUNTRIES | EDGE_COUNTRIES):
        return "edge"
    # A ReliefWeb listing with no country is usually remote or global work; a Grants.gov
    # listing with none of those countries is usually another region, so it is an edge case.
    if sector and (countries & STRONG_COUNTRIES or (not countries and not grants_gov)):
        return "likely_strong"
    if sector:
        return "edge"
    return "low"


def cmd_goldset(args):
    from openpyxl import Workbook
    from openpyxl.worksheet.datavalidation import DataValidation

    out = ROOT / "eval" / "gold_set.xlsx"
    if out.exists() and not args.force:
        return f"FAIL goldset: {out} exists and may hold labels. Use --force to overwrite."

    pool, keys = [], set()
    for path in args.pool:            # e.g. a ReliefWeb back-fill and a longer Grants.gov one
        for c in read_json(ROOT / path)["candidates"]:
            if c["key"] not in keys:
                keys.add(c["key"])
                pool.append(c)
    # Only listings the daily scan would score belong in the gold set.
    pool, dropped = geo.split(pool)
    print(f"Pool: {len(pool)} listings after the geography filter ({len(dropped)} left out)")
    targets = {"rule": 12, "likely_strong": 15, "edge": 25, "low": 18}
    rng = random.Random(SEED)
    groups = {k: [c for c in pool if bucket(c) == k] for k in targets}
    chosen = []
    for k, n in targets.items():
        rng.shuffle(groups[k])
        if k == "rule":
            # Listings the code forces to Strong from the agency code alone test little. Take
            # every other rule case first.
            groups[k].sort(key=rules.agency_code_only)
        elif k in ("edge", "low"):
            # Daily volume is mostly ReliefWeb; cap Grants.gov at about 40% of these strata.
            gg = [c for c in groups[k] if c["source_type"] == "Grants.gov"]
            rw = [c for c in groups[k] if c["source_type"] != "Grants.gov"]
            n_gg = min(len(gg), max(round(n * 0.4), n - len(rw)))
            groups[k] = gg[:n_gg] + rw[:n - n_gg]
        chosen += [(k, c) for c in groups[k][:n]]
    # Top up from other buckets if one stratum is short.
    short = sum(targets.values()) - len(chosen)
    rest = [(bucket(c), c) for c in pool if c["key"] not in {x[1]["key"] for x in chosen}]
    rng.shuffle(rest)
    chosen += rest[:max(short, 0)]

    # Stratified dev/test split: about 36% held out.
    rng.shuffle(chosen)
    per_bucket = Counter()
    rows = []
    for k, c in chosen:
        per_bucket[k] += 1
        split = "test" if per_bucket[k] % 3 == 0 else "dev"
        rows.append((k, split, c))

    # Save the exact candidates so eval scoring uses the same text.
    write_json(ROOT / "eval" / "gold_candidates.json", {
        "run_date": args.as_of, "window": {}, "fetched_until_utc": None,
        "candidates": [c for _, _, c in rows]})

    wb = Workbook()
    ws = wb.active
    ws.title = "Labels"
    head = ["Key", "Split", "Source", "Title", "Link", "Issued by", "Countries (listed)", "Deadline",
            "Your tier (S/P/L)", "Notes (optional)"]
    ws.append(head)
    for _, split, c in rows:
        ws.append([c["key"], split, c["source_type"], c["title"], c["url"], c.get("issuing_org"),
                   ", ".join(c.get("countries") or []), c.get("deadline"), None, None])
    dv = DataValidation(type="list", formula1='"S,P,L"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"I2:I{len(rows) + 1}")

    # The second rater gets a separate file (py scan.py secondrater), so they never see these labels.
    ws3 = wb.create_sheet("Instructions")
    for line in [
        "Tier each listing before seeing Claude's tiers (blind). Open the link and read the posting.",
        "S = Strong fit, P = Possible fit, L = Low relevance. Definitions: rubric.md in the repo.",
        *_rules_line(),
        "The Split column is for the evaluation (dev = used to tune, test = held out). Ignore it when labelling.",
    ]:
        ws3.append([line])

    _style(ws, (14, 7, 20, 60, 30, 28, 22, 11, 14, 30))
    wb.save(out)
    mix = Counter(k for k, _, _ in rows)
    return f"OK {len(rows)} listings ({dict(mix)}) -> {out}"


def _style(ws, widths):
    from openpyxl.styles import Alignment, Font
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.freeze_panes = "A2"
    for col, width in zip("ABCDEFGHIJ", widths):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if cell.data_type == "f":     # listing text that starts with "=" is text, never a formula
                cell.data_type = "s"


def _tier_dropdown(ws, col, n):
    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(type="list", formula1='"S,P,L"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"{col}2:{col}{n + 1}")


def cmd_second_rater(args):
    """Separate workbook for the second rater: every gold item, shuffled, no first-rater labels."""
    from openpyxl import Workbook
    out = ROOT / args.out
    if out.exists() and not args.force:
        return f"FAIL secondrater: {out} exists and may hold labels. Use --force to overwrite."
    items = list(read_json(ROOT / "eval" / "gold_candidates.json")["candidates"])
    # A different order from the first rater's sheet, so order effects are not shared.
    random.Random(SEED + 1).shuffle(items)

    wb = Workbook()
    ws = wb.active
    ws.title = "Labels"
    ws.append(["Key", "Source", "Title", "Link", "Issued by", "Countries (listed)", "Deadline",
               "Your tier (S/P/L)", "Notes (optional)"])
    for c in items:
        ws.append([c["key"], c["source_type"], c["title"], c["url"], c.get("issuing_org"),
                   ", ".join(c.get("countries") or []), c.get("deadline"), None, None])
    _tier_dropdown(ws, "H", len(items))
    _style(ws, (14, 20, 60, 30, 28, 22, 11, 14, 30))

    ws2 = wb.create_sheet("Instructions")
    for line in [
        "Purpose: your tiers are compared with another colleague's to measure how often two people agree.",
        "Work independently. Do not discuss any listing with the other rater until you have both finished.",
        "Before starting, read the capabilities document and rubric.md (tier definitions).",
        "For each row, open the link, read the posting, and choose a tier in column H:",
        "  S = Strong fit, P = Possible fit, L = Low relevance.",
        *_rules_line(),
        "Notes are optional; a few words on hard calls help when the two sets of tiers are compared.",
        "Suggested: two sittings of about 35 items each, to keep attention steady.",
    ]:
        ws2.append([line])
    ws2.column_dimensions["A"].width = 110

    wb.save(out)
    return f"OK {len(items)} listings, shuffled -> {out}"


def cmd_reconcile(args):
    """List the items where the two raters disagree, for them to settle together."""
    from openpyxl import Workbook
    out = ROOT / args.out
    if out.exists() and not args.force:
        return f"FAIL reconcile: {out} exists and may hold settled tiers. Use --force to overwrite."
    first = _read_first(ROOT / args.gold)
    second = _read_second(ROOT / args.second)
    gold = {c["key"]: c for c in read_json(ROOT / "eval" / "gold_candidates.json")["candidates"]}
    missing = [k for k in gold if k not in first or k not in second]
    if missing and not args.allow_incomplete:
        return (f"FAIL reconcile: {len(missing)} item(s) not yet labelled by both raters "
                f"(e.g. {missing[0]}). Finish labelling, or use --allow-incomplete.")
    both = [k for k in gold if k in first and k in second]
    if not both:
        return "FAIL reconcile: no item has been labelled by both raters yet."
    a, b = [first[k]["tier"] for k in both], [second[k] for k in both]
    agree = sum(x == y for x, y in zip(a, b))
    kappa = weighted_kappa(a, b)
    diff = [k for k in both if first[k]["tier"] != second[k]]
    # Listings where a code rule forces Strong fit: the scanner will rate them Strong whatever
    # the raters say, so settling them anything else means changing the rule. Show them first,
    # then the widest gaps (Strong vs Low).
    code_rules = {k: rules.deterministic_rules(gold[k]) for k in diff}
    diff.sort(key=lambda k: (not code_rules[k], -abs(ORD[first[k]["tier"]] - ORD[second[k]])))

    wb = Workbook()
    ws = wb.active
    ws.title = "Disagreements"
    ws.append(["Key", "Title", "Link", "First rater", "Second rater", "Settled tier (S/P/L)", "Reason (optional)",
               "Top-tier rule (scanner forces Strong)"])
    for k in diff:
        c = gold[k]
        ws.append([k, c["title"], c["url"], first[k]["tier"], second[k], None, None,
                   "; ".join(code_rules[k]) or None])
    _tier_dropdown(ws, "F", len(diff))
    _style(ws, (14, 60, 30, 14, 14, 14, 40, 30))
    wb.save(out)
    print(f"Both labelled: {len(both)}. Agreed: {agree} ({agree / len(both):.0%}). "
          f"Weighted kappa: {kappa:.2f}. To settle: {len(diff)}.")
    return f"OK {len(diff)} disagreement(s) to settle -> {out}"


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def weighted_kappa(a, b):
    """Quadratic-weighted Cohen's kappa for two lists of ordinal tiers."""
    pairs = [(ORD[x], ORD[y]) for x, y in zip(a, b) if x in ORD and y in ORD]
    n = len(pairs)
    if n == 0:
        return None
    k = 3
    obs = [[0] * k for _ in range(k)]
    for x, y in pairs:
        obs[x][y] += 1
    ra = [sum(obs[i]) for i in range(k)]
    cb = [sum(obs[i][j] for i in range(k)) for j in range(k)]
    num = den = 0.0
    for i in range(k):
        for j in range(k):
            w = (i - j) ** 2 / (k - 1) ** 2
            num += w * obs[i][j] / n
            den += w * ra[i] * cb[j] / (n * n)
    return 1 - num / den if den else 1.0


def _tier(value):
    """'S', 's', 'Strong' etc. -> full tier name, or None if blank or unrecognised."""
    return ABBR.get(str(value).strip().upper()[:1]) if value not in (None, "") else None


def _read_first(path):
    """First rater's labels from gold_set.xlsx (read-only): {key: {split, tier}}."""
    from openpyxl import load_workbook
    wb = load_workbook(path, data_only=True, read_only=True)
    out = {}
    for row in wb["Labels"].iter_rows(min_row=2, values_only=True):
        if row[0] and _tier(row[8]):
            out[row[0]] = {"split": row[1], "tier": _tier(row[8])}
    wb.close()      # read-only workbooks keep the file open until closed
    return out


def _read_second(path):
    """Second rater's labels from second_rater.xlsx: {key: tier}. Empty if the file is absent."""
    if not path.exists():
        return {}
    from openpyxl import load_workbook
    wb = load_workbook(path, data_only=True, read_only=True)
    out = {row[0]: _tier(row[7]) for row in wb["Labels"].iter_rows(min_row=2, values_only=True)
           if row[0] and _tier(row[7])}
    wb.close()
    return out


def _read_settled(path):
    """Settled tiers from reconcile.xlsx: {key: tier}. Empty if the file is absent."""
    if not path.exists():
        return {}
    from openpyxl import load_workbook
    wb = load_workbook(path, data_only=True, read_only=True)
    out = {row[0]: _tier(row[5]) for row in wb["Disagreements"].iter_rows(min_row=2, values_only=True)
           if row[0] and _tier(row[5])}
    wb.close()
    return out


def answer_key(first, second, settled):
    """Gold tier per item: the settled tier if there is one, otherwise the first rater's.
    Also returns the keys where the raters disagree and nothing is settled yet."""
    key = {k: {"split": v["split"], "tier": settled.get(k, v["tier"])} for k, v in first.items()}
    unsettled = [k for k, v in first.items() if k in second and second[k] != v["tier"] and k not in settled]
    return key, unsettled


def human_ceiling(first, second):
    """Weighted kappa between the two raters' independent labels on every item both labelled."""
    both = [k for k in first if k in second]
    if not both:
        return None, 0
    return weighted_kappa([first[k]["tier"] for k in both], [second[k] for k in both]), len(both)


def _read_review(path):
    from openpyxl import load_workbook
    wb = load_workbook(path, data_only=True, read_only=True)
    review = {}
    if "Review" in wb.sheetnames:
        for row in wb["Review"].iter_rows(min_row=2, values_only=True):
            if row[0]:
                review[row[0]] = {"fields_ok": row[-2], "rationale_ok": row[-1]}
    wb.close()
    return review


def shown(rec):
    """The tier staff would see. A listing left out after scoring is never shown, so it counts
    as Low relevance: if the answer key says Strong, that is a critical miss."""
    out = dict(rec, tier_scored=rec["tier"])
    if rec.get("geo_dropped"):
        out["tier"] = "Low relevance"
    return out


def cmd_eval(args):
    gold_c = read_json(ROOT / "eval" / "gold_candidates.json")
    first = _read_first(ROOT / args.gold)
    second = _read_second(ROOT / args.second)
    labels, unsettled = answer_key(first, second, _read_settled(ROOT / args.reconcile))
    review = _read_review(ROOT / args.review) if (ROOT / args.review).exists() else {}
    if unsettled:
        print(f"WARNING: {len(unsettled)} disagreement(s) between raters not settled yet; "
              f"using the first rater's tier for those. Run: py scan.py reconcile")
    if args.split != "all":
        # Score files may cover one split only, so the held-out test set stays unseen while tuning.
        gold_c = dict(gold_c, candidates=[c for c in gold_c["candidates"]
                                          if labels.get(c["key"], {}).get("split") == args.split])
    runs = []
    for path in args.scores:
        records, errors, warnings = validate_scores(gold_c, read_json(ROOT / path), gold_c["run_date"])
        if errors:
            print(f"{path}: {len(errors)} validation error(s), e.g. {errors[0]}")
            return f"FAIL eval: fix validation errors in {path}"
        runs.append({r["key"]: shown(r) for r in records})
    main = runs[0]
    split = args.split
    keys = [k for k, v in labels.items() if k in main and (split == "all" or v["split"] == split)]
    if not keys:
        return "FAIL eval: no labelled items in this split"

    human = [labels[k]["tier"] for k in keys]
    model = [main[k]["tier"] for k in keys]
    n = len(keys)

    # Confusion matrix (rows: human, columns: model)
    print(f"\nItems: {n} (split={split})\n")
    corner = "human \\ model"
    print(f"{corner:16}" + "".join(f"{t.split()[0]:>10}" for t in TIERS))
    for t in TIERS:
        print(f"{t.split()[0]:16}" + "".join(f"{sum(h == t and m == u for h, m in zip(human, model)):>10}"
                                             for u in TIERS))

    gates = []
    rule_keys = [k for k in keys if main[k]["rules_fired"]]
    rule_ok = all(main[k]["tier"] == "Strong fit" for k in rule_keys)
    gates.append(("Top-tier rules applied", "100%", f"{len(rule_keys)} rule items", rule_ok))
    crit = sum(h == "Strong fit" and m == "Low relevance" for h, m in zip(human, model))
    gates.append(("Human Strong scored Low", "0", str(crit), crit == 0))
    lows = [i for i, h in enumerate(human) if h == "Low relevance"]
    over = sum(model[i] == "Strong fit" for i in lows) / len(lows) if lows else 0.0
    gates.append(("Human Low scored Strong", "<= 10%", f"{over:.0%}", over <= 0.10))
    exact = sum(h == m for h, m in zip(human, model)) / n
    kappa_hm = weighted_kappa(human, model)
    # Human ceiling: the two raters' raw labels on all shared items, not only this split.
    kappa_hh, n_hh = human_ceiling(first, second)
    kappa_ok = None if kappa_hh is None else (kappa_hm is not None and kappa_hm >= kappa_hh - 0.10)
    gates.append(("Exact agreement", ">= 80%", f"{exact:.0%}", exact >= 0.80))
    gates.append(("Weighted kappa vs human ceiling", "within 0.10",
                  f"model {kappa_hm:.2f} / humans {kappa_hh:.2f} (n={n_hh})" if kappa_hh is not None
                  else f"model {kappa_hm:.2f} / humans: no second rater yet", kappa_ok))
    gates.append(("Funding never invented", "100%", "validator-enforced", True))
    if len(runs) > 1:
        same = sum(len({r[k]["tier"] for r in runs if k in r}) == 1 for k in keys) / n
        gates.append(("Same tier on repeat runs", ">= 90%", f"{same:.0%} over {len(runs)} runs", same >= 0.90))
    else:
        gates.append(("Same tier on repeat runs", ">= 90%", "needs 3 score files", None))
    if review:
        rk = [k for k in keys if k in review and review[k]["fields_ok"]]
        f_ok = sum(str(review[k]["fields_ok"]).upper().startswith("Y") for k in rk)
        gates.append(("Fields match source", ">= 95%", f"{f_ok}/{len(rk)}" if rk else "not yet reviewed",
                      f_ok / len(rk) >= 0.95 if rk else None))
        rr = [k for k in keys if k in review and review[k]["rationale_ok"]]
        r_ok = sum(str(review[k]["rationale_ok"]).upper().startswith("Y") for k in rr)
        gates.append(("Rationale quality", ">= 90% of 20+", f"{r_ok}/{len(rr)}" if rr else "not yet reviewed",
                      (len(rr) >= 20 and r_ok / len(rr) >= 0.90) if rr else None))
    else:
        gates.append(("Fields match source / rationale quality", "review sheet", "not yet reviewed", None))

    print("\nGate".ljust(40) + "Target".ljust(14) + "Result".ljust(40) + "Pass")
    for name, target, result, ok in gates:
        mark = "PASS" if ok else ("n/a" if ok is None else "FAIL")
        print(f"{name:39}{target:14}{result:40}{mark}")

    dropped = [k for k in keys if main[k].get("geo_dropped")]
    if dropped:
        print(f"\nLeft out after scoring (work outside {geo.LABEL}), counted as Low: {len(dropped)}")
        for k in dropped:
            print(f"  {k}: answer key {labels[k]['tier']}, Claude scored {main[k]['tier_scored']} -- "
                  f"{main[k]['geo_dropped']}")

    misses = [(k, labels[k]["tier"], main[k]["tier"], main[k]["rationale"]) for k in keys
              if labels[k]["tier"] != main[k]["tier"]]
    if misses:
        print("\nDisagreements:")
        for k, h, m, why in misses:
            print(f"  {k}: answer key {h}, Claude {m} -- {why}")

    write_json(ROOT / "eval" / f"eval_report_{split}.json", {
        "n": n, "gates": [{"gate": g[0], "target": g[1], "result": g[2], "pass": g[3]} for g in gates],
        "disagreements": [{"key": k, "human": h, "model": m, "rationale": w} for k, h, m, w in misses]})
    failed = [g[0] for g in gates if g[3] is False]
    return f"FAIL eval: {len(failed)} gate(s) failed: {failed}" if failed else "OK all scored gates passed"


def cmd_review_sheet(args):
    """Build eval/review.xlsx: one scoring run's listings for the human field and rationale checks.

    Listings left out after scoring are skipped (staff never see them). The two Y/N columns
    are last because cmd_eval reads them from the end of each row.
    """
    from openpyxl import Workbook
    out = ROOT / args.out
    if out.exists() and not args.force:
        return f"FAIL reviewsheet: {args.out} exists and may hold your review. Use --force to overwrite."
    gold_c = read_json(ROOT / "eval" / "gold_candidates.json")
    first = _read_first(ROOT / args.gold)
    gold_c = dict(gold_c, candidates=[c for c in gold_c["candidates"]
                                      if first.get(c["key"], {}).get("split") == args.split])
    records, errors, _ = validate_scores(gold_c, read_json(ROOT / args.scores), gold_c["run_date"])
    if errors:
        return f"FAIL reviewsheet: {args.scores} has validation errors, e.g. {errors[0]}"
    shown_recs = [r for r in records if not r.get("geo_dropped")]

    carried = {}
    if args.carry:
        # Keep earlier notes and rationale answers (same run, same rationales). Field answers are
        # left blank so the changed fields are checked again.
        from openpyxl import load_workbook
        cw = load_workbook(ROOT / args.carry, read_only=True, data_only=True)
        for row in cw["Review"].iter_rows(min_row=2, values_only=True):
            if row[0]:
                carried[row[0]] = {"note": row[-3], "rationale_ok": row[-1]}
        cw.close()

    wb = Workbook()
    ws = wb.active
    ws.title = "Review"
    ws.append(["Key", "Title", "Link", "Tier", "Rationale", "Donor (original source of funds)",
               "Contracting organisation", "Countries", "Deadline", "Max funding",
               "Notes (optional)", "Fields match source? (Y/N)", "Rationale sound? (Y/N)"])
    for r in shown_recs:
        prev = carried.get(r["key"], {})
        ws.append([r["key"], r["title"], r["url"], r["tier"], r["rationale"], r.get("donor") or "Not stated",
                   r.get("contracting_org") or r.get("issuing_org") or "Not stated",
                   ", ".join(r.get("countries") or []) or "Not specified",
                   (r.get("deadline") or "Not stated") + (" (estimated)" if r.get("deadline_estimated") else ""),
                   r.get("max_funding_display") or "Not stated",
                   (f"Earlier: {prev['note']}" if prev.get("note") else None), None, prev.get("rationale_ok")])
    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(type="list", formula1='"Y,N"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"L2:M{len(shown_recs) + 1}")
    _style(ws, (14, 45, 25, 12, 50, 26, 26, 20, 14, 18, 30, 14, 14))
    ins = wb.create_sheet("Instructions")
    for line in [
        "One row per listing staff would see, as Claude scored it in one test run.",
        "Fields match source: Y if donor, contracting organisation, countries, deadline and max funding",
        "all agree with the listing. Donor = original source of funds; contracting organisation = who would",
        "sign the contract (the posting organisation on ReliefWeb; the agency itself on Grants.gov).",
        "(links may have died: py scan.py listingtext --keys <key> saves the listing text to",
        "eval/listing_text.html). N if any is wrong.",
        "'Not stated' is correct when the listing does not state it. An invented value is an N.",
        "Rationale sound: Y if it cites a real fact from the listing and supports the tier given.",
        "Pass marks: fields match on at least 95% of rows; rationale sound on at least 90%.",
    ]:
        ins.append([line])
    ins.column_dimensions["A"].width = 110
    wb.save(out)
    return f"OK {len(shown_recs)} listing(s) to review -> {args.out}"


def cmd_eval_input(args):
    """Write one split's gold listings as a candidates file for a scoring run.

    The file has the same shape as runs/<date>/candidates.json, so a scorer follows rubric.md
    exactly as the daily task does. No labels are included.
    """
    gold_c = read_json(ROOT / "eval" / "gold_candidates.json")
    first = _read_first(ROOT / args.gold)
    chosen = [c for c in gold_c["candidates"] if first.get(c["key"], {}).get("split") == args.split]
    if not chosen:
        return f"FAIL evalinput: no listings in split {args.split!r}"
    out = ROOT / "eval" / "runs" / f"{args.split}_candidates.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_json(out, dict(gold_c, top_tier_rules=rules.for_scoring(), candidates=chosen))
    return f"OK wrote {len(chosen)} {args.split} listing(s) to {out.relative_to(ROOT)}"


def cmd_listing_text(args):
    """Write the stored full text of gold listings to one HTML page, for raters.

    ReliefWeb removes a listing once it closes (the link then returns HTTP 410), so raters
    who label late cannot open it. The text saved at fetch time is exactly what Claude
    scores, so labelling from it is valid. Default: every listing either rater left blank.
    """
    from html import escape
    cands = read_json(ROOT / "eval" / "gold_candidates.json")["candidates"]
    if args.keys:
        keys = set(args.keys)
    else:
        first, second = _read_first(ROOT / args.gold), _read_second(ROOT / args.second)
        keys = {c["key"] for c in cands if c["key"] not in first or c["key"] not in second}
    chosen = [c for c in cands if c["key"] in keys]
    if not chosen:
        return "OK nothing to write: every listing is labelled by both raters"
    out = ROOT / args.out
    if out.exists() and not args.force:
        return f"FAIL listingtext: {args.out} exists; use --force to overwrite"

    parts = []
    for c in sorted(chosen, key=lambda c: c["key"]):
        meta = [("Issued by", c.get("issuing_org")), ("Countries (listed)", ", ".join(c.get("countries") or [])),
                ("Deadline", c.get("deadline")), ("Eligibility", c.get("eligibility")),
                ("Original link (may be dead)", c.get("url"))]
        rows = "".join(f"<tr><th>{escape(k)}</th><td>{escape(str(v))}</td></tr>" for k, v in meta if v)
        cut = "<p class='cut'>The source text was cut at 12,000 characters; Claude sees the same text.</p>" \
            if c.get("text_truncated") else ""
        parts.append(f"<section id='{escape(c['key'])}'><h2>{escape(c['key'])}: {escape(c['title'])}</h2>"
                     f"<table>{rows}</table>{cut}<div class='text'>{escape(c.get('text') or '')}</div></section>")
    toc = "".join(f"<li><a href='#{escape(c['key'])}'>{escape(c['key'])}</a> {escape(c['title'][:90])}</li>"
                  for c in sorted(chosen, key=lambda c: c["key"]))
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Listing text for labelling</title>
<style>
body{{font:15px/1.55 system-ui,Segoe UI,sans-serif;max-width:860px;margin:0 auto;padding:16px;color:#1d2125;background:#fff}}
h1{{font-size:22px}} h2{{font-size:17px;margin-top:40px;border-top:2px solid #2b6cb0;padding-top:12px}}
table{{border-collapse:collapse;margin:8px 0}} th{{text-align:left;padding:2px 12px 2px 0;color:#555;font-weight:600;vertical-align:top}}
td{{padding:2px 0;word-break:break-word}} .text{{white-space:pre-wrap;background:#f6f7f9;padding:12px;border-radius:6px}}
.cut{{color:#9c4221;font-size:13px}}
</style></head><body>
<h1>Listing text for labelling ({len(chosen)} listings)</h1>
<p>These listings have closed and their links no longer open. Below is the text the scanner saved when it
fetched them, which is the same text Claude reads. Enter your tier in your own labelling sheet as usual.</p>
<ol>{toc}</ol>{''.join(parts)}</body></html>"""
    out.write_text(page, encoding="utf-8")
    return f"OK wrote {len(chosen)} listing(s) to {args.out}"


def register(sub):
    p = sub.add_parser("goldset", help="Build eval/gold_set.xlsx from a back-filled candidate pool")
    p.add_argument("--pool", nargs="+", default=["eval/pool.json"], help="One or more back-filled pools")
    p.add_argument("--as-of", default=date.today().isoformat(), help="Date used for 'closing within 7 days' flags")
    p.add_argument("--force", action="store_true", help="Overwrite an existing gold_set.xlsx")
    p.set_defaults(func=cmd_goldset)

    p = sub.add_parser("secondrater", help="Build eval/second_rater.xlsx: all gold items, shuffled, blind")
    p.add_argument("--out", default="eval/second_rater.xlsx")
    p.add_argument("--force", action="store_true", help="Overwrite an existing file")
    p.set_defaults(func=cmd_second_rater)

    p = sub.add_parser("reconcile", help="Build eval/reconcile.xlsx listing rater disagreements to settle")
    p.add_argument("--gold", default="eval/gold_set.xlsx")
    p.add_argument("--second", default="eval/second_rater.xlsx")
    p.add_argument("--out", default="eval/reconcile.xlsx")
    p.add_argument("--force", action="store_true", help="Overwrite an existing file")
    p.add_argument("--allow-incomplete", action="store_true", help="Run before both raters finish")
    p.set_defaults(func=cmd_reconcile)

    p = sub.add_parser("reviewsheet", help="Build eval/review.xlsx for the human field and rationale checks")
    p.add_argument("--gold", default="eval/gold_set.xlsx")
    p.add_argument("--scores", default="eval/runs/test_a.json")
    p.add_argument("--split", default="test", choices=["dev", "test"])
    p.add_argument("--out", default="eval/review.xlsx")
    p.add_argument("--carry", help="Earlier review to copy notes and rationale answers from")
    p.add_argument("--force", action="store_true", help="Overwrite an existing file")
    p.set_defaults(func=cmd_review_sheet)

    p = sub.add_parser("evalinput", help="Write one split's gold listings to eval/runs/<split>_candidates.json")
    p.add_argument("--gold", default="eval/gold_set.xlsx")
    p.add_argument("--split", default="dev", choices=["dev", "test"])
    p.set_defaults(func=cmd_eval_input)

    p = sub.add_parser("listingtext", help="Write saved listing text to eval/listing_text.html for raters")
    p.add_argument("--gold", default="eval/gold_set.xlsx")
    p.add_argument("--second", default="eval/second_rater.xlsx")
    p.add_argument("--keys", nargs="+", help="Listings to include (default: any either rater left blank)")
    p.add_argument("--out", default="eval/listing_text.html")
    p.add_argument("--force", action="store_true", help="Overwrite an existing file")
    p.set_defaults(func=cmd_listing_text)

    p = sub.add_parser("eval", help="Compare score files against the gold labels")
    p.add_argument("--gold", default="eval/gold_set.xlsx")
    p.add_argument("--second", default="eval/second_rater.xlsx")
    p.add_argument("--reconcile", default="eval/reconcile.xlsx")
    p.add_argument("--review", default="eval/review.xlsx", help="Human field and rationale review (reviewsheet)")
    p.add_argument("--scores", nargs="+", required=True, help="One or more scores files (3 for stability)")
    p.add_argument("--split", default="test", choices=["dev", "test", "all"])
    p.set_defaults(func=cmd_eval)
