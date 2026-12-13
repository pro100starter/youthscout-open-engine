import importlib.util
import json
import sqlite3
import socket
import pytest
from youthscout.config import load_config


def test_collect_is_send_free_and_retains_backlog(tmp_path, monkeypatch, capsys):
    from youthscout.cli import main
    from youthscout import scraper
    from youthscout.policies.synthetic import SOURCE, channel_html
    from youthscout.storage import PublicationRepository
    import yaml
    config = tmp_path / 'sources.yaml'
    config.write_text(yaml.safe_dump({'config_version': 1, 'policy': 'erasmus', 'sources': [
        {'type': 'telegram', 'username': SOURCE, 'url': 'https://t.me/' + SOURCE,
         'ngo': 'Synthetic', 'enabled': True, 'must': ['Erasmus+'],
         'any_of': ['Youth Exchange'], 'exclude': [], 'categorization': ''}],
        'enrichment': {'allowed_evidence_hosts': ['apply.example.org'],
         'authoritative_evidence_hosts': [], 'trusted_application_hosts': ['apply.example.org'],
         'max_links_per_post': 2}}))
    posts = scraper.parse_channel_html(SOURCE, channel_html(message_id=3) + channel_html(message_id=2))
    monkeypatch.setattr(scraper, 'scrape_channel', lambda *args, **kwargs: posts)
    db_path = tmp_path / 'collect.db'
    assert main(['collect', '--config', str(config), '--db', str(db_path), '--limit', '1']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['processed'] == 1
    assert report['live_publications'] == 0
    repo = PublicationRepository(db_path)
    assert repo.source_cursor(SOURCE) == '3'
    assert [p.message_id for p in repo.pending_source_posts(SOURCE, limit=10)] == ['3']
    assert main(['collect', '--config', str(config), '--db', str(db_path), '--limit', '1']) == 0
    assert json.loads(capsys.readouterr().out)['processed'] == 1
    assert repo.pending_source_posts(SOURCE, limit=10) == []
    assert repo.outbox_count() == 0


def test_review_approval_requires_send_and_explicit_parameters(tmp_path, capsys):
    from youthscout.cli import main
    path = tmp_path / 'missing.db'
    assert main(['review', 'approve', '--db', str(path), '--review-id', '1']) == 2
    assert 'explicit' in capsys.readouterr().err
    assert not path.exists()


def test_review_approval_integrates_current_policy_and_recording_adapter(tmp_path, monkeypatch, capsys):
    from youthscout.cli import main
    from youthscout.storage import PublicationRepository
    from youthscout.review import ReviewRepository
    from youthscout.policies.synthetic import SOURCE, channel_html
    from youthscout.scraper import parse_channel_html
    from youthscout import publisher, link_validation
    path = tmp_path / 'state.db'
    repository = PublicationRepository(path, main_target='-1001')
    observation = repository.observe(parse_channel_html(SOURCE, channel_html())[0], 'REJECT', ('MISSING_ERASMUS_EVIDENCE',))
    ReviewRepository(path)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO review_outbox(observation_id,opportunity_id,reason_codes_json,payload_text,payload_hash) VALUES(?,?,'[]','Synthetic','synthetic')", (observation.id, observation.opportunity_id))
    records = []
    def record(payload, **kwargs):
        records.append((payload, kwargs))
        assert kwargs['explicit'] is True
        assert kwargs['target'] == '-1001'
        return {'chat_id': '-1001', 'message_id': 123}
    monkeypatch.setattr(publisher, 'publish', record)
    monkeypatch.setattr(link_validation, 'validate_card_links', lambda payload, **kwargs: None)
    monkeypatch.setenv('SYNTHETIC_TEST_CREDENTIAL', 'synthetic-placeholder-not-a-credential')
    config = __import__('pathlib').Path(__file__).resolve().parents[1] / 'examples' / 'synthetic.yaml'
    assert main(['review', 'approve', '--review-id', '1', '--db', str(path), '--config', str(config),
                 '--target=-1001', '--approved-by', 'synthetic-operator', '--send',
                 '--token-env', 'SYNTHETIC_TEST_CREDENTIAL']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['delivery']['observation_id'] == observation.id
    assert len(records) == 1
    assert repository.published_count() == 1


def test_review_status_mapping_are_read_only(tmp_path, capsys):
    from youthscout.cli import main
    from youthscout.storage import PublicationRepository
    from youthscout.review import ReviewRepository
    from youthscout.policies.synthetic import SOURCE, channel_html, ACCEPT_TEXT
    from youthscout.scraper import parse_channel_html
    path = tmp_path / 'state.db'
    repo = PublicationRepository(path)
    observation = repo.observe(parse_channel_html(SOURCE, channel_html())[0], 'REJECT', ('MISSING_VENUE',))
    reviews = ReviewRepository(path)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO review_outbox(observation_id,opportunity_id,reason_codes_json,payload_text,payload_hash) VALUES(?,?,'[]','Synthetic','synthetic')", (observation.id, observation.opportunity_id))
    before = path.read_bytes()
    assert main(['review', 'status', '--db', str(path)]) == 0
    assert json.loads(capsys.readouterr().out)['review_statuses'] == {'pending': 1}
    assert main(['review', 'mapping', '--db', str(path)]) == 0
    mapping = json.loads(capsys.readouterr().out)['mapping']
    assert mapping[0]['review_id'] == 1
    assert mapping[0]['observation_id'] == observation.id
    assert path.read_bytes() == before
    missing = tmp_path / 'missing.db'
    assert main(['review', 'status', '--db', str(missing)]) == 2
    assert not missing.exists()


def test_help_and_version(capsys):
    from youthscout.cli import main
    with pytest.raises(SystemExit) as exc:
        main(['--help'])
    assert exc.value.code == 0
    assert 'collect' in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        main(['--version'])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == '0.1.0'


def test_offline_demo_persists_dedup_revisions_and_validates_links(tmp_path, monkeypatch, capsys):
    assert importlib.util.find_spec('youthscout.cli') is not None, 'standalone CLI missing'
    from youthscout.cli import main
    def no_network(*args, **kwargs):
        raise AssertionError('demo attempted network access')
    monkeypatch.setattr(socket, 'socket', no_network)
    monkeypatch.setattr(socket, 'getaddrinfo', no_network)
    assert main(['demo', '--state-dir', str(tmp_path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['mode'] == 'offline-demo'
    assert report['live_publications'] == 0
    assert report['decisions'] == {'ACCEPT': 4, 'REJECT': 1}
    assert report['duplicates'] == 2
    assert report['revision_numbers'] == [1, 2]
    assert report['validated_links'] == 2
    assert report['recorded_cards'] == 2
    assert len(list((tmp_path / 'cards').glob('*.html'))) == 2
    with sqlite3.connect(tmp_path / 'demo.sqlite3') as db:
        assert db.execute('select count(*) from observations').fetchone()[0] == 3
        assert db.execute('select count(*) from publication_outbox').fetchone()[0] == 2
        assert db.execute("select count(*) from publication_outbox where status='published' and attempt_count=1").fetchone()[0] == 2
    assert report['transport'] == 'fake-recording-only'
    assert [receipt['kind'] for receipt in report['delivery_receipts']] == ['initial', 'update']
    assert all(receipt['fake'] for receipt in report['delivery_receipts'])
    assert report['outbox_stats'] == {'total': 2, 'published': 2}
    assert main(['demo', '--state-dir', str(tmp_path)]) == 0
    repeated = json.loads(capsys.readouterr().out)
    assert repeated['live_publications'] == 0
    assert repeated['recorded_cards'] == 0
