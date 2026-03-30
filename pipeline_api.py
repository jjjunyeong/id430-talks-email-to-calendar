#!/usr/bin/env python3
"""
HTTP API to run seminar_email_pipeline.py --json.

  export GEMINI_API_KEY=...
  pip install -r requirements.txt
  uvicorn pipeline_api:app --reload --port 8765

Run the pipeline once from a terminal if token_pipeline.json is missing
(Google OAuth opens a browser).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from googleapiclient.discovery import build
from pydantic import BaseModel

from research_keywords import load_keywords, save_keywords
from seminar_email_pipeline import (
    get_google_credentials,
    get_primary_calendar_highlight,
    list_recent_messages,
)

ROOT = Path(__file__).resolve().parent
PIPELINE = ROOT / "seminar_email_pipeline.py"


class RunBody(BaseModel):
    dry_run: bool = False
    max_emails: int = 10


class KeywordsBody(BaseModel):
    keywords: list[str]


app = FastAPI(title="Seminar pipeline API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/keywords")
def get_keywords() -> dict[str, list[str]]:
    return {"keywords": load_keywords()}


@app.put("/api/keywords")
def put_keywords(body: KeywordsBody) -> dict[str, list[str]]:
    save_keywords(body.keywords)
    return {"keywords": load_keywords()}


@app.get("/api/calendar-highlight")
def calendar_highlight() -> dict:
    """Next upcoming primary-calendar event, or null if nothing is scheduled ahead."""
    try:
        creds = get_google_credentials()
        calendar = build("calendar", "v3", credentials=creds)
        return get_primary_calendar_highlight(calendar)
    except Exception as e:
        return {"ok": False, "error": str(e), "event": None}


@app.get("/api/inbox-preview")
def inbox_preview(max_emails: int = 10) -> dict:
    """Lightweight Gmail metadata (subject, from) for the same messages the pipeline scans."""
    n = max(1, min(max_emails, 50))
    try:
        creds = get_google_credentials()
    except Exception as e:
        return {"ok": False, "error": str(e), "emails": []}

    gmail = build("gmail", "v1", credentials=creds)
    messages = list_recent_messages(gmail, n)
    emails: list[dict[str, str]] = []
    for m in messages:
        mid = m["id"]
        meta = (
            gmail.users()
            .messages()
            .get(
                userId="me",
                id=mid,
                format="metadata",
                metadataHeaders=["Subject", "From", "Date"],
            )
            .execute()
        )
        headers = {
            h["name"].lower(): h["value"]
            for h in meta.get("payload", {}).get("headers", [])
        }
        emails.append(
            {
                "id": mid,
                "subject": headers.get("subject") or "(No subject)",
                "from": headers.get("from") or "",
                "date": headers.get("date") or "",
            }
        )
    return {"ok": True, "emails": emails}


@app.post("/api/run-pipeline")
def run_pipeline(body: RunBody) -> dict:
    if not PIPELINE.is_file():
        return {"ok": False, "error": f"Missing {PIPELINE}"}

    n = max(1, min(body.max_emails, 50))
    cmd = [
        sys.executable,
        str(PIPELINE),
        "--json",
        "--max",
        str(n),
    ]
    if body.dry_run:
        cmd.append("--dry-run")

    proc = subprocess.run(
        cmd,
        cwd=str(ROOT),
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=900,
    )

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()

    if proc.returncode != 0:
        parsed = None
        if out.startswith("{"):
            try:
                parsed = json.loads(out)
            except json.JSONDecodeError:
                pass
        if parsed and isinstance(parsed, dict) and parsed.get("ok") is False:
            outd = dict(parsed)
            outd["stderr"] = err
            outd["returncode"] = proc.returncode
            return outd
        return {
            "ok": False,
            "error": err or out or f"exit {proc.returncode}",
            "stdout": out[:4000],
            "returncode": proc.returncode,
        }

    if not out.startswith("{"):
        return {
            "ok": False,
            "error": "Pipeline did not print JSON on stdout",
            "stdout": out[:4000],
            "stderr": err[:4000],
            "returncode": proc.returncode,
        }

    try:
        data = json.loads(out)
    except json.JSONDecodeError as e:
        return {
            "ok": False,
            "error": f"Invalid JSON: {e}",
            "stdout": out[:4000],
            "stderr": err[:4000],
        }

    if err:
        data["_stderr"] = err
    return data


@app.delete("/api/calendar-event")
def delete_calendar_event(event_id: str) -> dict:
    """Delete an event from the user’s primary Google Calendar (same account as the pipeline)."""
    eid = (event_id or "").strip()
    if not eid:
        return {"ok": False, "error": "Missing event_id query parameter"}
    try:
        creds = get_google_credentials()
        calendar = build("calendar", "v3", credentials=creds)
        calendar.events().delete(calendarId="primary", eventId=eid).execute()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}
