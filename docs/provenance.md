# Source provenance and release rights

This project is derived from the private YouthScout repository at
https://github.com/pro100starter/YouthScout, commit
`1892ff0ddfc1da191afe606965e3b836ec4df8cd` (9 December 2026).

`provenance/export.json` records the allowlisted upstream Python paths, the
upstream SHA-256 and the initial exported SHA-256. Fourteen of the 23 exported
modules were subsequently adapted; the remaining nine are byte-identical to the
declared upstream blobs. `provenance/derived-files.json` maps new files to the
upstream modules they were derived from.

Only selected Python modules were exported. The original command line, signed
release gate, calibration scripts, source configuration, workbooks, captured
Telegram and Google Forms fixtures, logs, credentials, state, build artifacts and
the full Git history were excluded. No commits were created to simulate project
activity, and no upstream author metadata was imported.

## Review performed before release

1. Every `export.json` upstream path was resolved from the declared commit and
   its SHA-256 matched the recorded value (23/23).
2. Every changed module was diffed against its upstream blob; changes are limited
   to policy extraction, sanitization, removal of production destinations and the
   documented safety fixes.
3. The release tree, sdist and wheel were scanned for credentials, private keys,
   absolute server paths and runtime data; no findings remained.
4. The current production Telegram token was searched byte-for-byte across the
   release tree; no match was found.
5. Authored synthetic fixtures replaced all upstream captured fixtures; no
   third-party HTML, XLSX or message corpus is redistributed.
6. Production sources were not modified: original HEAD, tracked-file hashes and
   Git status were verified after the export.

## Rights and license

The rights holder is Denys (pro100starter). He approved the MIT license for the
first-party code and a new public repository without importing the private Git
history. `LICENSE` is the effective MIT grant for that code.

The license does not relicense dependencies, and it does not assert rights over
third-party material that is not present in this repository. Agent author labels
in the original repository are metadata, not ownership evidence.

The private upstream repository remains private and unchanged. This project is a
new repository; it does not claim the original commit history or channel metrics
as its own activity.
