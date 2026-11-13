"""Where the search engine runs, and whether it answers, in plain words.

It runs on this computer only, in Docker. Nothing here sends content anywhere.
"""
import os

import httpx

TIMEOUT_S = 2.0
START_OPENSEARCH = "start it with docker compose up -d --wait opensearch"


def opensearch_url() -> str:
    return os.environ.get("FFDRIVE_OPENSEARCH_URL", "http://127.0.0.1:9200").rstrip("/")


def opensearch_status() -> tuple[bool, str]:
    """Whether the search engine answers, and what to say about it."""
    try:
        reply = httpx.get(f"{opensearch_url()}/_cluster/health", timeout=TIMEOUT_S)
        status = reply.json().get("status") if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return False, f"Search is not running: {START_OPENSEARCH}."
    if status not in ("green", "yellow"):
        return False, f"Search is starting or not well (its status is {status or 'unknown'}); wait a moment, or " \
                      f"{START_OPENSEARCH}."
    return True, "Search is running."
