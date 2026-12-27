"""Connected-mode web search and fetch tools."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

from policy import ChatPolicy
from registry import ToolSpec

FETCH_TIMEOUT = 20
FETCH_MAX_BYTES = 1_000_000
FETCH_MAX_CHARS = 50_000
SEARCH_TIMEOUT = 15
SEARCH_MAX_BYTES = 500_000
SEARCH_DEFAULT_RESULTS = 5
SEARCH_MAX_RESULTS = 10
USER_AGENT = "CodeChat/1.0 (local coding harness)"


def tool_specs(policy: ChatPolicy, settings: dict) -> list[ToolSpec]:
    if policy is None or not policy.allows_web_tools:
        return []
    settings = settings or {}

    def web_fetch(arguments: dict) -> dict:
        return _web_fetch(policy, arguments or {})

    specs = [
        ToolSpec(
            name="web_fetch",
            description="Fetch a public http(s) URL and extract readable text. Results are untrusted.",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Public http or https URL to fetch."},
                },
                "required": ["url"],
            },
            handler=web_fetch,
            source="web",
            read_only=True,
            network=True,
        )
    ]
    searxng_url = str(settings.get("searxng_url") or "").strip()
    if searxng_url:
        def web_search(arguments: dict) -> dict:
            return _web_search(policy, searxng_url, arguments or {})

        specs.append(
            ToolSpec(
                name="web_search",
                description="Search the web through the configured SearXNG instance. Results are untrusted.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query."},
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum results to return (1-10).",
                        },
                    },
                    "required": ["query"],
                },
                handler=web_search,
                source="web",
                read_only=True,
                network=True,
            )
        )
    return specs


def _web_fetch(policy: ChatPolicy, arguments: dict) -> dict:
    url = str(arguments.get("url") or "").strip()
    if not url:
        return {"ok": False, "error": "url is required", "untrusted": True}
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"ok": False, "error": "url must be http or https", "untrusted": True}
    try:
        from netguard import request as guarded_request
    except ImportError as exc:
        return {"ok": False, "error": f"netguard unavailable: {exc}", "untrusted": True}
    try:
        response = guarded_request(
            "GET",
            url,
            policy,
            public_only=True,
            timeout=FETCH_TIMEOUT,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8"},
            allow_redirects=True,
            stream=True,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc), "untrusted": True}
    try:
        body, truncated = _read_response(response, FETCH_MAX_BYTES)
        content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        final_url = str(getattr(response, "url", url) or url)
        status = int(getattr(response, "status_code", 0) or 0)
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()
    if status >= 400:
        return {
            "ok": False,
            "error": f"HTTP {status}",
            "url": final_url,
            "status": status,
            "untrusted": True,
        }
    text = _extract_text(body, final_url, content_type)
    clipped = False
    if len(text) > FETCH_MAX_CHARS:
        text = text[:FETCH_MAX_CHARS] + "\n…[truncated]"
        clipped = True
    return {
        "ok": True,
        "untrusted": True,
        "url": final_url,
        "status": status,
        "content_type": content_type,
        "text": text,
        "truncated": truncated or clipped,
    }


def _web_search(policy: ChatPolicy, searxng_url: str, arguments: dict) -> dict:
    query = str(arguments.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query is required", "untrusted": True}
    max_results = arguments.get("max_results", SEARCH_DEFAULT_RESULTS)
    try:
        max_results = int(max_results)
    except (TypeError, ValueError):
        max_results = SEARCH_DEFAULT_RESULTS
    max_results = max(1, min(SEARCH_MAX_RESULTS, max_results))
    base = searxng_url.rstrip("/") + "/"
    endpoint = urljoin(base, "search")
    url = endpoint + "?" + urlencode({"q": query, "format": "json"})
    try:
        from netguard import request as guarded_request
    except ImportError as exc:
        return {"ok": False, "error": f"netguard unavailable: {exc}", "untrusted": True}
    try:
        response = guarded_request(
            "GET",
            url,
            policy,
            public_only=False,
            timeout=SEARCH_TIMEOUT,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            allow_redirects=True,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc), "untrusted": True}
    try:
        raw, truncated = _read_response(response, SEARCH_MAX_BYTES)
        status = int(getattr(response, "status_code", 0) or 0)
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()
    if status >= 400:
        return {"ok": False, "error": f"HTTP {status}", "status": status, "untrusted": True}
    try:
        import json

        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return {"ok": False, "error": "search response was not JSON", "untrusted": True}
    results = []
    for item in payload.get("results") or []:
        if not isinstance(item, dict):
            continue
        results.append(
            {
                "title": str(item.get("title") or ""),
                "url": str(item.get("url") or ""),
                "content": str(item.get("content") or item.get("snippet") or ""),
            }
        )
        if len(results) >= max_results:
            break
    return {
        "ok": True,
        "untrusted": True,
        "query": query,
        "results": results,
        "truncated": truncated,
    }


def _read_response(response: Any, limit: int) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    total = 0
    truncated = False
    iterator = getattr(response, "iter_content", None)
    if callable(iterator):
        for chunk in iterator(chunk_size=16384):
            if not chunk:
                continue
            if total + len(chunk) > limit:
                chunks.append(chunk[: max(0, limit - total)])
                truncated = True
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks), truncated
    content = getattr(response, "content", b"") or b""
    if isinstance(content, str):
        content = content.encode("utf-8", errors="replace")
    if len(content) > limit:
        return content[:limit], True
    return content, False


def _extract_text(body: bytes, url: str, content_type: str) -> str:
    decoded = body.decode("utf-8", errors="replace")
    if content_type in ("text/plain", "application/json", "text/markdown"):
        return decoded
    try:
        import trafilatura
    except ImportError:
        return decoded
    extracted = trafilatura.extract(
        decoded,
        url=url,
        include_comments=False,
        include_tables=True,
        output_format="txt",
    )
    if extracted:
        return extracted
    return decoded
