# Security policy

## Supported version

Version 0.1.0 is the current release. A verified maintainer disclosure contact
must be published before the repository accepts public reports; until then report
a non-sensitive summary through an already trusted private channel. Do not post
secrets in a public issue.

## Boundaries

- Dry-run must use offline synthetic inputs and a recording transport.
- Collection does not authorize delivery. Live delivery requires explicit opt-in,
  explicit destination configuration and supplied evaluation-only credentials.
- Never load production environment files, auth stores or database snapshots.
- SQLite state and receipts are private operational data, not public fixtures.
- Denied/unknown evidence fails closed. Review is an explicit exception workflow,
  not automatic acceptance of uncertain opportunities.
- Link fetching applies host/address/redirect/resource bounds. It is not a full OS
  sandbox, and successful HTTP retrieval does not prove a call is legitimate.
- A timed-out send is uncertain: do not automatically resend it.
- Optional reviewers must not obtain publishing credentials or override policy.

The operating-system user controls credentials and approval tooling. Local API
actor fields are audit records, not an external identity provider. Restrict access
to the working state and approval interface accordingly.

## Reporting

Until a verified private contact is published, report only a non-sensitive summary
to the repository owner via an already trusted private channel. Never include API
keys, copied databases, full private payloads or unredacted transport errors.

## Release gate

Run tests, dependency audit and `python tools/scan_export.py` against the exact
release tree and inspect source/wheel inventories. Secret scanning is heuristic,
not proof that all possible secrets are absent. Review the dependency advisory
output and package-license inventory. No live send test is permitted without a
separate approval and a dedicated test destination.
