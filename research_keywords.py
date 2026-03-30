"""Load/save research-interest keywords for seminar filtering (shared by pipeline + API)."""

from __future__ import annotations

import json
from pathlib import Path

KEYWORDS_PATH = Path(__file__).resolve().parent / "research_keywords.json"

DEFAULT_KEYWORDS: list[str] = [
    "Natural Language Processing",
    "LLM applications",
    "LLMs for social good",
    "LLMs in education",
    "LLM evaluation",
    "Sociocultural capability of LLMs",
    "Multicultural LLMs",
    "Cross-cultural LLMs",
]


def load_keywords() -> list[str]:
    if not KEYWORDS_PATH.exists():
        return list(DEFAULT_KEYWORDS)
    try:
        data = json.loads(KEYWORDS_PATH.read_text(encoding="utf-8"))
        kw = data.get("keywords")
        if isinstance(kw, list):
            out = [str(x).strip() for x in kw if str(x).strip()]
            # Empty list is valid — user cleared all topics; do not restore defaults.
            return out
    except (json.JSONDecodeError, OSError):
        pass
    return list(DEFAULT_KEYWORDS)


def save_keywords(keywords: list[str]) -> None:
    cleaned = [str(x).strip() for x in keywords if str(x).strip()]
    KEYWORDS_PATH.write_text(
        json.dumps({"keywords": cleaned}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
