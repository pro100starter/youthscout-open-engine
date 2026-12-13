from dataclasses import replace
from pathlib import Path
import pytest
from youthscout.scraper import parse_channel_html
from youthscout.policies.synthetic import SOURCE, channel_html
from youthscout.storage import PublicationRepository
from youthscout.cursor import unseen_after_cursor


def test_authored_telegram_html_fixture():
    path = Path(__file__).parent / 'fixtures' / 'telegram.html'
    assert path.is_file(), 'authored synthetic HTML fixture missing'
    posts = parse_channel_html(SOURCE, path.read_text())
    assert [post.message_id for post in posts] == ['2', '4']
    assert posts[0].links == ('https://apply.example.org/forms/synthetic-mobility',)
    assert posts[1].posted_at is None
    assert 'Synthetic text without a timestamp' in posts[1].text


def test_scraper_rejects_non_username_before_network(monkeypatch):
    from youthscout import scraper
    def no_get(*args, **kwargs):
        raise AssertionError('unsafe username reached network')
    monkeypatch.setattr(scraper.requests, 'get', no_get)
    with pytest.raises(ValueError, match='username'):
        scraper.scrape_channel('../unsafe')


def test_scraper_bounds_body_disables_redirects_and_closes_response(monkeypatch):
    from youthscout import scraper
    calls = []
    class Response:
        status_code = 200
        closed = False
        def raise_for_status(self):
            pass
        def iter_content(self, chunk_size):
            assert chunk_size <= 65536
            yield b'x' * (2_000_001)
        def close(self):
            self.closed = True
    response = Response()
    def get(*args, **kwargs):
        calls.append(kwargs)
        return response
    monkeypatch.setattr(scraper.requests, 'get', get)
    with pytest.raises(ValueError, match='size'):
        scraper.scrape_channel(SOURCE)
    assert calls[0]['allow_redirects'] is False
    assert calls[0]['stream'] is True
    assert response.closed


def test_parser_ignores_spoofed_source_and_invalid_message_identifiers():
    html = channel_html(source='unrelated_synthetic') + channel_html(message_id='bad') + channel_html()
    posts = parse_channel_html(SOURCE, html)
    assert [(p.source, p.message_id) for p in posts] == [(SOURCE, '2')]


def test_parser_preserves_text_time_links_and_skips_service_messages():
    html = channel_html() + channel_html(message_id=3).replace('class="tgme_widget_message"', 'class="tgme_widget_message service_message"')
    post, = parse_channel_html(SOURCE, html)
    assert post.posted_at.utcoffset().total_seconds() == 0
    assert '\nVenue: Warsaw, Poland\n' in post.text
    assert post.links == ('https://apply.example.org/forms/synthetic-mobility',)


def test_cursor_orders_bounds_and_deduplicates():
    posts = [parse_channel_html(SOURCE, channel_html(message_id=i))[0] for i in [8, 3, 5, 3]]
    assert [p.message_id for p in unseen_after_cursor(posts, cursor_message_id='2', limit=2)] == ['3', '5']
    assert unseen_after_cursor(posts, cursor_message_id='8', limit=2) == []
    assert unseen_after_cursor(posts, cursor_message_id=None, limit=0) == []
    with pytest.raises(ValueError):
        unseen_after_cursor(posts, cursor_message_id='not-id', limit=2)


def test_backlog_survives_restart_and_edit(tmp_path):
    path = tmp_path / 'state.db'
    repo = PublicationRepository(path)
    repo.bootstrap_source_cursor(SOURCE, '1')
    posts = [parse_channel_html(SOURCE, channel_html(message_id=i))[0] for i in [3, 2]]
    assert repo.capture_source_posts(SOURCE, posts) == 2
    restarted = PublicationRepository(path)
    assert restarted.source_cursor(SOURCE) == '3'
    assert [p.message_id for p in restarted.pending_source_posts(SOURCE, limit=1)] == ['2']
    assert restarted.capture_source_posts(SOURCE, posts) == 0
    edited = replace(posts[1], text=posts[1].text + '\nChanged deadline.')
    assert restarted.capture_source_posts(SOURCE, [edited]) == 1
    assert restarted.pending_source_posts(SOURCE, limit=1)[0].text.endswith('Changed deadline.')


def test_empty_first_preview_does_not_invent_cursor(tmp_path, monkeypatch):
    from youthscout.ingestion import collect
    from youthscout import scraper
    from youthscout.config import YouthScoutConfig, EnrichmentPolicy
    from youthscout.models import SourceRule
    config = YouthScoutConfig(1, {SOURCE: SourceRule(SOURCE, 'Synthetic', ('Erasmus+',), ('Youth Exchange',), (), '')},
                             EnrichmentPolicy((), (), (), 2))
    monkeypatch.setattr(scraper, 'scrape_channel', lambda *args, **kwargs: [])
    path = tmp_path / 'state.db'
    assert collect(config, path)['cursors'][SOURCE] is None
    assert PublicationRepository(path).source_cursor(SOURCE) is None


def test_backlog_completion_does_not_consume_concurrent_edit(tmp_path, monkeypatch):
    from youthscout.ingestion import collect
    from youthscout import scraper
    from youthscout.config import YouthScoutConfig, EnrichmentPolicy
    from youthscout.models import SourceRule
    original = parse_channel_html(SOURCE, channel_html())[0]
    edited = replace(original, text=original.text + '\nSynthetic concurrent edit')
    config = YouthScoutConfig(1, {SOURCE: SourceRule(SOURCE, 'Synthetic', ('Erasmus+',), ('Youth Exchange',), (), '')},
                             EnrichmentPolicy((), (), (), 2))
    monkeypatch.setattr(scraper, 'scrape_channel', lambda *args, **kwargs: [original])
    observe = PublicationRepository.observe
    def racing_observe(self, post, decision, codes):
        observation = observe(self, post, decision, codes)
        self.capture_source_posts(SOURCE, [edited])
        return observation
    monkeypatch.setattr(PublicationRepository, 'observe', racing_observe)
    path = tmp_path / 'state.db'
    assert collect(config, path)['processed'] == 1
    pending = PublicationRepository(path).pending_source_posts(SOURCE, limit=10)
    assert len(pending) == 1
    assert pending[0].text == edited.text
    import sqlite3
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM audit_outbox').fetchone()[0] == 0
    # The newer raw snapshot remains available for an audited next pass.
    monkeypatch.setattr(PublicationRepository, 'observe', observe)
    monkeypatch.setattr(scraper, 'scrape_channel', lambda *args, **kwargs: [edited])
    collect(config, path)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM audit_outbox').fetchone()[0] == 1
    assert PublicationRepository(path).pending_source_posts(SOURCE, limit=10) == []


def test_first_message_one_is_backlogged_without_exceeding_global_limit(tmp_path, monkeypatch):
    from youthscout.ingestion import collect
    from youthscout import scraper
    from youthscout.config import YouthScoutConfig, EnrichmentPolicy
    from youthscout.models import SourceRule
    sources = [SOURCE, 'synthetic_second']
    rules = {source: SourceRule(source, 'Synthetic', ('Erasmus+',), ('Youth Exchange',), (), '') for source in sources}
    config = YouthScoutConfig(1, rules, EnrichmentPolicy((), (), (), 2))
    monkeypatch.setattr(scraper, 'scrape_channel', lambda source, **kwargs: parse_channel_html(source, channel_html(source=source, message_id=1)))
    path = tmp_path / 'state.db'
    report = collect(config, path, limit=1)
    assert report['processed'] == 1
    repository = PublicationRepository(path)
    assert [p.message_id for p in repository.pending_source_posts('synthetic_second', limit=10)] == ['1']
    assert collect(config, path, limit=1)['processed'] == 1
    assert repository.pending_source_posts('synthetic_second', limit=10) == []


def test_pagination_budget_does_not_skip_unfetched_gap(tmp_path, monkeypatch):
    from youthscout.ingestion import collect
    from youthscout import scraper
    from youthscout.config import YouthScoutConfig, EnrichmentPolicy
    from youthscout.models import SourceRule
    repo = PublicationRepository(tmp_path / 'state.db')
    repo.bootstrap_source_cursor(SOURCE, '2')
    posts = parse_channel_html(SOURCE, channel_html(message_id=10))
    monkeypatch.setattr(scraper, 'scrape_channel', lambda *args, **kwargs: posts)
    config = YouthScoutConfig(1, {SOURCE: SourceRule(SOURCE, 'Synthetic', ('Erasmus+',), ('Youth Exchange',), (), '')},
                             EnrichmentPolicy((), (), (), 2))
    with pytest.raises(ValueError, match='budget exhausted'):
        collect(config, repo.path, max_pages=1)
    assert repo.source_cursor(SOURCE) == '2'
    assert repo.pending_source_posts(SOURCE, limit=10) == []
