"""Offline CLI tracer bullets; no real service or credential is used."""
import json
import sqlite3
import pytest
from pathlib import Path

from youthscout import cli, scraper
from youthscout.config import load_config
from youthscout.ingestion import collect
from youthscout.policies.synthetic import SOURCE, channel_html

CONFIG = Path(__file__).resolve().parents[1] / 'examples' / 'synthetic.yaml'


def test_collect_persists_send_free_audit_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(scraper, 'scrape_channel', lambda *a, **k: scraper.parse_channel_html(SOURCE, channel_html()))
    path = tmp_path / 'state.db'
    collect(load_config(CONFIG), path)
    with sqlite3.connect(path) as db:
        row = db.execute('SELECT status,payload_text FROM audit_outbox').fetchone()
        assert row is not None, 'collect must persist audit evidence for Main'
        assert row[0] == 'pending'
        assert 'ACCEPT' in row[1]
        assert db.execute('SELECT count(*) FROM publication_outbox').fetchone()[0] == 0
        assert db.execute('SELECT status FROM source_backlog').fetchone()[0] == 'processed'


def test_deliver_cli_runs_real_main_lifecycle_with_fake_adapters(tmp_path, monkeypatch, capsys):
    from youthscout import publisher, link_validation
    from youthscout.storage import PublicationRepository
    posts = scraper.parse_channel_html(SOURCE, channel_html())
    monkeypatch.setattr(scraper, 'scrape_channel', lambda *a, **k: posts)
    path = tmp_path / 'state.db'
    collect(load_config(CONFIG), path)
    records, checks = [], []
    def fake_publish(payload, **kwargs):
        records.append((payload, kwargs))
        return {'chat_id': '-1001', 'message_id': 123}
    monkeypatch.setattr(publisher, 'publish', fake_publish)
    monkeypatch.setattr(link_validation, 'validate_card_links', lambda payload, **kw: checks.append(payload))
    monkeypatch.setenv('SYNTHETIC_TEST_CREDENTIAL', 'synthetic-placeholder-not-a-credential')
    assert cli.main(['deliver', '--config', str(CONFIG), '--db', str(path), '--target=-1001',
                     '--token-env', 'SYNTHETIC_TEST_CREDENTIAL', '--send']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['deliveries'][0]['kind'] == 'initial'
    assert len(records) == len(checks) == 1
    assert records[0][1]['explicit'] is True
    assert records[0][1]['target'] == '-1001'
    assert PublicationRepository(path, main_target='-1001').published_count() == 1


def test_review_queue_creates_real_entries_without_send(tmp_path, capsys):
    from youthscout.storage import PublicationRepository
    path = tmp_path / 'state.db'
    repo = PublicationRepository(path)
    observation = repo.observe(scraper.parse_channel_html(SOURCE, channel_html())[0], 'REJECT', ('MISSING_VENUE',))
    assert cli.main(['review', 'queue', '--db', str(path), '--since', '2000-01-01T00:00:00+00:00']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['queued_review_ids'] == [1]
    assert report['live_publications'] == 0
    assert cli.main(['review', 'mapping', '--db', str(path)]) == 0
    assert json.loads(capsys.readouterr().out)['mapping'][0]['observation_id'] == observation.id
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT status,attempt_count FROM review_outbox').fetchone() == ('pending', 0)


@pytest.mark.parametrize('missing', ['--send', '--target=-1001', '--token-env'])
def test_deliver_authorization_fails_before_database_creation(tmp_path, capsys, missing):
    path = tmp_path / 'missing.db'
    args = ['deliver', '--config', str(CONFIG), '--db', str(path), '--target=-1001',
            '--token-env', 'SYNTHETIC_TEST_CREDENTIAL', '--send']
    index = args.index(missing)
    del args[index:index + (2 if missing == '--token-env' else 1)]
    assert cli.main(args) == 2
    assert 'explicit' in capsys.readouterr().err
    assert not path.exists()


@pytest.mark.parametrize('blocked', ['policy', 'current-rule', 'short-card', 'link'])
def test_delivery_safety_guards_prevent_fake_send(tmp_path, monkeypatch, capsys, blocked):
    from youthscout import publisher, link_validation, card
    from youthscout.storage import PublicationRepository
    path = tmp_path / 'state.db'
    monkeypatch.setattr(scraper, 'scrape_channel', lambda *a, **k: scraper.parse_channel_html(SOURCE, channel_html()))
    collect(load_config(CONFIG), path)
    def never_send(*args, **kwargs):
        raise AssertionError('unsafe publication')
    monkeypatch.setattr(publisher, 'publish', never_send)
    monkeypatch.setenv('SYNTHETIC_TEST_CREDENTIAL', 'synthetic-placeholder-not-a-credential')
    config = CONFIG
    if blocked == 'policy':
        config = tmp_path / 'current.yaml'
        config.write_text(CONFIG.read_text().replace('enabled: true', 'enabled: false'))
    if blocked == 'current-rule':
        import yaml
        current = yaml.safe_load(CONFIG.read_text())
        current['sources'][0]['exclude'] = ['Youth Exchange']
        config = tmp_path / 'current.yaml'
        config.write_text(yaml.safe_dump(current))
    if blocked == 'short-card':
        monkeypatch.setattr(card, 'is_short_card', lambda payload: True)
    def validate(payload, **kw):
        if blocked == 'link':
            raise ValueError('synthetic closed application')
    monkeypatch.setattr(link_validation, 'validate_card_links', validate)
    result = cli.main(['deliver', '--config', str(config), '--db', str(path), '--target=-1001',
                       '--token-env', 'SYNTHETIC_TEST_CREDENTIAL', '--send'])
    assert result == (2 if blocked == 'link' else 0)
    assert PublicationRepository(path, main_target='-1001').published_count() == 0
    if blocked == 'short-card':
        with sqlite3.connect(path) as db:
            assert db.execute('SELECT count(*) FROM card_hold').fetchone()[0] == 1
    capsys.readouterr()


def test_audit_and_backlog_completion_rollback_together(tmp_path, monkeypatch):
    from youthscout.storage import PublicationRepository
    path = tmp_path / 'state.db'
    PublicationRepository(path)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TRIGGER reject_audit BEFORE INSERT ON audit_outbox BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
    monkeypatch.setattr(scraper, 'scrape_channel', lambda *a, **k: scraper.parse_channel_html(SOURCE, channel_html()))
    with pytest.raises(sqlite3.IntegrityError, match='synthetic failure'):
        collect(load_config(CONFIG), path)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM audit_outbox').fetchone()[0] == 0
        assert db.execute('SELECT status FROM source_backlog').fetchone()[0] == 'pending'
