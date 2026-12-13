# Architecture

## Scope and inheritance

The candidate preserves the existing Python namespace `youthscout` to avoid a
mechanical package-wide rewrite. Distribution and entry point are renamed to
`youthscout-open-engine` and `youthscout-engine`. The exact curated source commit
and original hashes are recorded under `provenance/`.

This is a deterministic application with adapters, not a fully generic plugin
platform. The first adapter monitors public Telegram HTML; the first substantial
policy implementation is Erasmus-specific. The existing card renderer remains
Ukrainian. Localization and arbitrary source discovery are not claimed.

## Data flow

1. Explicit configuration selects sources and a policy pack.
2. The public Telegram adapter extracts message text, IDs, dates and links.
3. Cursor/backlog logic detects gaps and preserves raw observations.
4. Policy evaluation produces a decision plus machine-readable reasons.
5. Identity resolution and SQLite persistence preserve opportunities/revisions.
6. Rendering prepares a deterministic card without making a network request under
   the repository's SQLite writer transaction.
7. Review binds a display review ID to its observation and explicit approval.
   Approval is accepted only for that exact observation, inside a 24-hour window
   (from local queue creation or the Telegram review receipt), and only when the
   snapshot is still the latest unblocked ACCEPT or an unchanged manual-review
   rejection.
8. Delivery rechecks policy freshness, identity/latest state, hold expiry and
   validated application links, then uses a configured transport.
9. Confirmed target/message receipts update the outbox. Uncertain sends remain
   quarantined rather than being blindly retried.

A short-card hold and its approval belong to one exact observation. A materially
changed revision cannot inherit the old approval; it needs a fresh decision,
while the opportunity's original hold deadline never extends.

Some compatibility helpers from the upstream package remain. The verification
report identifies which public workflow was executed and limitations of older
low-level methods; module presence is not proof every helper is a supported CLI.

## Safety and concurrency

Classification at collection time is not permanent send authorization. A newer
observation, a blocked opportunity, an expired deadline or hold, or an approval
for a different observation must fail closed at the dispatch boundary.

External Telegram and SQLite do not provide a shared distributed transaction.
Local guard checks cannot guarantee remote exactly-once delivery after every
possible failure. A transport timeout is explicitly uncertain. No claim is made
that an external organizer cannot close an application between validation and
send. Tests cover deterministic local race injection and receipt validation.

Rendering and network validation must not run inside a SQLite writer
transaction. Short local state checks/claims may use transactions; the delivery
coordinator must synchronize local observations with dispatch separately.

## Offline demo

The demo uses authored synthetic posts, real policy/dedup/storage/render code,
injected offline responses for link validation and a recording transport. It is
not a live Telegram delivery test. Repeated state directories may retain prior
receipts; use a fresh directory for a fresh acceptance run.

## Dependencies and AI

SQLite is from Python's standard library. HTML/YAML/PDF/spreadsheet support comes
from declared runtime dependencies. No Hermes installation, OAuth store, OpenAI
SDK, model ID, API key or AI service is required. Any optional reviewer must be
bounded and unable to alter classification or acquire publisher credentials.

## Operational boundaries

State, secrets, scheduler configuration and deployment authorization belong to
the operator, not the public package. No production service files were copied or
modified. No automatic scheduler or live delivery is installed by packaging.
Public Telegram previews can omit messages and change markup; ingestion must
report gaps rather than promise complete Telegram history.
