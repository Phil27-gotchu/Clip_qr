"""Common interface for direct and encrypted-relay receive links."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


class LinkError(RuntimeError):
    """A link could not be established or used safely."""


@runtime_checkable
class Link(Protocol):
    """Small common surface consumed by the receiver controller."""

    kind: str
    label: str

    def send(self, data: str | bytes) -> None:
        """Send one application text or binary message over this link."""

    async def close(self) -> None:
        """Close the link and release its resources."""

    def is_open(self) -> bool:
        """Return True only when the path is authenticated and ready."""

    def route_ok(self) -> bool:
        """Return True when the active path still satisfies routing policy."""
