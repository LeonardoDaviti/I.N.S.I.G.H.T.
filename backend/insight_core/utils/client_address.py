"""Who is asking, for the routes only the owner's own devices may reach (0293: the browser's login window).

`client_ip(peer, headers)`: the direct peer's address, unless the peer is INSIGHT's own frontend (its nginx proxies
/api: frontend/nginx.conf sets X-Real-IP to the address it saw), when that header is the client. A forwarded header
from any other peer is ignored (anyone can send one). The frontend is known by its compose name
(INSIGHT_TRUSTED_PROXY_HOSTS, default "frontend"), resolved at each ask.

`from_own_device(peer, headers)`: whether that address is in INSIGHT_LOGIN_ALLOWED_NETS (default: loopback, and
Tailscale's 100.64.0.0/10 and fd7a:115c:a1e0::/48). Everything else (the LAN, the internet) is refused.
"""
from __future__ import annotations

import ipaddress
import os
import socket
from typing import Iterable, List, Mapping, Optional

DEFAULT_ALLOWED = "127.0.0.0/8,::1/128,100.64.0.0/10,fd7a:115c:a1e0::/48"
DEFAULT_PROXIES = "frontend"


def _nets(text: str) -> List[ipaddress._BaseNetwork]:
    out = []
    for item in text.split(","):
        item = item.strip()
        if item:
            out.append(ipaddress.ip_network(item, strict=False))
    return out


def allowed_nets(env: Optional[Mapping[str, str]] = None) -> List[ipaddress._BaseNetwork]:
    env = os.environ if env is None else env
    return _nets(env.get("INSIGHT_LOGIN_ALLOWED_NETS") or DEFAULT_ALLOWED)


def proxy_addresses(env: Optional[Mapping[str, str]] = None, resolve=socket.getaddrinfo) -> set:
    env = os.environ if env is None else env
    found = set()
    for host in (env.get("INSIGHT_TRUSTED_PROXY_HOSTS") or DEFAULT_PROXIES).split(","):
        host = host.strip()
        if not host:
            continue
        try:
            found.update(_plain(info[4][0]) for info in resolve(host, None))
        except OSError:
            continue
    return found


def _plain(address: str) -> str:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return str(ip)


def client_ip(peer: Optional[str], headers: Mapping[str, str], *, proxies: Optional[Iterable[str]] = None) -> Optional[str]:
    if not peer:
        return None
    try:
        peer = _plain(peer)
    except ValueError:
        return None
    trusted = set(proxies) if proxies is not None else proxy_addresses()
    if peer in trusted:
        forwarded = (headers.get("x-real-ip") or "").strip() or \
            (headers.get("x-forwarded-for") or "").split(",")[-1].strip()
        try:
            return _plain(forwarded) if forwarded else None
        except ValueError:
            return None
    return peer


def from_own_device(peer: Optional[str], headers: Mapping[str, str], *, proxies: Optional[Iterable[str]] = None,
                    env: Optional[Mapping[str, str]] = None) -> bool:
    address = client_ip(peer, headers, proxies=proxies)
    if address is None:
        return False
    ip = ipaddress.ip_address(address)
    return any(ip in net for net in allowed_nets(env) if net.version == ip.version)
