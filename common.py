"""
Shared helpers: .env loading, HTTP with retries, text cleaning, dates.

Standard library only, so the pipeline runs on any machine with Python 3.11+
without pip installs.
"""

import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def load_env(path=ROOT / ".env"):
    """Load KEY=VALUE lines from .env into os.environ (existing vars win)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def iso_day(text):
    """Check a date typed on the command line: YYYY-MM-DD only."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError(text)
    return datetime.strptime(text, "%Y-%m-%d").date().isoformat()


def env(key, default=None, required=False):
    value = os.environ.get(key, default)
    if required and not value:
        raise SystemExit(f"ERROR: {key} is not set. Add it to .env (see .env.example).")
    return value


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def http_json(url, payload=None, headers=None, method=None, max_retries=3, timeout=60):
    """Send a JSON request and return the parsed response.

    Retries transient failures (timeouts, connection errors, HTTP 429/5xx)
    with progressive backoff (5s, 10s).
    Client errors (4xx other than 429) raise immediately with the body printed.
    """
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
    hdrs.update(headers or {})
    method = method or ("POST" if data is not None else "GET")

    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            retryable = exc.code == 429 or exc.code >= 500
            if retryable and attempt < max_retries:
                wait = 5 * attempt
                print(f"  HTTP {exc.code} from {url.split('?')[0]}, retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            print(f"HTTP {exc.code} from {url.split('?')[0]}: {body[:800]}", file=sys.stderr)
            raise
        except (TimeoutError, urllib.error.URLError) as exc:
            if attempt < max_retries:
                wait = 5 * attempt
                print(f"  Attempt {attempt}/{max_retries} failed ({exc}), retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
            else:
                raise


def http_text(url, headers=None, max_retries=3, timeout=60, encoding=None):
    """GET a URL and return its body as text (RSS feeds, HTML pages), with the same retries.

    `encoding` overrides the charset the server declares (some feeds declare one and use another).

    Pass a User-Agent header (settings.USER_AGENT): some sites refuse urllib's default one.
    Error messages never include the query string, which may hold an API key.
    """
    hdrs = dict(headers or {})
    for attempt in range(1, max_retries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=timeout) as resp:
                charset = encoding or resp.headers.get_content_charset() or "utf-8"
                return resp.read().decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:
            if (exc.code == 429 or exc.code >= 500) and attempt < max_retries:
                time.sleep(5 * attempt)
                continue
            raise RuntimeError(f"HTTP {exc.code} from {url.split('?')[0]}") from None
        except (TimeoutError, urllib.error.URLError) as exc:
            if attempt < max_retries:
                time.sleep(5 * attempt)
                continue
            raise RuntimeError(f"Could not reach {url.split('?')[0]}: {exc}") from None


# ---------------------------------------------------------------------------
# Text cleaning
# ---------------------------------------------------------------------------

class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(raw):
    """Convert an HTML fragment to plain text with paragraph breaks kept."""
    if not raw:
        return ""
    parser = _TextExtractor()
    parser.feed(raw)
    return tidy(html.unescape("".join(parser.parts)))


def tidy(text):
    """Collapse runs of spaces and blank lines."""
    if not text:
        return ""
    text = text.replace("\r", "")
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def clip(text, limit):
    """Return (text, truncated_flag), cutting at the limit on a word boundary."""
    if len(text) <= limit:
        return text, False
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut + " [...]", True


def docx_to_text(path):
    """Extract paragraph text from a .docx file (no python-docx needed)."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
    lines = ["".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)) for p in paras]
    return html.unescape("\n".join(lines)).strip()


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

def utc_now():
    return datetime.now(timezone.utc)


def local_now():
    """Current time in the computer's local zone."""
    return datetime.now().astimezone()


def iso_date(value):
    """Return YYYY-MM-DD from an ISO timestamp string, or None."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")


def read_json(path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))
