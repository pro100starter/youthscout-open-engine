import sqlite3
from datetime import datetime, timezone
import pytest
from youthscout.models import Post
from youthscout.storage import PublicationRepository
from youthscout.review import ReviewRepository


def test_review_number_maps_to_observation_not_equal_number(tmp_path):
    path = tmp_path / 'state.sqlite'
    repo = PublicationRepository(path)
    repo.observe(Post('example', '1', 'https://example.org/1', 'unrelated', (), None), 'REJECT', ('CLOSED',))
    observation = repo.observe(Post('example', '2', 'https://example.org/2', 'review me', (), None),
                               'REJECT', ('MISSING_VENUE',))
    reviews = ReviewRepository(path)
    [review_id] = reviews.enqueue('2000-01-01T00:00:00+00:00')
    assert review_id != observation.id
    assert reviews.observation_id(review_id) == observation.id
    with pytest.raises(KeyError):
        reviews.observation_id(999)


def test_review_wrong_receipt_is_quarantined(tmp_path):
    from youthscout.review import deliver
    from youthscout.publisher import UncertainPublicationError
    path = tmp_path / 'state.sqlite'
    repo = PublicationRepository(path)
    repo.observe(Post('example', '1', 'https://example.org/1', 'review me', (), None),
                 'REJECT', ('MISSING_VENUE',))
    reviews = ReviewRepository(path)
    reviews.enqueue('2000-01-01T00:00:00+00:00')
    with pytest.raises(UncertainPublicationError):
        deliver(reviews, publish=lambda _: {'chat_id': 'WRONG', 'message_id': 1}, worker_id='test', limit=1)
    with reviews._db() as db:
        assert db.execute('SELECT status FROM review_outbox').fetchone()[0] == 'publishing'


def test_manual_approval_is_explicit_and_uses_review_mapping(tmp_path):
    from youthscout.delivery import approve_review
    path = tmp_path / 'state.sqlite'
    repo = PublicationRepository(path)
    repo.observe(Post('example', '1', 'https://example.org/1', 'unrelated', (), None), 'REJECT', ('CLOSED',))
    observation = repo.observe(Post('example', '2', 'https://example.org/2', 'review me', (), None),
                               'REJECT', ('MISSING_VENUE',))
    reviews = ReviewRepository(path)
    [review_id] = reviews.enqueue('2000-01-01T00:00:00+00:00')
    sent = []
    def transport(*a, **k):
        sent.append(a)
        return {'chat_id': 'main', 'message_id': 7}
    kwargs = dict(review_id=review_id, renderer=lambda o: f'approved {o.id}',
                  publish=transport, approved_by='operator', revalidate=lambda o: True)
    with pytest.raises(ValueError):
        approve_review(reviews, repo, **kwargs)
    assert sent == []
    result = approve_review(reviews, repo, explicit=True, **kwargs)
    assert result['observation_id'] == observation.id
    assert repo.get_outbox(result['outbox_id']).status == 'published'
    assert sent == [(f'approved {observation.id}',)]
    with pytest.raises(ValueError):
        approve_review(reviews, repo, explicit=True, **kwargs)
    assert len(sent) == 1


def test_review_transport_requires_explicit_numeric_destination(monkeypatch):
    from youthscout import review
    called = []
    monkeypatch.setattr(review.requests, 'post', lambda *a, **k: called.append(a))
    with pytest.raises(RuntimeError):
        review.publish_review('card', target='-1001', token='fake')
    with pytest.raises(ValueError):
        review.publish_review('card', explicit=True, target='review', token='fake')
    assert called == []


def test_review_queue_is_bound_to_configured_destination(tmp_path):
    path = tmp_path / 'state.sqlite'
    repo = PublicationRepository(path)
    observation = repo.observe(Post('example', '1', 'https://example.org/1', 'review me', (), None),
                               'REJECT', ('MISSING_VENUE',))
    first = ReviewRepository(path, target='-1001')
    first.enqueue('2000-01-01T00:00:00+00:00')
    second = ReviewRepository(path, target='-1002')
    assert second.claim_next('wrong-worker') is None
    assert first.claim_next('right-worker')['observation_id'] == observation.id


def test_approval_cannot_silently_override_new_review_reasons(tmp_path):
    from youthscout.delivery import approve_review
    from youthscout.models import Decision
    path = tmp_path / 'state.sqlite'
    repo = PublicationRepository(path)
    repo.observe(Post('example', '1', 'https://example.org/1', 'review me', (), None),
                 'REJECT', ('MISSING_VENUE',))
    reviews = ReviewRepository(path)
    [review_id] = reviews.enqueue('2000-01-01T00:00:00+00:00')
    with pytest.raises(ValueError):
        approve_review(reviews, repo, review_id=review_id, renderer=lambda _: 'card',
                       publish=lambda *a, **k: pytest.fail('must not dispatch'),
                       approved_by='operator', explicit=True,
                       revalidate=lambda _: Decision('REJECT', ('VENUE_CONFLICT',), {}))
    assert repo.outbox_count() == 0


def test_review_renderer_has_no_sqlite_writer_lock(tmp_path, monkeypatch):
    import sqlite3
    import youthscout.review as module
    path = tmp_path / 'state.sqlite'
    repo = PublicationRepository(path)
    repo.observe(Post('example', '1', 'https://example.org/1', 'review me', (), None),
                 'REJECT', ('MISSING_VENUE',))
    reviews = ReviewRepository(path)
    render = module.render_review_card
    def renderer(*a, **k):
        with sqlite3.connect(path, timeout=0) as db:
            db.execute('INSERT INTO opportunities DEFAULT VALUES')
        return render(*a, **k)
    monkeypatch.setattr(module, 'render_review_card', renderer)
    assert reviews.enqueue('2000-01-01T00:00:00+00:00')


def _queue_old_review(path, *, hours, pending=False):
    repo = PublicationRepository(path)
    observation = repo.observe(Post('example', '1', 'https://example.org/1', 'review me', (), None),
                               'REJECT', ('MISSING_VENUE',))
    reviews = ReviewRepository(path)
    [review_id] = reviews.enqueue('2000-01-01T00:00:00+00:00')
    with sqlite3.connect(path) as db:
        if pending:
            db.execute("UPDATE review_outbox SET created_at=datetime('now', ?)", (f'-{hours} hours',))
        else:
            db.execute("UPDATE review_outbox SET status='published', telegram_message_id=1, "
                       "published_at=datetime('now', ?)", (f'-{hours} hours',))
    return repo, reviews, review_id, observation


@pytest.mark.parametrize('pending', [False, True])
def test_manual_review_window_expires_before_dispatch(tmp_path, pending):
    from youthscout.delivery import approve_review
    path = tmp_path / 'state.sqlite'
    repo, reviews, review_id, _ = _queue_old_review(path, hours=48, pending=pending)
    sent = []
    with pytest.raises(ValueError, match='window'):
        approve_review(reviews, repo, review_id=review_id, renderer=lambda o: f'card {o.id}',
                       publish=lambda *a, **k: sent.append(a) or {'chat_id': 'main', 'message_id': 1},
                       approved_by='operator', explicit=True, revalidate=lambda _: True)
    assert sent == []
    assert repo.outbox_count() == 0
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM manual_approval').fetchone()[0] == 0


def test_manual_reservation_cannot_bypass_review_window(tmp_path):
    path = tmp_path / 'state.sqlite'
    repo, _, _, observation = _queue_old_review(path, hours=48)
    with pytest.raises(ValueError, match='window'):
        repo.reserve_manual_publication(observation.id, 'card', approved_by='operator', explicit=True)
    assert repo.outbox_count() == 0
