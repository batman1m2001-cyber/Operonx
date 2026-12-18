# auth

Who may call, and the token to call out with. PLANNED: no block yet. Today it is an
`auth:` resource that an `http:` or a model resource names.

## Use when
- An API takes a token it hands out itself (OAuth2, Keycloak).
- An API wants each request signed with a shared secret: `api_type: hmac`.

## Not when
- A fixed key in a header: `headers:` on the `http:` resource.
- A rule on data: `check`.

<!-- facts -->

## Config
```yaml file=resources.yaml
auth:databricks:
  api_type: oauth2  # or keycloak
  token_url: https://workspace.cloud.databricks.com/oidc/v1/token
  client_id: ${DATABRICKS_CLIENT_ID}
  client_secret: ${DATABRICKS_CLIENT_SECRET}
http:workspace:
  base_url: https://workspace.cloud.databricks.com
  auth: auth:databricks  # each call carries Authorization: Bearer <token>
```

## Example
Not run in the tests: it needs the token server.
```python norun
from operonx import END, START, graph
from operonx.providers.ops.http import HttpOp


@graph
def jobs():
    got = HttpOp.of(resource="http:workspace", method="GET", path="/api/2.1/jobs/list")
    START >> got >> END
```

## Pitfalls
- The token is fetched and refreshed for you; never fetch it in code.
- A model resource names it the same way: `api_key: auth:<name>`.
- hmac: an empty `key` or `secret` fails `denied` before anything is sent.
- Tests: `operonx.testing.fake_http(key, answers)` keeps the signed requests.

<!-- neighbours: http -->
