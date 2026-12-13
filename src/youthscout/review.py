"""Durable manual-review queue and destination-scoped delivery.

Displayed review IDs resolve through ReviewRepository.observation_id(), never by
assuming equality with observation IDs. Explicit approval uses delivery.approve_review.
Module execution delegates to the configured engine CLI.
"""
import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

from .audit import _REASON_TEXT, _bounded_html_text
from .publisher import DefinitivePublicationError, UncertainPublicationError, validate_receipt

# Set once the private review channel exists; until then nothing is sent.
REVIEW_TARGET: str | None = "review"
MAX_REVIEW_CARD_LENGTH = 3900

# Same set the Filter channel marks with ⚠️ (audit.render_audit_card).
MANUAL_REASONS = frozenset({
    'MISSING_VENUE', 'MISSING_ERASMUS_EVIDENCE', 'MISSING_DIRECT_SOURCE',
    'CONTRADICTORY_DATES', 'VENUE_CONFLICT', 'UNKNOWN_EVIDENCE_AUTHORITY',
    'UNBOUND_EXTERNAL_EVIDENCE', 'CROSS_SOURCE_CONFIRMATION_REQUIRED',
    'OFFICIAL_DATE_CONFLICT',
})

# Owner decision: European Solidarity Corps posts never go to review.
_ESC = re.compile(
    r'\bESC\b|European\s+Solidarity\s+Corps|корпус\w*\s+солідарност',
    re.IGNORECASE,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_outbox(
    id INTEGER PRIMARY KEY,
    observation_id INTEGER NOT NULL UNIQUE REFERENCES observations(id),
    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
    reason_codes_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','publishing','published','failed')),
    payload_text TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    claim_token TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    telegram_chat_id TEXT,
    telegram_message_id INTEGER,
    last_error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    published_at TEXT,
    CHECK(status <> 'published' OR (telegram_message_id IS NOT NULL AND published_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS review_outbox_opportunity ON review_outbox(opportunity_id);
"""


def needs_review(decision: str, reason_codes, text: str) -> bool:
    codes = tuple(reason_codes or ())
    return (
        decision == 'REJECT'
        and bool(codes)
        and all(code in MANUAL_REASONS for code in codes)
        and not _ESC.search(text or '')
    )


def render_review_card(review_id: int, *, source: str, message_id: str, post_url: str,
                       text: str, reason_codes) -> str:
    import html
    reasons = [_REASON_TEXT.get(code, 'Потрібна ручна перевірка.') for code in reason_codes]
    lines = [f'🟡 <b>На перевірку №{review_id}</b>', '']
    lines += [f'• {html.escape(reason)}' for reason in dict.fromkeys(reasons)]
    link = html.escape(post_url, quote=True)
    lines += ['', f'Джерело: <a href="{link}">@{html.escape(source)} #{html.escape(str(message_id))}</a>', '', '']
    prefix = '\n'.join(lines)
    return prefix + _bounded_html_text(text, MAX_REVIEW_CARD_LENGTH - len(prefix))


def _utc_sql(value: str) -> str:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError('--since must include a timezone')
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


class ReviewRepository:
    def __init__(self, path: Path, *, target: str = 'review'):
        if not isinstance(target, str) or not target.strip():
            raise ValueError('review destination ID is required')
        self.target = target
        self.path = Path(path)
        with self._db() as db:
            db.executescript(_SCHEMA)
            if 'target_chat_id' not in {row[1] for row in db.execute('PRAGMA table_info(review_outbox)')}:
                db.execute("ALTER TABLE review_outbox ADD COLUMN target_chat_id TEXT NOT NULL DEFAULT 'review'")

    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    def observation_id(self, review_id: int) -> int:
        """Resolve the displayed review number; it is NOT an observation number."""
        with self._db() as db:
            row = db.execute('SELECT observation_id FROM review_outbox WHERE id=?', (review_id,)).fetchone()
        if row is None:
            raise KeyError(review_id)
        return row[0]

    def enqueue(self, since: str, *, limit: int = 20) -> list[int]:
        """Queue current reviewable snapshots; render without a database write lock."""
        from .storage import PublicationRepository
        # Share the observation/dispatch advisory lock, not SQLite's writer lock.
        with PublicationRepository.dispatch_lock(self):
            return self._enqueue(since, limit=limit)

    def _enqueue(self, since: str, *, limit: int) -> list[int]:
        since_sql = _utc_sql(since)
        queued = []
        with self._db() as db:
            rows = db.execute("""SELECT o.* FROM observations o
                JOIN opportunities p ON p.id=o.opportunity_id
                WHERE o.decision='REJECT' AND o.created_at>=? AND p.blocked_reason IS NULL
                AND o.id=(SELECT x.id FROM observations x WHERE x.opportunity_id=o.opportunity_id
                    ORDER BY CASE WHEN x.posted_at IS NULL THEN 1 ELSE 0 END DESC,
                    datetime(x.posted_at) DESC,x.revision_no DESC LIMIT 1)
                AND NOT EXISTS(SELECT 1 FROM review_outbox r WHERE r.opportunity_id=o.opportunity_id)
                AND NOT EXISTS(SELECT 1 FROM publication_outbox p
                    WHERE p.opportunity_id=o.opportunity_id AND p.status IN ('pending','publishing','published'))
                ORDER BY o.id""", (since_sql,)).fetchall()
            review_id = db.execute('SELECT COALESCE(MAX(id),0)+1 FROM review_outbox').fetchone()[0]
        for row in rows:
            if len(queued) >= limit:
                break
            codes = tuple(json.loads(row['reason_codes_json']))
            if not needs_review(row['decision'], codes, row['text']):
                continue
            payload = render_review_card(review_id, source=row['source'], message_id=row['message_id'],
                post_url=row['post_url'], text=row['text'], reason_codes=codes)
            with self._db() as db:
                db.execute('BEGIN IMMEDIATE')
                cursor = db.execute("""INSERT OR IGNORE INTO review_outbox(
                    id,observation_id,opportunity_id,reason_codes_json,payload_text,payload_hash,target_chat_id)
                    SELECT ?,?,?,?,?,?,? WHERE NOT EXISTS(SELECT 1 FROM review_outbox WHERE opportunity_id=?)""",
                    (review_id, row['id'], row['opportunity_id'], json.dumps(codes), payload,
                     hashlib.sha256(payload.encode()).hexdigest(), self.target, row['opportunity_id']))
                if cursor.rowcount == 1:
                    queued.append(review_id)
                    review_id += 1
        return queued

    def claim_next(self, worker_id: str):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(
                "SELECT * FROM review_outbox WHERE status='pending' AND target_chat_id=? ORDER BY id LIMIT 1",
                (self.target,)
            ).fetchone()
            if row is None:
                return None
            token = f'{worker_id}:{uuid.uuid4().hex}'
            db.execute(
                """UPDATE review_outbox SET status='publishing',claim_token=?,
                   attempt_count=attempt_count+1,updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='pending'""",
                (token, row['id']),
            )
            return dict(row, claim_token=token, status='publishing')

    def mark_published(self, review_id: int, token: str, chat_id: str, message_id: int):
        validate_receipt({'chat_id': chat_id, 'message_id': message_id}, self.target)
        with self._db() as db:
            updated = db.execute(
                """UPDATE review_outbox SET status='published',telegram_chat_id=?,
                   telegram_message_id=?,published_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='publishing' AND claim_token=? AND target_chat_id=?""",
                (chat_id, message_id, review_id, token, self.target),
            )
            if updated.rowcount != 1:
                raise RuntimeError('review claim is stale or not publishing')

    def mark_failed(self, review_id: int, token: str, error: str):
        with self._db() as db:
            db.execute(
                """UPDATE review_outbox SET status='failed',last_error=?,updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='publishing' AND claim_token=?""",
                (error[:300], review_id, token),
            )


def publish_review(text: str, *, target: str | None = None, token: str | None = None,
                   explicit: bool = False) -> dict:
    from .publisher import publish_review as send
    return send(text, target=target, token=token, explicit=explicit)


def deliver(repository: ReviewRepository, *, publish, worker_id: str, limit: int) -> list[dict]:
    delivered = []
    while len(delivered) < limit:
        claimed = repository.claim_next(worker_id)
        if claimed is None:
            break
        try:
            receipt = publish(claimed['payload_text'])
        except DefinitivePublicationError as exc:
            repository.mark_failed(claimed['id'], claimed['claim_token'], str(exc))
            raise
        # Uncertain outcomes stay 'publishing': never risk a duplicate.
        validate_receipt(receipt, repository.target)
        repository.mark_published(claimed['id'], claimed['claim_token'],
                                  receipt['chat_id'], receipt['message_id'])
        delivered.append({'review_id': claimed['id'], 'message_id': receipt['message_id']})
    return delivered


def main(argv=None) -> int:
    # Keep module execution as a compatibility alias, not a second unconfigured
    # sending path. The configured CLI owns authorization and destinations.
    from .cli import main as engine_main
    return engine_main(argv)


if __name__ == '__main__':
    raise SystemExit(main())
