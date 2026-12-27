"""Single outbound HTTP path with loopback, public-fetch, and redirect checks."""

from __future__ import annotations

import ipaddress
import socket
from typing import Any, List, Optional, Sequence, Tuple
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter

from policy import ChatPolicy, PolicyError

DEFAULT_TIMEOUT = 30.0
_ALLOWED_SCHEMES = frozenset({"http", "https"})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)

# openai 2.x talks to the API through httpx.Client (checked: openai 2.29.0, httpx 0.28.1).
_OPENAI_HTTPX_CLIENT_MIN = (0, 27)


def _strip_host(host: str) -> str:
    value = (host or "").strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    if "%" in value:
        value = value.split("%", 1)[0]
    return value


def _parse_ip(value: str) -> Optional[ipaddress._BaseAddress]:
    try:
        addr = ipaddress.ip_address(_strip_host(value))
    except ValueError:
        return None
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        return mapped
    return addr


def resolve_host_ips(host: str) -> List[str]:
    """Resolve host to unique IP strings. Literal IPs are returned as-is."""
    hostname = _strip_host(host)
    if not hostname:
        return []
    literal = _parse_ip(hostname)
    if literal is not None:
        return [str(literal)]
    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError, UnicodeError):
        return []
    found: List[str] = []
    seen = set()
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        parsed = _parse_ip(str(sockaddr[0]))
        if parsed is None:
            continue
        text = str(parsed)
        if text not in seen:
            seen.add(text)
            found.append(text)
    return found


def is_loopback_ip(value: str) -> bool:
    addr = _parse_ip(value)
    return bool(addr is not None and addr.is_loopback)


def is_loopback_host(host: str) -> bool:
    """True only when DNS resolves and every address is loopback."""
    ips = resolve_host_ips(host)
    if not ips:
        return False
    return all(is_loopback_ip(ip) for ip in ips)


def _parsed_http_url(url: str):
    if not isinstance(url, str) or not url.strip():
        raise PolicyError("URL must be a non-empty string")
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise PolicyError("Only http and https URLs are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise PolicyError("URLs with userinfo are not allowed")
    if parsed.hostname is None or parsed.hostname == "":
        raise PolicyError("URL is missing a host")
    return parsed


def is_loopback_url(url: str) -> bool:
    try:
        parsed = _parsed_http_url(url)
    except PolicyError:
        return False
    return is_loopback_host(parsed.hostname)


def check_url(url: str, policy: ChatPolicy) -> str:
    parsed = _parsed_http_url(url)
    host = parsed.hostname
    if policy is None or policy.is_private or not policy.allows_remote_network:
        if not is_loopback_host(host):
            raise PolicyError(
                f"Private policy allows loopback URLs only; refused host {host!r}"
            )
    return url.strip()


def _is_blocked_public_ip(value: str) -> bool:
    addr = _parse_ip(value)
    if addr is None:
        return True
    if addr in _METADATA_IPS:
        return True
    if (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
        or not addr.is_global
    ):
        return True
    return False


def check_public_url(url: str, policy: ChatPolicy) -> str:
    if policy is None or policy.is_private or not policy.allows_web_tools:
        raise PolicyError("Public web fetch is allowed only in connected chats")
    parsed = _parsed_http_url(url)
    host = parsed.hostname
    ips = resolve_host_ips(host)
    if not ips:
        raise PolicyError(f"Could not resolve host {host!r} for public fetch")
    blocked = [ip for ip in ips if _is_blocked_public_ip(ip)]
    if blocked:
        raise PolicyError(
            f"Public fetch refused host {host!r} because it resolves to non-public address {blocked[0]}"
        )
    return url.strip()


def _normalize_peer(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    addr = _parse_ip(value)
    return str(addr) if addr is not None else None


def _socket_peer(sock: Any) -> Optional[str]:
    if sock is None:
        return None
    getter = getattr(sock, "getpeername", None)
    if not callable(getter):
        inner = getattr(sock, "socket", None) or getattr(sock, "_sock", None)
        if inner is not None and inner is not sock:
            return _socket_peer(inner)
        return None
    try:
        peer = getter()
    except OSError:
        return None
    if not peer:
        return None
    return _normalize_peer(str(peer[0]))


def peer_ip_from_response(response: requests.Response) -> Optional[str]:
    cached = getattr(response, "_codechat_peer_ip", None)
    if cached:
        return cached
    raw = getattr(response, "raw", None)
    if raw is None:
        return None
    seen = set()
    stack: List[Any] = [raw]
    while stack:
        obj = stack.pop()
        if obj is None:
            continue
        ident = id(obj)
        if ident in seen:
            continue
        seen.add(ident)
        peer = _socket_peer(getattr(obj, "sock", None))
        if peer:
            return peer
        peer = _socket_peer(obj if hasattr(obj, "getpeername") else None)
        if peer:
            return peer
        for attr in ("_connection", "connection", "_fp", "fp", "raw", "_sock"):
            child = getattr(obj, attr, None)
            if child is not None:
                stack.append(child)
    return None


class _PeerCaptureAdapter(HTTPAdapter):
    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        response = super().send(
            request,
            stream=stream,
            timeout=timeout,
            verify=verify,
            cert=cert,
            proxies=proxies,
        )
        peer = peer_ip_from_response(response)
        response._codechat_peer_ip = peer
        return response


def _header_map(headers: Optional[Any]) -> dict:
    if not headers:
        return {}
    return {str(key): value for key, value in dict(headers).items()}


def _drop_authorization(headers: dict) -> dict:
    return {
        key: value
        for key, value in headers.items()
        if key.lower() != "authorization"
    }


def pin_url(url: str, expected_ips: Sequence[str]) -> Tuple[str, str]:
    """Rewrite URL to a pre-checked IP so a later DNS answer cannot rebind."""
    if not expected_ips:
        raise PolicyError("Could not pin URL without a resolved address")
    parsed = urlparse(url)
    ip = expected_ips[0]
    host = f"[{ip}]" if ":" in ip else ip
    if parsed.port:
        netloc = f"{host}:{parsed.port}"
    else:
        netloc = host
    pinned = parsed._replace(netloc=netloc).geturl()
    header = parsed.hostname or ""
    if parsed.port:
        header = f"{header}:{parsed.port}"
    return pinned, header


def _host_key(url: str) -> Tuple[str, str, Optional[int]]:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    scheme = (parsed.scheme or "").lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, host, port


def _redirect_target(current_url: str, response: requests.Response) -> Optional[str]:
    location = response.headers.get("Location")
    if not location:
        return None
    return urljoin(current_url, location)


def _next_method(method: str, status: int) -> str:
    upper = method.upper()
    if status == 303:
        return "GET"
    if status in (301, 302) and upper not in ("GET", "HEAD"):
        return "GET"
    return upper


def _verify_peer(
    response: requests.Response,
    *,
    policy: ChatPolicy,
    public_only: bool,
    expected_ips: Sequence[str],
) -> None:
    peer = getattr(response, "_codechat_peer_ip", None) or peer_ip_from_response(response)
    if public_only:
        if not peer:
            response.close()
            raise PolicyError("Could not verify the connected peer address for public fetch")
        if _is_blocked_public_ip(peer):
            response.close()
            raise PolicyError(
                f"Public fetch connected to non-public peer {peer}; possible DNS rebinding"
            )
        allowed = {_normalize_peer(ip) for ip in expected_ips}
        if allowed and peer not in allowed:
            response.close()
            raise PolicyError(
                f"Public fetch peer {peer} was not in the pre-checked address set"
            )
        return
    if policy is None or policy.is_private or not policy.allows_remote_network:
        if not peer:
            response.close()
            raise PolicyError("Could not verify the connected peer address under private policy")
        if not is_loopback_ip(peer):
            response.close()
            raise PolicyError(
                f"Private policy connected to non-loopback peer {peer}"
            )


def request(
    method: str,
    url: str,
    policy: ChatPolicy,
    *,
    public_only: bool = False,
    max_redirects: int = 5,
    **kwargs: Any,
) -> requests.Response:
    if max_redirects < 0:
        raise PolicyError("max_redirects must be >= 0")
    kwargs = dict(kwargs)
    kwargs.pop("allow_redirects", None)
    timeout = kwargs.pop("timeout", DEFAULT_TIMEOUT)
    headers = _header_map(kwargs.pop("headers", None))
    proxies = kwargs.pop("proxies", None)
    private = policy is None or policy.is_private or not policy.allows_remote_network
    isolate_env = private or public_only
    if isolate_env:
        proxies = {"http": None, "https": None}

    current_method = (method or "GET").upper()
    current_url = url
    history: List[requests.Response] = []
    session = requests.Session()
    session.trust_env = not isolate_env
    session.cookies.clear()
    adapter = _PeerCaptureAdapter()
    session.mount("http://", adapter)
    session.mount("https://", adapter)

    try:
        for hop in range(max_redirects + 1):
            if public_only:
                check_public_url(current_url, policy)
            else:
                check_url(current_url, policy)
            expected_ips = resolve_host_ips(urlparse(current_url).hostname or "")
            if not public_only and (policy is None or policy.is_private or not policy.allows_remote_network):
                if not expected_ips or not all(is_loopback_ip(ip) for ip in expected_ips):
                    raise PolicyError("Private policy allows loopback URLs only")
            if public_only:
                blocked = [ip for ip in expected_ips if _is_blocked_public_ip(ip)]
                if not expected_ips or blocked:
                    raise PolicyError("Public fetch refused after DNS re-check")

            hop_kwargs = dict(kwargs)
            if current_method in ("GET", "HEAD") and hop > 0:
                hop_kwargs.pop("data", None)
                hop_kwargs.pop("json", None)
                hop_kwargs.pop("files", None)

            pinned_url, host_header = pin_url(current_url, expected_ips)
            hop_headers = dict(headers)
            hop_headers.setdefault("Host", host_header)
            response = session.request(
                current_method,
                pinned_url,
                headers=hop_headers,
                timeout=timeout,
                allow_redirects=False,
                proxies=proxies,
                **hop_kwargs,
            )
            session.cookies.clear()
            _verify_peer(
                response,
                policy=policy,
                public_only=public_only,
                expected_ips=expected_ips,
            )

            if response.status_code not in _REDIRECT_STATUSES:
                response.history = list(history)
                return response

            target = _redirect_target(current_url, response)
            if not target:
                response.history = list(history)
                return response
            if hop >= max_redirects:
                response.close()
                raise PolicyError(f"Exceeded max_redirects ({max_redirects})")

            previous_host = _host_key(current_url)
            next_host = _host_key(target)
            if previous_host[1:] != next_host[1:]:
                headers = _drop_authorization(headers)

            history.append(response)
            current_url = target
            current_method = _next_method(current_method, response.status_code)
        raise PolicyError(f"Exceeded max_redirects ({max_redirects})")
    except Exception:
        session.close()
        raise
    finally:
        session.cookies.clear()


def _httpx_version_tuple(version: str) -> Tuple[int, ...]:
    parts: List[int] = []
    for chunk in str(version).split("."):
        digits = ""
        for char in chunk:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def _require_httpx():
    try:
        import httpx
    except ImportError as exc:
        raise PolicyError("httpx is required for the OpenAI HTTP client") from exc
    version = _httpx_version_tuple(getattr(httpx, "__version__", "0"))
    if version < _OPENAI_HTTPX_CLIENT_MIN:
        raise PolicyError(
            f"httpx {getattr(httpx, '__version__', '?')} is too old for the OpenAI SDK client"
        )
    try:
        import openai  # noqa: F401  # installed SDK uses httpx.Client via http_client=
    except ImportError:
        pass
    return httpx


def httpx_client(policy: ChatPolicy, **kwargs: Any):
    """Build an httpx.Client suitable for openai.OpenAI(http_client=...)."""
    httpx = _require_httpx()
    options = dict(kwargs)
    hooks = dict(options.pop("event_hooks", None) or {})
    request_hooks = list(hooks.get("request") or [])
    response_hooks = list(hooks.get("response") or [])

    def _guard_request(request: Any) -> None:
        url = str(request.url)
        check_url(url, policy)
        expected_ips = resolve_host_ips(urlparse(url).hostname or "")
        if policy is None or policy.is_private or not policy.allows_remote_network:
            if not expected_ips or not all(is_loopback_ip(ip) for ip in expected_ips):
                raise PolicyError("Private policy allows loopback URLs only")
        pinned, host_header = pin_url(url, expected_ips)
        request.url = httpx.URL(pinned)
        request.headers["Host"] = host_header

    def _guard_response(response: Any) -> None:
        if policy is None or policy.is_private or not policy.allows_remote_network:
            peer = None
            stream = getattr(response, "stream", None) or getattr(response, "extensions", {})
            network_stream = None
            if isinstance(stream, dict):
                network_stream = stream.get("network_stream")
            getter = getattr(network_stream, "get_extra_info", None)
            if callable(getter):
                try:
                    info = getter("peername") or getter("socket")
                    if info and not isinstance(info, tuple):
                        info = info.getpeername()
                    if isinstance(info, tuple) and info:
                        peer = str(info[0])
                except Exception:
                    peer = None
            if peer and not is_loopback_ip(peer):
                raise PolicyError(f"Private policy connected to non-loopback peer {peer}")

    request_hooks.insert(0, _guard_request)
    response_hooks.insert(0, _guard_response)
    private = policy is None or policy.is_private or not policy.allows_remote_network
    if private:
        options["trust_env"] = False
        options["follow_redirects"] = False
    else:
        options.setdefault("follow_redirects", False)
        options.setdefault("trust_env", True)

    client_cls = httpx.Client
    if private:
        class _NoPersistClient(httpx.Client):
            def send(self, request, *args, **send_kwargs):
                response = super().send(request, *args, **send_kwargs)
                self.cookies.clear()
                return response

        client_cls = _NoPersistClient

    return client_cls(
        event_hooks={"request": request_hooks, "response": response_hooks},
        **options,
    )
