# Security policy

## Supported version

Version 0.1.0 is the current release.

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

Use **Report a vulnerability** on the repository's
[Security advisories page](https://github.com/pro100starter/youthscout-open-engine/security/advisories)
to send a private report to the maintainer. Include the affected version, impact,
and any relevant synthetic inputs or redacted logs. Keep vulnerability details
out of public issues. Omit credentials, production data, and unredacted logs.

## Release gate

Run tests, dependency audit and `python tools/scan_export.py` against the exact
release tree and inspect source/wheel inventories. Secret scanning is heuristic,
not proof that all possible secrets are absent. Review the dependency advisory
output and package-license inventory. No live send test is permitted without a
separate approval and a dedicated test destination.
