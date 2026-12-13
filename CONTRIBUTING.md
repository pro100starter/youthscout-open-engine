# Contributing

Contributions are welcome under the project's MIT license (see `LICENSE`).
Unless stated otherwise, a contribution is submitted under the same terms.

Keep changes small. Write a failing synthetic regression before fixing behavior;
retain meaningful RED and GREEN evidence. Never introduce production credentials,
real channel IDs, personal paths, production databases or scraped fixtures.

Use the locked environment and run the complete suite and export scanner. Put
runtime state outside the source tree. Run integration tests against local fake
transports, not real Telegram. Collection tests must use authored synthetic HTML.

Every source adapter must preserve cursor gaps rather than silently dropping
posts. Every publisher must validate exact receipts and quarantine uncertain
sends. Approval must bind the review ID, observation, actor, freshness and hold
policy; a display number is not an observation ID.

Document limitations, changes in policy semantics and any dependency/license
changes. Do not copy upstream tests or data without inspecting provenance. Do
not add activity-only commits, invented usage statistics or fabricated test
results. See SECURITY.md for disclosure handling.
