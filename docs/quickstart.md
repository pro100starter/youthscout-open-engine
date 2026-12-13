# Quickstart

## Install and run offline

Use Linux with Python 3.11 or newer. From the source root:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
youthscout-engine --help
youthscout-engine demo --state-dir ./demo-state
```

No Telegram token, Hermes or AI service is needed. The synthetic demo is offline
and must report zero real Telegram publications. Its state is disposable; do not
include `demo-state/` or any other runtime database in a source release.

To install hash-pinned runtime dependencies, use `requirements.lock`:

```sh
python -m pip install --require-hashes -r requirements.lock
python -m pip install --no-deps .
```

The full development lock is `uv.lock`; `requirements-dev.lock` is a hash-pinned
export including tests and build/security tools. `uv sync --frozen --extra test
--extra release` installs that development environment. The runtime SBOM does not
include the engine itself or claim runtime dependence on all development tools.

## Public collection

Inspect `examples/` and command help for the candidate configuration format.
Choose your own public source and policy; no production source list is bundled.
Collection writes to an explicitly chosen disposable SQLite database, persists
classification plus audit evidence, and does not itself authorize publication:

```sh
youthscout-engine collect --config my-sources.yaml --db ./state.sqlite3
```

If a source has not been bootstrapped, the first cycle imports only the current
visible preview and records a cursor. Later cycles either bridge to that cursor
or fail without advancing. Never silence cursor gaps or backfill expired
opportunities as a workaround. Collection requires network access; the demo does not.

## Review and delivery

Queue reviewable rejects locally without sending:

```sh
youthscout-engine review queue --db ./state.sqlite3 --since 2026-01-01T00:00:00+00:00
youthscout-engine review mapping --db ./state.sqlite3
```

Review IDs and observation IDs are distinct. Resolve the review mapping and
verify the current observation before approval. An operator actor string is an
audit field, not proof of a real Telegram user's identity.

Delivery processes at most one card per invocation and requires explicit
authorization, a numeric destination and the *name* of a token environment
variable (never the token itself):

```sh
youthscout-engine deliver --config my-sources.yaml --db ./state.sqlite3 \
  --target=-1001 --token-env MY_TEST_BOT_TOKEN --send
```

Approval of a reviewed rejection is subject to the same 24-hour review window as
the displayed notice; a changed short-card revision requires a fresh approval.
Use a dedicated test channel and separate approval before any live send.
Delivery for v0.1.0 was verified with fake transports only.

## Build and verification

```sh
uv run --frozen --extra test python -m pytest -p no:cacheprovider
uv pip check
python tools/scan_export.py
uv run --frozen --extra release pip-audit -r requirements.lock --require-hashes
uv run --frozen --extra release python -m build
```

Build artifacts are MIT licensed. Verification results are time-dependent; rerun
the suite, dependency audit and scanner for the exact commit being released.
The source and wheel must be scanned and their inventories inspected before
distribution.
