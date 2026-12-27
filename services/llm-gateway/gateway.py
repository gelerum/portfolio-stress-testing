"""Internal, non-streaming OpenAI-compatible Chat Completions proxy."""

import json
import logging
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler

from codex_backend import BackendError, CodexBackend

MAX_BODY = 256 * 1024
MAX_RESPONSE = 2 * 1024 * 1024
LOGGER = logging.getLogger("llm_gateway")
TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
AGENT_NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")


def token_counts(usage):
    usage = usage if isinstance(usage, dict) else {}
    counts = {}
    for key in TOKEN_FIELDS:
        value = usage.get(key)
        counts[key] = value if type(value) is int and value >= 0 else None
    return counts


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def handler_for(base_url=None, api_key="", timeout=30, *, codex=None):
    endpoint = None
    if codex is None:
        url = urllib.parse.urlsplit(base_url or "")
        if (
            url.scheme not in {"http", "https"} or not url.hostname
            or url.username or url.password or url.fragment or url.query
        ):
            raise ValueError("LLM_UPSTREAM_BASE_URL must be an HTTP(S) base URL without credentials")
        endpoint = base_url.rstrip("/") + "/chat/completions"
    if not 0 < timeout <= 120:
        raise ValueError("LLM_UPSTREAM_TIMEOUT must be between 0 and 120 seconds")
    opener = urllib.request.build_opener(NoRedirect())
    backend = "codex" if codex is not None else "openai"

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, format, *args):
            # Do not log caller-supplied paths, prompts, responses or keys.
            pass

        def reply(self, status, payload):
            body = json.dumps(payload, ensure_ascii=True).encode()
            self.response_status = status
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def error(self, status, code):
            self.reply(status, {"error": {"message": code.replace("_", " "), "code": code,
                                          "type": "invalid_request_error" if status < 500 else "server_error"}})

        def do_GET(self):
            if self.path == "/healthz":
                self.reply(200, {"status": "ok"})
            else:
                self.error(404, "not_found")

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                return self.error(404, "not_found")
            started = time.monotonic()
            names = self.headers.get_all("X-LLM-Agent", [])
            agent = names[0] if len(names) == 1 and AGENT_NAME.fullmatch(names[0]) else "unknown"
            self.response_status = 500
            self.request_bytes = None
            self.usage = {}
            try:
                self.chat_completion()
            finally:
                LOGGER.info("%s", json.dumps({
                    "event": "llm_request", "agent": agent, "backend": backend,
                    "status": self.response_status, "request_bytes": self.request_bytes,
                    "latency_ms": round((time.monotonic() - started) * 1000, 3),
                    **token_counts(self.usage),
                }))

        def chat_completion(self):
            if self.headers.get("Transfer-Encoding"):
                return self.error(400, "unsupported_transfer_encoding")
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self.error(411, "content_length_required")
            if not 0 < size <= MAX_BODY:
                return self.error(413, "invalid_body_size")
            try:
                raw = self.rfile.read(size)
                self.request_bytes = len(raw)
                if len(raw) != size:
                    return self.error(400, "incomplete_body")
                payload = json.loads(raw)
            except (ValueError, RecursionError):
                return self.error(400, "invalid_json")
            except socket.timeout:
                return self.error(408, "request_timeout")
            if not isinstance(payload, dict):
                return self.error(400, "invalid_request")
            model, messages = payload.get("model"), payload.get("messages")
            if not isinstance(model, str) or not model.strip() or not isinstance(messages, list) or not messages:
                return self.error(400, "model_and_messages_required")
            if payload.get("stream", False) is not False:
                return self.error(400, "streaming_not_supported")
            if codex is not None:
                try:
                    reply = codex.complete(payload, usage=self.usage)
                except BackendError as error:
                    return self.error(error.status, error.code)
                return self.reply(200, reply)
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            if api_key:
                headers["Authorization"] = "Bearer " + api_key
            request = urllib.request.Request(endpoint, data=raw, headers=headers, method="POST")
            try:
                with opener.open(request, timeout=timeout) as response:
                    data = response.read(MAX_RESPONSE + 1)
                if len(data) > MAX_RESPONSE:
                    return self.error(502, "upstream_response_too_large")
                result = json.loads(data)
                if isinstance(result, dict):
                    self.usage = result.get("usage")
                if not isinstance(result, dict) or not isinstance(result.get("choices"), list):
                    return self.error(502, "invalid_upstream_response")
            except urllib.error.HTTPError as error:
                error.close()
                if error.code in {400, 422, 429}:
                    return self.error(error.code, "upstream_rate_limited" if error.code == 429 else "upstream_rejected_request")
                return self.error(502, "upstream_error")
            except (TimeoutError, urllib.error.URLError) as error:
                if isinstance(getattr(error, "reason", error), TimeoutError):
                    return self.error(504, "upstream_timeout")
                return self.error(502, "upstream_unavailable")
            except (OSError, ValueError, RecursionError):
                return self.error(502, "invalid_upstream_response")
            self.reply(200, result)

    return Handler


def configure_logging(log_path):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if log_path:
        log_file = RotatingFileHandler(log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        log_file.setFormatter(logging.Formatter("%(message)s"))
        LOGGER.addHandler(log_file)


def main():
    configure_logging(os.environ.get("LLM_REQUEST_LOG_PATH"))
    mode = os.environ.get("LLM_BACKEND", "openai")
    timeout = float(os.environ.get("LLM_UPSTREAM_TIMEOUT", "30"))
    if mode == "openai":
        handler = handler_for(os.environ["LLM_UPSTREAM_BASE_URL"],
                              os.environ.get("LLM_UPSTREAM_API_KEY", ""), timeout)
    elif mode == "codex":
        handler = handler_for(codex=CodexBackend(
            os.environ["LLM_CODEX_MODEL"], os.environ["CODEX_HOME"], timeout,
            reasoning_effort=os.environ.get("LLM_CODEX_REASONING_EFFORT", "medium"),
        ))
    else:
        raise ValueError("LLM_BACKEND must be openai or codex")
    with ThreadingHTTPServer(("0.0.0.0", 8080), handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
