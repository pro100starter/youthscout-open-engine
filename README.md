# YouthScout Open Engine

YouthScout Open Engine helps student groups and youth organizations turn public
Telegram posts about educational opportunities into reviewed, deduplicated
listings. It classifies posts against a configurable policy, preserves revisions
in SQLite, and checks application links before delivery. The first release
includes an Erasmus+ policy pack and an offline demo.

[Version 0.1.0](https://github.com/pro100starter/youthscout-open-engine/releases/tag/v0.1.0) was published on
13 December 2026 under the [MIT License](LICENSE). It is a code-only extraction
of the private YouthScout deployment. See the [release provenance](docs/provenance.md)
and [export inventory](provenance/export.json) for the scope of the extraction.

## Project Background

The engine grew out of [YouthScout](https://t.me/youthscout), a Telegram channel
that has been sharing educational opportunities since August 2026. The following
figures describe the original YouthScout deployment as of 13 December 2026:

- **275 channel subscribers**, recorded through the Telegram Bot API.
- **63 unique opportunities published** between 14 September and 13 December
  2026, counted from confirmed delivery receipts. Edits to an existing card
  count toward the same opportunity.
- **17 monitoring sources** configured and used by the collector.
- **157 commits** in the original private repository through 9 December 2026.

The public repository began with v0.1.0. Its technical verification is
documented in the [release notes](RELEASE_NOTES.md) and
[GitHub Actions](https://github.com/pro100starter/youthscout-open-engine/actions).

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

Install Git and Python 3.11 or newer on Linux. The engine uses `fcntl` and Unix
resource limits.

```sh
git clone --branch v0.1.0 https://github.com/pro100starter/youthscout-open-engine.git
cd youthscout-open-engine
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
youthscout-engine --help
youthscout-engine demo --state-dir ./demo-state
```

The demo uses authored synthetic content and an offline validating/recording
transport. It publishes nothing to Telegram and needs no token, Hermes, OpenAI or
other AI service.

For installation with hash-pinned runtime dependencies:

```sh
python -m pip install --require-hashes -r requirements.lock
python -m pip install --no-deps .
```

See [quickstart](docs/quickstart.md) for collection, review and explicitly gated
delivery. Collection and delivery are separate actions; never reuse production
credentials while evaluating.

## Try it with your organization

Start with the offline demo above. To evaluate collection for your own
opportunity feed, follow the [public collection guide](docs/quickstart.md#public-collection).
It collects into a local SQLite database without publishing to Telegram.

Share feedback through [GitHub Issues](https://github.com/pro100starter/youthscout-open-engine/issues).
For a bug or installation problem, include your OS and Python version, the
command you ran, and a synthetic example when possible. For security reports,
follow the [security policy](SECURITY.md).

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
