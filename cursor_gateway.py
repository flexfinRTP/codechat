"""Authenticated local gateway so Cursor can use Ornith and Qwen4 with tools."""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests
from flask import Flask, Response, jsonify, request, stream_with_context

from runtime_control import (
    MODELS,
    apply_model,
    normalize_model,
    read_runtime,
    read_server_context,
    read_server_model,
)
from tokens import count_tokens, estimate_tokens, media_tokens, message_text
from tools import parse_text_tool_calls, parse_tool_arguments, strip_tool_markup

from paths import resolve_llm_root

LLM_ROOT = resolve_llm_root()
KEY_PATH = Path(os.getenv("CURSOR_GATEWAY_KEY_FILE", str(LLM_ROOT / "cursor-gateway.key")))
LOG_PATH = LLM_ROOT / "logs" / "cursor-gateway-requests.log"
UPSTREAM = os.getenv("CURSOR_GATEWAY_UPSTREAM", "http://127.0.0.1:8080")
HOST = "127.0.0.1"
PORT = int(os.getenv("CURSOR_GATEWAY_PORT", "8081"))
LOCAL_ALIASES = set(MODELS)


def require_loopback_upstream(url: str = UPSTREAM) -> str:
    from netguard import is_loopback_url
    from urllib.parse import urlparse

    raw = (url or "").strip()
    parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    check = f"{parsed.scheme}://{parsed.netloc}"
    if not is_loopback_url(check):
        raise RuntimeError(
            f"CURSOR_GATEWAY_UPSTREAM must be a loopback URL; refused {url!r}"
        )
    return raw.rstrip("/")

app = Flask(__name__)


def load_or_create_key() -> str:
    if KEY_PATH.is_file():
        key = KEY_PATH.read_text(encoding="utf-8").strip()
        if key:
            return key
    key = secrets.token_urlsafe(32)
    KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    KEY_PATH.write_text(key + "\n", encoding="utf-8")
    return key


GATEWAY_KEY = load_or_create_key()


def request_token() -> str:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return (request.headers.get("api-key") or request.headers.get("x-api-key") or "").strip()


def authorized() -> bool:
    token = request_token()
    if not token or len(token) != len(GATEWAY_KEY):
        return False
    return secrets.compare_digest(token, GATEWAY_KEY)


def unauthorized() -> Tuple[Response, int]:
    return jsonify({"error": {"message": "Invalid API key", "type": "auth_error"}}), 401


def model_catalog() -> Dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {"id": spec["alias"], "object": "model", "owned_by": "local"}
            for spec in MODELS.values()
        ],
    }


def requested_model(payload: Optional[Dict[str, Any]]) -> Optional[str]:
    if not payload:
        return None
    raw = str(payload.get("model") or "").strip()
    if not raw:
        return None
    if raw in LOCAL_ALIASES:
        return raw
    lowered = raw.lower()
    if lowered in {"ornith", "ornith-1.5", "ornith-uncensored"}:
        return "ornith-uncensored"
    if lowered in {"qwen4", "unbound", "unbound-v2"}:
        return "unbound-v2"
    return raw


def live_context_window() -> int:
    loaded = read_server_context(UPSTREAM + "/v1")
    if loaded:
        return int(loaded)
    return int(read_runtime()["context_window"])


def log_request(event: Dict[str, Any]) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        event = dict(event)
        event["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        return


def message_blob(message: Dict[str, Any]) -> str:
    parts = [message_text(message)]
    if message.get("tool_calls"):
        parts.append(json.dumps(message.get("tool_calls"), ensure_ascii=False))
    if message.get("tool_call_id"):
        parts.append(str(message.get("tool_call_id")))
    if message.get("name"):
        parts.append(str(message.get("name")))
    return "\n".join(part for part in parts if part)


def media_parts(message: Dict[str, Any]) -> List[dict]:
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [
        part for part in content
        if isinstance(part, dict) and part.get("type") in ("image_url", "video_url", "input_video")
    ]


def drop_message_media(message: Dict[str, Any], note: str) -> Dict[str, Any]:
    updated = dict(message)
    content = message.get("content")
    if isinstance(content, list):
        text = "\n".join(
            part.get("text") or ""
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        ).strip()
        updated["content"] = (text + "\n" + note).strip()
    else:
        updated["content"] = ((str(content or "") + "\n" + note).strip())
    return updated


def evict_oldest_media(messages: List[Dict[str, Any]], protected: Optional[set] = None) -> bool:
    protected = protected or set()
    for index, message in enumerate(messages):
        if index in protected:
            continue
        if media_parts(message):
            messages[index] = drop_message_media(
                message,
                "[Media omitted from the live window to fit the context budget. Re-read the file if you still need it.]",
            )
            return True
    return False


def estimate_request_tokens(body: Dict[str, Any]) -> int:
    total = 0
    for message in body.get("messages") or []:
        if isinstance(message, dict):
            total += estimate_tokens(message_blob(message)) + media_tokens(message) + 4
    if body.get("tools"):
        total += estimate_tokens(json.dumps(body.get("tools"), ensure_ascii=False))
    return total


def _text_only_messages(messages: List[Any]) -> List[Any]:
    cleaned = []
    for message in messages:
        if not isinstance(message, dict):
            cleaned.append(message)
            continue
        item = dict(message)
        if isinstance(item.get("content"), list):
            item["content"] = message_text(item)
        cleaned.append(item)
    return cleaned


def server_request_tokens(body: Dict[str, Any]) -> int:
    blob = json.dumps(
        {"messages": _text_only_messages(body.get("messages") or []), "tools": body.get("tools") or []},
        ensure_ascii=False,
    )
    count, source = count_tokens(blob, UPSTREAM + "/v1", timeout=20.0)
    media = 0
    for message in body.get("messages") or []:
        if isinstance(message, dict):
            media += media_tokens(message)
    if source == "server":
        return count + media
    return max(count + media, estimate_request_tokens(body))


def truncate_text(text: str, keep_tokens: int, keep_tail: bool = False) -> str:
    if keep_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= keep_tokens:
        return text
    keep_chars = max(200, keep_tokens * 3)
    if len(text) <= keep_chars:
        return text
    if keep_tail:
        return "[Earlier text trimmed to fit the local context window.]\n" + text[-keep_chars:]
    return text[:keep_chars] + "\n[Text trimmed to fit the local context window.]"


def set_message_text(message: Dict[str, Any], text: str) -> Dict[str, Any]:
    updated = dict(message)
    kept = media_parts(message)
    if kept:
        updated["content"] = [{"type": "text", "text": text}] + kept
    else:
        updated["content"] = text
    return updated


def shrink_tools(tools: Any, keep_tokens: int) -> Any:
    if not tools:
        return tools
    blob = json.dumps(tools, ensure_ascii=False)
    if estimate_tokens(blob) <= keep_tokens:
        return tools
    if not isinstance(tools, list):
        return tools
    slim = []
    for tool in tools:
        if not isinstance(tool, dict):
            slim.append(tool)
            continue
        item = json.loads(json.dumps(tool))
        function = item.get("function")
        if isinstance(function, dict) and isinstance(function.get("description"), str):
            function["description"] = function["description"][:240]
        slim.append(item)
    return slim


def latest_user_index(messages: List[Dict[str, Any]]) -> Optional[int]:
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "user":
            return index
    return None


def drop_oldest_turn(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    start = 0
    while start < len(messages) and messages[start].get("role") == "system":
        start += 1
    latest_user = latest_user_index(messages)
    protected_from = latest_user if latest_user is not None else max(start, len(messages) - 1)
    if start >= protected_from:
        return messages
    end = start + 1
    while end < protected_from and messages[end].get("role") != "user":
        end += 1
    return messages[:start] + messages[end:]


def output_budget(body: Dict[str, Any], context_window: int) -> Tuple[int, int]:
    max_out = body.get("max_tokens") or body.get("max_completion_tokens") or 2048
    try:
        max_out = int(max_out)
    except (TypeError, ValueError):
        max_out = 2048
    reserved = max(768, min(max_out, max(768, context_window // 6)))
    budget = max(1024, context_window - reserved)
    return reserved, budget


def fit_chat_request(body: Dict[str, Any], context_window: int, aggressive: bool = False) -> Dict[str, Any]:
    fitted = dict(body)
    messages = [dict(message) for message in (fitted.get("messages") or []) if isinstance(message, dict)]
    reserved, budget = output_budget(fitted, context_window)
    if aggressive:
        budget = max(1024, int(budget * 0.75))
    fitted["max_tokens"] = reserved
    if "max_completion_tokens" in fitted:
        fitted["max_completion_tokens"] = reserved
    if fitted.get("tools") and not fitted.get("tool_choice"):
        fitted["tool_choice"] = "auto"

    def over_budget() -> bool:
        probe = dict(fitted)
        probe["messages"] = messages
        return estimate_request_tokens(probe) > budget

    latest_user = latest_user_index(messages)
    message_cap = budget // 2 if not aggressive else budget // 3
    for index, message in enumerate(messages):
        role = str(message.get("role") or "")
        if latest_user is not None and index == latest_user:
            continue
        text = message_blob(message)
        cap = budget // 2 if role == "system" else message_cap
        if role == "tool":
            cap = budget // 4 if not aggressive else budget // 6
        if estimate_tokens(text) > cap:
            keep_tail = role in {"tool", "assistant"}
            messages[index] = set_message_text(
                message,
                truncate_text(message_text(message), cap, keep_tail=keep_tail),
            )

    while over_budget():
        trimmed = drop_oldest_turn(messages)
        if trimmed == messages:
            break
        messages = trimmed

    latest_user = latest_user_index(messages)
    protected_media = {latest_user} if latest_user is not None else set()
    if messages:
        protected_media.add(len(messages) - 1)
    while over_budget() and evict_oldest_media(messages, protected_media):
        pass
    while over_budget() and evict_oldest_media(messages):
        pass

    if over_budget():
        for index, message in enumerate(messages):
            if message.get("role") == "tool":
                messages[index] = set_message_text(
                    message,
                    truncate_text(message_text(message), max(200, budget // 8), keep_tail=False),
                )
            if not over_budget():
                break

    if over_budget() and latest_user is not None:
        messages[latest_user] = set_message_text(
            messages[latest_user],
            truncate_text(message_text(messages[latest_user]), budget // 3, keep_tail=True),
        )

    if over_budget():
        for index, message in enumerate(messages):
            if message.get("role") == "system":
                messages[index] = set_message_text(
                    message,
                    truncate_text(message_text(message), max(400, budget // 4), keep_tail=False),
                )

    if over_budget() and fitted.get("tools"):
        fitted["tools"] = shrink_tools(fitted.get("tools"), max(1200, budget // 3))

    fitted["messages"] = messages
    return fitted


def ensure_model(model_id: str) -> None:
    alias = normalize_model(model_id)
    runtime = read_runtime()
    served = read_server_model(UPSTREAM + "/v1")
    if served == alias:
        return
    loaded_ctx = read_server_context(UPSTREAM + "/v1") or runtime["context_window"]
    apply_model(UPSTREAM + "/v1", alias, int(loaded_ctx), 8192)


def json_tool_call(text: str) -> List[Dict[str, Any]]:
    stripped = (text or "").strip()
    if not stripped.startswith("{") or '"name"' not in stripped:
        return []
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []
    name = data.get("name") or data.get("function")
    if not name:
        return []
    return [{
        "id": "text-1",
        "name": name,
        "arguments": parse_tool_arguments(data.get("arguments") or data.get("parameters") or {}),
    }]


def openai_tool_calls(text: str) -> List[Dict[str, Any]]:
    parsed = parse_text_tool_calls(text) or json_tool_call(text)
    calls = []
    for index, call in enumerate(parsed):
        arguments = call.get("arguments") or {}
        calls.append({
            "id": call.get("id") or f"call_{index+1}",
            "type": "function",
            "function": {
                "name": call.get("name"),
                "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        })
    return calls


def promote_text_tool_calls(payload: Dict[str, Any]) -> Dict[str, Any]:
    choices = payload.get("choices")
    if not isinstance(choices, list):
        return payload
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("tool_calls"):
            continue
        text = message_text(message)
        calls = openai_tool_calls(text)
        if not calls:
            continue
        message["tool_calls"] = calls
        message["content"] = strip_tool_markup(text) or None
        choice["finish_reason"] = "tool_calls"
    return payload


def parse_sse_payloads(raw: bytes) -> List[str]:
    text = raw.decode("utf-8", errors="replace")
    payloads = []
    for block in text.split("\n\n"):
        data_lines = [line[5:].strip() for line in block.splitlines() if line.startswith("data:")]
        if data_lines:
            payloads.append("\n".join(data_lines))
    return payloads


def assemble_stream(raw: bytes) -> Dict[str, Any]:
    content_parts: List[str] = []
    tool_calls: Dict[int, Dict[str, Any]] = {}
    saw_tool_delta = False
    finish = "stop"
    meta = {"id": "chatcmpl-local", "model": "", "created": int(time.time())}
    for data in parse_sse_payloads(raw):
        if data == "[DONE]":
            continue
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            continue
        meta["id"] = payload.get("id") or meta["id"]
        meta["model"] = payload.get("model") or meta["model"]
        meta["created"] = payload.get("created") or meta["created"]
        for choice in payload.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta") or {}
            message = choice.get("message") or {}
            piece = delta.get("content")
            if piece is None:
                piece = message.get("content")
            if isinstance(piece, str) and piece:
                content_parts.append(piece)
            native_calls = delta.get("tool_calls") or message.get("tool_calls") or []
            if native_calls:
                saw_tool_delta = True
            for item in native_calls:
                if not isinstance(item, dict):
                    continue
                index = int(item.get("index") or 0)
                slot = tool_calls.setdefault(index, {
                    "id": item.get("id") or f"call_{index+1}",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                })
                if item.get("id"):
                    slot["id"] = item["id"]
                function = item.get("function") or {}
                if function.get("name"):
                    slot["function"]["name"] = function["name"]
                if function.get("arguments"):
                    slot["function"]["arguments"] += str(function["arguments"])
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
    return {
        "meta": meta,
        "content": "".join(content_parts),
        "tool_calls": [tool_calls[index] for index in sorted(tool_calls)],
        "saw_tool_delta": saw_tool_delta,
        "finish_reason": finish,
    }


def encode_sse(payload: Dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def tool_call_stream(assembled: Dict[str, Any], calls: List[Dict[str, Any]]) -> bytes:
    meta = assembled["meta"]
    preface = strip_tool_markup(assembled.get("content") or "")
    chunks = [
        encode_sse({
            "id": meta["id"],
            "object": "chat.completion.chunk",
            "created": meta["created"],
            "model": meta["model"],
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "content": preface or None},
                "finish_reason": None,
            }],
        })
    ]
    for index, call in enumerate(calls):
        function = call.get("function") or {}
        chunks.append(encode_sse({
            "id": meta["id"],
            "object": "chat.completion.chunk",
            "created": meta["created"],
            "model": meta["model"],
            "choices": [{
                "index": 0,
                "delta": {
                    "tool_calls": [{
                        "index": index,
                        "id": call.get("id") or f"call_{index+1}",
                        "type": "function",
                        "function": {"name": function.get("name") or "", "arguments": ""},
                    }]
                },
                "finish_reason": None,
            }],
        }))
        arguments = function.get("arguments") or "{}"
        chunks.append(encode_sse({
            "id": meta["id"],
            "object": "chat.completion.chunk",
            "created": meta["created"],
            "model": meta["model"],
            "choices": [{
                "index": 0,
                "delta": {"tool_calls": [{"index": index, "function": {"arguments": arguments}}]},
                "finish_reason": None,
            }],
        }))
    chunks.append(encode_sse({
        "id": meta["id"],
        "object": "chat.completion.chunk",
        "created": meta["created"],
        "model": meta["model"],
        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
    }))
    chunks.append(b"data: [DONE]\n\n")
    return b"".join(chunks)


def rewrite_tool_stream(raw: bytes) -> bytes:
    assembled = assemble_stream(raw)
    if assembled["saw_tool_delta"]:
        return raw
    calls = openai_tool_calls(assembled.get("content") or "")
    if not calls:
        return raw
    return tool_call_stream(assembled, calls)


def responses_to_chat(body: Dict[str, Any]) -> Dict[str, Any]:
    messages = []
    raw_input = body.get("input")
    if isinstance(body.get("instructions"), str) and body.get("instructions"):
        messages.append({"role": "system", "content": body["instructions"]})
    if isinstance(raw_input, str):
        messages.append({"role": "user", "content": raw_input})
    elif isinstance(raw_input, list):
        for item in raw_input:
            if isinstance(item, str):
                messages.append({"role": "user", "content": item})
            elif isinstance(item, dict):
                role = item.get("role") or "user"
                content = item.get("content") or item.get("text") or ""
                messages.append({"role": role, "content": content})
    chat = {
        "model": body.get("model"),
        "messages": messages or [{"role": "user", "content": ""}],
        "stream": bool(body.get("stream")),
        "tools": body.get("tools"),
        "tool_choice": body.get("tool_choice"),
        "max_tokens": body.get("max_output_tokens") or body.get("max_tokens") or 2048,
    }
    return {key: value for key, value in chat.items() if value is not None}


def chat_to_responses(payload: Dict[str, Any], model: str) -> Dict[str, Any]:
    text = ""
    tool_calls = []
    choices = payload.get("choices") or []
    if choices and isinstance(choices[0], dict):
        message = choices[0].get("message") or {}
        text = message_text(message)
        tool_calls = message.get("tool_calls") or []
    output = []
    if text:
        output.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
    for call in tool_calls:
        function = call.get("function") or {}
        output.append({
            "type": "function_call",
            "call_id": call.get("id"),
            "name": function.get("name"),
            "arguments": function.get("arguments") or "{}",
        })
    return {
        "id": payload.get("id") or "resp_local",
        "object": "response",
        "model": model,
        "output": output,
        "status": "completed",
    }


def upstream_headers() -> Dict[str, str]:
    headers = {"Content-Type": "application/json"}
    accept = request.headers.get("Accept")
    if accept:
        headers["Accept"] = accept
    return headers


def proxy_upstream(path: str, payload: Optional[bytes] = None, convert_stream_tools: bool = False) -> Response:
    url = require_loopback_upstream(UPSTREAM) + path
    method = request.method
    stream = False
    body_obj: Dict[str, Any] = {}
    if payload:
        try:
            body_obj = json.loads(payload.decode("utf-8"))
            stream = bool(body_obj.get("stream"))
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            stream = False
    from policy import ChatPolicy, MODE_PRIVATE
    from netguard import request as guarded_request

    upstream = guarded_request(
        method,
        url,
        ChatPolicy(mode=MODE_PRIVATE),
        params=request.args,
        data=payload if payload is not None else request.get_data(),
        headers=upstream_headers(),
        timeout=600,
        stream=True,
    )
    excluded = {"content-encoding", "content-length", "transfer-encoding", "connection"}
    headers = [(k, v) for k, v in upstream.headers.items() if k.lower() not in excluded]
    content_type = upstream.headers.get("Content-Type") or ""
    wants_stream = upstream.ok and (stream or "text/event-stream" in content_type)
    if wants_stream:
        if convert_stream_tools:
            raw = b"".join(chunk for chunk in upstream.iter_content(chunk_size=None) if chunk)
            raw = rewrite_tool_stream(raw)
            return Response(raw, status=upstream.status_code, headers=headers)

        def generate() -> Iterable[bytes]:
            for chunk in upstream.iter_content(chunk_size=None):
                if chunk:
                    yield chunk

        return Response(stream_with_context(generate()), status=upstream.status_code, headers=headers)
    content = upstream.content
    if upstream.ok and path.rstrip("/").endswith("chat/completions"):
        try:
            parsed = json.loads(content.decode("utf-8"))
            content = json.dumps(promote_text_tool_calls(parsed), ensure_ascii=False).encode("utf-8")
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
            pass
    return Response(content, status=upstream.status_code, headers=headers)


def prepare_chat_body(body: Dict[str, Any], aggressive: bool = False) -> Dict[str, Any]:
    model_id = requested_model(body)
    if model_id:
        body = dict(body)
        body["model"] = model_id
        ensure_model(model_id)
    context_window = live_context_window()
    fitted = fit_chat_request(body, context_window, aggressive=aggressive)
    reserved, budget = output_budget(fitted, context_window)
    if server_request_tokens(fitted) > budget:
        fitted = fit_chat_request(fitted, context_window, aggressive=True)
        fitted["max_tokens"] = reserved
    return fitted


def is_context_error(response: Response) -> bool:
    if response.status_code != 400:
        return False
    text = response.get_data(as_text=True).lower()
    return "exceed_context_size" in text or "exceeds the available context" in text


@app.before_request
def require_key():
    if request.path in {"/health"} or request.method == "OPTIONS":
        return None
    if not authorized():
        return unauthorized()
    return None


@app.get("/health")
def health():
    return jsonify({"ok": True, "context_window": live_context_window()})


@app.get("/v1/models")
@app.get("/models")
def models():
    return jsonify(model_catalog())


@app.route("/v1/<path:subpath>", methods=["GET", "POST", "OPTIONS"])
@app.route("/<path:subpath>", methods=["GET", "POST", "OPTIONS"])
def proxy(subpath: str):
    if request.method == "OPTIONS":
        return Response(status=204)
    payload = request.get_data()
    path = request.path if request.path.startswith("/v1/") else "/v1/" + subpath
    is_chat = request.method == "POST" and subpath.rstrip("/") in {"chat/completions", "v1/chat/completions", "completions"}
    is_responses = request.method == "POST" and subpath.rstrip("/") in {"responses", "v1/responses"}
    if is_chat or is_responses:
        try:
            body = json.loads(payload.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = {}
        if is_responses:
            body = responses_to_chat(body)
            path = "/v1/chat/completions"
        try:
            fitted = prepare_chat_body(body)
        except ValueError as exc:
            return jsonify({"error": {"message": str(exc), "type": "invalid_request_error"}}), 400
        except Exception as exc:
            return jsonify({"error": {"message": str(exc), "type": "server_error"}}), 503
        log_request({
            "path": path,
            "model": fitted.get("model"),
            "messages": len(fitted.get("messages") or []),
            "tools": len(fitted.get("tools") or []),
            "stream": bool(fitted.get("stream")),
            "context_window": live_context_window(),
            "prompt_tokens": estimate_request_tokens(fitted),
        })
        convert_stream_tools = bool(fitted.get("tools"))
        payload = json.dumps(fitted).encode("utf-8")
        response = proxy_upstream(path, payload, convert_stream_tools=convert_stream_tools)
        if is_context_error(response):
            fitted = fit_chat_request(fitted, live_context_window(), aggressive=True)
            payload = json.dumps(fitted).encode("utf-8")
            response = proxy_upstream(path, payload, convert_stream_tools=convert_stream_tools)
        if is_responses and response.status_code == 200 and not fitted.get("stream"):
            try:
                chat_payload = json.loads(response.get_data(as_text=True))
                converted = chat_to_responses(chat_payload, str(fitted.get("model") or ""))
                return jsonify(converted)
            except (TypeError, json.JSONDecodeError):
                return response
        return response
    return proxy_upstream(path, payload)


def main() -> None:
    require_loopback_upstream(UPSTREAM)
    print(f"Cursor gateway listening on http://{HOST}:{PORT}/v1")
    app.run(host=HOST, port=PORT, threaded=True)


if __name__ == "__main__":
    main()
