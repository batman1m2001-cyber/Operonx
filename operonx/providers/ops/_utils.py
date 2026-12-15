"""Shared helpers for provider ops."""

from operonx.core.registry import ResourceHub


def resolve_hub() -> ResourceHub:
    """Return the active ResourceHub singleton.

    Raises ``RuntimeError`` if no hub has been loaded. Construct an
    ``Operon`` engine to install one.
    """
    return ResourceHub.instance()


def resource_key(resource: str, category: str) -> str:
    """The hub key of a block's resource: ``"<category>:<name>"``. A resource written with its
    category (``embed:bge``) is kept as it is written; a bare name (``bge``) gets *category*."""
    head, sep, _ = str(resource).partition(":")
    if sep and head == category:
        return str(resource)
    return f"{category}:{resource}"
