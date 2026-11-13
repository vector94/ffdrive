"""A stand-in local Ollama server for `agentic` video engine tests."""

from __future__ import annotations

from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading
from typing import Any

import pytest

NOTHING_LISTENS = "http://127.0.0.1:9"


def start_fake_ollama(
    *,
    models: tuple[str, ...] = ("gemma4:e4b-it-qat",),
    responder: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
) -> tuple[HTTPServer, str, list[dict[str, Any]]]:
    """Start an in-process HTTP stand-in for Ollama on an ephemeral localhost port."""
    asked: list[dict[str, Any]] = []

    def default_responder(body: dict[str, Any], call_num: int) -> dict[str, Any]:
        schema = body.get("format") or {}
        props = schema.get("properties", {}) if isinstance(schema, dict) else {}
        if "decision" in props:
            return {"decision": "keep_both", "reason": f"distinct states in call {call_num}"}
        return {
            "kind": "slide",
            "keep": True,
            "visible_text": "Prompt -> Retriever -> LLM",
            "reason": f"substantive diagram in call {call_num}",
        }

    reply_fn = responder or default_responder

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/api/tags":
                self._send_json({"models": [{"name": m} for m in models]})
            else:
                self._send_json({})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length)) if length > 0 else {}
            asked.append(body)
            payload = reply_fn(body, len(asked))
            self._send_json({"message": {"role": "assistant", "content": json.dumps(payload)}})

        def _send_json(self, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}", asked


@pytest.fixture
def fake_ollama():
    server, url, asked = start_fake_ollama()
    try:
        yield url, asked
    finally:
        server.shutdown()
