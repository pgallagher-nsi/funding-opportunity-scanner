"""
Email HTML for the daily digest. All listing values are HTML-escaped.
"""

from datetime import date
from html import escape

import geo
from settings import CFG

TIERS = ["Strong fit", "Possible fit", "Low relevance"]
ACCENT = {"Strong fit": "#1b7f3b", "Possible fit": "#b26a00", "Low relevance": "#6b7280"}


def fmt_money(rec):
    mf = rec.get("max_funding_display")
    return mf or "Not stated"


def fmt_date(iso):
    if not iso:
        return "Not stated"
    d = date.fromisoformat(iso)
    return f"{d.day} {d.strftime('%b %Y')}"


def fmt_deadline(rec):
    text = fmt_date(rec.get("deadline"))
    if rec.get("deadline") and rec.get("deadline_estimated"):
        text += " (estimated)"
    if rec.get("deadline_note"):
        text += f"; note: {rec['deadline_note']}"
    return text


def _countries(rec):
    return ", ".join(rec.get("countries") or []) or "Not specified"


def _title_link(rec):
    href = rec.get("sharepoint_url") or rec["url"]
    return f'<a href="{escape(href)}" style="color:#1a4f8b;font-weight:bold;text-decoration:none;">{escape(rec["title"])}</a>'


def _flags(rec):
    flags = [f"Rule: {r}" for r in rec.get("rules_fired") or []] + list(rec.get("flags") or [])
    if not flags:
        return ""
    # Separator between chips: Outlook ignores inline-block margins, so chips ran together.
    chips = '<span style="color:#94a3b8;"> &middot; </span>'.join(
        f'<span style="display:inline-block;background:#eef2f7;color:#334155;border-radius:3px;'
        f'padding:1px 6px;margin:2px 4px 0 0;font-size:12px;">{escape(f)}</span>' for f in flags)
    return f"<div>{chips}</div>"


def _contracting(rec):
    org = rec.get("contracting_org") or rec.get("issuing_org") or "Not stated"
    return "Same as donor" if org == rec.get("donor") and org != "Not stated" else org


def _funding_chain(rec):
    """Compact form for the low-relevance table: 'Example Foundation via Example Relief Agency'."""
    donor = rec.get("donor") if rec.get("donor") not in (None, "Not stated") else None
    org = rec.get("contracting_org") or rec.get("issuing_org")
    if donor and org and org != donor:
        return f"{donor} via {org}"
    return donor or org or ""


def card(rec):
    accent = ACCENT[rec["tier"]]
    return f"""
<div style="border-left:4px solid {accent};padding:8px 12px;margin:0 0 14px 0;background:#fafafa;">
  <div style="font-size:15px;">{_title_link(rec)}</div>
  <div style="font-size:13px;color:#333;margin-top:4px;line-height:1.5;">
    <strong>Donor:</strong> {escape(rec.get('donor') or 'Not stated')} &nbsp;|&nbsp;
    <strong>Contracting organisation:</strong> {escape(_contracting(rec))}<br/>
    <strong>Countries:</strong> {escape(_countries(rec))} &nbsp;|&nbsp;
    <strong>Max funding:</strong> {escape(fmt_money(rec))} &nbsp;|&nbsp;
    <strong>Deadline:</strong> {escape(fmt_deadline(rec))}<br/>
    <em>{escape(rec.get('rationale', ''))}</em>
  </div>
  {_flags(rec)}
  <div style="font-size:12px;margin-top:4px;"><a href="{escape(rec['url'])}" style="color:#64748b;">{escape(rec['source_type'])} listing</a></div>
</div>"""


def low_table(records):
    rows = "".join(f"""
  <tr>
    <td style="padding:4px 6px;border-bottom:1px solid #e5e7eb;">{_title_link(r)}<br/><span style="color:#6b7280;">{escape(r.get('rationale', ''))}</span></td>
    <td style="padding:4px 6px;border-bottom:1px solid #e5e7eb;">{escape(_funding_chain(r))}</td>
    <td style="padding:4px 6px;border-bottom:1px solid #e5e7eb;">{escape(_countries(r))}</td>
    <td style="padding:4px 6px;border-bottom:1px solid #e5e7eb;white-space:nowrap;">{escape(fmt_deadline(r))}</td>
  </tr>""" for r in records)
    return f"""
<table style="width:100%;border-collapse:collapse;font-size:13px;">
  <tr style="text-align:left;color:#6b7280;"><th style="padding:4px 6px;">Opportunity</th><th style="padding:4px 6px;">Donor / contracting org.</th><th style="padding:4px 6px;">Countries</th><th style="padding:4px 6px;">Deadline</th></tr>
  {rows}
</table>"""


def subject(run_date, counts):
    d = date.fromisoformat(run_date)
    label = f"{d.strftime('%a')} {d.day} {d.strftime('%b %Y')}"
    if not sum(counts.values()):
        return f"Funding opportunities, {label}: no new listings"
    return (f"Funding opportunities, {label}: {counts['Strong fit']} strong, "
            f"{counts['Possible fit']} possible, {counts['Low relevance']} low")


def build(run_date, records, list_url=None, checks=None, window_text="", excluded_count=0, sources=()):
    by_tier = {t: [r for r in records if r["tier"] == t] for t in TIERS}
    counts = {t: len(v) for t, v in by_tier.items()}

    left_out = (f" {excluded_count} listing{'s' if excluded_count != 1 else ''} located only outside "
                f"{geo.LABEL} {'were' if excluded_count != 1 else 'was'} left out."
                if excluded_count else "")
    org, intro = CFG["organisation"]["name"], CFG["organisation"]["email_intro"]
    basis = f"the {org} capabilities statement" if org else "your organisation's capabilities statement"
    source_text = f" from {', '.join(sources)}" if sources else ""
    parts = [f"""<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="font-family:Segoe UI,Arial,sans-serif;max-width:760px;margin:auto;padding:16px;color:#111;">
<h1 style="font-size:20px;margin:0 0 4px 0;">Funding opportunities</h1>
<p style="color:#555;margin:0 0 12px 0;font-size:13px;">New listings{escape(source_text)}{escape(window_text)}.
{escape(intro)}{escape(left_out)} Tiers are a first read by Claude against {escape(basis)}, so check before acting.</p>"""]

    if not records:
        parts.append('<p style="font-size:14px;">No new listings today. The scan ran normally.</p>')
    for tier in TIERS:
        if not by_tier[tier]:
            continue
        parts.append(f'<h2 style="font-size:16px;color:{ACCENT[tier]};border-bottom:2px solid {ACCENT[tier]};'
                     f'padding-bottom:3px;margin-top:22px;">{tier} ({counts[tier]})</h2>')
        if tier == "Low relevance":
            parts.append(low_table(by_tier[tier]))
        else:
            parts.extend(card(r) for r in by_tier[tier])

    if checks:
        items = "".join(f"<li>{escape(c)}</li>" for c in checks)
        parts.append(f'<h2 style="font-size:14px;color:#7c2d12;margin-top:22px;">Checks for the reviewer</h2>'
                     f'<ul style="font-size:12px;color:#7c2d12;">{items}</ul>')

    if list_url:
        footer = (f'Comment, claim an opportunity or update its pursuit status in SharePoint. '
                  f'<a href="{escape(list_url)}">Open the Funding Opportunities list</a>. '
                  f'Titles link to the SharePoint entry; "listing" links go to the original posting.')
    else:
        footer = ("Preview only: nothing was written to SharePoint, so titles link to the original "
                  "posting. In the daily email, titles link to the SharePoint entry.")
    parts.append(f"""<hr style="border:none;border-top:1px solid #ddd;margin-top:24px;"/>
<p style="color:#666;font-size:12px;">{footer}</p>
</body></html>""")
    return subject(run_date, counts), "".join(parts), counts
