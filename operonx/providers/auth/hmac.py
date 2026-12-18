"""``api_type: hmac`` — sign each request with a shared secret (HMAC-SHA256).

    auth:binance:
      api_type: hmac
      key: ${BINANCE_API_KEY:}
      secret: ${BINANCE_API_SECRET:}
      key_header: X-MBX-APIKEY        # the key sent as this header
      timestamp_param: timestamp      # ms since the epoch, added before signing
      params: {recvWindow: 10000}     # added before signing
      signature_param: signature      # sha256 over the query string as sent

The query string the request already has is kept as it is sent; the timestamp, then
``params``, are appended, the whole is signed, and the signature goes last. Nothing is fetched:
the signer has no token and no thread.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any
from urllib.parse import urlencode

from .config import HmacConfig

__all__ = ["AuthDenied", "HmacSigner"]


class AuthDenied(Exception):
    """An ``auth:`` resource cannot sign or authorise a request (no key, no secret): the call
    fails ``denied`` (its ``status_code`` is 401) before anything is sent."""

    status_code = 401


def _now_ms() -> int:
    """Milliseconds since the epoch (a test fixes it)."""
    return int(time.time() * 1000)


class HmacSigner:
    """An ``auth:`` resource with ``api_type: hmac``: :meth:`apply` signs a request."""

    def __init__(self, config: HmacConfig, name: str = "") -> None:
        self.config = config
        self.name = name

    def apply(self, request: Any) -> Any:
        """Sign *request* (an ``httpx.Request``) in place and give it back."""
        c = self.config
        if not c.key or not c.secret:
            missing = " and ".join(n for n in ("key", "secret") if not getattr(c, n))
            raise AuthDenied(
                f"{self.name or 'auth'}: no {missing} to sign the request with; set it in "
                "resources.yaml (from the environment)"
            )
        added = []
        if c.timestamp_param:
            added.append((c.timestamp_param, _now_ms()))
        added += list(c.params.items())
        query = request.url.query.decode("ascii")
        if added:
            query = f"{query}&{urlencode(added)}" if query else urlencode(added)
        signature = hmac.new(c.secret.encode(), query.encode(), hashlib.sha256).hexdigest()
        signed = urlencode([(c.signature_param, signature)])
        query = f"{query}&{signed}" if query else signed
        request.url = request.url.copy_with(query=query.encode("ascii"))
        if c.key_header:
            request.headers[c.key_header] = c.key
        return request
