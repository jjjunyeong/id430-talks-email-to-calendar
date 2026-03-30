#!/usr/bin/env python3
"""
Call Gemini via the Google GenAI SDK (google-genai).

Requires GEMINI_API_KEY in the environment (see .env.example).
Get a key: https://aistudio.google.com/apikey
"""

from __future__ import annotations

import os
from typing import Optional

from google import genai

GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()


def call_gemini(
    text_prompt: str,
    model_name: str,
    *,
    api_key: Optional[str] = None,
) -> str:
    """Send a text prompt to Gemini and return the model text response."""
    key = (api_key or GEMINI_API_KEY or "").strip()
    if not key:
        raise ValueError(
            "Missing API key: set GEMINI_API_KEY in the environment or pass api_key=."
        )

    client = genai.Client(api_key=key)
    response = client.models.generate_content(
        model=model_name,
        contents=text_prompt,
    )
    return response.text


if __name__ == "__main__":
    import argparse
    import sys

    p = argparse.ArgumentParser(description="Test Gemini text generation.")
    p.add_argument("prompt", nargs="?", default="Say hello in one short sentence.")
    p.add_argument(
        "--model",
        default="gemini-2.5-flash",
        help="Model id (e.g. gemini-2.0-flash, gemini-2.5-flash)",
    )
    args = p.parse_args()
    try:
        out = call_gemini(args.prompt, args.model)
        print(out)
    except ValueError as e:
        print(e, file=sys.stderr)
        sys.exit(1)
