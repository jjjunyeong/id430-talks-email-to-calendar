#!/usr/bin/env python3
"""
Delete Google Calendar events from the primary calendar.

By default, only removes events created by seminar_email_pipeline.py (description
contains "Source Gmail message id:"). Use --all-in-range with --yes to delete
every event in the time window (dangerous).

Uses token_pipeline.json and credentials.json (same OAuth setup as the pipeline).

Calendar "cache" in this project: ``seminar_email_pipeline.py`` keeps prefetched
events **in memory only** for a single run — nothing is written to disk for that.
There is no stale local copy of Google Calendar to clear. This script still removes
any optional ``LOCAL_CALENDAR_CACHE_FILES`` below if they exist (e.g. from a future
version), so running with ``--execute`` cleans those too.

  python delete_calendar_events.py              # dry-run: list what would be deleted
  python delete_calendar_events.py --execute      # actually delete (pipeline events only)
  python delete_calendar_events.py --all-in-range --yes --execute  # delete ALL in range
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# Same scopes as seminar_email_pipeline.py so token_pipeline.json works.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]

OAUTH_LOCAL_PORT = int(os.environ.get("OAUTH_LOCAL_PORT", "8080"))

SCRIPT_DIR = Path(__file__).resolve().parent
CREDENTIALS_FILE = SCRIPT_DIR / "credentials.json"
TOKEN_FILE = SCRIPT_DIR / "token_pipeline.json"

PIPELINE_MARKER = "Source Gmail message id:"

# Not used by the current pipeline; deleted on --execute if present (future-proof).
LOCAL_CALENDAR_CACHE_FILES = [
    SCRIPT_DIR / ".calendar_prefetch_cache.json",
]


def remove_local_calendar_cache_files() -> list[Path]:
    """Remove optional on-disk calendar cache files; return paths that were deleted."""
    removed: list[Path] = []
    for path in LOCAL_CALENDAR_CACHE_FILES:
        try:
            if path.is_file():
                path.unlink()
                removed.append(path)
        except OSError as e:
            print(f"Could not remove {path}: {e}", file=sys.stderr)
    return removed


def get_credentials() -> Credentials:
    creds: Credentials | None = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_FILE.exists():
                print(
                    "Missing credentials.json next to this script.",
                    file=sys.stderr,
                )
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_FILE), SCOPES
            )
            creds = flow.run_local_server(port=OAUTH_LOCAL_PORT)
        TOKEN_FILE.write_text(creds.to_json())
    return creds


def list_events_in_range(
    calendar,
    time_min: datetime,
    time_max: datetime,
) -> list[dict]:
    items: list[dict] = []
    page_token = None
    tmin = time_min.isoformat()
    tmax = time_max.isoformat()
    while True:
        resp = (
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
            .execute()
        )
        items.extend(resp.get("items", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return items


def should_delete(ev: dict, *, only_pipeline: bool) -> bool:
    if not only_pipeline:
        return True
    desc = ev.get("description") or ""
    return PIPELINE_MARKER in desc


def main() -> None:
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

    ap = argparse.ArgumentParser(
        description="Delete calendar events (default: pipeline-created only)."
    )
    ap.add_argument(
        "--execute",
        action="store_true",
        help="Perform deletion (default is dry-run: list only).",
    )
    ap.add_argument(
        "--all-in-range",
        action="store_true",
        help=f"Delete every event in the time window, not only {PIPELINE_MARKER!r} events.",
    )
    ap.add_argument(
        "--yes",
        action="store_true",
        help="Required with --all-in-range to confirm you understand the risk.",
    )
    ap.add_argument(
        "--days-past",
        type=int,
        default=730,
        help="Days before now to include (default 730).",
    )
    ap.add_argument(
        "--days-future",
        type=int,
        default=730,
        help="Days after now to include (default 730).",
    )
    args = ap.parse_args()

    if args.all_in_range and not args.yes:
        print(
            "Refusing: --all-in-range requires --yes (this deletes all events in the window).",
            file=sys.stderr,
        )
        sys.exit(1)

    only_pipeline = not args.all_in_range
    now = datetime.now(ZoneInfo("UTC"))
    tmin = now - timedelta(days=max(0, args.days_past))
    tmax = now + timedelta(days=max(0, args.days_future))

    creds = get_credentials()
    calendar = build("calendar", "v3", credentials=creds)

    events = list_events_in_range(calendar, tmin, tmax)
    targets = [ev for ev in events if should_delete(ev, only_pipeline=only_pipeline)]

    mode = "pipeline-tagged only" if only_pipeline else "ALL in range"
    print(
        f"Window: {tmin.date()} → {tmax.date()} UTC | "
        f"events in range: {len(events)} | "
        f"to delete ({mode}): {len(targets)}"
    )

    for ev in targets:
        st = ev.get("start", {})
        start = st.get("dateTime") or st.get("date") or "?"
        summary = ev.get("summary", "(no title)")
        print(f"  - {start} | {summary}")
        print(f"    id={ev.get('id')}")

    if not args.execute:
        print("\nDry run. Pass --execute to delete.")
        print(
            "(The pipeline does not save prefetched calendar events to disk; "
            "there is no calendar cache file to clear unless one is listed in "
            "LOCAL_CALENDAR_CACHE_FILES.)"
        )
        return

    deleted = 0
    for ev in targets:
        eid = ev.get("id")
        if not eid:
            continue
        try:
            calendar.events().delete(calendarId="primary", eventId=eid).execute()
            deleted += 1
        except Exception as e:
            print(f"Failed to delete {eid}: {e}", file=sys.stderr)

    print(f"\nDeleted {deleted} event(s).")

    removed = remove_local_calendar_cache_files()
    if removed:
        print("Removed local cache file(s):")
        for p in removed:
            print(f"  {p}")
    else:
        print(
            "No local calendar cache files to remove "
            "(pipeline prefetch is in-memory only; see module docstring)."
        )


if __name__ == "__main__":
    main()
