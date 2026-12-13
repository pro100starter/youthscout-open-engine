# Coverage matrix and limitations

The synthetic suite replaces the published-corpus dependency, not the entire
historical upstream corpus. No assertion is made that all upstream tests or all
real-world language formats remain covered.

Required acceptance domains:

- Authored Telegram HTML: text, links, timestamps and pagination/cursor behavior
- Configured policy selection and deterministic ACCEPT/REJECT reasons
- Opportunity identity, repeated observation suppression and material revisions
- Persistent SQLite state and separate delivery outboxes
- Deterministic card fields and application/source-link validation
- Review display ID mapping to the exact observation
- Review approval window expiry for local and delivered notices
- Current-date revalidation of a stored ACCEPT
- Manual latest-observation and blocked-identity safeguards
- Short-card approval bound to the exact observation; stale revision must re-approve
- Hold expiry even when description enrichment arrives late
- Observation changes during pre-dispatch validation
- Rendering/network callbacks outside the SQLite writer transaction
- Wrong target/receipt, opt-in and uncertain-send handling
- Installed CLI and synthetic offline end-to-end execution
- Exact-export scanner behavior

The final verification report records actual collected/passed tests and measured
coverage where available. This matrix is not a substitute for execution results.
Live Telegram writes, production migration, exhaustive inherited rule behavior,
Windows portability, external organizer legitimacy and owner identity-provider
integration are not validated by a synthetic suite.
