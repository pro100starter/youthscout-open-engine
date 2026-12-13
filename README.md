# YouthScout Open Engine

A deterministic, explainable engine for monitoring public Telegram opportunity
posts: it classifies them against a configurable policy, keeps every revision in
SQLite, prepares cards, supports an explicit review workflow, and delivers only
after policy, hold and link checks pass.

Version 0.1.0. MIT licensed. Derived from the private YouthScout automation
through a curated code-only export. No upstream Git history, production
database, captured third-party fixtures, channel configuration or credentials
are included. See [provenance](docs/provenance.md) and the exact file inventory
in `provenance/export.json`.

## Project Background

YouthScout Open Engine is the open-source extraction of the engine that has been
running the YouthScout Telegram channel since August 2026. The original project
is a private repository and a production deployment; the figures below describe
that original project, **not** this new repository.

Original YouthScout, verified on 13 December 2026:

- development started on **1 August 2026**;
- **157 commits** in the original private repository up to 9 December 2026;
- **275 subscribers** of the public Telegram channel (Telegram Bot API);
- **17 monitoring sources** configured and used by the collector;
- **63 unique opportunities** published in the last 90 days, counted from the
  delivery journal (distinct opportunities with a confirmed delivery receipt);
- public channel: https://t.me/youthscout

The delivery journal covers 14 September to 13 December 2026 and records 82
published outbox rows for those 63 opportunities because card updates reuse the
same Telegram message. This new repository has no stars, forks, users or
downloads to report: it has not been published yet, and no artificial activity
has been created.

## What it does

- Public Telegram HTML ingestion with persistent cursors, backlog and fail-closed gap handling
- Configured deterministic classification with explicit reason codes
- Identity resolution, deduplication and material revisions
- SQLite persistence with separate audit, review and publication outboxes
- Deterministic opportunity cards, bounded safe fetch and application-link validation
- Review workflow with display-ID to observation mapping and a 24-hour approval window
- Exact send/edit receipts, one-card pacing and uncertain-send quarantine

The Erasmus policy is a separately selectable policy pack. The inherited card
renderer remains Ukrainian and the Telegram adapter reads public preview pages,
which may omit posts. This is not a general web search engine, an OCR system or a
guarantee of application eligibility.

No AI service is required. Any optional reviewer must stay outside the delivery
credential path and cannot change classification.

## Quick start

Python 3.11 or newer on Linux is required (`fcntl` and Unix resource limits are
used). Windows is not supported by this release.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install .
youthscout-engine --help
youthscout-engine demo --state-dir ./demo-state
```

The demo uses authored synthetic content and an offline validating/recording
transport. It publishes nothing to Telegram and needs no token, Hermes, OpenAI or
other AI service.

For hash-pinned installation:

```sh
python -m pip install --require-hashes -r requirements.lock
python -m pip install --no-deps .
```

See [quickstart](docs/quickstart.md) for collection, review and explicitly gated
delivery. Collection and delivery are separate actions; never reuse production
credentials while evaluating.

## Development

```sh
uv sync --frozen --extra test --extra release
uv run --frozen --extra test python -m pytest -p no:cacheprovider
uv run --frozen --extra release pip-audit -r requirements.lock --require-hashes
uv run --frozen --extra release python -m build
python tools/scan_export.py
```

Dependency vulnerability results are time-dependent: a clean scan today is not a
perpetual assurance. See `SECURITY.md`, `THIRD_PARTY_NOTICES.md` and
`docs/coverage-matrix.md` for the exact verification scope and limitations.

## License

First-party code is licensed under the MIT License, copyright 2026 Denys
(pro100starter). See `LICENSE`. Third-party dependencies keep their own licenses;
their notice summary is in `THIRD_PARTY_NOTICES.md`. No captured third-party
material is redistributed.
