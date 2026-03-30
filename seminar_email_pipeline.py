#!/usr/bin/env python3
"""
Pipeline: fetch recent Gmail messages → word-match filter (seminar/colloquium cues) →
Gemini only on survivors (research relevance + structured fields) → create Google
Calendar events (skips duplicates on primary).

Requires:
  - credentials.json (OAuth desktop), Gmail API + Google Calendar API enabled
  - OAuth consent: test users + scopes for Gmail read + Calendar events
  - GEMINI_API_KEY

First run uses token_pipeline.json (combined scopes). Delete it if you change scopes.

Environment:
  GEMINI_API_KEY       — required (or default in gemini_client)
  research_keywords.json — editable list of research interests (see research_keywords.py)
  GMAIL_ACCOUNT        — optional expected inbox (warning only)
  DEFAULT_TZ           — default IANA timezone when model omits offset (default Asia/Seoul)
  GEMINI_MODEL         — default gemini-2.5-flash
  PIPELINE_DRY_RUN=1   — parse only; do not create calendar events
  PIPELINE_CAL_DAYS_PAST / PIPELINE_CAL_DAYS_FUTURE — prefetch window for duplicate
    check (default 120 / 540 days from now in UTC); widen if talks fall outside
  PIPELINE_EXTRA_SEMINAR_KEYWORDS — optional comma-separated substrings added to the
    default keyword pre-filter (colloquium, invited talk, seminar, 세미나) before Gemini
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import warnings

# google.api_core emits a noisy FutureWarning on Python 3.10 (EOL notice); not actionable for this script.
warnings.filterwarnings(
    "ignore",
    message="You are using a Python version",
    category=FutureWarning,
)
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from gemini_client import call_gemini
from research_keywords import load_keywords

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]

MAX_EMAILS = 10
OAUTH_LOCAL_PORT = int(os.environ.get("OAUTH_LOCAL_PORT", "8080"))
TARGET_EMAIL = os.environ.get("GMAIL_ACCOUNT", "")
DEFAULT_TZ_NAME = os.environ.get("DEFAULT_TZ", "Asia/Seoul")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
BODY_MAX_CHARS = 120_000

# Duplicate detection: same Gmail source id in description, or same title + start within this many seconds.
DUPLICATE_START_TOLERANCE_SEC = 120

# Single Calendar API prefetch: load events in [now - PAST, now + FUTURE] (UTC) once per run.
CAL_PREFETCH_DAYS_PAST = int(os.environ.get("PIPELINE_CAL_DAYS_PAST", "120"))
CAL_PREFETCH_DAYS_FUTURE = int(os.environ.get("PIPELINE_CAL_DAYS_FUTURE", "540"))

SCRIPT_DIR = Path(__file__).resolve().parent
CREDENTIALS_FILE = SCRIPT_DIR / "credentials.json"
TOKEN_FILE = SCRIPT_DIR / "token_pipeline.json"

# At least one must appear in subject+body (case-insensitive for Latin) before calling Gemini.
_DEFAULT_SEMINAR_KEYWORDS = (
    "colloquium",
    "invited talk",
    "seminar",
    "special lecture",
    "세미나",
    "강연"
)


def get_extraction_system_prompt() -> str:
    """Gemini instructions: research relevance + fields (keyword pre-filter already applied)."""
    keywords = load_keywords()
    kw_lines = "\n".join(f"  - {k}" for k in keywords) if keywords else "  (none — treat all academic talks as eligible)"
    return f"""You extract structured calendar information from an email.

Context: This message already passed an automatic keyword filter (e.g. contains terms like colloquium, invited talk, seminar, or 세미나 in the subject or body). Do NOT re-apply that same keyword check. Your job is to judge research-topic fit, rule out inappropriate invite types, and extract fields for a calendar event.

Return ONLY valid JSON (no markdown fences, no commentary) with exactly this shape:
{{
  "relevant": boolean,
  "title": null,
  "start_time": null,
  "end_time": null,
  "timezone": null,
  "location": null,
  "matched_keywords": null,
  "abstract": null,
  "speaker_name": null,
  "speaker_institution": null,
  "speaker_bio": null,
  "additional_notes": null
}}

Relevance rules (apply in order):
1) The message should still describe a schedulable academic talk, colloquium session, or similar presentation with a date/time (or enough to infer). Set "relevant" to false if, despite keyword overlap, the content is not actually about a specific session to attend (e.g. boilerplate-only, wrong hit on a common word), pure spam, or no inferrable schedule.
2) Exclusions (set "relevant" to false even if the topic matches the research keywords below): emails whose primary purpose is a call for participation, call for papers, submission deadline, peer review invitation, or organizing/program-committee announcement; generic workshop or conference announcements aimed at recruiting submissions or registrants without a clear invited talk or session you attend as audience at a stated time. Examples: "Call for participation" for a named workshop (e.g. ORIGen), special-issue CFPs, "submit your paper by …" — these are not calendar items for this task. If the email mixes a CFP with a separate invited talk that has its own time and speaker, you may set "relevant" to true only for that talk if it is clearly described as such.
3) Research-interest filter: set "relevant" to true ONLY if the talk topic substantially aligns with at least ONE of these interests (match broadly: synonyms, related subfields, and typical NLP/LLM education or cross-cultural angles count):
{kw_lines}
4) If the talk is clearly outside these areas (e.g. unrelated engineering, biology, pure finance with no LLM/NLP/education/social-good angle), set "relevant" to false.
5) If there is no reasonable connection to any listed interest, set "relevant" to false.

When "relevant" is false, set all other fields to null.

When "relevant" is true, fill fields as follows:
- "matched_keywords": JSON array of strings listing EVERY research-interest phrase from the numbered list above that genuinely applies to this talk. Use the exact wording from that list when possible (e.g. "LLM evaluation", "Natural Language Processing"). Include at least one. If a phrase is a close synonym, map it to the closest list item. This field is required when relevant is true.
- "title": talk title or event title if present.
- "start_time" / "end_time": ISO 8601 datetimes WITH timezone offset when possible (e.g. 2026-10-14T22:30:00+09:00). If the email states local time and timezone (or city/institution), encode that offset. If only duration is given, set end_time accordingly.
- "timezone": IANA name if you can infer it (e.g. Asia/Seoul, America/New_York); else null.
- "location": Zoom/Teams/Webex URL, meeting ID, or physical room/building/campus; null if unknown.
- "abstract": talk abstract if present.
- "speaker_name": speaker's full name as stated in the invite (e.g. a "Speaker:" line); null if unknown.
- "speaker_institution": university, department, lab, company, or host organization for this talk; null if unknown.
- "speaker_bio": longer speaker biography or intro paragraph if present (separate from name and institution).
- "additional_notes": host, website, dial-in, or anything else useful not covered above.

If times are ambiguous, make your best inference from the email date header and stated local time, and prefer the institution's likely timezone for that location."""


def strip_html(html: str) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", unescape(text)).strip()


def extract_email_plain_text(payload: dict | None, max_chars: int = BODY_MAX_CHARS) -> str:
    """Collect plain text from Gmail message payload (multipart + HTML fallback)."""
    chunks: list[str] = []

    def walk(part: dict | None) -> None:
        if not part:
            return
        mime = part.get("mimeType", "")
        body = part.get("body") or {}
        data = body.get("data")
        if data:
            raw = base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
            if mime == "text/plain":
                chunks.append(raw)
            elif mime == "text/html":
                chunks.append(strip_html(raw))
        for sub in part.get("parts", []) or []:
            walk(sub)

    walk(payload)
    text = "\n\n".join(c for c in chunks if c).strip()
    return text[:max_chars]


def _seminar_keyword_tokens() -> tuple[str, ...]:
    extra = os.environ.get("PIPELINE_EXTRA_SEMINAR_KEYWORDS", "").strip()
    if not extra:
        return _DEFAULT_SEMINAR_KEYWORDS
    parts = [p.strip() for p in extra.split(",") if p.strip()]
    return tuple(dict.fromkeys((*_DEFAULT_SEMINAR_KEYWORDS, *parts)))


def email_text_for_keyword_filter(full: dict[str, Any]) -> str:
    """Subject + body (+ snippet fallback) for substring matching."""
    payload = full.get("payload") or {}
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    subject = headers.get("subject", "") or ""
    body = extract_email_plain_text(payload)
    if not body:
        body = full.get("snippet", "") or ""
    return f"{subject}\n{body}"


def passes_seminar_keyword_filter(full: dict[str, Any]) -> bool:
    """
    True if subject or body contains any seminar/colloquium cue (cheap filter before Gemini).
    """
    text = email_text_for_keyword_filter(full)
    if not text.strip():
        return False
    lower = text.lower()
    for token in _seminar_keyword_tokens():
        if token == "세미나":
            if "세미나" in text:
                return True
        elif token == "강연":
            if "강연" in text:
                return True
        else:
            if token.lower() in lower:
                return True
    return False


def get_google_credentials() -> Credentials:
    creds: Credentials | None = None
    if TOKEN_FILE.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
        except ValueError as e:
            print(
                f"Replacing invalid {TOKEN_FILE.name} ({e}). "
                "You will sign in again in the browser.",
                file=sys.stderr,
            )
            TOKEN_FILE.unlink(missing_ok=True)
            creds = None
        else:
            if creds and not creds.refresh_token:
                print(
                    f"{TOKEN_FILE.name} has no refresh_token; removing it. "
                    "Sign in again to obtain a long-lived token.",
                    file=sys.stderr,
                )
                TOKEN_FILE.unlink(missing_ok=True)
                creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_FILE.exists():
                print(
                    "Missing credentials.json (OAuth desktop client).",
                    file=sys.stderr,
                )
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_FILE), SCOPES
            )
            # offline access + consent so Google returns a refresh_token (required to save credentials).
            creds = flow.run_local_server(
                port=OAUTH_LOCAL_PORT,
                access_type="offline",
                prompt="consent",
            )
        TOKEN_FILE.write_text(creds.to_json())
    return creds


def list_recent_messages(gmail, n: int) -> list[dict[str, Any]]:
    resp = (
        gmail.users().messages().list(userId="me", maxResults=n).execute()
    )
    return resp.get("messages", [])


def fetch_message_full(gmail, msg_id: str) -> dict[str, Any]:
    return (
        gmail.users()
        .messages()
        .get(userId="me", id=msg_id, format="full")
        .execute()
    )


def message_to_prompt(full: dict[str, Any]) -> str:
    payload = full.get("payload") or {}
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    subject = headers.get("subject", "")
    from_addr = headers.get("from", "")
    date_hdr = headers.get("date", "")
    body = extract_email_plain_text(payload)
    if not body:
        body = full.get("snippet", "") or ""

    return f"""Email headers:
Subject: {subject}
From: {from_addr}
Date: {date_hdr}

Body:
{body}
"""


def parse_json_from_gemini(text: str) -> Optional[dict[str, Any]]:
    """Parse JSON object from model output; handles optional ```json fences."""
    if not text or not text.strip():
        return None
    s = text.strip()
    fence = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", s, re.IGNORECASE)
    if fence:
        s = fence.group(1).strip()
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", s)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    if not isinstance(obj, dict):
        return None
    return obj


def zone_from_extraction(data: dict[str, Any], fallback: ZoneInfo) -> ZoneInfo:
    name = data.get("timezone")
    if isinstance(name, str) and name.strip():
        try:
            return ZoneInfo(name.strip())
        except Exception:
            pass
    return fallback


def parse_iso_datetime(
    s: Any, default_tz: ZoneInfo
) -> Optional[datetime]:
    if s is None or (isinstance(s, str) and not s.strip()):
        return None
    raw = str(s).strip()
    if raw.lower() in ("null", "none"):
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt


def gmail_source_line(gmail_message_id: str) -> str:
    return f"Source Gmail message id: {gmail_message_id}"


def _extract_matched_keywords(data: dict[str, Any]) -> list[str]:
    raw = data.get("matched_keywords")
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def _optional_str_field(data: dict[str, Any], key: str) -> Optional[str]:
    v = data.get(key)
    if isinstance(v, str) and v.strip():
        return v.strip()
    return None


def _speaker_header_line(data: dict[str, Any]) -> Optional[str]:
    """Short speaker + institution line for calendar description and API report."""
    name = _optional_str_field(data, "speaker_name")
    inst = _optional_str_field(data, "speaker_institution")
    if name and inst:
        return f"Speaker: {name} — {inst}"
    if name:
        return f"Speaker: {name}"
    if inst:
        return f"Institution: {inst}"
    return None


def build_calendar_description(
    data: dict[str, Any], gmail_message_id: str
) -> str:
    parts: list[str] = []
    speaker_line = _speaker_header_line(data)
    if speaker_line:
        parts.append(speaker_line)
    mk = _extract_matched_keywords(data)
    if mk:
        parts.append(
            "Matched research interests:\n" + "\n".join(f"• {k}" for k in mk)
        )
    ab = data.get("abstract")
    if isinstance(ab, str) and ab.strip():
        parts.append("Abstract:\n" + ab.strip())
    bio = data.get("speaker_bio")
    if isinstance(bio, str) and bio.strip():
        parts.append("Speaker bio:\n" + bio.strip())
    notes = data.get("additional_notes")
    if isinstance(notes, str) and notes.strip():
        parts.append("Notes:\n" + notes.strip())
    parts.append(gmail_source_line(gmail_message_id))
    return "\n\n---\n\n".join(parts)


def normalize_title(title: str) -> str:
    return " ".join(title.strip().lower().split())


def _event_start_datetime(ev: dict[str, Any]) -> Optional[datetime]:
    start = ev.get("start") or {}
    raw = start.get("dateTime")
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def list_events_in_window(
    calendar,
    window_start: datetime,
    window_end: datetime,
) -> list[dict[str, Any]]:
    """List events in [window_start, window_end] (paginated). One logical read."""
    items: list[dict[str, Any]] = []
    page_token: Optional[str] = None
    tmin = window_start.isoformat()
    tmax = window_end.isoformat()
    while True:
        req = (
            calendar.events()
            .list(
                calendarId="primary",
                timeMin=tmin,
                timeMax=tmax,
                singleEvents=True,
                orderBy="startTime",
                maxResults=250,
                pageToken=page_token,
            )
        )
        resp = req.execute()
        items.extend(resp.get("items", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return items


def parse_pipeline_calendar_description(desc: str) -> dict[str, Any]:
    """Extract speaker + matched keywords from a pipeline-built event description."""
    out: dict[str, Any] = {
        "speaker_name": None,
        "speaker_institution": None,
        "matched_keywords": [],
    }
    if not desc or not isinstance(desc, str):
        return out
    for block in desc.split("\n\n---\n\n"):
        block = block.strip()
        if not block:
            continue
        first_line, _, rest = block.partition("\n")
        first_line = first_line.strip()
        if first_line.startswith("Speaker: "):
            rest_line = first_line[len("Speaker: ") :].strip()
            if " — " in rest_line:
                a, b = rest_line.split(" — ", 1)
                out["speaker_name"] = a.strip()
                out["speaker_institution"] = b.strip()
            else:
                out["speaker_name"] = rest_line
        elif first_line.startswith("Institution: "):
            out["speaker_institution"] = first_line[len("Institution: ") :].strip()
        elif first_line.startswith("Matched research interests:"):
            body = rest if rest else ""
            for line in body.split("\n"):
                line = line.strip()
                if line.startswith("• "):
                    out["matched_keywords"].append(line[2:].strip())
                elif line.startswith("- "):
                    out["matched_keywords"].append(line[2:].strip())
    return out


def _highlight_event_start(ev: dict[str, Any]) -> Optional[datetime]:
    """Start time for ordering (supports timed and all-day events)."""
    start = ev.get("start") or {}
    raw = start.get("dateTime")
    if raw:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
    raw_date = start.get("date")
    if raw_date:
        try:
            d = datetime.strptime(raw_date, "%Y-%m-%d").date()
            return datetime.combine(d, datetime.min.time(), tzinfo=ZoneInfo("UTC"))
        except ValueError:
            return None
    return None


def _event_start_end_iso_for_highlight(ev: dict[str, Any]) -> tuple[str, str]:
    """ISO strings for API/UI (all-day gets a fixed-offset midday span for display)."""
    s = ev.get("start") or {}
    e = ev.get("end") or {}
    if s.get("dateTime"):
        st = s["dateTime"]
        if st.endswith("Z"):
            st = st[:-1] + "+00:00"
        et = e.get("dateTime") or s["dateTime"]
        if et.endswith("Z"):
            et = et[:-1] + "+00:00"
        return st, et
    if s.get("date"):
        d0 = s["date"]
        d1 = (e.get("date") or d0).strip()
        # Single-day–style display in KST
        return f"{d0}T12:00:00+09:00", f"{d1}T13:00:00+09:00"
    return "", ""


def select_highlight_calendar_event(
    events: list[dict[str, Any]], now: datetime
) -> Optional[dict[str, Any]]:
    """
    First upcoming event (start >= ``now``), or None if nothing is scheduled ahead.
    ``events`` must be sorted by start time ascending (as returned by Calendar API).
    """
    for ev in events:
        dt = _highlight_event_start(ev)
        if dt is not None and dt >= now:
            return ev
    return None


def get_primary_calendar_highlight(calendar) -> dict[str, Any]:
    """
    Next upcoming event on the primary calendar, or no event if nothing is ahead.
    """
    now = datetime.now(ZoneInfo("UTC"))
    window_start = now
    window_end = now + timedelta(days=400)
    events = list_events_in_window(calendar, window_start, window_end)
    chosen = select_highlight_calendar_event(events, now)
    if chosen is None:
        return {"ok": True, "event": None}
    desc = chosen.get("description") or ""
    parsed = parse_pipeline_calendar_description(desc)
    start_s, end_s = _event_start_end_iso_for_highlight(chosen)
    return {
        "ok": True,
        "event": {
            "title": (chosen.get("summary") or "").strip() or "Untitled talk",
            "start": start_s,
            "end": end_s,
            "htmlLink": chosen.get("htmlLink") or None,
            "speaker_name": parsed["speaker_name"],
            "speaker_institution": parsed["speaker_institution"],
            "matched_keywords": parsed["matched_keywords"],
        },
    }


def prefetch_primary_calendar_events(
    calendar,
) -> tuple[list[dict[str, Any]], datetime, datetime]:
    """
    Single prefetch of primary calendar for duplicate checks (minimize API calls).

    Returns (events, window_start_utc, window_end_utc).
    """
    now = datetime.now(ZoneInfo("UTC"))
    window_start = now - timedelta(days=CAL_PREFETCH_DAYS_PAST)
    window_end = now + timedelta(days=CAL_PREFETCH_DAYS_FUTURE)
    items = list_events_in_window(calendar, window_start, window_end)
    return items, window_start, window_end


def find_existing_duplicate_event(
    cached_events: list[dict[str, Any]],
    *,
    start: datetime,
    title: str,
    gmail_message_id: str,
) -> Optional[tuple[dict[str, Any], str]]:
    """
    Return (existing_event, reason) if primary calendar already has this invitation.

    Matches if:
      1) event description contains the same ``Source Gmail message id`` line, or
      2) same normalized title and start time within DUPLICATE_START_TOLERANCE_SEC.

    ``cached_events`` is updated in-memory when new events are inserted in the same run.
    """
    marker = gmail_source_line(gmail_message_id)

    for ev in cached_events:
        desc = ev.get("description") or ""
        if marker in desc:
            return (ev, "already linked to this Gmail message")

    norm = normalize_title(title) if title else ""
    start_utc = start.astimezone(ZoneInfo("UTC"))

    for ev in cached_events:
        ev_start = _event_start_datetime(ev)
        if ev_start is None:
            continue
        delta = abs((ev_start.astimezone(ZoneInfo("UTC")) - start_utc).total_seconds())
        if delta > DUPLICATE_START_TOLERANCE_SEC:
            continue
        summary = ev.get("summary") or ""
        if norm and normalize_title(summary) == norm:
            return (ev, "same title and start time")

    return None


def _iana_tz_name(tz: ZoneInfo) -> str:
    return getattr(tz, "key", None) or str(tz)


def create_calendar_event(
    calendar,
    data: dict[str, Any],
    start: datetime,
    end: datetime,
    tz: ZoneInfo,
    gmail_message_id: str,
) -> dict[str, Any]:
    title = data.get("title") or "Seminar / talk"
    if not isinstance(title, str):
        title = "Seminar / talk"
    loc = data.get("location")
    location = loc.strip() if isinstance(loc, str) and loc.strip() else None
    tz_name = _iana_tz_name(tz)

    body = {
        "summary": title.strip()[:1024],
        "description": build_calendar_description(data, gmail_message_id),
        "start": {
            "dateTime": start.isoformat(),
            "timeZone": tz_name,
        },
        "end": {
            "dateTime": end.isoformat(),
            "timeZone": tz_name,
        },
    }
    if location:
        body["location"] = location[:1024]

    return (
        calendar.events().insert(calendarId="primary", body=body).execute()
    )


def process_one_email(
    gmail,
    calendar,
    full: dict[str, Any],
    *,
    calendar_events: list[dict[str, Any]],
    prefetch_start: datetime,
    prefetch_end: datetime,
    dry_run: bool,
    model: str,
    report: Optional[dict[str, Any]] = None,
    log: Any = print,
) -> None:
    mid = full.get("id", "?")
    if not passes_seminar_keyword_filter(full):
        log(
            f"  [{mid}] Skipped (no seminar/colloquium keyword in subject or body)."
        )
        if report is not None:
            report["skipped"].append(
                {"messageId": mid, "reason": "keyword_filter"}
            )
        return

    prompt = get_extraction_system_prompt() + "\n\n" + message_to_prompt(full)
    try:
        raw = call_gemini(prompt, model)
    except ValueError as e:
        err_msg = f"Gemini error: {e}"
        log(f"  [{mid}] {err_msg}")
        if report is not None:
            report["errors"].append(
                {"messageId": mid, "stage": "gemini", "message": err_msg}
            )
        return
    except Exception as e:
        err_msg = f"Gemini failed: {e}"
        log(f"  [{mid}] {err_msg}")
        if report is not None:
            report["errors"].append(
                {"messageId": mid, "stage": "gemini", "message": str(e)}
            )
        return

    data = parse_json_from_gemini(raw)
    if data is None:
        log(f"  [{mid}] Could not parse JSON from model.")
        log(f"  Raw (truncated): {raw[:500]}...")
        if report is not None:
            report["errors"].append(
                {
                    "messageId": mid,
                    "stage": "parse",
                    "message": "Could not parse JSON from model",
                }
            )
        return

    relevant = data.get("relevant")
    if relevant is not True:
        log(f"  [{mid}] Skipped (Gemini: not relevant to your topics or rules).")
        if report is not None:
            report["skipped"].append(
                {"messageId": mid, "reason": "not_relevant"}
            )
        return

    default_tz = ZoneInfo(DEFAULT_TZ_NAME)
    tz = zone_from_extraction(data, default_tz)

    start = parse_iso_datetime(data.get("start_time"), tz)
    if start is None:
        log(
            f"  [{mid}] Relevant but no parseable start_time; skip calendar.",
        )
        if report is not None:
            report["skipped"].append(
                {"messageId": mid, "reason": "no_parseable_start_time"}
            )
        return

    end = parse_iso_datetime(data.get("end_time"), tz)
    if end is None:
        end = start + timedelta(hours=1)

    if end <= start:
        end = start + timedelta(hours=1)

    title = data.get("title") or "Seminar"
    summary_for_match = data.get("title") or "Seminar / talk"
    if not isinstance(summary_for_match, str):
        summary_for_match = "Seminar / talk"

    log(f"  [{mid}] Relevant: {str(title)[:80]}...")
    log(f"       {start.isoformat()} → {end.isoformat()}")

    if start < prefetch_start or start > prefetch_end:
        log(
            f"       Warning: start time outside prefetch window "
            f"({prefetch_start.date()}–{prefetch_end.date()} UTC); "
            "duplicate detection may miss existing events. "
            "Increase PIPELINE_CAL_DAYS_PAST / PIPELINE_CAL_DAYS_FUTURE.",
        )

    dup = find_existing_duplicate_event(
        calendar_events,
        start=start,
        title=summary_for_match,
        gmail_message_id=mid,
    )
    if dup:
        ev, reason = dup
        elink = ev.get("htmlLink", "")
        log(f"       Skipped — {reason}.")
        if elink:
            log(f"       Existing event: {elink}")
        if report is not None:
            report["skipped"].append(
                {
                    "messageId": mid,
                    "reason": "duplicate",
                    "detail": reason,
                    "existingHtmlLink": elink or None,
                }
            )
        return

    if dry_run:
        log("       (dry run — no calendar event created)")
        if report is not None:
            report["skipped"].append(
                {
                    "messageId": mid,
                    "reason": "dry_run",
                    "title": str(title)[:1024],
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "matched_keywords": _extract_matched_keywords(data),
                    "speaker_name": _optional_str_field(data, "speaker_name"),
                    "speaker_institution": _optional_str_field(
                        data, "speaker_institution"
                    ),
                }
            )
        return

    try:
        created = create_calendar_event(
            calendar, data, start, end, tz, mid
        )
        calendar_events.append(created)
        link = created.get("htmlLink", "")
        log(f"       Calendar: {link}")
        if report is not None:
            report["added"].append(
                {
                    "messageId": mid,
                    "eventId": created.get("id"),
                    "title": created.get("summary", str(title)),
                    "htmlLink": link or None,
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "matched_keywords": _extract_matched_keywords(data),
                    "speaker_name": _optional_str_field(data, "speaker_name"),
                    "speaker_institution": _optional_str_field(
                        data, "speaker_institution"
                    ),
                }
            )
    except Exception as e:
        log(f"  [{mid}] Calendar API error: {e}")
        if report is not None:
            report["errors"].append(
                {"messageId": mid, "stage": "calendar", "message": str(e)}
            )


def main() -> None:
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

    ap = argparse.ArgumentParser(
        description="Gmail → Gemini → Google Calendar pipeline for seminar emails."
    )
    ap.add_argument(
        "--max",
        type=int,
        default=MAX_EMAILS,
        help=f"Number of recent messages (default {MAX_EMAILS}).",
    )
    ap.add_argument(
        "--model",
        default=GEMINI_MODEL,
        help="Gemini model id.",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Extract with Gemini but do not create calendar events.",
    )
    ap.add_argument(
        "--json",
        action="store_true",
        help="Print a single JSON object to stdout (progress on stderr). For API/UI use.",
    )
    args = ap.parse_args()

    dry_run = args.dry_run or os.environ.get("PIPELINE_DRY_RUN", "").lower() in (
        "1",
        "true",
        "yes",
    )
    json_mode = args.json

    if not os.environ.get("GEMINI_API_KEY"):
        msg = "Set GEMINI_API_KEY in the environment."
        if json_mode:
            print(
                json.dumps({"ok": False, "error": msg}),
                file=sys.stdout,
            )
        else:
            print(msg, file=sys.stderr)
        sys.exit(1)

    creds = get_google_credentials()
    gmail = build("gmail", "v1", credentials=creds)
    calendar = build("calendar", "v3", credentials=creds)

    profile = gmail.users().getProfile(userId="me").execute()
    address = profile.get("emailAddress", "")
    if TARGET_EMAIL and address.lower() != TARGET_EMAIL.lower():
        print(
            f"Warning: signed in as {address}, GMAIL_ACCOUNT expects {TARGET_EMAIL}.",
            file=sys.stderr,
        )

    n_fetch = max(1, min(args.max, 50))
    messages = list_recent_messages(gmail, n_fetch)
    if not messages:
        if json_mode:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "added": [],
                        "skipped": [],
                        "errors": [],
                        "meta": {
                            "note": "no_messages",
                            "dry_run": dry_run,
                            "emails_fetched": 0,
                        },
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print("No messages.")
        return

    cal_events, prefetch_start, prefetch_end = prefetch_primary_calendar_events(calendar)
    report: Optional[dict[str, Any]] = None
    if json_mode:
        report = {
            "ok": True,
            "added": [],
            "skipped": [],
            "errors": [],
            "meta": {
                "dry_run": dry_run,
                "emails_fetched": len(messages),
                "calendar_prefetch_count": len(cal_events),
                "prefetch_range_utc": [
                    prefetch_start.isoformat(),
                    prefetch_end.isoformat(),
                ],
                "research_keywords": load_keywords(),
            },
        }

    def log(msg: str) -> None:
        print(msg, file=sys.stderr if json_mode else sys.stdout)

    log(
        f"Loaded {len(cal_events)} calendar event(s) from primary "
        f"({prefetch_start.date()} → {prefetch_end.date()} UTC, one API read).\n"
    )
    log(
        f"Processing {len(messages)} recent message(s) (dry_run={dry_run}). "
        "Duplicates are checked against the in-memory list (updated after each insert).\n"
    )

    for m in messages:
        mid = m["id"]
        full = fetch_message_full(gmail, mid)
        process_one_email(
            gmail,
            calendar,
            full,
            calendar_events=cal_events,
            prefetch_start=prefetch_start,
            prefetch_end=prefetch_end,
            dry_run=dry_run,
            model=args.model,
            report=report,
            log=log,
        )

    if json_mode and report is not None:
        print(json.dumps(report, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
