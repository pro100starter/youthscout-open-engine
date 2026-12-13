# Recommendation: pypdf upgrade in production YouthScout

Status: recommendation only. Nothing in the production repository, virtual
environment, database or services was changed.

## Finding

- Production pins `pypdf==6.15.0` in `requirements.txt` and `pyproject.toml`, and
  the installed production virtual environment resolves to `pypdf-6.15.0`.
- `pip-audit` against the open engine's hash-pinned runtime lock reports **29
  known advisories** for pypdf 6.15.0. They are denial-of-service classes:
  crafted PDFs causing unbounded memory use, long runtimes or infinite loops in
  outline, page-label, xref, font and form parsing paths. They are not remote
  code execution findings in the advisory text.
- The open engine pins `pypdf==6.21.4`. A repeat audit of the same lock with that
  version reports **no known vulnerabilities** (verified 13 December 2026).
- Production reaches pypdf only through the bounded PDF worker used for infopack
  enrichment: fixed argv, stdin-only bytes, 1 MB input limit, page/object/decoded
  byte limits, CPU and memory rlimits, 5-second timeout, and no shell. That
  materially reduces exposure, but does not fix the library defects.

## Risk assessment

The worker already treats PDFs as hostile and enforces resource limits, so the
practical risk is degraded availability or a failed enrichment for a hostile
document, not a compromise of the host. Upgrading is nevertheless recommended
because the defects are fixed upstream and the change is a patch-level library
bump with no API migration expected for the used surface (`PdfReader`,
`page.get_contents`, `page.extract_text`, `reader.xref`,
`reader.xref_objStm`, `reader.resolved_objects`).

## Suggested procedure (not executed)

1. Work in an isolated branch and a separate virtual environment; do not touch
   the running service or its state database.
2. Update both `requirements.txt` and `pyproject.toml` to `pypdf==6.21.4`, then
   refresh the production lock or installed environment in that isolated copy.
3. Run the production test suite, including the PDF worker resource-limit and
   malformed-input tests, plus a manual extraction of a representative infopack.
4. Exercise the worker against a generated blank PDF and a deliberately malformed
   PDF, confirming bounded stderr, non-zero exit and no runaway memory.
5. Verify `pip check` and run `pip-audit` on the resulting lock.
6. Only after a green run, schedule a normal deployment window with a database
   backup, restart the delivery timers and confirm one collection and delivery
   cycle. No queue replay or bulk send should be needed for a library bump.

Rollback is restoring the previous pin and environment; no schema change is
involved.

## Verification commands used for this recommendation

```sh
# open engine, hash-pinned runtime lock
.venv/bin/python -m pip_audit -r requirements.lock --require-hashes

# advisory detail for the pinned version (isolated environment)
.venv/bin/python -m pip_audit -r requirements.lock --require-hashes --format json
```

The production environment was only inspected for its pinned and installed
version. It was not audited in place, because that would require running tools
inside the production virtual environment and could alter caches.
