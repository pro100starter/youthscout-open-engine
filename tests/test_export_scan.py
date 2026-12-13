"""Synthetic scanner checks; no real credentials or personal data."""
import json
from pathlib import Path
import subprocess
import sys

SCANNER = Path(__file__).resolve().parents[1] / "tools" / "scan_export.py"


def run_scan(root):
    return subprocess.run([sys.executable, str(SCANNER), "--root", str(root)], capture_output=True, text=True)


def test_scanner_accepts_first_party_synthetic_tree(tmp_path):
    (tmp_path / "sample.py").write_text('TITLE = "Synthetic workshop"\n')
    result = run_scan(tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["findings"] == []
    assert report["files_scanned"] == 1


def test_scanner_rejects_sensitive_material_without_echoing_it(tmp_path):
    marker = "sk-" + "x" * 40
    (tmp_path / "private.txt").write_text(marker)
    (tmp_path / "state.sqlite").write_bytes(b"SQLite format 3\x00")
    result = run_scan(tmp_path)
    assert result.returncode == 1
    assert marker not in result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert {f["kind"] for f in report["findings"]} >= {"credential_pattern", "runtime_or_binary_data"}


def test_scanner_rejects_symlink_without_reading_target(tmp_path):
    root = tmp_path / "release"
    root.mkdir()
    private = tmp_path / "outside.txt"
    private.write_text("Not release content")
    (root / "unexpected.txt").symlink_to(private)
    result = run_scan(root)
    assert result.returncode == 1
    assert json.loads(result.stdout)["findings"] == [{"path": "unexpected.txt", "kind": "symlink"}]
