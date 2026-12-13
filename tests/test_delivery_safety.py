import sqlite3
import pytest
from datetime import datetime, timezone

from youthscout.models import Post, Decision
from youthscout.storage import PublicationRepository


def post(text='Project open', message='1'):
    return Post('example', message, f'https://example.org/{message}', text,
                ('https://example.org/application',), datetime(2026, 1, 1, tzinfo=timezone.utc))


def test_renderer_runs_without_sqlite_writer_transaction(tmp_path):
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    repo.observe(post(), 'ACCEPT', ())
    def renderer(observation):
        with sqlite3.connect(repo.path, timeout=0) as db:
            db.execute("INSERT INTO opportunities DEFAULT VALUES")
        return 'card'
    assert len(repo.enqueue_eligible(renderer, limit=1)) == 1


@pytest.mark.parametrize('unsafe', ['stale', 'blocked'])
def test_manual_reservation_rejects_unsafe_observation(tmp_path, unsafe):
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    old = repo.observe(post(), 'REJECT', ('MISSING_VENUE',))
    if unsafe == 'stale':
        repo.observe(post('Project cancelled'), 'REJECT', ('CLOSED',))
    else:
        with repo._db() as db:
            db.execute("UPDATE opportunities SET blocked_reason='IDENTITY_CONFLICT'")
    with pytest.raises(ValueError):
        repo.reserve_manual_publication(old.id, 'approved card', approved_by='operator', explicit=True)
    assert repo.outbox_count() == 0


def accepted(repo):
    p = post()
    repo.bootstrap_source_cursor(p.source, '1')
    # Capture requires messages newer than the cursor.
    p = post(message='2')
    repo.capture_source_posts(p.source, [p])
    observation = repo.observe(p, 'ACCEPT', ())
    repo.enqueue_audit(observation.id, payload_text='audit', cycle_id='test')
    return observation


def run_main(repo, publish, **kwargs):
    from youthscout.main_flow import deliver_main_opportunities
    kwargs.setdefault('revalidate', lambda _: Decision('ACCEPT', (), {}))
    return deliver_main_opportunities(repo, renderer=lambda _: 'card', publish=publish,
        worker_id='test', enqueue_limit=10, send_limit=10, max_total_messages=None, **kwargs)


def test_short_card_revision_requires_fresh_approval_before_main(tmp_path):
    from youthscout.main_flow import ShortCardHold
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    old = accepted(repo)
    hold = ShortCardHold(24, lambda _: True)
    sent = []
    transport = lambda *a, **k: sent.append(a) or {'chat_id': 'main', 'message_id': 1}
    assert run_main(repo, transport, short_card_hold=hold) == []
    repo.approve_short_card(old.id)
    with repo._db() as db:
        deadline = db.execute('SELECT held_until FROM card_hold').fetchone()[0]
    revision = repo.observe(post('Changed short payload not approved', '2'), 'ACCEPT', ())
    repo.enqueue_audit(revision.id, payload_text='changed audit', cycle_id='test')
    assert run_main(repo, transport, short_card_hold=hold) == []
    assert sent == []
    with repo._db() as db:
        row = db.execute('SELECT observation_id, approved_at, held_until FROM card_hold').fetchone()
    assert tuple(row) == (revision.id, None, deadline)
    repo.approve_short_card(revision.id)
    assert run_main(repo, transport, short_card_hold=hold)
    assert len(sent) == 1


@pytest.mark.parametrize('unsafe', ['stale-held', 'stale-new-hold', 'blocked', 'reject'])
def test_short_card_approval_rejects_unsafe_observation(tmp_path, unsafe):
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    old = accepted(repo)
    repo.hold_short_card(old.id, hours=24)
    requested = old.id
    if unsafe.startswith('stale'):
        revision = repo.observe(post('Changed short payload', '2'), 'ACCEPT', ())
        if unsafe == 'stale-new-hold':
            repo.hold_short_card(revision.id, hours=24)
    elif unsafe == 'blocked':
        with repo._db() as db:
            db.execute("UPDATE opportunities SET blocked_reason='IDENTITY_CONFLICT'")
    else:
        rejected = repo.observe(post('Project cancelled', '2'), 'REJECT', ('CLOSED',))
        # A hold must not make a rejected snapshot approvable either.
        with repo._db() as db:
            db.execute('UPDATE card_hold SET observation_id=?', (rejected.id,))
        requested = rejected.id
    with pytest.raises(ValueError):
        repo.approve_short_card(requested)
    with repo._db() as db:
        assert db.execute('SELECT approved_at FROM card_hold').fetchone()[0] is None


def test_late_enrichment_cannot_resurrect_expired_hold(tmp_path):
    from youthscout.main_flow import ShortCardHold
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    observation = accepted(repo)
    repo.hold_short_card(observation.id, hours=24)
    with repo._db() as db:
        db.execute("UPDATE card_hold SET held_until=datetime('now', '-1 minute')")
    repo.set_card_enrichment(observation.id, 'late description')
    sent = []
    run_main(repo, lambda *a, **k: sent.append(a) or {'chat_id': 'main', 'message_id': 1},
             short_card_hold=ShortCardHold(24, lambda _: True))
    assert sent == []


def test_concurrent_reject_during_link_validation_prevents_dispatch(tmp_path):
    import threading
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    accepted(repo)
    other = PublicationRepository(repo.path)
    def link_validator(_):
        thread = threading.Thread(target=lambda: other.observe(post('Project cancelled', '2'), 'REJECT', ('CLOSED',)))
        thread.start()
        thread.join(timeout=3)
        assert not thread.is_alive()
    sent = []
    run_main(repo, lambda *a, **k: sent.append(a) or {'chat_id': 'main', 'message_id': 1},
             link_validator=link_validator)
    assert sent == []


def test_stored_accept_is_reclassified_on_dispatch_day(tmp_path):
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    accepted(repo)
    checked = []
    def today_policy(observation):
        checked.append(observation.id)
        return Decision('REJECT', ('DEADLINE_PASSED',), {})
    sent = []
    run_main(repo, lambda *a, **k: sent.append(a), revalidate=today_policy)
    assert checked
    assert sent == []
    assert repo.get_outbox(1).status == 'failed'


def test_destinations_are_instance_local_and_receipts_exact(tmp_path):
    first = PublicationRepository(tmp_path / 'one.sqlite', main_target='-1001', audit_target='-2001')
    second = PublicationRepository(tmp_path / 'two.sqlite', main_target='-1002', audit_target='-2002')
    accepted(first)
    accepted(second)
    assert run_main(first, lambda *a, **k: {'chat_id': '-1001', 'message_id': 3})
    assert run_main(second, lambda *a, **k: {'chat_id': '-1002', 'message_id': 4})
    assert first.get_outbox(1).telegram_chat_id == '-1001'
    assert second.get_outbox(1).telegram_chat_id == '-1002'


@pytest.mark.parametrize('which', ['publish', 'publish_review', 'publish_audit'])
def test_transport_requires_opt_in_and_concrete_target(monkeypatch, which):
    from youthscout import publisher
    calls = []
    monkeypatch.setattr(publisher.requests, 'post', lambda *a, **k: calls.append((a, k)))
    send = getattr(publisher, which)
    with pytest.raises(RuntimeError):
        send('card', target='-1001', token='fake')
    with pytest.raises(ValueError):
        send('card', explicit=True, target='main', token='fake')
    assert calls == []


@pytest.mark.parametrize('bad_receipt', [None, {'chat_id': '-wrong', 'message_id': 1},
                                       {'chat_id': 'main', 'message_id': True}])
def test_uncertain_main_receipt_quarantined_without_retry(tmp_path, bad_receipt):
    from youthscout.publisher import UncertainPublicationError
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    accepted(repo)
    calls = []
    def transport(*a, **k):
        calls.append(a)
        return bad_receipt
    with pytest.raises(UncertainPublicationError):
        run_main(repo, transport)
    assert repo.get_outbox(1).status == 'publishing'
    assert run_main(repo, transport) == []
    assert len(calls) == 1


def test_audit_worker_cannot_claim_other_destination(tmp_path):
    first = PublicationRepository(tmp_path / 'state.sqlite', audit_target='-2001')
    accepted(first)
    second = PublicationRepository(first.path, audit_target='-2002')
    assert second.claim_next_audit('wrong-worker') is None
    assert first.claim_next_audit('right-worker').target_chat_id == '-2001'


@pytest.mark.parametrize('outcome', ['definitive', 'uncertain', 'wrong-receipt'])
def test_audit_delivery_preserves_definitive_vs_uncertain_outcomes(tmp_path, outcome):
    from youthscout.audit_flow import deliver_audit_outbox
    from youthscout.publisher import DefinitivePublicationError, UncertainPublicationError
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    accepted(repo)
    def transport(_):
        if outcome == 'definitive':
            raise DefinitivePublicationError('rejected')
        if outcome == 'uncertain':
            raise UncertainPublicationError('timeout')
        return {'chat_id': 'WRONG', 'message_id': 1}
    expected = DefinitivePublicationError if outcome == 'definitive' else UncertainPublicationError
    with pytest.raises(expected):
        deliver_audit_outbox(repo, worker_id='test', publish=transport, limit=1)
    with repo._db() as db:
        status = db.execute('SELECT status FROM audit_outbox').fetchone()[0]
    assert status == ('failed' if outcome == 'definitive' else 'publishing')


def test_audit_render_has_no_fixed_destination_link():
    from youthscout.audit import render_audit_card
    rendered = render_audit_card(post(), event='NEW', decision='ACCEPT', reason_codes=(),
                                 opportunity_status='DUPLICATE', canonical_main_message_id=7)
    assert 'https://t.me/' not in rendered
    assert '#7' in rendered


def test_dispatch_serializes_observation_but_not_sqlite_writer(tmp_path):
    import threading
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    accepted(repo)
    other = PublicationRepository(repo.path)
    started, completed = threading.Event(), threading.Event()
    errors = []
    def observe_later():
        started.set()
        try:
            other.observe(post('Project cancelled', '2'), 'REJECT', ('CLOSED',))
        except Exception as exc:
            errors.append(exc)
        finally:
            completed.set()
    thread = threading.Thread(target=observe_later)
    def transport(*a, **k):
        thread.start()
        assert started.wait(1)
        assert not completed.wait(.1), 'observation must wait for final dispatch'
        # Network callback must never inherit an open SQLite writer transaction.
        with sqlite3.connect(repo.path, timeout=0) as db:
            db.execute('INSERT INTO opportunities DEFAULT VALUES')
        return {'chat_id': 'main', 'message_id': 9}
    try:
        assert run_main(repo, transport)
    finally:
        thread.join(timeout=3)
    assert completed.is_set()
    assert not errors
    assert repo.get_outbox(1).status == 'published'


def test_revalidation_is_required_and_no_retry_on_unknown_exception(tmp_path):
    repo = PublicationRepository(tmp_path / 'missing.sqlite')
    accepted(repo)
    assert run_main(repo, lambda *a, **k: pytest.fail('must not dispatch'), revalidate=None) == []
    assert repo.get_outbox(1).status == 'failed'
    repo = PublicationRepository(tmp_path / 'unknown.sqlite')
    accepted(repo)
    def unknown(*a, **k):
        raise OSError('connection disappeared')
    with pytest.raises(OSError):
        run_main(repo, unknown)
    assert repo.get_outbox(1).status == 'publishing'
    assert run_main(repo, unknown) == []


def test_revisions_dedup_and_operator_recovery_are_preserved(tmp_path):
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    observation = accepted(repo)
    assert repo.observe(post(message='2'), 'ACCEPT', ()).is_new is False
    assert run_main(repo, lambda *a, **k: {'chat_id': 'main', 'message_id': 8})
    revision = repo.observe(post('Project updated', '2'), 'ACCEPT', ())
    assert revision.opportunity_id == observation.opportunity_id
    assert revision.revision_no == observation.revision_no + 1
    repo.enqueue_audit(revision.id, payload_text='audit revision', cycle_id='test')
    from youthscout.main_flow import deliver_main_opportunities
    from youthscout.publisher import UncertainPublicationError
    with pytest.raises(UncertainPublicationError):
        deliver_main_opportunities(repo, renderer=lambda _: 'changed card',
            publish=lambda *a, **k: {'chat_id': 'main', 'message_id': 999},
            worker_id='test', enqueue_limit=10, send_limit=10, max_total_messages=None,
            revalidate=lambda _: True)
    assert repo.get_outbox(2).status == 'publishing'
    repo.recover_outbox(2, action='confirm-not-sent', operator='operator', reason='provider checked')
    claimed = repo.claim_next('recovery')
    assert repo.reply_message_id(claimed) == 8
    repo.mark_published(claimed.id, claimed.claim_token, 'main', 8)
    assert repo.get_outbox(2).status == 'published'
    assert len(repo.recovery_audit(2)) == 1


def test_manual_notice_does_not_require_an_ai_service():
    from youthscout.audit import manual_review_notice
    notice = manual_review_notice(7, post(), ('MISSING_VENUE',))
    assert 'Claude' not in notice


def test_real_policy_rejects_an_accept_after_its_dates_expire(tmp_path):
    from datetime import date
    from youthscout.rules import RuleEngine
    from youthscout.models import SourceRule
    from youthscout.policies.synthetic import SOURCE, ACCEPT_TEXT, channel_html
    from youthscout.scraper import parse_channel_html
    p = parse_channel_html(SOURCE, channel_html(ACCEPT_TEXT))[0]
    rule = SourceRule(SOURCE, 'Synthetic organization', ('Erasmus+',), ('Youth Exchange',), ('internship',), '')
    old = RuleEngine(today=date(2030, 1, 1)).decide(p, rule)
    assert old.decision == 'ACCEPT'
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    repo.bootstrap_source_cursor(p.source, str(int(p.message_id) - 1))
    repo.capture_source_posts(p.source, [p])
    observation = repo.observe(p, old.decision, old.reason_codes)
    repo.enqueue_audit(observation.id, payload_text='audit', cycle_id='test')
    def current_policy(o):
        restored = Post(o.source, o.message_id, o.post_url, o.text, o.links,
                        datetime.fromisoformat(o.posted_at) if o.posted_at else None, o.evidence)
        return RuleEngine(today=date(2031, 1, 1)).decide(restored, rule)
    assert run_main(repo, lambda *a, **k: pytest.fail('expired card dispatched'),
                    revalidate=current_policy) == []
    assert repo.get_outbox(1).status == 'failed'


@pytest.mark.parametrize('status,data,error', [
    (200, {'ok': True, 'result': {'chat': {'id': -1001}, 'message_id': 7}}, None),
    (200, {'ok': True, 'result': {'chat': {'id': -1002}, 'message_id': 7}}, 'uncertain'),
    (200, {'ok': True, 'result': {'chat': {'id': -1001}, 'message_id': 8}}, 'uncertain'),
    (200, {'ok': True, 'result': {'chat': {'id': -1001}, 'message_id': True}}, 'uncertain'),
    (200, {'ok': False}, 'definitive'),
    (400, {}, 'uncertain'),
    (503, {'ok': False}, 'uncertain'),
    (200, [], 'uncertain'),
])
def test_numeric_transport_exact_edit_receipts_without_network(monkeypatch, status, data, error):
    from youthscout import publisher
    calls = []
    class Response:
        status_code = status
        def json(self):
            return data
    def fake_http(url, *, json, timeout):
        calls.append(json)
        return Response()
    monkeypatch.setattr(publisher.requests, 'post', fake_http)
    def send():
        return publisher.publish('card', explicit=True, target='-1001', token='fake', reply_to_message_id=7)
    if error:
        expected = publisher.DefinitivePublicationError if error == 'definitive' else publisher.UncertainPublicationError
        with pytest.raises(expected):
            send()
    else:
        assert send()['message_id'] == 7
    assert calls == [{'chat_id': '-1001', 'text': 'card', 'parse_mode': 'HTML',
                      'disable_web_page_preview': True, 'message_id': 7}]


def test_hold_expiring_during_final_policy_check_cannot_dispatch(tmp_path):
    repo = PublicationRepository(tmp_path / 'state.sqlite')
    observation = accepted(repo)
    repo.hold_short_card(observation.id, hours=24)
    repo.set_card_enrichment(observation.id, 'description before expiry')
    def policy(_):
        with repo._db() as db:
            db.execute("UPDATE card_hold SET held_until=datetime('now', '-1 minute')")
        return True
    assert run_main(repo, lambda *a, **k: pytest.fail('expired during revalidation'),
                    revalidate=policy) == []
