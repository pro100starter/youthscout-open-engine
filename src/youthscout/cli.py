"""Send-free collection, explicitly gated delivery, and an offline lifecycle demo."""
import argparse
from collections import Counter

import json
from pathlib import Path
import sys
import sqlite3
import os
import re
from datetime import datetime

from .card import render_main_card
from .config import ConfigError, EnrichmentPolicy, load_config
from .enrichment import FetchedDocument, _validate_url_shape
from .link_validation import validate_card_links
from .models import SourceRule
from .models import Post
from .rules import RuleEngine
from .scraper import parse_channel_html
from .storage import PublicationRepository
from .policies.synthetic import (
    APPLICATION_URL, DEMO_TODAY, SOURCE, ACCEPT_TEXT, REVISED_TEXT, REJECT_TEXT, channel_html,
)


class DeterministicFetcher:
    """Finite fixture map and request budget; never falls back to the network."""
    def __init__(self, *, budget=3):
        self.budget = budget
        self.calls = []

    def __call__(self, url, role):
        if len(self.calls) >= self.budget:
            raise ValueError('synthetic fetch budget exhausted')
        _validate_url_shape(url, ('apply.example.org',))
        if url != APPLICATION_URL or role != 'application':
            raise ValueError('unknown synthetic document')
        self.calls.append((url, role))
        return FetchedDocument(url, role, 'Synthetic application form. Applications are open.')


class RecordingTransport:
    """Local-only transport. Its interface cannot publish to Telegram."""
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.records = []

    def record(self, observation, payload):
        path = self.directory / f'{observation.id}.html'
        path.write_text(payload, encoding='utf-8')
        self.records.append({'observation_id': observation.id, 'path': str(path)})


    def publish(self, payload, *, reply_to_message_id=None):
        """Fake Telegram-shaped receipt, including edit/update message identity."""
        sequence = len(self.records) + 1
        path = self.directory / f'{sequence}.html'
        path.write_text(payload, encoding='utf-8')
        receipt = {'chat_id': 'offline-demo', 'message_id': reply_to_message_id or sequence}
        self.records.append({'path': str(path), 'fake': True, **receipt})
        return receipt


def run_demo(state_dir):
    from .ingestion import persist_audit_evidence
    from .main_flow import deliver_main_opportunities, ShortCardHold
    from .card import is_short_card
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    repository = PublicationRepository(state_dir / 'demo.sqlite3', main_target='offline-demo')
    if repository.source_cursor(SOURCE) is None:
        repository.bootstrap_source_cursor(SOURCE, '1')
    policy = EnrichmentPolicy(('apply.example.org',), (), ('apply.example.org',), 3)
    rule = SourceRule(SOURCE, 'Synthetic organization', ('Erasmus+',), ('Youth Exchange',), (), '')
    engine = RuleEngine(today=DEMO_TODAY, policy='erasmus')
    first = parse_channel_html(SOURCE, channel_html())[0]
    revised = parse_channel_html(SOURCE, channel_html(REVISED_TEXT))[0]
    rejected = parse_channel_html(SOURCE, channel_html(REJECT_TEXT, message_id=3))[0]
    # Never replay an old revision over the latest persisted observation.
    events = ([first, first, revised, revised, rejected]
              if not repository.has_observation(SOURCE, '2') else [revised, rejected])
    fetcher = DeterministicFetcher()
    transport = RecordingTransport(state_dir / 'cards')
    decisions = Counter()
    duplicates = 0
    revisions = []
    receipts = []
    for post in events:
        repository.capture_source_posts(SOURCE, [post])
        decision = engine.decide(post, rule)
        decisions[decision.decision] += 1
        observation = repository.observe(post, decision.decision, decision.reason_codes)
        if not observation.is_new:
            duplicates += 1
            continue
        persist_audit_evidence(repository, post, observation)
        if observation.decision == 'ACCEPT':
            revisions.append(observation.revision_no)
            deliveries = deliver_main_opportunities(repository,
                renderer=lambda item: render_main_card(item, trusted_application_hosts=policy.trusted_application_hosts),
                publish=transport.publish, worker_id='offline-recording', enqueue_limit=10, send_limit=10,
                max_total_messages=None, revalidate=lambda item: engine.decide(Post(item.source,
                    item.message_id, item.post_url, item.text, item.links,
                    datetime.fromisoformat(item.posted_at) if item.posted_at else None, item.evidence), rule),
                link_validator=lambda payload: validate_card_links(payload, policy=policy, fetcher=fetcher),
                short_card_hold=ShortCardHold(hours=24, is_short=is_short_card))
            receipts.extend(dict(delivery, fake=True, chat_id=repository.main_target) for delivery in deliveries)
    report = {'mode': 'offline-demo', 'database': str(repository.path),
              'decisions': dict(decisions), 'duplicates': duplicates,
              'revision_numbers': revisions, 'validated_links': len(fetcher.calls),
              'recorded_cards': len(transport.records), 'live_publications': 0,
              'transport': 'fake-recording-only', 'delivery_receipts': receipts,
              'outbox_stats': {'total': repository.outbox_count(), 'published': repository.published_count()}}
    (state_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report


def deliver_from_cli(args):
    if not (args.send and args.config and args.target
            and re.fullmatch(r'-?[1-9][0-9]*', args.target)
            and args.token_env and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', args.token_env)):
        raise ValueError('explicit --send, --config, numeric --target and --token-env are required')
    if not args.db.is_file():
        raise ValueError('delivery database does not exist')
    config = load_config(args.config)
    token = os.environ.get(args.token_env)
    if not token:
        raise ValueError('the explicitly named token environment variable is empty')
    from . import publisher, link_validation
    from .main_flow import deliver_main_opportunities, ShortCardHold
    from .card import is_short_card
    repository = PublicationRepository(args.db, main_target=args.target)
    engine = RuleEngine(policy=config.policy, future_erasmus_formats=config.future_erasmus_formats,
                        historical_guard=repository.has_pre_activation_identity)
    def revalidate(observation):
        rule = config.rules.get(observation.source)
        if rule is None:
            return False
        return engine.decide(Post(observation.source, observation.message_id, observation.post_url,
            observation.text, observation.links,
            datetime.fromisoformat(observation.posted_at) if observation.posted_at else None,
            observation.evidence), rule)
    deliveries = deliver_main_opportunities(repository,
        renderer=lambda observation: render_main_card(observation,
            trusted_application_hosts=config.enrichment.trusted_application_hosts,
            future_erasmus_formats=config.future_erasmus_formats, layout=config.main_card_layout),
        publish=lambda text, **kwargs: publisher.publish(text, explicit=True, target=args.target, token=token, **kwargs),
        worker_id='explicit-cli', enqueue_limit=1, send_limit=1, max_total_messages=None,
        revalidate=revalidate, short_card_hold=ShortCardHold(hours=24, is_short=is_short_card),
        link_validator=lambda payload: link_validation.validate_card_links(payload, policy=config.enrichment,
            future_erasmus_formats=config.future_erasmus_formats))
    return {'mode': 'explicit-main-delivery', 'deliveries': deliveries}


def approve_from_cli(args):
    # Validate every explicit authorization before opening the database or
    # reading the named environment variable. Nothing guesses a destination.
    if not (args.send and args.approved_by and args.approved_by.strip() and args.config
            and args.review_id and args.review_id > 0 and args.target
            and re.fullmatch(r'-?[1-9][0-9]*', args.target)
            and args.token_env and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', args.token_env)):
        raise ValueError('explicit --send, --approved-by, --config, --review-id, numeric --target and --token-env are required')
    if not args.db.is_file():
        raise ValueError('review database does not exist')
    config = load_config(args.config)
    token = os.environ.get(args.token_env)
    if not token:
        raise ValueError('the explicitly named token environment variable is empty')
    from .delivery import approve_review
    from .review import ReviewRepository
    from . import publisher, link_validation
    repository = PublicationRepository(args.db, main_target=args.target)
    reviews = ReviewRepository(args.db)
    engine = RuleEngine(policy=config.policy, future_erasmus_formats=config.future_erasmus_formats,
                        historical_guard=repository.has_pre_activation_identity)
    def revalidate(observation):
        rule = config.rules.get(observation.source)
        if rule is None:
            raise ValueError('observation source is not enabled in the current configuration')
        post = Post(observation.source, observation.message_id, observation.post_url,
                    observation.text, observation.links,
                    datetime.fromisoformat(observation.posted_at) if observation.posted_at else None,
                    observation.evidence)
        return engine.decide(post, rule)
    def renderer(observation):
        return render_main_card(observation, trusted_application_hosts=config.enrichment.trusted_application_hosts,
                                future_erasmus_formats=config.future_erasmus_formats, layout=config.main_card_layout)
    result = approve_review(reviews, repository, review_id=args.review_id, renderer=renderer,
        publish=lambda text, **kwargs: publisher.publish(text, explicit=True, target=args.target, token=token, **kwargs),
        approved_by=args.approved_by, explicit=True, revalidate=revalidate,
        link_validator=lambda payload: link_validation.validate_card_links(payload, policy=config.enrichment,
                                                          future_erasmus_formats=config.future_erasmus_formats))
    return {'mode': 'explicit-review-approval', 'delivery': result}


def queue_reviews_from_cli(args):
    if not args.db.is_file():
        raise ValueError('review database does not exist')
    if not args.since or not 1 <= args.limit <= 1000:
        raise ValueError('review queue requires --since with timezone and --limit 1..1000')
    from .review import ReviewRepository, _utc_sql
    _utc_sql(args.since)  # Reject invalid input before migrations.
    queued = ReviewRepository(args.db).enqueue(args.since, limit=args.limit)
    return {'mode': 'review-queue-only', 'queued_review_ids': queued, 'live_publications': 0}


def review_report(path, action):
    """Inspect an existing database without migrations, enqueue, or send."""
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError('review database does not exist')
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'observations' not in tables:
            raise ValueError('not an engine database')
        if action == 'status':
            statuses = dict(db.execute('SELECT status,COUNT(*) FROM review_outbox GROUP BY status')) if 'review_outbox' in tables else {}
            return {'mode': 'review-read-only', 'review_statuses': statuses,
                    'decisions': dict(db.execute('SELECT decision,COUNT(*) FROM observations GROUP BY decision'))}
        mapping = [dict(row) for row in db.execute('SELECT id AS review_id,observation_id,opportunity_id,status FROM review_outbox ORDER BY id')] if 'review_outbox' in tables else []
        return {'mode': 'review-read-only', 'mapping': mapping}


def build_parser():
    parser = argparse.ArgumentParser(prog='youthscout-engine', description='Configurable opportunities engine. Collection never sends.')
    parser.add_argument('--version', action='version', version='0.1.0')
    commands = parser.add_subparsers(dest='command', required=True)
    demo = commands.add_parser('demo', help='Fully offline synthetic functional demo; zero live publications')
    demo.add_argument('--state-dir', type=Path, required=True)
    collection = commands.add_parser('collect', help='Read public Telegram previews and persist decisions; never send')
    collection.add_argument('--config', type=Path, required=True)
    collection.add_argument('--db', type=Path, required=True)
    collection.add_argument('--limit', type=int, default=100)
    collection.add_argument('--max-pages', type=int, default=5)
    delivery = commands.add_parser('deliver', help='Explicitly authorized Main delivery with current-policy safety checks')
    delivery.add_argument('--config', type=Path, required=True)
    delivery.add_argument('--db', type=Path, required=True)
    delivery.add_argument('--target')
    delivery.add_argument('--token-env')
    delivery.add_argument('--send', action='store_true')
    review = commands.add_parser('review', help='Read-only status/mapping, or explicitly authorized single-card approval')
    review.add_argument('action', choices=('status', 'mapping', 'queue', 'approve'))
    review.add_argument('--since', help='Queue snapshots created since this ISO timestamp (timezone required)')
    review.add_argument('--limit', type=int, default=20)
    review.add_argument('--db', type=Path, required=True)
    review.add_argument('--review-id', type=int)
    review.add_argument('--config', type=Path)
    review.add_argument('--target', help='Exact numeric destination; use --target=-123 for negative IDs')
    review.add_argument('--approved-by')
    review.add_argument('--send', action='store_true', help='Explicitly authorize one live manual approval')
    review.add_argument('--token-env', help='Name of environment variable, never a token on the command line')
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == 'demo':
            report = run_demo(args.state_dir)
        elif args.command == 'collect':
            from .ingestion import collect
            report = collect(load_config(args.config), args.db, limit=args.limit, max_pages=args.max_pages)
        elif args.command == 'deliver':
            report = deliver_from_cli(args)
        elif args.command == 'review':
            if args.action == 'approve':
                report = approve_from_cli(args)
            elif args.action == 'queue':
                report = queue_reviews_from_cli(args)
            else:
                report = review_report(args.db, args.action)
        else:
            parser.error('unknown command')
    except (ConfigError, ValueError, OSError, sqlite3.Error, RuntimeError, KeyError) as exc:
        print(f'youthscout-engine: {exc}', file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
