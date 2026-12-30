"""Check both the gateway peer and the viewer forwarded by the trusted distribution."""

import hmac
from ipaddress import ip_address, ip_network

from domain_models import Problem
from memo import audit


def load_blacklist(value):
    return tuple(ip_network(entry.strip(), strict=False) for entry in value.split(",") if entry.strip())


def check_client(request, settings):
    peer = request.client.host if request.client else ""
    gateway = "gateway_request_id" in request.scope
    secret = settings["edge_secret"]
    trusted = gateway and bool(secret) and hmac.compare_digest(
        secret.encode(), request.headers.get("X-Memo-Origin", "").encode())
    addresses = [peer]
    if gateway and (trusted or not secret):
        try:
            addresses.append(str(ip_address(request.headers.get("X-Memo-Viewer-IP", ""))))
        except ValueError:
            pass
    request.state.client = audit.client_details(request.headers, addresses[-1] if trusted else peer, edge=trusted)
    request.state.address = addresses[-1]
    for address in addresses:
        if address and any(ip_address(address) in network for network in settings.get("blocked", ())):
            raise Problem("Access denied", 403)
