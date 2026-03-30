# Seminar email → Google Calendar

Web UI and pipeline that scan recent Gmail for seminar-style invites, filter with keywords, use **Google Gemini** for topic matching and extraction, and create events on **Google Calendar** (with optional preview / dry-run).

## Stack

- **Frontend:** React, Vite
- **Backend:** Python, FastAPI, Uvicorn
- **APIs:** Gmail API, Google Calendar API, Gemini (Google GenAI)

## Prerequisites

- Python 3.10+ (recommended)
- Node.js 18+ and npm
- A Google Cloud project with **Gmail API** and **Google Calendar API** enabled
- OAuth **Desktop app** credentials (JSON from Google Cloud Console)
- A **Gemini API key** ([Google AI Studio](https://aistudio.google.com/apikey))

## Setup

1. **Clone** the repository.

2. **Python virtual environment** (from repo root):

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. **Environment variables** — copy `.env.example` to `.env` and set at least:

   ```bash
   GEMINI_API_KEY=your_key_here
   ```

   Export them before running Python (or use a tool like `direnv`):

   ```bash
   set -a && source .env && set +a
   ```

4. **Google OAuth client file** — download the desktop client JSON from Google Cloud Console, save as `credentials.json` in the project root **next to the Python modules** (same folder as this README). Do not commit this file.

   You can start from `credentials.example.json` for the expected shape only (replace with your real JSON).

5. **Research keywords** (optional) — copy `research_keywords.example.json` to `research_keywords.json` and edit the `keywords` array. If the file is missing, the app uses built-in defaults on first load.

6. **First sign-in** — run the pipeline or API once; a browser opens for Google OAuth. Tokens are saved locally as `token_pipeline.json` (gitignored).

7. **Run the API** (terminal 1):

   ```bash
   uvicorn pipeline_api:app --reload --port 8765
   ```

8. **Run the web app** (terminal 2):

   ```bash
   cd web && npm install && npm run dev
   ```

   Open the URL Vite prints (default `http://localhost:5173`). The dev server proxies `/api` to the FastAPI port.

## Security

- Never commit `credentials.json`, `token_pipeline.json`, `.env`, or real API keys.
- If a secret was ever committed, **rotate** OAuth client secret and API keys and remove the file from Git history.

### Before your first `git push`

If any secret file was already tracked by Git, stop tracking it (the files stay on disk):

```bash
git rm --cached --ignore-unmatch credentials.json token_pipeline.json .env research_keywords.json 2>/dev/null
```

Then commit the updated `.gitignore` and templates.

## CLI pipeline (optional)

You can run the pipeline without the UI:

```bash
export GEMINI_API_KEY=...
python seminar_email_pipeline.py --json --max 10
```

Use `--dry-run` to skip calendar writes.
