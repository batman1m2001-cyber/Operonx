# http

Calls an API the project does not own, and uses the answer (`HttpOp`).

## Use when
- The flow always makes this call and reads the answer.

## Not when
- One way, the answer unused: `notify`.
- An agent chooses when to call it: give it to the agent as a tool.
- You serve an endpoint: that is a `ServiceOp` with `http(...)`, not this block.

<!-- facts -->

## Config
```yaml file=resources.yaml
http:binance:
  base_url: https://api.binance.com
  headers: {X-MBX-APIKEY: "${BINANCE_API_KEY}"}
  auth: auth:binance  # optional: a token fetched for you
  verify_ssl: true  # false: a certificate the image cannot check
```

## Example
Not run in the tests: it needs the API.
```python norun
from operonx import END, START, Outside, graph, transform

BINANCE = Outside("binance", "The exchange's API.", resource="http:binance")


@transform
def ask(symbol: str) -> dict:
    return {"query": {"symbol": symbol}}


@graph
def price(symbol):
    q = ask(symbol=symbol)
    got = BINANCE.call(method="GET", path="/api/v3/ticker/price", query=q["query"])
    START >> q >> got >> END  # out: status, body, headers
```

## Pitfalls
- Build a dict input in a `transform`, never a dict of Refs in the call.
- Status not 2xx fails: 401/403 `denied`, 404 `not_found`, 429 `limit`, 5xx `transport`.
- Only GET is retried by default; another method needs `idempotent=True`.

<!-- neighbours: notify, queue, auth -->
