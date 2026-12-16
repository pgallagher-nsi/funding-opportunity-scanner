"""
Microsoft Graph helpers: app-only token, sendMail, SharePoint list items.

Required application permissions on the app registration:
  - Mail.Send
  - Lists.SelectedOperations.Selected (write on the Funding Opportunities list), or
    Sites.Selected with write on the list's site as the fallback.
"""

import json
import urllib.error
import urllib.parse
import urllib.request

from common import env, http_json

GRAPH = "https://graph.microsoft.com/v1.0"
_token = None
_list_cache = {}


def token():
    """Acquire (once per run) an OAuth2 client-credentials token for Graph."""
    global _token
    if _token:
        return _token
    tenant = env("AZURE_TENANT_ID", required=True)
    data = urllib.parse.urlencode({
        "client_id": env("AZURE_CLIENT_ID", required=True),
        "client_secret": env("AZURE_CLIENT_SECRET", required=True),
        "scope": "https://graph.microsoft.com/.default",
        "grant_type": "client_credentials",
    }).encode("utf-8")
    req = urllib.request.Request(
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Graph token request failed ({exc.code}). The client secret may have "
                           f"expired or been rotated. Detail: {detail[:300]}") from exc
    _token = body["access_token"]
    return _token


def _auth(extra=None):
    h = {"Authorization": f"Bearer {token()}"}
    h.update(extra or {})
    return h


# ---------------------------------------------------------------------------
# Mail
# ---------------------------------------------------------------------------

def send_mail(subject, html_body, recipients):
    sender = env("SENDER_EMAIL", required=True)
    http_json(f"{GRAPH}/users/{sender}/sendMail", {
        "message": {
            "subject": subject,
            "body": {"contentType": "HTML", "content": html_body},
            "toRecipients": [{"emailAddress": {"address": r}} for r in recipients],
        },
        "saveToSentItems": True,
    }, headers=_auth())


# ---------------------------------------------------------------------------
# SharePoint list
# ---------------------------------------------------------------------------

def list_info():
    """Return {site_id, list_id, web_url} for the configured list (cached)."""
    if _list_cache:
        return _list_cache
    # Preferred: ids from .env. With a list-only grant (Lists.SelectedOperations.Selected)
    # the app may not read the site itself, so the name lookup below would fail.
    site_id, list_id, list_url = env("SHAREPOINT_SITE_ID"), env("SHAREPOINT_LIST_ID"), env("SHAREPOINT_LIST_URL")
    if site_id and list_id and list_url:
        _list_cache.update(site_id=site_id, list_id=list_id, web_url=list_url.rstrip("/"))
        return _list_cache
    host = env("SHAREPOINT_HOSTNAME", required=True)
    path = env("SHAREPOINT_SITE_PATH", required=True)
    name = env("SHAREPOINT_LIST_NAME", required=True)
    site = http_json(f"{GRAPH}/sites/{host}:{path}", headers=_auth())
    lst = http_json(f"{GRAPH}/sites/{site['id']}/lists/{urllib.parse.quote(name)}", headers=_auth())
    _list_cache.update(site_id=site["id"], list_id=lst["id"], web_url=lst["webUrl"].rstrip("/"))
    return _list_cache


def _items_url():
    info = list_info()
    return f"{GRAPH}/sites/{info['site_id']}/lists/{info['list_id']}/items"


def item_link(item_id):
    """Direct link to the item's display form (Graph's webUrl is unreliable for items)."""
    return f"{list_info()['web_url']}/DispForm.aspx?ID={item_id}"


def find_item_by_key(source_key):
    """Return the item id for a SourceKey, or None. SourceKey is an indexed column."""
    safe = source_key.replace("'", "''")
    # Encode the whole filter expression: its spaces are invalid in a URL.
    filt = urllib.parse.quote(f"fields/SourceKey eq '{safe}'")
    url = f"{_items_url()}?$filter={filt}&$select=id"
    resp = http_json(url, headers=_auth())
    values = resp.get("value", [])
    return values[0]["id"] if values else None


def create_item(fields):
    resp = http_json(_items_url(), {"fields": fields}, headers=_auth())
    return resp["id"]


def update_item(item_id, fields):
    http_json(f"{_items_url()}/{item_id}/fields", fields, headers=_auth(), method="PATCH")
