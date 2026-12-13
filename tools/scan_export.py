"""Dependency-free source export scanner. Findings contain no matched values."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

EXCLUDED_PARTS = {".git", ".venv", "__pycache__", ".pytest_cache", "build", "dist", "htmlcov"}


def scan(root: Path) -> dict:
    findings = []
    count = 0
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in EXCLUDED_PARTS or part.endswith(".egg-info") for part in rel.parts):
            continue
        if path.is_symlink():
            findings.append({"path": str(rel), "kind": "symlink"})
            continue
        if not path.is_file():
            continue
        count += 1
        if path.suffix in {".sqlite", ".db", ".xlsx", ".log", ".pem", ".key"} or path.name.startswith(".env"):
            findings.append({"path": str(rel), "kind": "runtime_or_binary_data"})
        data = path.read_bytes()
        patterns = {
            "credential_pattern": rb"(?:sk-(?:proj-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{25,}|[0-9]{6,12}:[A-Za-z0-9_-]{30,50})",
            "private_key": rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
            "server_path": rb"/(?:home|srv|var/lib|etc/youthscout)/[A-Za-z0-9_.-]+",
        }
        for kind, pattern in patterns.items():
            for match in re.finditer(pattern, data):
                findings.append({"path": str(rel), "kind": kind, "line": data[:match.start()].count(b"\n") + 1})
    return {"files_scanned": count, "findings": findings}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    report = scan(args.root)
    print(json.dumps(report, indent=2))
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
