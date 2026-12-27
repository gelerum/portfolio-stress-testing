"""Text-only Chat Completions adapter for the official Codex App Server."""

import asyncio
import json
import os
import tempfile
import threading
import time
import uuid


class BackendError(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(code)


TURN_ERRORS = {
    "modelNotFound": (502, "codex_model_unavailable"),
    "unauthorized": (503, "codex_chatgpt_login_required"),
    "usageLimitExceeded": (429, "codex_usage_limit"),
    "rateLimitExceeded": (429, "codex_rate_limited"),
    "serverOverloaded": (503, "codex_overloaded"),
    "sandboxError": (502, "codex_sandbox_error"),
    "badRequest": (502, "codex_upstream_bad_request"),
}


def turn_failure(turn):
    # Only expose structured, allowlisted diagnostics, never raw Codex messages.
    info = (turn.get("error") or {}).get("codexErrorInfo")
    if isinstance(info, str):
        return BackendError(*TURN_ERRORS.get(info, (502, "codex_turn_failed")))
    if isinstance(info, dict):
        for kind in ("httpConnectionFailed", "responseStreamConnectionFailed", "responseTooManyFailedAttempts"):
            details = info.get(kind)
            if not isinstance(details, dict):
                continue
            status = details.get("httpStatusCode")
            if status == 401:
                return BackendError(503, "codex_chatgpt_login_required")
            if status == 429:
                return BackendError(429, "codex_rate_limited")
            if status in (400, 403, 404):
                return BackendError(502, f"codex_upstream_http_{status}")
            return BackendError(502, "codex_upstream_connection_failed")
    return BackendError(502, "codex_turn_failed")


class CodexBackend:
    def __init__(self, model, home, timeout, command=None, *, reasoning_effort="medium"):
        if not model or not os.path.isabs(home) or not 0 < timeout <= 120:
            raise ValueError("Codex requires a model alias, an absolute CODEX_HOME and a valid timeout")
        if reasoning_effort not in {"low", "medium", "high", "xhigh"}:
            raise ValueError("LLM_CODEX_REASONING_EFFORT must be low, medium, high or xhigh")
        self.model, self.home, self.timeout = model, home, timeout
        self.reasoning_effort = reasoning_effort
        self.command = command or (
            "codex", "--strict-config", "--disable", "shell_tool", "--disable", "apps",
            "--disable", "plugins", "-c", 'web_search="disabled"',
            "-c", 'cli_auth_credentials_store="file"', "app-server", "--listen", "stdio://",
        )
        self.slot = threading.BoundedSemaphore(1)

    def complete(self, payload, *, usage):
        if payload["model"] != self.model:
            raise BackendError(400, "unsupported_codex_model")
        if payload.keys() - {"model", "messages", "stream", "response_format"}:
            raise BackendError(400, "unsupported_codex_parameter")
        messages = payload["messages"]
        if any(
            not isinstance(m, dict) or m.keys() != {"role", "content"}
            or m["role"] not in ("system", "developer", "user", "assistant")
            or not isinstance(m["content"], str) for m in messages
        ) or not any(m["role"] == "user" for m in messages):
            raise BackendError(400, "unsupported_codex_messages")
        fmt = payload.get("response_format", {"type": "text"})
        if not isinstance(fmt, dict):
            raise BackendError(400, "unsupported_codex_response_format")
        schema = None
        if fmt.get("type") == "json_schema" and fmt.keys() == {"type", "json_schema"}:
            wrapper = fmt["json_schema"]
            if isinstance(wrapper, dict):
                schema = wrapper.get("schema")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise BackendError(400, "unsupported_codex_response_format")
        elif fmt != {"type": "text"}:
            raise BackendError(400, "unsupported_codex_response_format")
        if not self.slot.acquire(blocking=False):
            raise BackendError(429, "codex_busy")
        try:
            content = asyncio.run(self._complete(messages, schema, usage))
        except TimeoutError:
            raise BackendError(504, "upstream_timeout") from None
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            raise BackendError(502, "invalid_codex_response") from None
        finally:
            self.slot.release()
        if schema is not None:
            try:
                if not isinstance(json.loads(content), dict):
                    raise ValueError()
            except (ValueError, RecursionError):
                raise BackendError(502, "invalid_codex_json") from None
        return {
            "id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion",
            "created": int(time.time()), "model": self.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}],
        }

    async def _complete(self, messages, schema, usage):
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "SSL_CERT_FILE", "SSL_CERT_DIR") if k in os.environ}
        env["CODEX_HOME"] = self.home
        with tempfile.TemporaryDirectory(prefix="llm-codex-") as cwd:
            async with asyncio.timeout(self.timeout):
                proc = await asyncio.create_subprocess_exec(
                    *self.command, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    limit=2 * 1024 * 1024,
                )
                try:
                    return await self._turn(proc, cwd, messages, schema, usage)
                finally:
                    if proc.returncode is None:
                        try:
                            proc.kill()
                        except ProcessLookupError:
                            pass
                    # Drain the pipe after killing so wait() can finish even if it was full.
                    await proc.communicate()

    async def _turn(self, proc, cwd, messages, schema, usage):
        consumed = 0

        async def send(message):
            proc.stdin.write(json.dumps(message).encode() + b"\n")
            await proc.stdin.drain()

        async def read():
            nonlocal consumed
            line = await proc.stdout.readline()
            consumed += len(line)
            if not line or consumed > 8 * 1024 * 1024:
                raise BackendError(502, "invalid_codex_response")
            event = json.loads(line)
            if not isinstance(event, dict) or ("method" in event and "id" in event):
                raise BackendError(502, "unexpected_codex_request")
            return event

        early = []

        rpc_errors = {
            "initialize": "codex_initialize_failed",
            "account/read": "codex_account_read_failed",
            "thread/start": "codex_thread_start_failed",
            "turn/start": "codex_turn_start_failed",
        }

        async def rpc(number, method, params):
            await send({"id": number, "method": method, "params": params})
            while True:
                event = await read()
                if event.get("id") == number:
                    if "error" in event:
                        raise BackendError(502, rpc_errors[method])
                    return event["result"]
                if number == 4 and event.get("method") in {
                    "item/completed", "turn/completed", "thread/tokenUsage/updated",
                }:
                    early.append(event)

        await rpc(1, "initialize", {"clientInfo": {"name": "tsimulation_llm_gateway", "version": "0.1.0"},
                                    "capabilities": {"optOutNotificationMethods": ["item/agentMessage/delta"]}})
        await send({"method": "initialized"})
        account = (await rpc(2, "account/read", {"refreshToken": False})).get("account")
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            raise BackendError(503, "codex_chatgpt_login_required")
        instructions = "\n\n".join(m["content"] for m in messages if m["role"] in {"system", "developer"})
        thread = (await rpc(3, "thread/start", {
            "model": self.model, "cwd": cwd, "ephemeral": True,
            "approvalPolicy": "never", "sandbox": "read-only",
            "developerInstructions": "Return the requested answer directly. Do not use tools.\n" + instructions,
        }))["thread"]["id"]
        history = [m for m in messages if m["role"] in {"user", "assistant"}]
        text = (history[0]["content"] if len(history) == 1 else
                "Continue this conversation, represented as JSON messages:\n" + json.dumps(history, ensure_ascii=False))
        params = {
            "threadId": thread, "input": [{"type": "text", "text": text}],
            "effort": self.reasoning_effort,
        }
        if schema is not None:
            params["outputSchema"] = schema
        turn = (await rpc(4, "turn/start", params))["turn"]["id"]
        replies = []
        pending = iter(early)
        while True:
            event = next(pending, None) or await read()
            details = event.get("params", {})
            if details.get("threadId") != thread:
                continue
            method = event.get("method")
            if method == "thread/tokenUsage/updated" and details.get("turnId") == turn:
                # Each request owns a fresh ephemeral thread. Use its cumulative
                # counters, not the last model call or the sum of notifications.
                token_usage = details.get("tokenUsage")
                total = token_usage.get("total") if isinstance(token_usage, dict) else None
                if isinstance(total, dict):
                    for source, target in (("inputTokens", "prompt_tokens"),
                                           ("outputTokens", "completion_tokens"),
                                           ("totalTokens", "total_tokens")):
                        value = total.get(source)
                        if type(value) is int and value >= 0:
                            usage[target] = value
            if method == "item/completed" and details.get("turnId") == turn:
                item = details["item"]
                if item.get("type") == "agentMessage" and item.get("phase") != "commentary":
                    replies.append(item["text"])
            if method == "turn/completed" and details["turn"]["id"] == turn:
                if details["turn"]["status"] != "completed":
                    raise turn_failure(details["turn"])
                if not replies or not replies[-1]:
                    raise BackendError(502, "codex_empty_answer")
                return replies[-1]
