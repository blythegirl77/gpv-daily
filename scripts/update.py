#!/usr/bin/env python3
"""Fetch the G.P. Vanier daily announcements PDF and rebuild docs/index.html.

Normally driven by a Claude scheduled task following ROUTINE.md (fetch -> Claude writes draft.json -> publish).
The optional "api" mode does it all in one go with the Claude API. Steps:
  1. Work out which school day to publish (evening run -> tomorrow, morning run -> today).
  2. Skip if docs/data.json already has that day (makes repeat runs free).
  3. Find the PDF (upload folder can be the target month or the month before).
  4. Ask Claude to turn it into structured JSON matching the page template.
  5. Write docs/data.json and docs/index.html.

Exit codes: 0 = updated or nothing to do, 1 = real error (GitHub emails you).
"""

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Vancouver")
ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
DATA_FILE = DOCS / "data.json"
TEMPLATE = ROOT / "template.html"

SITE = "https://www.comoxvalleyschools.ca/gp-vanier-secondary/"
UPLOADS = SITE + "wp-content/uploads/sites/29/"
MODEL = os.environ.get("CLAUDE_MODEL") or "claude-opus-5-5"
UA = "Mozilla/5.0 (compatible; vanier-today-bot/1.0)"

CATEGORIES = ["heads", "g12", "g11", "money", "careers", "school"]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["date", "date_label", "block_order", "schedule", "items", "deadlines"],
    "properties": {
        "date": {"type": "string", "description": "Date the announcements are for, YYYY-MM-DD."},
        "date_label": {"type": "string", "description": "e.g. 'Thursday, November 26, 2026'"},
        "block_order": {"type": "string", "description": "Block rotation printed under the date, e.g. 'DCBA'. Empty string if none."},
        "schedule": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["time", "ampm", "what", "where", "start_minutes"],
                "properties": {
                    "time": {"type": "string", "description": "'7:00', '3:15', or a word like 'Lunch'."},
                    "ampm": {"type": "string", "description": "'am', 'pm', or '' when time is a word."},
                    "what": {"type": "string"},
                    "where": {"type": "string"},
                    "start_minutes": {"type": "integer", "description": "Minutes after midnight (Lunch = 720). -1 if unknown."},
                },
            },
        },
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["category", "title", "body", "alert", "tags", "due", "link_text", "link_url"],
                "properties": {
                    "category": {"type": "string", "enum": CATEGORIES},
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "alert": {"type": "boolean"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "due": {"type": "boolean"},
                    "link_text": {"type": "string"},
                    "link_url": {"type": "string"},
                },
            },
        },
        "deadlines": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["when", "what"],
                "properties": {"when": {"type": "string"}, "what": {"type": "string"}},
            },
        },
    },
}

PROMPT = """You are turning G.P. Vanier Secondary School's daily announcements PDF into content for a \
phone-friendly web page that students open from a QR code. Accuracy matters more than style: students act on \
these times, rooms and deadlines.

Rules:
- Use ONLY what the PDF says. Never invent or guess details. Copy times, dates, room numbers, names, \
amounts and URLs exactly.
- Include every announcement in the PDF (new announcements, careers/volunteer, bursaries and scholarships, \
past news and reminders). Skip placeholders like "Stay tuned!".
- Rewrite each announcement as a card: a short plain title (no ALL CAPS, no "Attention Grade 12s"), and a \
body of 1-3 short friendly sentences a student can scan in seconds. Keep every actionable detail (what, \
when, where, who to see, how to apply). Drop filler and long background history.
- category: "heads" = new or time-sensitive news for everyone (today/this week, cancellations, meetings, \
teams); "g12" = mainly for Grade 12s / grads; "g11" = mainly for Grade 11s; "money" = bursaries, \
scholarships and awards; "careers" = careers, jobs, volunteering; "school" = ongoing reminders, clubs, \
store, services, contests. Order cards: heads, g12, g11, money, careers, school; within a group keep PDF order.
- alert = true only for urgent or important changes (cancellations, closures, things happening very soon, \
key events). Use it sparingly (about 1-3 per day).
- tags: 0-2 very short chips such as "Fri · Lunch", "Rm 119", "Due Feb 15", "Apply by Jan 31". \
due = true when the tags are about a deadline.
- link_url: the single most useful http(s) URL written in that announcement, or "" if none. link_text: a \
short readable version like "uvic.ca" or "beedieluminaries.ca", or "" if no link. Skip very long booking \
links unless they are the only way to act.
- schedule: every row of the "Clubs / Meetings / Practices / Tryouts today" table, plus any other \
activity explicitly happening today at a stated time or "lunch" (e.g. a lunch concert). Sort by time; \
"Lunch" sorts at 12:00. Use short room names like "Room 192".
- deadlines: dated upcoming events and deadlines mentioned anywhere, soonest first, at most 8. \
"when" is short like "Fri, Nov 27" or "Feb 15". Skip dates already past.
- date / date_label / block_order come from the PDF header."""


def log(msg):
    print(msg, flush=True)


def target_date(now, override=None):
    """Evening runs publish the next school day; morning runs publish today."""
    if override:
        return dt.date.fromisoformat(override)
    day = now.date() if now.hour < 15 else now.date() + dt.timedelta(days=1)
    while day.weekday() >= 5:  # Sat/Sun -> Monday
        day += dt.timedelta(days=1)
    return day


def fetch(url, limit=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(limit) if limit else r.read()


NET_ERRORS = []


def try_pdf(url):
    # Missing files get a real 404. A 200 that isn't a PDF is the site's occasional busy/bot-check page,
    # so wait a while and ask again politely before giving up and reporting it.
    for wait in (0, 10, 30, 60):
        if wait:
            log(f"  got a web page instead of the PDF; trying again in {wait}s")
            time.sleep(wait)
        time.sleep(1)  # be gentle with the school's server
        try:
            data = fetch(url)
        except urllib.error.HTTPError as e:
            log(f"  {e.code} {url}")
            if e.code >= 500:  # the server had a problem; that's not the same as "not posted"
                NET_ERRORS.append(url)
            return None
        except (urllib.error.URLError, TimeoutError) as e:
            log(f"  error {getattr(e, 'reason', e)} {url}")
            NET_ERRORS.append(url)
            return None
        if data.startswith(b"%PDF"):
            log(f"  found {url}")
            return data
    log(f"  still not a PDF after waiting: {url}")
    NET_ERRORS.append(url)
    return None


def month_spellings(day):
    """The school has used both 'November-26' and 'Dec-1' in file names."""
    full, abbr = day.strftime("%B"), day.strftime("%b")
    out = [full, abbr]
    if abbr == "Sep":
        out.append("Sept")
    return out


def find_pdf(day):
    months = month_spellings(day)

    # 1. The school homepage links the current announcements; use the link whose name matches this date.
    try:
        html = fetch(SITE).decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        log(f"  homepage fetch failed: {e}")
        html = ""
    month_re = "|".join(months)
    pattern = re.compile(
        rf'href="([^"]*Announcements?[^"]*?(?:{month_re})[-_ ]0?{day.day}(?:st|nd|rd|th)?(?:-\d+)?\.pdf)"', re.I)
    for url in dict.fromkeys(pattern.findall(html)):
        data = try_pdf(url)
        if data:
            return url, data

    # 2. Otherwise guess the upload address (the folder can be the month before the announcement date).
    names = [f"Announcements-for-{m}-{day.day}" for m in months]
    folders = []
    for d in (day, day.replace(day=1) - dt.timedelta(days=1)):
        f = f"{d.year}/{d.month:02d}/"
        if f not in folders:
            folders.append(f)
    for url in [UPLOADS + f + n + s + ".pdf" for f in folders for n in names for s in ("", "-1")]:
        data = try_pdf(url)
        if data:
            return url, data
    return None, None


def pdf_links(path):
    """Hyperlinks hidden behind 'click here' text. Unwraps Outlook safelinks (they embed staff emails)."""
    try:
        import pypdf
    except ImportError:
        return []
    out = []
    for page in pypdf.PdfReader(path).pages:
        for a in page.get("/Annots") or []:
            uri = (a.get_object().get("/A") or {}).get("/URI")
            if not uri or not str(uri).lower().startswith("http"):
                continue
            uri = str(uri)
            if "safelinks.protection.outlook.com" in uri:
                uri = urllib.parse.parse_qs(urllib.parse.urlparse(uri).query).get("url", [""])[0]
            if uri and uri not in out:
                out.append(uri)
    return out


def extract(pdf_bytes, day):
    import anthropic  # only needed for the optional API mode

    client = anthropic.Anthropic()
    content = [
        {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf",
                       "data": base64.standard_b64encode(pdf_bytes).decode()},
        },
        {"type": "text", "text": f"{PROMPT}\n\nThese announcements should be for {day:%A, %B %-d, %Y}."},
    ]
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=32000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": content}],
    ) as stream:
        msg = stream.get_final_message()

    u = msg.usage
    log(f"  model={msg.model} stop={msg.stop_reason} in={u.input_tokens} out={u.output_tokens}")
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude declined the request")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("Response was cut off (max_tokens)")
    text = next(b.text for b in msg.content if b.type == "text")
    return json.loads(text)


def clean(data, day, pdf_url):
    if data.get("date") != day.isoformat():
        # The file name matched the date, so trust it; the PDF header may just have a typo.
        log(f"  warning: PDF header says {data.get('date')!r}, expected {day.isoformat()}; using the file's date")
        data["date"] = day.isoformat()
        data["date_label"] = f"{day:%A, %B} {day.day}, {day.year}"
    if not data.get("items"):
        raise RuntimeError("No announcements were extracted")
    for it in data["items"]:
        u = it.get("link_url", "")
        if "safelinks.protection.outlook.com" in u:
            it["link_url"] = urllib.parse.parse_qs(urllib.parse.urlparse(u).query).get("url", [""])[0]
        if not re.match(r"^https?://", it.get("link_url", ""), re.I):
            it["link_url"] = ""
            it["link_text"] = ""
    data["pdf_url"] = pdf_url
    data["generated_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    return data


def render(data):
    payload = json.dumps(data, ensure_ascii=False, indent=1)
    # Keep the JSON from ever closing the <script> tag.
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    html = TEMPLATE.read_text(encoding="utf-8")
    marker = "/*DATA*/null/*END*/"
    if marker not in html:
        raise RuntimeError("DATA marker missing from template.html")
    DOCS.mkdir(exist_ok=True)
    (DOCS / "index.html").write_text(html.replace(marker, payload), encoding="utf-8")
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", nargs="?", default="api", choices=["fetch", "publish", "render", "api"],
                    help="fetch: download the PDF to --out and stop. publish: validate --draft JSON and build "
                         "the page. render: rebuild index.html from docs/data.json. api: do everything with "
                         "the Claude API (needs ANTHROPIC_API_KEY).")
    ap.add_argument("--date", help="YYYY-MM-DD to publish instead of the automatic choice")
    ap.add_argument("--force", action="store_true", help="continue even if that date is already published")
    ap.add_argument("--out", default="announcements.pdf", help="fetch: where to save the PDF")
    ap.add_argument("--draft", default="draft.json", help="publish: JSON written by Claude (see SCHEMA)")
    args = ap.parse_args()

    now = dt.datetime.now(TZ)
    log(f"Vancouver time: {now:%a %Y-%m-%d %H:%M}")

    if args.mode == "render":
        render(json.loads(DATA_FILE.read_text(encoding="utf-8")))
        log("Re-rendered docs/index.html")
        return 0

    day = target_date(now, args.date)
    log(f"Target school day: {day:%A %Y-%m-%d}")

    if args.mode == "publish":
        draft = json.loads(Path(args.draft).read_text(encoding="utf-8"))
        meta = json.loads(Path(args.out + ".json").read_text(encoding="utf-8"))
        day = dt.date.fromisoformat(meta["date"])
        data = clean(draft, day, meta["url"])
        render(data)
        log(f"Published {len(data['items'])} announcements, {len(data['schedule'])} schedule rows for {day}.")
        return 0

    if DATA_FILE.exists() and not args.force:
        current = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if current.get("date") == day.isoformat():
            log("STATUS: already-published. Nothing to do.")
            return 0

    url, pdf = find_pdf(day)
    if not pdf and NET_ERRORS:
        log(f"STATUS: error. Could not download from the school website ({len(NET_ERRORS)} failed requests). "
            "The site may be busy or blocking the download; the next scheduled run will try again.")
        return 1
    if not pdf:
        log("STATUS: no-pdf. Nothing posted for that day yet (or no school). Leaving the page as is.")
        return 0

    if args.mode == "fetch":
        Path(args.out).write_bytes(pdf)
        Path(args.out + ".json").write_text(json.dumps({"date": day.isoformat(), "url": url}), encoding="utf-8")
        log(f"STATUS: fetched. Saved {args.out} ({len(pdf)} bytes) for {day}.")
        links = pdf_links(args.out)
        if links:
            log("Links behind 'click here' text in the PDF (use these, not wrapped Outlook links):")
            for u in links:
                log(f"  {u}")
        return 0

    data = clean(extract(pdf, day), day, url)
    render(data)
    log(f"Published {len(data['items'])} announcements, {len(data['schedule'])} schedule rows.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
