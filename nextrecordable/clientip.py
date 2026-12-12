"""Which client a request counts against, for the per-client daily limits.

The free lookups (20 a day) and key-recovery requests (5 a day) are counted
per client address. Behind the bundled Caddy proxy that address arrives in
X-Forwarded-For; anywhere else the header is just text the client sent.
"""

from __future__ import annotations

import ipaddress

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

# Who may set X-Forwarded-For: loopback and private networks, which covers the
# bundled Caddy container on the Compose network. Override with a comma list of
# addresses or CIDRs in NEXTRECORDABLE_TRUSTED_PROXIES ("none" trusts no one).
DEFAULT_TRUSTED_PROXIES = ("127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                           "fc00::/7")


def parse_trusted_proxies(value: str | None) -> list[Network]:
    if value is None or not value.strip():
        items: tuple[str, ...] | list[str] = DEFAULT_TRUSTED_PROXIES
    elif value.strip().lower() == "none":
        return []
    else:
        items = [v.strip() for v in value.split(",") if v.strip()]
    return [ipaddress.ip_network(v, strict=False) for v in items]


def _trusted(addr: str, networks: list[Network]) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(ip in n for n in networks)


def client_address(peer: str | None, forwarded_for: str,
                   trusted: list[Network]) -> str:
    """The address per-client limits count against.

    X-Forwarded-For is only believed when the connection comes from a trusted
    proxy, and then the right-most address the proxies did not add is used.
    The left-most entry is whatever the client typed: counting by it let anyone
    reset the free-lookup and key-recovery limits by sending a new header with
    each request, whenever the app was reachable without Caddy in front.
    """
    peer = peer or "unknown"
    if not forwarded_for or not _trusted(peer, trusted):
        return peer
    hops = [h.strip() for h in forwarded_for.split(",") if h.strip()]
    for hop in reversed(hops):
        if not _trusted(hop, trusted):
            return hop
    return hops[0] if hops else peer
