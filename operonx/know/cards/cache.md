# cache

A value kept for a while that may be lost: it has a time to live (ttl).

## Use when
- A value is costly to get again (a key, a token, an answer) and may expire.

## Not when
- It must not be lost: `store`.
- It lives only for one run: `session`.
- You want to memoise a block in the process: `cache=` on that block.

<!-- facts -->

## Config
```yaml file=resources.yaml
cache:main:
  api_type: memory  # redis is to come
  ttl: 3600         # seconds, unless the set says ttl=
```

## Example
```python
import asyncio

from operonx import END, START, ExecOp, bootstrap, graph
from operonx.providers.ops.cache import CacheOp


@graph
def keep_and_read(key):
    kept = CacheOp.of(resource="cache:main", verb="set", key=key, value="abc", ttl=60)
    got = CacheOp.of(resource="cache:main", verb="get", key=key)
    START >> kept >> got >> END


bootstrap()
out = asyncio.run(ExecOp(keep_and_read, params={"key": None}).run(inputs={"key": "msn:key"}))
assert (out["hit"], out["value"]) == (True, "abc")
```

## Pitfalls
- A miss is not a failure: `hit` is False and `value` is None. Branch on `hit`.
- Every verb may be retried (`retry=`); none is retried unless asked.

<!-- neighbours: store, session, memory -->
