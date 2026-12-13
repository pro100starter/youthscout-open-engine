# Release notes — v0.1.0

Date prepared: 2026-12-13
Status: published 2026-12-13
Repository: https://github.com/pro100starter/youthscout-open-engine

## What this is

The first open-source release of the engine behind YouthScout. It is a
deterministic pipeline for public Telegram opportunity monitoring, explainable
classification, revision-safe storage, card preparation, explicit review and
guarded Telegram delivery.

This is a new repository. It does not contain the private YouthScout Git history,
production configuration, database, credentials or captured third-party content.

## Highlights

- Offline, credential-free demonstration: `youthscout-engine demo --state-dir DIR`
- Send-free public collection with persistent cursors and gap detection
- Erasmus policy isolated as a selectable policy pack
- Exact review-ID to observation mapping with a 24-hour approval window
- Dispatch revalidates the stored decision against current policy and date
- Short-card holds bound to one observation; revisions require fresh approval
- One-card-per-run delivery, exact receipts, uncertain-send quarantine
- Hash-pinned dependency locks, CycloneDX SBOMs, CI and export scanner

## Verified before release

- 117 tests passed in the isolated environment (Python 3.12), 50% statement coverage
- Fresh wheel install from hash-pinned requirements; offline demo with sockets blocked
- Read-only collection smoke test against a public channel, zero publications
- pip-audit: no known vulnerabilities in runtime or development locks
- Export scanner: no findings in working tree, sdist or wheel
- No current production credential present in the release tree
- Original production repository unchanged (same HEAD, clean worktree, 240 files)

## Changes from the audited candidate

- MIT license approved and applied; copyright 2026 Denys (pro100starter)
- Package metadata: MIT license, author, project URLs, classifiers
- README Project Background added with verified original-project metrics
- Review approval window and exact-observation hold binding fixed and tested
- Delivery pacing fixed at one card per invocation at the CLI seam
- Provenance documentation extended with derived-file mapping

## Known limitations

- Erasmus-only policy engine; Ukrainian card renderer; Linux only
- Public preview ingestion may not see every channel post
- Optional AI reviewer is not included; no AI service is required
- Live Telegram delivery was not exercised in verification
- External application status can change between validation and send
- Coverage is 50%; legacy helpers remain without CLI entry points

## Upgrade note for the private production deployment

Production YouthScout still pins `pypdf==6.15.0`, which pip-audit reports with 29
known advisories (resource exhaustion and infinite loops on crafted PDFs). The
open engine pins `pypdf==6.21.4`, where the audit is clean. Upgrading production
is recommended but was deliberately not performed. See
`docs/pypdf-upgrade-recommendation.md`.
