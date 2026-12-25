"""LAN share readiness checks."""

from __future__ import annotations

import http.client
import ipaddress
from urllib.parse import urlsplit


def verify_local_share(url: str, expected_size: int) -> None:
    """Confirm the local share token is serving the expected file via HEAD.

    This only checks the host machine's route to its own bound address. It
    cannot establish that another device or the wider LAN can reach the link.
    """
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "http" or not parsed.netloc or parsed.username is not None:
            raise ValueError("expected an HTTP URL with an IP address")
        if parsed.query or parsed.fragment or not parsed.path or parsed.path == "/":
            raise ValueError("expected a token URL without query or fragment")
        address = parsed.hostname
        if address is None:
            raise ValueError("missing server address")
        ipaddress.ip_address(address)
        port = parsed.port or 80
        # HTTPConnection accepts bare IPv6 literals, but scoped IPv6 URLs
        # would make the interface selection ambiguous here.
        if "%" in address:
            raise ValueError("scoped IP addresses are not supported")
    except (ValueError, TypeError) as error:
        raise OSError(f"Cannot verify local share: invalid HTTP/IP address ({error}).") from error

    connection = None
    try:
        connection = http.client.HTTPConnection(address, port, timeout=2)
        connection.request("HEAD", parsed.path)
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f"Local share check failed: server returned HTTP {response.status}.")
        length = response.getheader("Content-Length")
        if length is None:
            raise OSError("Local share check failed: server did not provide Content-Length.")
        try:
            actual_size = int(length)
        except (TypeError, ValueError) as error:
            raise OSError("Local share check failed: invalid Content-Length.") from error
        if actual_size != expected_size:
            raise OSError(
                f"Local share check failed: expected {expected_size} bytes, server reports {actual_size}."
            )
    except OSError as error:
        if isinstance(error, (TimeoutError, ConnectionError)) or not str(error).startswith("Local share check failed:"):
            raise OSError(f"Could not reach the local share at {address}:{port}: {error}") from error
        raise
    except http.client.HTTPException as error:
        raise OSError(f"Could not verify the local share at {address}:{port}: invalid HTTP response ({error}).") from error
    finally:
        if connection is not None:
            connection.close()
