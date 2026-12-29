"""Local CA and HTTPS certificate for the phone chat server."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Iterable, List

from phone.lan import lan_addresses, primary_lan_ip
from phone.paths import cert_dir


def openssl_bin() -> str:
    found = shutil.which("openssl")
    if found:
        return found
    candidates = [
        Path(r"C:\Program Files\Git\usr\bin\openssl.exe"),
        Path(r"C:\Program Files\Git\mingw64\bin\openssl.exe"),
        Path("/usr/bin/openssl"),
        Path("/usr/local/bin/openssl"),
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    raise RuntimeError("OpenSSL is required to make the local phone HTTPS certificate.")


def _run(args: List[str]) -> None:
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "openssl failed").strip()
        raise RuntimeError(detail)


def ca_cert_path() -> Path:
    return cert_dir() / "ca.crt"


def server_cert_path() -> Path:
    return cert_dir() / "server.crt"


def server_key_path() -> Path:
    return cert_dir() / "server.key"


def _san_names(ips: Iterable[str]) -> str:
    lines = ["DNS.1 = localhost", "IP.1 = 127.0.0.1"]
    index_ip = 2
    index_dns = 2
    seen = {"127.0.0.1", "localhost"}
    for ip in ips:
        if ip in seen:
            continue
        seen.add(ip)
        lines.append(f"IP.{index_ip} = {ip}")
        index_ip += 1
        lines.append(f"DNS.{index_dns} = {ip}")
        index_dns += 1
    return "\n".join(lines)


def _write_san(path: Path, ips: Iterable[str]) -> None:
    path.write_text(
        "\n".join(
            [
                "[req]",
                "distinguished_name = req_distinguished_name",
                "[req_distinguished_name]",
                "[v3_req]",
                "basicConstraints = CA:FALSE",
                "keyUsage = digitalSignature, keyEncipherment",
                "extendedKeyUsage = serverAuth",
                "subjectAltName = @alt_names",
                "[alt_names]",
                _san_names(ips),
                "",
            ]
        ),
        encoding="utf-8",
    )


def _cert_covers(cert_path: Path, ip: str) -> bool:
    if not cert_path.is_file():
        return False
    result = subprocess.run(
        [openssl_bin(), "x509", "-in", str(cert_path), "-noout", "-text"],
        capture_output=True,
        text=True,
        check=False,
    )
    text = result.stdout or ""
    return ip in text and "DNS:localhost" in text.replace(" ", "")


def ensure_certs(force: bool = False) -> dict:
    openssl = openssl_bin()
    root = cert_dir()
    ca_key = root / "ca.key"
    ca_crt = ca_cert_path()
    server_key = server_key_path()
    server_csr = root / "server.csr"
    server_crt = server_cert_path()
    san = root / "san.cnf"
    ips = lan_addresses() or [primary_lan_ip()]
    primary = primary_lan_ip()
    if primary not in ips:
        ips.insert(0, primary)

    if force or not ca_key.is_file() or not ca_crt.is_file():
        _run([openssl, "genrsa", "-out", str(ca_key), "4096"])
        _run(
            [
                openssl,
                "req",
                "-x509",
                "-new",
                "-nodes",
                "-key",
                str(ca_key),
                "-sha256",
                "-days",
                "3650",
                "-out",
                str(ca_crt),
                "-subj",
                "/CN=CodeChat Phone Local CA",
            ]
        )

    need_server = force or not server_key.is_file() or not _cert_covers(server_crt, primary)
    if need_server:
        _write_san(san, ips)
        _run([openssl, "genrsa", "-out", str(server_key), "2048"])
        _run(
            [
                openssl,
                "req",
                "-new",
                "-key",
                str(server_key),
                "-out",
                str(server_csr),
                "-subj",
                "/CN=CodeChat Phone",
            ]
        )
        serial = root / "ca.srl"
        args = [
            openssl,
            "x509",
            "-req",
            "-in",
            str(server_csr),
            "-CA",
            str(ca_crt),
            "-CAkey",
            str(ca_key),
            "-out",
            str(server_crt),
            "-days",
            "825",
            "-sha256",
            "-extfile",
            str(san),
            "-extensions",
            "v3_req",
        ]
        if serial.is_file():
            args.extend(["-CAserial", str(serial)])
        else:
            args.extend(["-CAcreateserial"])
        _run(args)

    if os.name != "nt":
        os.chmod(ca_key, 0o600)
        os.chmod(server_key, 0o600)

    return {
        "ca_cert": str(ca_crt),
        "server_cert": str(server_crt),
        "server_key": str(server_key),
        "lan_ip": primary,
    }
