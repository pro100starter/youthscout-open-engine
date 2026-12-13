"""Bounded public-preview ingestion. No publication or external enrichment."""
from collections import Counter
from pathlib import Path
import sqlite3
import json
import hashlib

from . import scraper
from .rules import RuleEngine
from .storage import PublicationRepository


def _raw_hash(post):
    raw = json.dumps({'url': post.url, 'text': post.text, 'links': post.links,
                      'posted_at': post.posted_at.isoformat() if post.posted_at else None},
                     ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode()).hexdigest()


def persist_audit_evidence(repository, post, observation):
    """Atomically record local evidence and consume only this exact raw snapshot.

    enqueue_audit's legacy completion is unguarded; ingestion must not use it
    because a concurrent capture may already have replaced the backlog row.
    No audit message is dispatched or represented as published here.
    """
    from .audit import render_audit_card
    payload = render_audit_card(post, event=repository.audit_event(observation.id),
                                decision=observation.decision, reason_codes=observation.reason_codes)
    with sqlite3.connect(repository.path, timeout=10) as db:
        db.execute('BEGIN IMMEDIATE')
        matching = db.execute('SELECT 1 FROM source_backlog WHERE source=? AND message_id=? AND raw_hash=?',
                              (post.source, int(post.message_id), _raw_hash(post))).fetchone()
        if matching is None:
            return False
        db.execute('''INSERT OR IGNORE INTO audit_outbox(
            observation_id,source,cycle_id,target_chat_id,payload_text,payload_hash)
            VALUES(?,?,?,?,?,?)''',
            (observation.id, post.source, 'collect:' + _raw_hash(post), repository.audit_target,
             payload, hashlib.sha256(payload.encode()).hexdigest()))
        db.execute("UPDATE source_backlog SET status='processed',updated_at=CURRENT_TIMESTAMP WHERE source=? AND message_id=? AND raw_hash=?",
                   (post.source, int(post.message_id), _raw_hash(post)))
    return True


def collect(config, db_path, *, limit=100, max_pages=5):
    if not 1 <= limit <= 1000 or not 1 <= max_pages <= 20:
        raise ValueError('limit must be 1..1000 and max-pages 1..20')
    repository = PublicationRepository(Path(db_path))
    engine = RuleEngine(policy=config.policy, future_erasmus_formats=config.future_erasmus_formats,
                        historical_guard=repository.has_pre_activation_identity)
    processed = 0
    captured = 0
    decisions = Counter()
    cursors = {}
    for source, rule in config.rules.items():
        previous = repository.source_cursor(source)
        posts = scraper.scrape_channel(source)
        all_posts = list(posts)
        # A first run intentionally imports only the current public preview.
        # Subsequent runs bridge to the durable cursor or fail without advancing.
        if previous is not None and posts:
            oldest = min(int(p.message_id) for p in posts)
            pages = 1
            while oldest > int(previous):
                if pages >= max_pages:
                    raise ValueError(f'pagination budget exhausted for {source}; cursor not advanced')
                older = scraper.scrape_channel(source, before_message_id=str(oldest))
                pages += 1
                if not older:
                    break
                next_oldest = min(int(p.message_id) for p in older)
                if next_oldest >= oldest:
                    raise ValueError(f'pagination made no progress for {source}; cursor not advanced')
                all_posts.extend(older)
                oldest = next_oldest
        if previous is None and not all_posts:
            cursors[source] = None
            continue
        if previous is None:
            minimum = min(int(p.message_id) for p in all_posts)
            repository.bootstrap_source_cursor(source, str(max(1, minimum - 1)))
            # Cursor values must be positive. Seed message 1 into the same
            # durable backlog rather than bypassing the global process limit.
            for post in all_posts:
                if post.message_id == '1':
                    with sqlite3.connect(repository.path) as db:
                        seeded = db.execute('''INSERT OR IGNORE INTO source_backlog(
                            source,message_id,post_url,text,links_json,posted_at,raw_hash)
                            VALUES(?,?,?,?,?,?,?)''',
                            (source, 1, post.url, post.text, json.dumps(post.links, ensure_ascii=False),
                             post.posted_at.isoformat() if post.posted_at else None,
                             _raw_hash(post)))
                        captured += max(0, seeded.rowcount)
        captured += repository.capture_source_posts(source, all_posts)
        for post in repository.pending_source_posts(source, limit=max(0, limit - processed)):
            decision = engine.decide(post, rule)
            observation = repository.observe(post, decision.decision, decision.reason_codes)
            persist_audit_evidence(repository, post, observation)
            decisions[decision.decision] += 1
            processed += 1
        cursors[source] = repository.source_cursor(source)
    return {'mode': 'collect-only', 'processed': processed, 'captured': captured,
            'decisions': dict(decisions), 'cursors': cursors,
            'bootstrap': 'current-visible-preview', 'live_publications': 0}
