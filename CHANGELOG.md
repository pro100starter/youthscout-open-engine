# Changelog

All notable changes to this project are documented here. The format follows
Keep a Changelog, and the project uses semantic versioning.

## 0.1.0 — 2026-12-13

First public release of the open engine.

### Added

- Curated Python-source export from the private YouthScout repository at commit
  `1892ff0`, without importing its Git history, data or configuration.
- Offline synthetic demo with a recording transport: zero live publications, no
  credentials and no AI service required.
- Send-free public Telegram collection with cursors, backlog and fail-closed gaps.
- Erasmus policy pack with a selectable policy facade and packaged constants.
- Review workflow with display-ID mapping, local queueing and explicit approval.
- SQLite outboxes, receipts, operator recovery and uncertain-send quarantine.
- Hash-pinned dependency locks, CycloneDX SBOMs, CI and an export scanner.
- Provenance manifests for exported and derived files.

### Changed

- Production destinations replaced by instance-scoped configuration; delivery
  requires an explicit numeric target and a token variable name.
- Dangerous legacy paths omitted from the CLI: signed bulk publishing,
  calibration and XLSX rule loading.

### Fixed

- Review display numbers are no longer treated as observation IDs.
- Stored ACCEPT is revalidated against current policy and date before dispatch.
- Manual approval requires the latest unblocked observation and preserves the
  original review reasons.
- Short-card hold expiry is enforced before enrichment and again before send.
- Short-card approval is bound to the exact observation; a changed revision needs
  a fresh approval and cannot extend the original deadline.
- Review approval is limited to a 24-hour window bound to that observation.
- Dispatch is serialized with observation writes; rendering and network checks no
  longer run inside a SQLite writer transaction.
- Explicit delivery processes one card per invocation.

### Security

- MIT license applied to first-party code, copyright 2026 Denys (pro100starter).
- Current production credential confirmed absent from the release tree.
- Runtime dependency audit clean after upgrading pypdf to 6.21.4.
- Production deployment remains on pypdf 6.15.0 by design; the upgrade
  recommendation is documented but not executed.
