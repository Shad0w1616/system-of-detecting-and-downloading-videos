"""Validation for every external URL fetched by the agent."""
import ipaddress
import socket
from urllib.parse import urlparse


def validate_external_url(url, allow_private=False, resolver=socket.getaddrinfo):
    parsed = urlparse(url)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError('Invalid media URL')
    try:
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    except ValueError as exc:
        raise ValueError('Invalid media URL') from exc
    try:
        addresses = {ipaddress.ip_address(entry[4][0])
                     for entry in resolver(parsed.hostname, port, type=socket.SOCK_STREAM)}
    except (OSError, ValueError) as exc:
        raise OSError('Media host cannot be resolved') from exc
    if not addresses:
        raise OSError('Media host cannot be resolved')
    if not allow_private and any(not address.is_global for address in addresses):
        raise ValueError('Media URL resolves to a non-public address')
    return parsed
