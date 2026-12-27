# Dependency backend workflow

The backend workflow is a private, fixture-only dependency service. It lets a
reviewed app adapter exercise deterministic HTTP requests, fixture time and
state transitions before a device or guest is involved.

```sh
python3 -B -m scripts.workflows backend \
  --input examples/workflows/backend-record.json
python3 -B -m scripts.workflows backend \
  --input examples/workflows/backend-replay.json
```

The installed binary uses the same command after rebuilding:

```sh
ashnazg workflow backend --input examples/workflows/backend-record.json
```

`argv[0]` is the registered `backend` verb. A record request starts one fresh
service bound to an ephemeral `127.0.0.1` port, sends the declared requests in
order, and closes the service before returning. The port is never included in
the receipt. A replay request consumes its `recording` rows in order and does
not create a socket, read a file other than the input, or contact an upstream.

## Request contract

The input has `schema: 1`, an opaque `run_id`, `mode` (`record` or `replay`),
an Ashnazg-owned `fixture` identifier, a fixture `clock`, and a bounded
`requests` list. Each request has an HTTP method, a local path, optional safe
headers/body, and an optional injected fault. `clock.advances` and a request's
`advance` value are logical seconds; they never change the host clock or a
harness deadline.

The owned fixture exposes only these routes:

* `GET /v1/state` and `GET /v1/config` return the current revision, values and
  fixture time.
* `POST`, `PUT` or `PATCH /v1/write` requires `key`, `value` and the current
  `revision`. A stale revision returns `409 conflicting_write` and never
  mutates state.

The supported injected faults are `offline` (503), `timeout` (a delayed 504),
`expired_auth` (401), and `conflicting_write` (409). The receipt reports the
fixed reason code and preserves the response row; no retry or fallback is
performed after a fault. Every run starts from `initial_state` and verifies
that its private state resets after cleanup.

## Record/replay boundary

Recordings contain only canonical method, local path, allow-listed headers,
JSON body, status and allow-listed response headers/body. Replay compares the
whole next request, including order and JSON value types, and fails closed on a mismatch,
missing row or unconsumed row. This makes a race or write conflict reproducible
without a model, account or service process.

An explicit `upstream` is optional and must be an unauthenticated `http://`
URL with a literal loopback IP (`127.0.0.1` or `::1`) plus
`allow_loopback: true`. Hostnames, redirects, public addresses, HTTPS,
userinfo, query strings and fragments are rejected. Credentials and
credential-shaped text are rejected before a request is sent and are never
redacted into a receipt after the fact. The workflow has no public-network or
SSRF mode.

An explicit upstream reports `loopback_upstream`. Reset verification covers
only the local state model in that mode. The workflow never resets a service
it does not own. Replay rejects injected adapters.

The receipt is evidence of a synthetic/loopback backend only. It includes
`live_execution`, `network_calls: 0`, `external_calls: 0`, reset and cleanup
checks, ordered logical events, the sanitized recording and final fixture
state. It does not establish normal-guest parity, app compatibility or a
production service result.

The focused suite includes 128 deterministic fault trials, concurrent isolated
runs, replay-without-socket coverage, credential/public-upstream rejection and
CLI coverage:

```sh
  python3 -B -m unittest -v tests.test_workflow_backend
```
