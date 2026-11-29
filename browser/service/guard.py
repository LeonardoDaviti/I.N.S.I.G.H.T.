"""Where the browser may go: INSIGHT's rule (backend ingestion/http.py, is_public_address) before every navigation.

A host must resolve only to globally routable addresses (not private, loopback, link-local, CGNAT, reserved or
multicast; an IPv4 address written as IPv6 judged as the IPv4 one). BROWSER_ALLOW_HOSTS names hosts allowed anyway
(the service's tests: a local test site). Lightpanda also blocks private addresses for every request a page makes
(--block-private-networks), the allowed hosts' addresses exempted.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import urllib.parse
from typing import FrozenSet, List


class Refused(Exception):
    """An address the browser never opens: not http(s), not resolving, or not public."""


def allowed_hosts() -> FrozenSet[str]:
    return frozenset(h.strip().lower() for h in os.getenv("BROWSER_ALLOW_HOSTS", "").split(",") if h.strip())


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def resolve(host: str) -> List[str]:
    try:
        return list(dict.fromkeys(i[4][0] for i in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)))
    except OSError as exc:
        raise Refused(f"cannot resolve {host}: {exc}") from None


def host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")


def check(url: str) -> str:
    """The url's host when the browser may open it; else Refused."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise Refused(f"not a web address: {url[:200]}")
    host = host_of(url)
    found = resolve(host)
    if not found:
        raise Refused(f"cannot resolve {host}")
    if host not in allowed_hosts() and not all(is_public_address(a) for a in found):
        raise Refused(f"{host} is not a public host")
    return host


def exempt_cidrs() -> List[str]:
    """Lightpanda's exemptions from --block-private-networks: the allowed hosts' addresses."""
    out: List[str] = []
    for host in sorted(allowed_hosts()):
        try:
            for address in resolve(host):
                out.append(f"-{address}/{128 if ':' in address else 32}")
        except Refused:
            continue
    return out
