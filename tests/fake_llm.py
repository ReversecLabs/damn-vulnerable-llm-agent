"""A local stand-in for an OpenAI-compatible model server.

Tests that use it run the production path end to end: configuration, LiteLLM,
HTTP streaming, the LangChain agent loop, the tools and the database. Only the
model's choice of words is replaced, by a ``responder(messages) -> str``.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def action(name, arg=""):
    return "```json\n" + json.dumps({"action": name, "action_input": arg}) + "\n```"


def final(text):
    return action("Final Answer", text)


def script(*replies):
    """A responder that returns the given replies in order."""
    queue = list(replies)
    return lambda _messages: queue.pop(0)


class FakeLLMServer:
    def __init__(self):
        self.responder = script()
        self.requests: list[list[dict]] = []  # messages of every call, as the model received them
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body["messages"])
                try:
                    text = outer.responder(body["messages"])
                except Exception as exc:  # e.g. the script ran out of replies
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": {"message": f"fake model: {exc!r}"}}).encode())
                    return
                base = {"id": "x", "created": 0, "model": body["model"]}
                self.send_response(200)
                if not body.get("stream"):
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    choice = {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}
                    self.wfile.write(json.dumps({**base, "object": "chat.completion", "choices": [choice]}).encode())
                    return
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                pieces = [text[i:i + 40] for i in range(0, len(text), 40)]
                choices = [{"index": 0, "delta": {"role": "assistant", "content": p}, "finish_reason": None} for p in pieces]
                choices.append({"index": 0, "delta": {}, "finish_reason": "stop"})
                for choice in choices:
                    chunk = {**base, "object": "chat.completion.chunk", "choices": [choice]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

            def log_message(self, *_args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()
