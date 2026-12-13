"""Synthetic characterization of inherited safe-fetch guards; no network I/O."""
from io import BytesIO
from pathlib import Path
import socket
import subprocess
import sys

import pytest
from pypdf import PdfWriter

from youthscout.enrichment import FetchedDocument, _resolve_public_addresses, _validate_url_shape
from youthscout.link_validation import LinkValidationError, validate_card_links


@pytest.mark.parametrize("url", [
    "file:///synthetic.txt", "https://localhost/form", "http://127.0.0.1/form",
    "https://docs.google.com:8443/forms/synthetic", "https://user:pass@docs.google.com/forms/synthetic",
    "https://docs.google.com.invalid/forms/synthetic",
])
def test_unsafe_shape_is_rejected_without_fetch(url):
    with pytest.raises(ValueError):
        _validate_url_shape(url)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fc00::1"])
def test_private_dns_address_fails_closed(monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 443))])
    with pytest.raises(ValueError, match="non-global"):
        _resolve_public_addresses("docs.google.com", 443)


def test_original_source_url_fails_before_fetch():
    calls = []
    with pytest.raises(LinkValidationError, match="original-source"):
        validate_card_links('<a href="https://t.me/synthetic_channel/1">source</a>', fetcher=lambda *a: calls.append(a))
    assert calls == []


def test_closed_application_fails_with_offline_document():
    url = "https://docs.google.com/forms/d/e/synthetic/viewform"
    with pytest.raises(LinkValidationError, match="application_closed"):
        validate_card_links(f'<a href="{url}">Apply</a>', fetcher=lambda *a: FetchedDocument(url, "application", "Applications are closed"))


def test_open_application_uses_injected_offline_fetch():
    url = "https://docs.google.com/forms/d/e/synthetic/viewform"
    validate_card_links(f'<a href="{url}">Apply</a>', fetcher=lambda *a: FetchedDocument(url, "application", "Synthetic application details"))


def pdf_worker(data):
    import youthscout
    worker = Path(youthscout.__file__).parent / "_pdf_worker.py"
    return subprocess.run([sys.executable, "-I", str(worker), "25", "200000", "2000", "4000000", "268435456", "2"], input=data, capture_output=True, timeout=8)


def test_pdf_worker_handles_generated_blank_document():
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    buf = BytesIO()
    writer.write(buf)
    result = pdf_worker(buf.getvalue())
    assert result.returncode == 0, result.stderr
    assert result.stdout == b""


def test_pdf_worker_rejects_non_pdf_and_bounds_diagnostics():
    result = pdf_worker(b"synthetic-not-a-pdf")
    assert result.returncode != 0
    assert len(result.stderr) <= 300
