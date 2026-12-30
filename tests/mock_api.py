"""Loopback-only service fixtures. Nothing leaves this machine."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def show(self, body, code=200):
        raw = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization"), None))
        if self.path.startswith("/anthropic/"):
            if (
                self.headers.get("x-api-key") != "vs-test-key"
                or self.headers.get("anthropic-version") != "2026-10-21"
                or "Authorization" in self.headers
            ):
                return self.show({"error": {"message": "missing key or version"}}, 401)
            if self.path.endswith("/models"):
                effort = {
                    "supported": True,
                    "low": {"supported": False},
                    "medium": {"supported": True},
                    "high": {"supported": True},
                    "xhigh": {"supported": False},
                    "max": {"supported": True},
                }
                self.show(
                    {
                        "data": [{"id": "claude-mock", "capabilities": {"effort": effort}}],
                        "last_id": "claude-mock",
                        "has_more": True,
                    }
                )
            elif self.path.endswith("/models?after_id=claude-mock"):
                self.show(
                    {
                        "data": [{"id": "claude-opus-5", "capabilities": {"effort": {"supported": False}}}],
                        "has_more": False,
                    }
                )
            else:
                self.show({"error": {"message": "page format"}}, 400)
            return
        if self.path.startswith("/api/v1/models?"):
            first = "page_no=1&" in self.path
            self.show(
                {
                    "success": True,
                    "output": {
                        "page_no": 1 if first else 2,
                        "page_size": 1,
                        "total": 2,
                        "models": [
                            {"model": "qwen4-max" if first else "qwen3.6-plus", "name": "Display Name"}
                        ],
                    },
                }
            )
            return
        if self.path == "/v1beta/openai/models":
            self.show({"models": [{"name": "models/gemini-3-flash-preview"}], "nextPageToken": "page 2"})
            return
        if self.path == "/v1beta/openai/models?pageToken=page+2":
            self.show({"models": [{"name": "models/gemini-4-neon"}]})
            return
        if self.path.startswith("/redirect/"):
            self.send_response(302)
            self.send_header("Location", "/should-never-be-requested")
            self.end_headers()
            return
        if self.path.startswith("/denied/"):
            self.show({"error": {"message": self.headers["Authorization"]}}, 401)
            return
        if self.path.startswith("/empty/"):
            self.show({"data": []})
            return
        if self.path.startswith("/bad/"):
            self.show({"error": {"message": self.headers.get("Authorization", "")}})
            return
        if self.path.endswith("/models"):
            self.show(
                {
                    "data": [
                        {"id": "gpt-5.4"},
                        {"id": "kimi-k3.1-pro"},
                        {"id": "kimi-k2.6"},
                        {"id": "deepseek-v4-pro", "effort": {"supported_levels": ["high", "max"]}},
                    ],
                    "has_more": True,
                    "last_id": "deepseek-v4-pro",
                }
            )
        elif self.path.endswith("/models?after=deepseek-v4-pro"):
            self.show(
                {
                    "data": [
                        {"id": "custom-model", "reasoning_efforts": ["low", "medium", "high"]},
                        {"id": "gpt-5.4"},
                    ],
                    "has_more": False,
                }
            )
        else:
            self.show({"error": {"message": "unrecognized API path"}}, 404)

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, self.headers.get("Authorization"), d))
        if self.path.startswith("/deny/"):
            self.show({"error": {"message": "invalid key"}}, 401)
            return
        if self.path.endswith("/messages"):
            if self.headers.get("x-api-key") != "vs-test-key" or not self.headers.get("anthropic-version"):
                return self.show({"error": {"message": "missing anthro headers"}}, 401)
            stop = "max_tokens" if self.path.startswith("/limit/") else "end_turn"
            events = [
                {"type": "message_start", "message": {}},
                {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "ignored"}},
                {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "assign dout = din;"},
                },
                {"type": "message_delta", "delta": {"stop_reason": stop}},
                {"type": "message_stop"},
            ]
            normal = {
                "type": "message",
                "content": [
                    {"type": "thinking", "thinking": "ignored"},
                    {"type": "text", "text": "assign dout = din;"},
                ],
                "stop_reason": stop,
            }
        elif self.path.endswith("/responses"):
            events = [
                {"type": "response.created"},
                {"type": "response.reasoning_summary_text.delta", "delta": "hidden"},
                {"type": "response.output_text.delta", "delta": "assign "},
                {"type": "response.output_text.delta", "delta": "dout = din;"},
                {"type": "response.completed", "response": {"status": "completed"}},
            ]
            normal = {
                "status": "completed",
                "output": [
                    {"type": "reasoning", "summary": []},
                    {"type": "message", "content": [{"type": "output_text", "text": "assign dout = din;"}]},
                ],
            }
        elif self.path.endswith("/chat/completions"):
            events = [
                {"choices": [{"delta": {"reasoning_content": "hidden"}}]},
                {"choices": [{"delta": {"content": "assign "}}]},
                {"choices": [{"delta": {"content": "dout = din;"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]
            normal = {"choices": [{"message": {"content": "assign dout = din;"}, "finish_reason": "stop"}]}
            if self.path.startswith("/bench/"):
                from studio import ROOT

                src = (ROOT / "examples/pulse_counter/sim/tb_pulse_counter.v").read_text(encoding="utf-8")
                text = src.replace("module tb_pulse_counter;", "module tb_pulse_counter_ai;")
                normal["choices"][0]["message"]["content"] = text
        else:
            self.show({"error": {"message": "unsupported path"}}, 404)
            return
        if d.get("input") == "请只回复 OK" or d.get("messages") == [
            {"role": "user", "content": "请只回复 OK"}
        ]:

            def probe_text(value):
                if isinstance(value, dict):
                    return {k: probe_text(v) for k, v in value.items()}
                if isinstance(value, list):
                    return [probe_text(v) for v in value]
                return {"assign ": "O", "dout = din;": "K", "assign dout = din;": "OK"}.get(value, value)

            normal, events = probe_text(normal), probe_text(events)
        if self.path.startswith("/length/"):
            normal["choices"][0]["finish_reason"] = "length"
        if not d["stream"]:
            self.show(normal)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.end_headers()
        try:
            for e in events:
                if self.path.startswith("/short/") and e is events[-1]:
                    return
                if self.path.startswith("/missing-stop/") and e is events[-1]:
                    break
                self.wfile.write(b"data: " + json.dumps(e).encode() + b"\n\n")
                self.wfile.flush()
                if self.path.startswith("/slow/"):
                    time.sleep(0.22)
            self.wfile.write(b"data: [DONE]\n\n")
        except (ConnectionError, OSError):
            pass


@contextmanager
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.seen = []
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(srv.server_address[1]), srv.seen
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(2)
