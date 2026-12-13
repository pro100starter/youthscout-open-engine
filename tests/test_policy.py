from datetime import date
import pytest
from youthscout.rules import RuleEngine
from youthscout.config import load_config, ConfigError
from pathlib import Path
import yaml


def test_synthetic_config_selects_policy(tmp_path):
    path = tmp_path / 'config.yaml'
    path.write_text(yaml.safe_dump({'config_version': 1, 'policy': 'erasmus', 'sources': [],
        'enrichment': {'allowed_evidence_hosts': [], 'authoritative_evidence_hosts': [],
                       'trusted_application_hosts': [], 'max_links_per_post': 2}}))
    assert load_config(path).policy == 'erasmus'
    raw = yaml.safe_load(path.read_text())
    raw['policy'] = 'unknown'
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(ConfigError, match='policy'):
        load_config(path)


def test_optional_reviewer_has_no_agent_specific_environment_dependency():
    from youthscout import quality_gate
    text = Path(quality_gate.__file__).read_text()
    assert 'HERMES_HOME' not in text


def test_policy_has_no_source_identity_exceptions():
    from youthscout.policies import erasmus
    text = Path(erasmus.__file__).read_text()
    assert 'post.source ==' not in text
    assert 'post.source !=' not in text


def test_synthetic_examples_are_loadable():
    root = Path(__file__).resolve().parents[1]
    path = root / 'examples' / 'synthetic.yaml'
    assert path.is_file(), 'synthetic source example missing'
    config = load_config(path)
    assert config.policy == 'erasmus'
    assert set(config.rules) == {'synthetic_mobility'}
    pack = load_config(root / 'policy_packs' / 'erasmus.yaml')
    assert pack.policy == 'erasmus'
    assert pack.rules == {}


def test_policy_data_is_bundled_resource():
    import json
    from importlib.resources import files
    data = files('youthscout.policies').joinpath('erasmus.json')
    assert data.is_file(), 'policy literals must be packaged independently'
    values = json.loads(data.read_text())
    assert values['max_undated_post_age_days'] == 30
    assert 'accommodation' in values['full_funding_items']


def test_unknown_policy_is_rejected():
    with pytest.raises(ValueError, match="policy"):
        RuleEngine(policy="not-a-policy", today=date(2030, 1, 1))


def test_named_erasmus_policy_is_separate():
    engine = RuleEngine(policy="erasmus", today=date(2030, 1, 1))
    assert type(engine.policy).__module__ == "youthscout.policies.erasmus"
