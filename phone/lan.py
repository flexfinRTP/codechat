"""LAN address, bind host, and a local-subnet firewall rule for the phone server."""

from __future__ import annotations

import ipaddress
import os
import socket
import subprocess
from typing import List, Optional


PHONE_PORT = int(os.getenv("CODECHAT_PHONE_PORT") or "5443")
SETUP_PORT = int(os.getenv("CODECHAT_PHONE_SETUP_PORT") or "5080")
FIREWALL_RULE = "CodeChat Phone LAN"


def _is_usable_lan(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    if not addr.is_private:
        return False
    # Hyper-V / WSL adapters are private but phones cannot use them.
    if ip.startswith("172.17.") or ip.startswith("172.18.") or ip.startswith("172.19."):
        return False
    return True


def lan_addresses() -> List[str]:
    found: List[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if _is_usable_lan(ip) and ip not in found:
                found.append(ip)
    except OSError:
        pass
    if os.name == "nt" and not found:
        try:
            import subprocess

            output = subprocess.run(
                ["ipconfig"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout or ""
            for line in output.splitlines():
                if "IPv4" not in line:
                    continue
                ip = line.split(":")[-1].strip()
                if _is_usable_lan(ip) and ip not in found:
                    found.append(ip)
        except OSError:
            pass
    found.sort(key=lambda item: (0 if item.startswith("192.168.") else 1, item))
    return found


def primary_lan_ip() -> str:
    override = (os.getenv("CODECHAT_PHONE_HOST") or "").strip()
    if override:
        return override
    addresses = lan_addresses()
    if not addresses:
        raise RuntimeError("No LAN IPv4 address found. Connect this PC to Wi-Fi.")
    return addresses[0]


def host_allowed(host_header: str) -> bool:
    host = (host_header or "").strip().lower()
    if not host:
        return False
    if host.startswith("["):
        end = host.find("]")
        name = host[1:end] if end != -1 else host
    elif host.count(":") == 1:
        name = host.rsplit(":", 1)[0]
    else:
        name = host
    if name in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        addr = ipaddress.ip_address(name)
    except ValueError:
        return False
    return bool(addr.is_private or addr.is_loopback)


def ensure_firewall_rule(port: int = PHONE_PORT) -> Optional[str]:
    """Allow inbound TCP on the phone port from the local subnet. Best effort."""
    if os.name != "nt":
        return None
    check = subprocess.run(
        ["netsh", "advfirewall", "firewall", "show", "rule", f"name={FIREWALL_RULE}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if check.returncode == 0 and FIREWALL_RULE in (check.stdout or ""):
        return "present"
    added = subprocess.run(
        [
            "netsh",
            "advfirewall",
            "firewall",
            "add",
            "rule",
            f"name={FIREWALL_RULE}",
            "dir=in",
            "action=allow",
            "protocol=TCP",
            f"localport={port},{SETUP_PORT}",
            "remoteip=LocalSubnet",
            "profile=any",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if added.returncode == 0:
        return "added"
    detail = (added.stderr or added.stdout or "firewall rule was not added").strip()
    return detail
