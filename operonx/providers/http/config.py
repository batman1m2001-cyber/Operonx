"""HTTP resource configuration (``http:<name>``)."""

from typing import ClassVar, Dict

from operonx.core.utils import YamlModel


class HttpConfig(YamlModel):
    """An API the project does not own: ``http:binance`` in ``resources.yaml``.

    ::

        http:binance:
          base_url: https://api.binance.com
          headers:
            X-MBX-APIKEY: ${BINANCE_API_KEY}
          rate_limit: {per_second: 10}

    Attributes:
        base_url: Where every path of the block is joined to.
        headers: Sent with every call (a key from the environment goes here, as ``${VAR}``).
            A call's own ``headers`` input is added over them.
        timeout: Seconds one call may take before it fails with type ``timeout``.

    ``rate_limit:`` is the hub's, as on any resource.
    """

    _category: ClassVar[str] = "http"

    base_url: str
    headers: Dict[str, str] = {}
    timeout: float = 30.0
