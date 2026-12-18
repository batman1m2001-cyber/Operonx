# call an outside API

The flow calls an API the project does not own and uses the answer. The card:
`operonx know http`.

1. [easy] Declare it in `resources.yaml`: `http:<name>` with `base_url`, and `headers`
   with keys as `${VAR}`. A token the API hands out: an `auth:` resource (`operonx know auth`).
2. [easy] Declare it once in code: `API = Outside("<name>", "One sentence.",
   resource="http:<name>")`.
3. [easy] Build the query or body in a `transform`: it returns `{"query": {...}}`.
4. [easy] Call it: `got = API.call(method="GET", path="/x/{id}", params=p["params"],
   query=q["query"])`. Outputs: `status`, `body`, `headers`.
5. [hard] A write (POST, PUT): add `idempotent=True` only if a second call does no harm;
   else it is never retried.
6. [hard] Handle a failure: 401/403 `denied`, 404 `not_found`, 429 `limit`, 5xx
   `transport` (`operonx know handle a failure`).
7. [easy] Test against a local stand-in server, never the real API.
