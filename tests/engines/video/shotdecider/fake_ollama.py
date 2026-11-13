"""A stand-in for Ollama, for the shotdecider tests: import `ollama` (the fixture) and `NOTHING_LISTENS`."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

NOTHING_LISTENS = "http://127.0.0.1:9"


@pytest.fixture
def ollama():
    """A stand-in for Ollama on a free port: it has llama3.1:8b and answers every chat."""
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._reply({"models": [{"name": "llama3.1:8b"}]} if self.path == "/api/tags" else {})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(body)
            content = '{"chapters": []}' if body.get("format") == "json" else "A talk about the roadmap."
            self._reply({"message": {"role": "assistant", "content": content}})

        def _reply(self, data):
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", asked
    server.shutdown()
