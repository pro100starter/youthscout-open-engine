from dataclasses import replace
from datetime import date
import pytest
from youthscout.rules import RuleEngine
from youthscout.models import SourceRule
from youthscout.policies.synthetic import SOURCE, channel_html, ACCEPT_TEXT, APPLICATION_URL
from youthscout.scraper import parse_channel_html
from youthscout.card import render_main_card
from youthscout.config import EnrichmentPolicy
from youthscout.enrichment import FetchedDocument
from youthscout.link_validation import validate_card_links, LinkValidationError
from youthscout.storage import PublicationRepository

RULE = SourceRule(SOURCE, 'Synthetic organization', ('Erasmus+',), ('Youth Exchange',), ('internship',), '')
POLICY = EnrichmentPolicy(('apply.example.org',), (), ('apply.example.org',), 3)


def post(text=ACCEPT_TEXT):
    return parse_channel_html(SOURCE, channel_html(text))[0]


@pytest.mark.parametrize('text,reason', [
    (ACCEPT_TEXT.replace('Warsaw, Poland', 'Kyiv, Ukraine'), 'VENUE_IN_UKRAINE'),
    (ACCEPT_TEXT.replace('Warsaw, Poland', 'online'), 'FULLY_ONLINE'),
    (ACCEPT_TEXT + '\nApplications are closed.', 'APPLICATION_CLOSED'),
    (ACCEPT_TEXT.replace('15 June 2030', '15 June 2029'), 'CONTRADICTORY_DATES'),
    (ACCEPT_TEXT.replace('Youth Exchange', 'internship'), 'PRIMARY_OUT_OF_SCOPE'),
    (ACCEPT_TEXT.replace('Venue: Warsaw, Poland', ''), 'MISSING_VENUE'),
])
def test_erasmus_rejects_unsafe_calls(text, reason):
    decision = RuleEngine(today=date(2030, 1, 1)).decide(post(text), RULE)
    assert decision.decision == 'REJECT'
    assert reason in decision.reason_codes


def test_accept_render_and_link_validation_use_real_core():
    item = post()
    assert RuleEngine(today=date(2030, 1, 1)).decide(item, RULE).decision == 'ACCEPT'
    payload = render_main_card(item, trusted_application_hosts=POLICY.trusted_application_hosts)
    assert 'Synthetic Bridges' in payload
    assert APPLICATION_URL in payload
    assert 'https://t.me/' not in payload
    calls = []
    def fetch(url, role):
        calls.append((url, role))
        return FetchedDocument(url, role, 'Applications open')
    validate_card_links(payload, policy=POLICY, fetcher=fetch)
    assert calls == [(APPLICATION_URL, 'application')]


@pytest.mark.parametrize('text', ['Applications are closed', 'Access denied', ''])
def test_inaccessible_application_blocks_card(text):
    payload = render_main_card(post(), trusted_application_hosts=POLICY.trusted_application_hosts)
    with pytest.raises(LinkValidationError):
        validate_card_links(payload, policy=POLICY,
                            fetcher=lambda url, role: FetchedDocument(url, role, text))


def test_storage_deduplicates_cross_source_and_tracks_revision(tmp_path):
    repo = PublicationRepository(tmp_path / 'state.db')
    original = post()
    a = repo.observe(original, 'ACCEPT', ('TEST',))
    duplicate = repo.observe(original, 'ACCEPT', ('TEST',))
    assert not duplicate.is_new
    syndicated = replace(original, source='synthetic_second', message_id='8', url='https://t.me/synthetic_second/8')
    b = repo.observe(syndicated, 'ACCEPT', ('TEST',))
    assert a.opportunity_id == b.opportunity_id
    assert b.revision_no == a.revision_no + 1  # provenance is revision material
    changed = replace(original, text=original.text.replace('15 June 2030', '20 June 2030'))
    c = repo.observe(changed, 'ACCEPT', ('TEST',))
    assert c.is_material
    assert c.opportunity_id == a.opportunity_id
    assert c.revision_no > b.revision_no


def test_synthetic_pdf_worker_extracts_text_and_limits_pages():
    from io import BytesIO
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    from youthscout.enrichment import extract_document_text
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                             NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b'BT /F1 12 Tf 10 100 Td (Synthetic PDF opportunity) Tj ET')
    page[NameObject('/Contents')] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    assert extract_document_text(output.getvalue(), 'application/pdf', 'infopack') == 'Synthetic PDF opportunity'
    for _ in range(25):
        writer.add_blank_page(width=200, height=200)
    output = BytesIO()
    writer.write(output)
    with pytest.raises(RuntimeError, match='page limit'):
        extract_document_text(output.getvalue(), 'application/pdf', 'infopack')
    with pytest.raises(RuntimeError, match='invalid PDF'):
        extract_document_text(b'%PDF-corrupt synthetic document', 'application/pdf', 'infopack')


def test_safe_fetch_rejects_private_dns_and_bad_shapes(monkeypatch):
    from youthscout import enrichment
    import socket
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))])
    with pytest.raises(ValueError):
        enrichment.safe_fetch('https://apply.example.org/forms/synthetic', 'application',
                              allowed_evidence_hosts=('apply.example.org',), trusted_application_hosts=('apply.example.org',))
    for url in ['http://127.0.0.1/private', 'https://user:password@apply.example.org/form', 'file:///synthetic']:
        with pytest.raises(ValueError):
            enrichment.safe_fetch(url, 'application', allowed_evidence_hosts=('apply.example.org',))


def test_policy_isolation_preserves_presentation_date_parser():
    from youthscout.form_presentation import _identity
    identity = _identity('Проєкт: Synthetic Identity Коли: 10-17 July 2030 Де: Warsaw, Poland Тобі можна подавати заявку')
    assert identity[0] == 'synthetic identity'
    assert identity[1] == (date(2030, 7, 10), date(2030, 7, 17))


def test_unsafe_source_and_too_many_links_are_rejected_before_fetch():
    def forbidden(*args):
        raise AssertionError('unsafe payload fetched')
    with pytest.raises(LinkValidationError, match='original-source'):
        validate_card_links('<a href="https://t.me/synthetic/2">source</a>', fetcher=forbidden)
    with pytest.raises(LinkValidationError, match='too_many_links'):
        validate_card_links(''.join(f'<a href="https://apply.example.org/{i}">Apply</a>' for i in range(4)), fetcher=forbidden)
