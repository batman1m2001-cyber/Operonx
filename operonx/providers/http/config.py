"""HTTP resource configuration (``http:<name>``)."""

from typing import ClassVar, Dict, Optional

from pydantic import field_validator

from operonx.core.utils import YamlModel


class HttpConfig(YamlModel):
    """An API the project does not own: ``http:binance`` in ``resources.yaml``.

    ::

        http:binance:
          base_url: https://api.binance.com
          headers:
            X-MBX-APIKEY: ${BINANCE_API_KEY}
          rate_limit: {per_second: 10}

        http:lakehouse:
          base_url: https://workspace.cloud.databricks.com/api/2.0
          auth: auth:databricks

    Attributes:
        base_url: Where every path of the block is joined to.
        headers: Sent with every call (a key from the environment goes here, as ``${VAR}``).
            A call's own ``headers`` input is added over them.
        timeout: Seconds one call may take before it fails with type ``timeout``.
        auth: An ``auth:<name>`` resource, applied to every call (``apply(request)``): a
            keycloak or oauth2 one adds ``Authorization: Bearer`` with its token, fetched and
            renewed by it; an hmac one signs the query string. A plain key from the
            environment is a header instead.
        verify_ssl: Check the server's TLS certificate (the default). ``false`` for a host
            whose certificate the image cannot check (a private CA, an inspecting proxy):
            the calls are then open to whoever sits on the path, headers and keys included.
        keepalive: How many connections stay open between calls (httpx keeps 20 when unset):
            more for an API many runs call at once, so a call does not open a new one.
        follow_redirects: Follow a 3xx answer to its ``Location`` (the default; up to 20,
            then the call fails with type ``invalid``). ``false`` gives the 3xx as the
            answer, which a call not counting it ok then raises. With ``auth:`` a redirect
            to another host is refused (same ``invalid`` failure): a signed or bearer
            request is never re-sent to a host the resource does not name.

    ``rate_limit:`` is the hub's, as on any resource.
    """

    _category: ClassVar[str] = "http"

    base_url: str
    headers: Dict[str, str] = {}
    timeout: float = 30.0
    auth: Optional[str] = None
    verify_ssl: bool = True
    keepalive: Optional[int] = None
    follow_redirects: bool = True

    @field_validator("auth")
    @classmethod
    def _an_auth_resource(cls, value: Optional[str]) -> Optional[str]:
        from operonx.core.registry.resource_hub import TOKEN_REF_PREFIXES

        if value is not None and value.partition(":")[0] not in TOKEN_REF_PREFIXES:
            raise ValueError(f"auth: names an auth:<name> resource, not {value!r}")
        return value
