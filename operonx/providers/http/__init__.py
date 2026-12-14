"""The backend of an ``http:<name>`` resource: an API the project does not own.

Its block is :class:`operonx.providers.ops.http.HttpOp`. The client is ``httpx``'s, made
when a call first needs it (``pip install operonx[providers]``).
"""

from operonx.providers.http.config import HttpConfig

__all__ = ["HttpConfig", "create_http"]


def create_http(config: HttpConfig):
    """The client of an ``http:`` resource."""
    from operonx.providers.http.client import HttpClient

    return HttpClient(config)
