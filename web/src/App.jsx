import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

/** Shorter display for From: header (name before <email>). */
function shortFrom(raw) {
  if (!raw) return "";
  const angle = raw.indexOf("<");
  let s = angle > 0 ? raw.slice(0, angle).trim() : raw;
  s = s.replace(/^["']|["']$/g, "").trim();
  return s.length > 52 ? `${s.slice(0, 50)}…` : s;
}

const KST_TZ = "Asia/Seoul";

/** Human-readable range in Korea Standard Time for calendar cards. */
function formatEventRangeKST(isoStart, isoEnd) {
  try {
    const s = new Date(isoStart);
    const e = new Date(isoEnd);
    if (Number.isNaN(s.getTime()) || Number.isNaN(e.getTime())) {
      return `${isoStart} → ${isoEnd}`;
    }
    const dateFmt = new Intl.DateTimeFormat("en-US", {
      timeZone: KST_TZ,
      weekday: "short",
      year: "numeric",
      month: "short",
      day: "numeric",
    });
    const timeFmt = new Intl.DateTimeFormat("en-US", {
      timeZone: KST_TZ,
      hour: "numeric",
      minute: "2-digit",
      hour12: true,
    });
    const d1 = dateFmt.format(s);
    const d2 = dateFmt.format(e);
    const t1 = timeFmt.format(s);
    const t2 = timeFmt.format(e);
    if (d1 === d2) {
      return `${d1} · ${t1} – ${t2} (KST)`;
    }
    return `${d1} ${t1} – ${d2} ${t2} (KST)`;
  } catch {
    return `${isoStart} → ${isoEnd}`;
  }
}

/** Shared body: speaker, institution, matched keywords (same as pipeline result cards). */
function EventCardDetails({ ev }) {
  return (
    <div className="event-card-details">
      <p className="card-field">
        <span className="card-field-label">Speaker name</span>
        {": "}
        <span className="card-field-value">
          {(typeof ev.speaker_name === "string" && ev.speaker_name.trim()) || "—"}
        </span>
      </p>
      <p className="card-field">
        <span className="card-field-label">Institution</span>
        {": "}
        <span className="card-field-value">
          {(typeof ev.speaker_institution === "string" &&
            ev.speaker_institution.trim()) ||
            "—"}
        </span>
      </p>
      <p className="card-field card-field--interests">
        <span className="card-field-label">Related keywords</span>
        {": "}
        <span className="card-field-value">
          {Array.isArray(ev.matched_keywords) && ev.matched_keywords.length > 0
            ? ev.matched_keywords.join(" · ")
            : "—"}
        </span>
      </p>
    </div>
  );
}

export default function App() {
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [dryRun, setDryRun] = useState(false);
  /** How many recent Gmail messages to preview and send through the pipeline (API allows 1–50). */
  const [maxEmailsInput, setMaxEmailsInput] = useState("10");
  /** Messages we’re scanning (same order as the pipeline). */
  const [inboxEmails, setInboxEmails] = useState(null);
  /** fetching = loading list; analyzing = Gemini + calendar pipeline. */
  const [scanPhase, setScanPhase] = useState(null);
  /** Which email is shown in the spotlight during analysis (0-based). */
  const [spotlightIndex, setSpotlightIndex] = useState(0);
  /** Opacity transition between cards (fade out → next → fade in). */
  const [spotlightFade, setSpotlightFade] = useState(true);
  /** After all preview messages have been shown, same panel shows calendar step. */
  const [spotlightAddingCalendar, setSpotlightAddingCalendar] = useState(false);
  const spotlightTimerRef = useRef(null);
  const spotlightFadeTimeoutRef = useRef(null);
  const spotlightIndexRef = useRef(0);

  const [keywords, setKeywords] = useState([]);
  const [newKeyword, setNewKeyword] = useState("");
  const [kwLoading, setKwLoading] = useState(true);
  const [kwSaved, setKwSaved] = useState(false);

  const [calendarHighlight, setCalendarHighlight] = useState(null);
  const [calendarHighlightLoading, setCalendarHighlightLoading] = useState(true);
  const [calendarHighlightError, setCalendarHighlightError] = useState(null);

  /** Calendar event ids removed via X (still in `result.added` until next run). */
  const [removedEventIds, setRemovedEventIds] = useState([]);
  const [deletingEventId, setDeletingEventId] = useState(null);
  const [calendarEventDeleteError, setCalendarEventDeleteError] = useState(null);

  const loadCalendarHighlight = useCallback(async () => {
    setCalendarHighlightLoading(true);
    setCalendarHighlightError(null);
    try {
      const res = await fetch("/api/calendar-highlight");
      const data = await res.json();
      if (data.ok === false) {
        setCalendarHighlight(null);
        setCalendarHighlightError(data.error || "Could not load calendar");
        return;
      }
      setCalendarHighlight(data.event ?? null);
    } catch (e) {
      setCalendarHighlight(null);
      setCalendarHighlightError(String(e));
    } finally {
      setCalendarHighlightLoading(false);
    }
  }, []);

  const loadKeywords = useCallback(async () => {
    setKwLoading(true);
    try {
      const res = await fetch("/api/keywords");
      const data = await res.json();
      if (Array.isArray(data.keywords)) {
        setKeywords(data.keywords);
      }
    } catch {
      setKeywords([]);
    } finally {
      setKwLoading(false);
    }
  }, []);

  useEffect(() => {
    loadKeywords();
  }, [loadKeywords]);

  useEffect(() => {
    loadCalendarHighlight();
  }, [loadCalendarHighlight]);

  const deleteCalendarEvent = useCallback(async (ev) => {
    if (!ev?.eventId) return;
    setCalendarEventDeleteError(null);
    setDeletingEventId(ev.eventId);
    try {
      const params = new URLSearchParams({ event_id: ev.eventId });
      const res = await fetch(`/api/calendar-event?${params}`, {
        method: "DELETE",
      });
      const data = await res.json();
      if (!data.ok) {
        setCalendarEventDeleteError(data.error || "Could not delete event");
        return;
      }
      setRemovedEventIds((prev) =>
        prev.includes(ev.eventId) ? prev : [...prev, ev.eventId],
      );
      loadCalendarHighlight();
    } catch (e) {
      setCalendarEventDeleteError(String(e));
    } finally {
      setDeletingEventId(null);
    }
  }, [loadCalendarHighlight]);

  async function saveKeywords(next) {
    setKwSaved(false);
    const res = await fetch("/api/keywords", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keywords: next }),
    });
    const data = await res.json();
    if (Array.isArray(data.keywords)) {
      setKeywords(data.keywords);
      setKwSaved(true);
      setTimeout(() => setKwSaved(false), 2000);
    }
  }

  function removeKeyword(i) {
    const next = keywords.filter((_, j) => j !== i);
    setKeywords(next);
    saveKeywords(next);
  }

  function addKeyword() {
    const t = newKeyword.trim();
    if (!t || keywords.includes(t)) return;
    const next = [...keywords, t];
    setKeywords(next);
    setNewKeyword("");
    saveKeywords(next);
  }

  async function run() {
    const parsed = parseInt(maxEmailsInput, 10);
    const n = Math.min(
      50,
      Math.max(1, Number.isNaN(parsed) ? 10 : parsed),
    );
    setLoading(true);
    setResult(null);
    setRemovedEventIds([]);
    setCalendarEventDeleteError(null);
    setInboxEmails(null);
    setSpotlightIndex(0);
    spotlightIndexRef.current = 0;
    setSpotlightFade(true);
    setSpotlightAddingCalendar(false);
    setScanPhase("fetching");
    try {
      try {
        const prevRes = await fetch(
          `/api/inbox-preview?max_emails=${encodeURIComponent(n)}`,
        );
        const prevData = await prevRes.json();
        if (Array.isArray(prevData.emails) && prevData.emails.length > 0) {
          setInboxEmails(prevData.emails);
        } else {
          setInboxEmails([]);
        }
      } catch {
        setInboxEmails([]);
      }

      setScanPhase("analyzing");
      const res = await fetch("/api/run-pipeline", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dry_run: dryRun, max_emails: n }),
      });
      const data = await res.json();
      setResult(data);
    } catch (e) {
      setResult({ ok: false, error: String(e) });
    } finally {
      setLoading(false);
      setScanPhase(null);
    }
    loadCalendarHighlight();
  }

  /** Cycle spotlight card while Gemini pipeline runs (simulated pacing). */
  useEffect(() => {
    if (spotlightTimerRef.current) {
      clearInterval(spotlightTimerRef.current);
      spotlightTimerRef.current = null;
    }
    if (spotlightFadeTimeoutRef.current) {
      clearTimeout(spotlightFadeTimeoutRef.current);
      spotlightFadeTimeoutRef.current = null;
    }
    if (scanPhase !== "analyzing" || !inboxEmails?.length) {
      return;
    }
    setSpotlightAddingCalendar(false);
    setSpotlightIndex(0);
    setSpotlightFade(true);
    spotlightIndexRef.current = 0;
    const n = inboxEmails.length;
    // Slower pacing: ~4.5–9s per card (was ~1.7–3.4s), scaled by inbox size.
    const intervalMs = Math.min(9000, Math.max(4500, 30000 / Math.max(n, 1)));
    const fadeMs = 380;
    spotlightTimerRef.current = window.setInterval(() => {
      const prev = spotlightIndexRef.current;
      if (prev >= n - 1) {
        if (spotlightTimerRef.current) {
          clearInterval(spotlightTimerRef.current);
          spotlightTimerRef.current = null;
        }
        setSpotlightAddingCalendar(true);
        return;
      }
      setSpotlightFade(false);
      spotlightFadeTimeoutRef.current = window.setTimeout(() => {
        spotlightFadeTimeoutRef.current = null;
        const next = prev + 1;
        spotlightIndexRef.current = next;
        setSpotlightIndex(next);
        setSpotlightFade(true);
      }, fadeMs);
    }, intervalMs);
    return () => {
      if (spotlightTimerRef.current) {
        clearInterval(spotlightTimerRef.current);
        spotlightTimerRef.current = null;
      }
      if (spotlightFadeTimeoutRef.current) {
        clearTimeout(spotlightFadeTimeoutRef.current);
        spotlightFadeTimeoutRef.current = null;
      }
    };
  }, [scanPhase, inboxEmails]);

  const spotlightEmail =
    scanPhase === "analyzing" &&
    inboxEmails &&
    inboxEmails.length > 0 &&
    !spotlightAddingCalendar
      ? inboxEmails[Math.min(spotlightIndex, inboxEmails.length - 1)]
      : null;

  const added = result?.added;
  const visibleAdded = useMemo(() => {
    if (!Array.isArray(added)) return [];
    return added.filter(
      (ev) => !ev.eventId || !removedEventIds.includes(ev.eventId),
    );
  }, [added, removedEventIds]);
  const showError =
    result &&
    result.ok === false &&
    result.error &&
    !Array.isArray(result.added);

  return (
    <div className="app-shell">
      <header className="hero">
        <span className="hero-badge">From email to your calendar</span>
        <h1>Don’t miss the talks that matter to you</h1>
        <p className="lead">
          We scan your recent mail for seminar and colloquium invites, keep the
          ones that match <strong>topics you choose below</strong>, and can add
          them straight to Google Calendar—so you spend less time sorting
          invites and more time going to the right events.
        </p>
      </header>

      <section className="panel recent-talk" aria-labelledby="recent-talk-heading">
        <div className="panel-header">
          <div className="panel-icon" aria-hidden="true">
            ◆
          </div>
          <div>
            <h2 className="panel-title" id="recent-talk-heading">
              Next talk on your calendar
            </h2>
            <p className="panel-desc">
              The next upcoming talk on your Google Calendar.
            </p>
          </div>
        </div>
        {calendarHighlightLoading && (
          <p className="recent-talk-status muted">Loading your calendar…</p>
        )}
        {!calendarHighlightLoading && calendarHighlightError && (
          <p className="recent-talk-status err-inline" role="status">
            {calendarHighlightError}
          </p>
        )}
        {!calendarHighlightLoading &&
          !calendarHighlightError &&
          !calendarHighlight && (
            <p className="recent-talk-empty muted">Nothing scheduled ahead.</p>
          )}
        {!calendarHighlightLoading && !calendarHighlightError && calendarHighlight && (
          <div className="event-card recent-talk-card">
            <p className="title">
              {calendarHighlight.title || "Untitled talk"}
            </p>
            <p className="time">
              {formatEventRangeKST(
                calendarHighlight.start,
                calendarHighlight.end,
              )}
            </p>
            <EventCardDetails ev={calendarHighlight} />
            {calendarHighlight.htmlLink && (
              <a
                href={calendarHighlight.htmlLink}
                target="_blank"
                rel="noreferrer"
              >
                Open in Google Calendar
              </a>
            )}
          </div>
        )}
      </section>

      <section className="panel keywords" aria-labelledby="kw-heading">
        <div className="panel-header">
          <div className="panel-icon" aria-hidden="true">
            ✓
          </div>
          <div>
            <h2 className="panel-title" id="kw-heading">
              Which topics do you want to hear about?
            </h2>
            <p className="panel-desc">
              You’ll only see invites that fit at least one of these phrases
              (think of them as your research interests). Change the list anytime—
              we save it for the next run.
            </p>
          </div>
        </div>

        {kwLoading ? (
          <p className="loading-dots">Loading your topics…</p>
        ) : (
          <>
            <div className="kw-list">
              {keywords.map((k, i) => (
                <span key={`${k}-${i}`} className="kw-chip">
                  <span>{k}</span>
                  <button
                    type="button"
                    className="del"
                    title="Remove"
                    onClick={() => removeKeyword(i)}
                  >
                    ×
                  </button>
                </span>
              ))}
              {keywords.length === 0 && (
                <span className="muted">
                  Add a few phrases you care about to get started.
                </span>
              )}
            </div>
            <div className="kw-add">
              <input
                type="text"
                value={newKeyword}
                onChange={(e) => setNewKeyword(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && addKeyword()}
                placeholder="e.g. LLM evaluation, NLP for education…"
              />
              <button type="button" className="btn-secondary" onClick={addKeyword}>
                Add
              </button>
            </div>
            {kwSaved && <p className="kw-saved">Saved — we’ll use this list next time</p>}
          </>
        )}
      </section>

      <div className="actions">
        <button
          type="button"
          className="btn-primary"
          disabled={loading}
          onClick={run}
        >
          {loading
            ? scanPhase === "fetching"
              ? "Opening your inbox…"
              : spotlightAddingCalendar
                ? dryRun
                  ? "Finishing preview…"
                  : "Adding to your calendar…"
                : "Working through your messages…"
            : "Find talks & update my calendar"}
        </button>
        <div className="check-group">
          <div className="max-emails-field">
            <label htmlFor="max-emails">Recent messages to look through</label>
            <input
              id="max-emails"
              type="number"
              min={1}
              max={50}
              value={maxEmailsInput}
              disabled={loading}
              onChange={(e) => setMaxEmailsInput(e.target.value)}
              onBlur={() => {
                const v = parseInt(maxEmailsInput, 10);
                if (Number.isNaN(v) || v < 1) {
                  setMaxEmailsInput("10");
                } else {
                  setMaxEmailsInput(String(Math.min(50, v)));
                }
              }}
            />
          </div>
          <label>
            <input
              type="checkbox"
              checked={dryRun}
              onChange={(e) => setDryRun(e.target.checked)}
            />
            Preview only — don’t add anything to my calendar yet
          </label>
        </div>
      </div>

      {(loading ||
        (inboxEmails && inboxEmails.length > 0) ||
        (result && inboxEmails?.length)) && (
        <section className="inbox-feed" aria-live="polite">
          {loading && scanPhase === "fetching" && !inboxEmails && (
            <div className="inbox-feed-loading">
              <span className="inbox-shimmer" />
              <p>Pulling up your latest messages…</p>
            </div>
          )}

          {scanPhase === "analyzing" &&
            inboxEmails &&
            inboxEmails.length > 0 &&
            spotlightAddingCalendar && (
              <div className="inbox-spotlight">
                <div className="inbox-feed-header">
                  <h3 className="inbox-feed-title">
                    {dryRun ? "Finishing your preview" : "Adding to your calendar"}
                  </h3>
                  <p className="inbox-feed-sub">
                    {dryRun
                      ? "We’re wrapping up the scan — nothing is written to your calendar yet."
                      : "We’re creating events for the talks that matched your topics."}
                  </p>
                </div>
                <div className="inbox-spotlight-stage">
                  <div className="inbox-feed-loading inbox-feed-loading--spotlight">
                    <span className="inbox-shimmer" />
                    <p>
                      {dryRun
                        ? "Finishing your preview…"
                        : "Adding to your calendar…"}
                    </p>
                  </div>
                </div>
              </div>
            )}

          {spotlightEmail && (
            <div className="inbox-spotlight">
              <div className="inbox-feed-header">
                <h3 className="inbox-feed-title">Checking this message now</h3>
                <p className="inbox-feed-sub">
                  We read each email in order, match it to your topics, and check if it’s a talk worth adding.
                </p>
              </div>
              <div className="inbox-spotlight-stage">
                <div
                  className={
                    "inbox-spotlight-card" +
                    (spotlightFade ? " inbox-spotlight-card--visible" : "")
                  }
                >
                  <p className="inbox-spotlight-subject">{spotlightEmail.subject}</p>
                  {(spotlightEmail.from || spotlightEmail.date) && (
                    <p className="inbox-spotlight-meta">
                      {shortFrom(spotlightEmail.from)}
                      {spotlightEmail.date ? ` · ${spotlightEmail.date}` : ""}
                    </p>
                  )}
                  <div className="inbox-spotlight-glow" aria-hidden="true" />
                </div>
              </div>
              <p className="inbox-spotlight-progress">
                Message{" "}
                {Math.min(spotlightIndex, inboxEmails.length - 1) + 1} of{" "}
                {inboxEmails.length}
              </p>
            </div>
          )}

          {!loading &&
            inboxEmails &&
            inboxEmails.length > 0 &&
            scanPhase === null && (
              <p className="inbox-spotlight-summary">
                Looked through {inboxEmails.length} recent messages in your inbox.
              </p>
            )}

          {loading && inboxEmails && inboxEmails.length === 0 && (
            <p className="inbox-feed-empty">
              We couldn’t load a quick preview of subjects, but we’re still
              running a full scan in the background.
            </p>
          )}
        </section>
      )}

      {showError && (
        <div className="err" role="alert">
          <strong>Something went wrong.</strong>
          {"\n\n"}
          {result.error}
        </div>
      )}

      {result && result.ok !== false && Array.isArray(added) && (
        <section className="results">
          <h2>
            {added.length === 0
              ? "Nothing new added this time"
              : visibleAdded.length === 0
                ? "Removed from your calendar"
                : visibleAdded.length === 1
                  ? "1 new event on your calendar"
                  : `${visibleAdded.length} new events on your calendar`}
          </h2>
          {calendarEventDeleteError && (
            <p className="results-delete-err" role="alert">
              {calendarEventDeleteError}
            </p>
          )}
          {added.length === 0 ? (
            <p className="empty-state">
              We didn’t add anything—either there were no matching invites in your
              recent messages, or those talks were already on your calendar. Try
              again after new mail arrives, or turn off “preview only” if you were
              testing.
            </p>
          ) : visibleAdded.length === 0 ? (
            <p className="empty-state">
              You removed every event from this run. Run the pipeline again to add
              new talks.
            </p>
          ) : (
            <ul className="event-cards">
              {visibleAdded.map((ev) => (
                <li key={ev.messageId} className="event-card">
                  <div className="event-card-head">
                    <p className="title">{ev.title || "Untitled talk"}</p>
                    {ev.eventId ? (
                      <button
                        type="button"
                        className="event-card-dismiss"
                        title="Remove from Google Calendar"
                        aria-label="Remove from Google Calendar"
                        disabled={deletingEventId === ev.eventId}
                        onClick={() => deleteCalendarEvent(ev)}
                      >
                        ×
                      </button>
                    ) : null}
                  </div>
                  <p className="time">
                    {formatEventRangeKST(ev.start, ev.end)}
                  </p>
                  <EventCardDetails ev={ev} />
                  {ev.htmlLink && (
                    <a href={ev.htmlLink} target="_blank" rel="noreferrer">
                      Open in Google Calendar
                    </a>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}
