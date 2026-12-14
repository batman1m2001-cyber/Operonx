"""Shared helpers for provider ops."""

from operonx.core.registry import ResourceHub
from operonx.core.registry.config_registry import RENAMED_CATEGORIES


def resolve_hub() -> ResourceHub:
    """Return the active ResourceHub singleton.

    Raises ``RuntimeError`` if no hub has been loaded. Construct an
    ``Operon`` engine to install one.
    """
    return ResourceHub.instance()


def resource_key(resource: str, category: str) -> str:
    """The hub key of a block's resource: ``"<category>:<name>"``. A resource written with its
    category (``embed:bge``) or with the category's 1.57 name (``embedding:bge``) is kept as it
    is written, and the hub finds it under either name; a bare name (``bge``) gets *category*."""
    head, sep, _ = str(resource).partition(":")
    if sep and (head == category or RENAMED_CATEGORIES.get(head) == category):
        return str(resource)
    return f"{category}:{resource}"
