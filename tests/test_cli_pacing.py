"""One-card pacing at the actual CLI orchestration seam."""
from pathlib import Path
from youthscout import cli, main_flow
from youthscout.storage import PublicationRepository


def test_explicit_delivery_defaults_to_one_card_per_invocation(tmp_path, monkeypatch):
    path = tmp_path / 'state.sqlite3'
    PublicationRepository(path)
    observed = {}
    def capture(repository, **kwargs):
        observed.update(kwargs)
        return []
    monkeypatch.setattr(main_flow, 'deliver_main_opportunities', capture)
    monkeypatch.setenv('SYNTHETIC_EVALUATION_TOKEN', 'not-a-real-credential')
    config = Path(__file__).resolve().parents[1] / 'examples' / 'synthetic.yaml'
    result = cli.main(['deliver', '--config', str(config), '--db', str(path),
                       '--target=-1001', '--token-env', 'SYNTHETIC_EVALUATION_TOKEN', '--send'])
    assert result == 0
    assert observed['send_limit'] == 1
    assert observed['enqueue_limit'] == 1
