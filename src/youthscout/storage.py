import hashlib
import fcntl
from contextlib import contextmanager
from functools import wraps
import json
import sqlite3
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from .dedup import canonical_url, dedup_worthy_url, project_key, title_dates_key
from .cursor import _message_number
from .models import ExternalEvidence, Post


MAX_CARD_LENGTH = 3900


@dataclass(frozen=True)
class Observation:
    id: int
    opportunity_id: int
    revision_no: int
    source: str
    message_id: str
    post_url: str
    text: str
    links: tuple[str, ...]
    decision: str
    reason_codes: tuple[str, ...]
    evidence: ExternalEvidence
    posted_at: str | None
    content_hash: str
    is_material: bool
    is_new: bool = True


@dataclass(frozen=True)
class OutboxItem:
    id: int
    opportunity_id: int
    observation_id: int
    kind: str
    reply_to_outbox_id: int | None
    target_chat_id: str
    status: str
    payload_text: str
    payload_hash: str
    attempt_count: int
    claim_token: str | None
    telegram_chat_id: str | None
    telegram_message_id: int | None


@dataclass(frozen=True)
class SourceReplyOutboxItem:
    id: int
    parent_outbox_id: int
    target_chat_id: str
    source_url: str
    payload_text: str
    payload_hash: str
    status: str
    attempt_count: int
    claim_token: str | None
    parent_message_id: int
    telegram_chat_id: str | None
    telegram_message_id: int | None


@dataclass(frozen=True)
class AuditOutboxItem:
    id: int
    observation_id: int
    source: str
    cycle_id: str
    target_chat_id: str
    status: str
    payload_text: str
    payload_hash: str
    claim_token: str | None
    telegram_message_id: int | None


@dataclass(frozen=True)
class AuditOpportunityContext:
    status: str
    canonical_main_message_id: int | None


def _serialized_observation(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.dispatch_lock():
            return method(self, *args, **kwargs)
    return wrapped


class PublicationRepository:
    @contextmanager
    def dispatch_lock(self):
        """Serialize observation commits and final dispatch across processes.

        This advisory lock is separate from SQLite: no writer transaction is
        held over network IO. All observation writers must use observe().
        Callbacks inside this section must not recursively write observations.
        """
        with self.path.resolve().with_suffix(self.path.suffix + '.dispatch.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def __init__(self, path: Path, *, main_target: str = 'main', audit_target: str = 'audit'):
        if not isinstance(main_target, str) or not main_target.strip() or not isinstance(audit_target, str) or not audit_target.strip():
            raise ValueError('destination IDs must be nonempty strings')
        self.main_target = main_target
        self.audit_target = audit_target
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _migrate(self) -> None:
        with self._db() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS opportunities(
                    id INTEGER PRIMARY KEY,
                    blocked_reason TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS observations(
                    id INTEGER PRIMARY KEY,
                    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
                    revision_no INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    text TEXT NOT NULL,
                    links_json TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    reason_codes_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL DEFAULT '{}',
                    posted_at TEXT,
                    content_hash TEXT NOT NULL,
                    is_material INTEGER NOT NULL CHECK(is_material IN (0,1)),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(opportunity_id, revision_no)
                );
                CREATE TABLE IF NOT EXISTS delivery_issue(
                    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
                    observation_id INTEGER NOT NULL REFERENCES observations(id),
                    reason_code TEXT NOT NULL,
                    error TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    resolved INTEGER NOT NULL DEFAULT 0 CHECK(resolved IN (0,1)),
                    resolved_at TEXT,
                    PRIMARY KEY(opportunity_id, observation_id)
                );
                CREATE TABLE IF NOT EXISTS opportunity_keys(
                    kind TEXT NOT NULL,
                    value TEXT NOT NULL,
                    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
                    PRIMARY KEY(kind, value)
                );
                CREATE TABLE IF NOT EXISTS publication_outbox(
                    id INTEGER PRIMARY KEY,
                    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
                    observation_id INTEGER NOT NULL UNIQUE REFERENCES observations(id),
                    kind TEXT NOT NULL CHECK(kind IN ('initial','update')),
                    reply_to_outbox_id INTEGER REFERENCES publication_outbox(id),
                    target_chat_id TEXT NOT NULL DEFAULT 'main',
                    status TEXT NOT NULL CHECK(status IN ('pending','publishing','published','failed')),
                    payload_text TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    claim_token TEXT,
                    claimed_at TEXT,
                    last_error TEXT,
                    telegram_chat_id TEXT,
                    telegram_message_id INTEGER,
                    published_at TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    CHECK((kind='initial' AND reply_to_outbox_id IS NULL) OR
                          (kind='update' AND reply_to_outbox_id IS NOT NULL)),
                    CHECK(status <> 'published' OR
                          (telegram_chat_id IS NOT NULL AND telegram_message_id IS NOT NULL AND published_at IS NOT NULL))
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_initial_message_per_opportunity
                    ON publication_outbox(opportunity_id) WHERE kind='initial';
                CREATE INDEX IF NOT EXISTS publication_telegram_message_lookup
                    ON publication_outbox(telegram_chat_id, telegram_message_id)
                    WHERE telegram_message_id IS NOT NULL;
                CREATE TABLE IF NOT EXISTS source_reply_outbox(
                    id INTEGER PRIMARY KEY,
                    parent_outbox_id INTEGER NOT NULL UNIQUE REFERENCES publication_outbox(id),
                    target_chat_id TEXT NOT NULL DEFAULT 'main',
                    source_url TEXT NOT NULL,
                    payload_text TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending','publishing','published','failed')),
                    claim_token TEXT,
                    claimed_at TEXT,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    telegram_chat_id TEXT,
                    telegram_message_id INTEGER,
                    published_at TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    CHECK(status <> 'published' OR
                        (telegram_chat_id IS NOT NULL AND telegram_message_id IS NOT NULL AND published_at IS NOT NULL))
                );
                CREATE UNIQUE INDEX IF NOT EXISTS unique_source_reply_telegram_message
                    ON source_reply_outbox(telegram_chat_id, telegram_message_id)
                    WHERE telegram_message_id IS NOT NULL;
                CREATE TABLE IF NOT EXISTS publication_recovery_audit(
                    id INTEGER PRIMARY KEY,
                    outbox_id INTEGER NOT NULL REFERENCES publication_outbox(id),
                    action TEXT NOT NULL CHECK(action IN ('retry-failed','confirm-not-sent','confirm-delivered')),
                    operator TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    before_status TEXT NOT NULL,
                    after_status TEXT NOT NULL,
                    telegram_chat_id TEXT,
                    telegram_message_id INTEGER,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS source_cursors(
                    source TEXT PRIMARY KEY,
                    message_id INTEGER NOT NULL CHECK(message_id > 0),
                    bootstrapped_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS source_backlog(
                    source TEXT NOT NULL,
                    message_id INTEGER NOT NULL CHECK(message_id > 0),
                    post_url TEXT NOT NULL,
                    text TEXT NOT NULL,
                    links_json TEXT NOT NULL,
                    posted_at TEXT,
                    raw_hash TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending','processed')),
                    captured_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(source,message_id)
                );
                CREATE TABLE IF NOT EXISTS audit_outbox(
                    id INTEGER PRIMARY KEY,
                    observation_id INTEGER NOT NULL UNIQUE REFERENCES observations(id),
                    source TEXT NOT NULL,
                    cycle_id TEXT NOT NULL,
                    target_chat_id TEXT NOT NULL DEFAULT 'audit',
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending','publishing','published','failed')),
                    payload_text TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    claim_token TEXT,
                    claimed_at TEXT,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    telegram_message_id INTEGER,
                    last_error TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    published_at TEXT
                );
                PRAGMA user_version=10;
                """
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(observations)")}
            if "evidence_json" not in columns:
                db.execute("ALTER TABLE observations ADD COLUMN evidence_json TEXT NOT NULL DEFAULT '{}'")
            observation_sql = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='observations'"
            ).fetchone()[0]
            compact_sql = "".join(observation_sql.lower().split())
            if "unique(source,message_id)" in compact_sql:
                db.commit()
                db.execute("PRAGMA foreign_keys=OFF")
                db.execute("PRAGMA legacy_alter_table=ON")
                db.executescript(
                    """
                    BEGIN IMMEDIATE;
                    ALTER TABLE observations RENAME TO observations_legacy;
                    CREATE TABLE observations(
                        id INTEGER PRIMARY KEY,
                        opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
                        revision_no INTEGER NOT NULL,
                        source TEXT NOT NULL,
                        message_id TEXT NOT NULL,
                        post_url TEXT NOT NULL,
                        text TEXT NOT NULL,
                        links_json TEXT NOT NULL,
                        decision TEXT NOT NULL,
                        reason_codes_json TEXT NOT NULL,
                        evidence_json TEXT NOT NULL DEFAULT '{}',
                        posted_at TEXT,
                        content_hash TEXT NOT NULL,
                        is_material INTEGER NOT NULL CHECK(is_material IN (0,1)),
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(opportunity_id, revision_no)
                    );
                    INSERT INTO observations(
                        id,opportunity_id,revision_no,source,message_id,post_url,text,
                        links_json,decision,reason_codes_json,evidence_json,posted_at,
                        content_hash,is_material,created_at
                    ) SELECT
                        id,opportunity_id,revision_no,source,message_id,post_url,text,
                        links_json,decision,reason_codes_json,evidence_json,posted_at,
                        content_hash,is_material,created_at
                    FROM observations_legacy;
                    DROP TABLE observations_legacy;
                    COMMIT;
                    """
                )
                db.execute("PRAGMA legacy_alter_table=OFF")
                db.execute("PRAGMA foreign_keys=ON")
                violations = db.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise RuntimeError("observation revision migration broke foreign keys")
            recovery_audit_sql = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='publication_recovery_audit'"
            ).fetchone()[0]
            if "publication_outbox_legacy" in recovery_audit_sql:
                # A historical outbox-table rebuild renamed this foreign key while
                # foreign keys were disabled, leaving recovery writes unusable.
                db.commit()
                db.execute("PRAGMA foreign_keys=OFF")
                db.executescript(
                    """
                    BEGIN IMMEDIATE;
                    ALTER TABLE publication_recovery_audit RENAME TO publication_recovery_audit_legacy;
                    CREATE TABLE publication_recovery_audit(
                        id INTEGER PRIMARY KEY,
                        outbox_id INTEGER NOT NULL REFERENCES publication_outbox(id),
                        action TEXT NOT NULL CHECK(action IN ('retry-failed','confirm-not-sent','confirm-delivered')),
                        operator TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        before_status TEXT NOT NULL,
                        after_status TEXT NOT NULL,
                        telegram_chat_id TEXT,
                        telegram_message_id INTEGER,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    INSERT INTO publication_recovery_audit(
                        id,outbox_id,action,operator,reason,before_status,after_status,
                        telegram_chat_id,telegram_message_id,created_at
                    ) SELECT
                        id,outbox_id,action,operator,reason,before_status,after_status,
                        telegram_chat_id,telegram_message_id,created_at
                    FROM publication_recovery_audit_legacy;
                    DROP TABLE publication_recovery_audit_legacy;
                    COMMIT;
                    """
                )
                db.execute("PRAGMA foreign_keys=ON")
                violations = db.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise RuntimeError("recovery audit migration broke foreign keys")
            columns = {row[1] for row in db.execute("PRAGMA table_info(observations)")}
            if "evidence_json" not in columns:
                db.execute("ALTER TABLE observations ADD COLUMN evidence_json TEXT NOT NULL DEFAULT '{}'")
            opportunity_columns = {row[1] for row in db.execute("PRAGMA table_info(opportunities)")}
            if "blocked_reason" not in opportunity_columns:
                db.execute("ALTER TABLE opportunities ADD COLUMN blocked_reason TEXT")
            outbox_columns = {
                row[1] for row in db.execute("PRAGMA table_info(publication_outbox)")
            }
            if "target_chat_id" not in outbox_columns:
                db.execute(
                    """ALTER TABLE publication_outbox ADD COLUMN target_chat_id TEXT
                       NOT NULL DEFAULT 'main'"""
                )
            db.execute("DROP INDEX IF EXISTS unique_telegram_message")
            db.execute(
                """CREATE INDEX IF NOT EXISTS publication_telegram_message_lookup
                   ON publication_outbox(telegram_chat_id, telegram_message_id)
                   WHERE telegram_message_id IS NOT NULL"""
            )
            # Short v2 cards (the operator, 2026-12-05): a manual «Про проєкт» text
            # and a one-time 12h hold before Main, announced in Audit.
            db.execute(
                """CREATE TABLE IF NOT EXISTS card_enrichment(
                    observation_id INTEGER PRIMARY KEY REFERENCES observations(id),
                    about_text TEXT NOT NULL CHECK(length(trim(about_text)) BETWEEN 1 AND 600),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS card_hold(
                    opportunity_id INTEGER PRIMARY KEY REFERENCES opportunities(id),
                    observation_id INTEGER NOT NULL REFERENCES observations(id),
                    held_until TEXT NOT NULL,
                    notified_at TEXT,
                    approved_at TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"""
            )
            # ⚠️ posts sent to the review channel: once per project, 24h to answer.
            db.execute(
                """CREATE TABLE IF NOT EXISTS review_notice(
                    opportunity_id INTEGER PRIMARY KEY REFERENCES opportunities(id),
                    observation_id INTEGER NOT NULL REFERENCES observations(id),
                    sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"""
            )
            # A ⚠️ post the operator approved by hand (the operator, 2026-12-06).
            db.execute(
                """CREATE TABLE IF NOT EXISTS manual_approval(
                    observation_id INTEGER PRIMARY KEY REFERENCES observations(id),
                    outbox_id INTEGER NOT NULL REFERENCES publication_outbox(id),
                    reason_codes_json TEXT NOT NULL,
                    approved_by TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"""
            )
            db.execute("CREATE TABLE IF NOT EXISTS migration_done(name TEXT PRIMARY KEY)")
            if not db.execute("SELECT 1 FROM migration_done WHERE name='project_keys'").fetchone():
                # Older posts get the «project name + country» key too, so a
                # repost of an older project is recognised. Keys are only
                # added; existing projects are never merged after the fact.
                for observation_id, opportunity_id, text in db.execute(
                        "SELECT id, opportunity_id, text FROM observations ORDER BY id").fetchall():
                    named = project_key(text)
                    if named:
                        db.execute(
                            "INSERT OR IGNORE INTO opportunity_keys(kind,value,opportunity_id) VALUES(?,?,?)",
                            ("project", named, opportunity_id))
                db.execute("INSERT INTO migration_done(name) VALUES('project_keys')")
            db.execute("PRAGMA user_version=10")

    @staticmethod
    def _identity_keys(post: Post) -> list[tuple[str, str]]:
        keys = [
            ("url", canonical_url(url))
            for url in post.links
            if dedup_worthy_url(url)
        ]
        title_key = title_dates_key(post.text)
        if title_key:
            keys.append(("title_dates", title_key))
        named = project_key(post.text)
        if named:
            keys.append(("project", named))
        if not keys:
            keys.append(("source_message", f"{post.source}:{post.message_id}"))
        return list(dict.fromkeys(keys))

    @staticmethod
    def _content_hash(
        post: Post, decision: str, reason_codes: tuple[str, ...]
    ) -> str:
        payload = json.dumps(
            {
                "source": post.source,
                "message_id": post.message_id,
                "post_url": post.url,
                "text": post.text,
                "links": sorted(post.links),
                "posted_at": post.posted_at.isoformat() if post.posted_at else None,
                "decision": decision,
                "reason_codes": reason_codes,
                "evidence": {key: value for key, value in asdict(post.evidence).items()
                             if key != 'presentation' or value is not None} if post.evidence else {},
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    @staticmethod
    def _observation(row: sqlite3.Row, *, is_new: bool = True) -> Observation:
        evidence_data = json.loads(row["evidence_json"] or "{}")
        if "evidence_urls" in evidence_data:
            evidence_data["evidence_urls"] = tuple(evidence_data["evidence_urls"])
        return Observation(
            id=row["id"],
            opportunity_id=row["opportunity_id"],
            revision_no=row["revision_no"],
            source=row["source"],
            message_id=row["message_id"],
            post_url=row["post_url"],
            text=row["text"],
            links=tuple(json.loads(row["links_json"])),
            decision=row["decision"],
            reason_codes=tuple(json.loads(row["reason_codes_json"])),
            evidence=ExternalEvidence(**evidence_data),
            posted_at=row["posted_at"],
            content_hash=row["content_hash"],
            is_material=bool(row["is_material"]),
            is_new=is_new,
        )

    @staticmethod
    def _outbox(row: sqlite3.Row) -> OutboxItem:
        return OutboxItem(
            id=row["id"],
            opportunity_id=row["opportunity_id"],
            observation_id=row["observation_id"],
            kind=row["kind"],
            reply_to_outbox_id=row["reply_to_outbox_id"],
            target_chat_id=row["target_chat_id"],
            status=row["status"],
            payload_text=row["payload_text"],
            payload_hash=row["payload_hash"],
            attempt_count=row["attempt_count"],
            claim_token=row["claim_token"],
            telegram_chat_id=row["telegram_chat_id"],
            telegram_message_id=row["telegram_message_id"],
        )

    @staticmethod
    def _source_reply(row: sqlite3.Row) -> SourceReplyOutboxItem:
        return SourceReplyOutboxItem(
            id=row["id"], parent_outbox_id=row["parent_outbox_id"],
            target_chat_id=row["target_chat_id"], source_url=row["source_url"],
            payload_text=row["payload_text"], payload_hash=row["payload_hash"],
            status=row["status"], attempt_count=row["attempt_count"],
            claim_token=row["claim_token"], parent_message_id=row["parent_message_id"],
            telegram_chat_id=row["telegram_chat_id"], telegram_message_id=row["telegram_message_id"],
        )

    @staticmethod
    def _audit_outbox(row: sqlite3.Row) -> AuditOutboxItem:
        return AuditOutboxItem(
            id=row["id"],
            observation_id=row["observation_id"],
            source=row["source"],
            cycle_id=row["cycle_id"],
            target_chat_id=row["target_chat_id"],
            status=row["status"],
            payload_text=row["payload_text"],
            payload_hash=row["payload_hash"],
            claim_token=row["claim_token"],
            telegram_message_id=row["telegram_message_id"],
        )

    def has_pre_activation_identity(self, post: Post, cutoff) -> bool:
        """Read durable source/recruitment history, including cross-source reposts.

        Never rewrite old decisions. Missing/naive historic timestamps fail
        closed; identity uses the same concrete keys as ordinary observation.
        """
        from .future_formats import FutureErasmusFormats
        policy = FutureErasmusFormats(True, cutoff)
        keys = self._identity_keys(post)
        with self._db() as db:
            ids = {row[0] for row in db.execute(
                'SELECT opportunity_id FROM observations WHERE source=? AND message_id=?',
                (post.source, post.message_id))}
            for kind, value in keys:
                ids.update(row[0] for row in db.execute(
                    'SELECT opportunity_id FROM opportunity_keys WHERE kind=? AND value=?',
                    (kind, value)))
            return any(not policy.permits(row[0]) for identity in ids
                       for row in db.execute('SELECT posted_at FROM observations WHERE opportunity_id=?', (identity,)))

    @_serialized_observation
    def observe(self, post: Post, decision: str, reason_codes: tuple[str, ...]) -> Observation:
        keys = self._identity_keys(post)
        content_hash = self._content_hash(post, decision, reason_codes)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT * FROM observations
                   WHERE source=? AND message_id=?
                   ORDER BY revision_no DESC LIMIT 1""",
                (post.source, post.message_id),
            ).fetchone()
            if existing and existing["content_hash"] == content_hash:
                return self._observation(existing, is_new=False)

            opportunity_ids = sorted(
                ({existing["opportunity_id"]} if existing else set())
                | {
                    row[0]
                    for kind, value in keys
                    for row in db.execute(
                        "SELECT opportunity_id FROM opportunity_keys WHERE kind=? AND value=?",
                        (kind, value),
                    ).fetchall()
                }
            )
            if opportunity_ids:
                opportunity_id = min(opportunity_ids)
                if len(opportunity_ids) > 1:
                    db.executemany(
                        "UPDATE opportunities SET blocked_reason='IDENTITY_CONFLICT' WHERE id=?",
                        [(item_id,) for item_id in opportunity_ids],
                    )
                    db.executemany(
                        """UPDATE publication_outbox
                           SET status='failed', last_error='IDENTITY_CONFLICT',
                               updated_at=CURRENT_TIMESTAMP
                           WHERE opportunity_id=? AND status='pending'""",
                        [(item_id,) for item_id in opportunity_ids],
                    )
            else:
                opportunity_id = db.execute("INSERT INTO opportunities DEFAULT VALUES").lastrowid

            prior_hash = db.execute(
                "SELECT 1 FROM observations WHERE opportunity_id=? AND content_hash=?",
                (opportunity_id, content_hash),
            ).fetchone()
            revision_no = db.execute(
                "SELECT COALESCE(MAX(revision_no),0)+1 FROM observations WHERE opportunity_id=?",
                (opportunity_id,),
            ).fetchone()[0]
            cursor = db.execute(
                """INSERT INTO observations(
                       opportunity_id,revision_no,source,message_id,post_url,text,links_json,
                       decision,reason_codes_json,evidence_json,posted_at,content_hash,is_material
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    opportunity_id,
                    revision_no,
                    post.source,
                    post.message_id,
                    post.url,
                    post.text,
                    json.dumps(post.links, ensure_ascii=False),
                    decision,
                    json.dumps(reason_codes, ensure_ascii=False),
                    json.dumps(asdict(post.evidence) if post.evidence else {}, ensure_ascii=False),
                    post.posted_at.isoformat() if post.posted_at else None,
                    content_hash,
                    0 if prior_hash else 1,
                ),
            )
            current_id = db.execute(
                """SELECT id FROM observations WHERE opportunity_id=?
                    ORDER BY CASE WHEN posted_at IS NULL THEN 1 ELSE 0 END DESC,
                             datetime(posted_at) DESC, revision_no DESC
                    LIMIT 1""",
                (opportunity_id,),
            ).fetchone()[0]
            if current_id == cursor.lastrowid:
                superseded_reason = (
                    "SUPERSEDED_BY_NON_ACCEPT"
                    if decision in ("REVIEW", "REJECT")
                    else "SUPERSEDED_BY_NEWER_OBSERVATION"
                )
                db.execute(
                    """UPDATE publication_outbox
                       SET status='failed', last_error=?, updated_at=CURRENT_TIMESTAMP
                       WHERE opportunity_id=? AND status='pending'""",
                    (superseded_reason, opportunity_id),
                )
            db.executemany(
                "INSERT OR IGNORE INTO opportunity_keys(kind,value,opportunity_id) VALUES(?,?,?)",
                [(kind, value, opportunity_id) for kind, value in keys],
            )
            row = db.execute("SELECT * FROM observations WHERE id=?", (cursor.lastrowid,)).fetchone()
            return self._observation(row)

    def audit_event(self, observation_id: int) -> str:
        with self._db() as db:
            observation = db.execute(
                "SELECT source,message_id FROM observations WHERE id=?",
                (observation_id,),
            ).fetchone()
            if observation is None:
                raise KeyError(observation_id)
            count = db.execute(
                """SELECT COUNT(*) FROM observations
                   WHERE source=? AND message_id=?""",
                (observation["source"], observation["message_id"]),
            ).fetchone()[0]
            return "NEW" if count == 1 else "UPDATE"

    def audit_opportunity_context(self, observation_id: int) -> AuditOpportunityContext:
        with self._db() as db:
            observation = db.execute(
                "SELECT id,opportunity_id,source,message_id FROM observations WHERE id=?",
                (observation_id,),
            ).fetchone()
            if observation is None:
                raise KeyError(observation_id)
            prior = db.execute(
                """SELECT source,message_id FROM observations
                   WHERE opportunity_id=? AND id<?""",
                (observation["opportunity_id"], observation_id),
            ).fetchall()
            if not prior:
                status = "NEW"
            elif any(
                row["source"] != observation["source"]
                or row["message_id"] != observation["message_id"]
                for row in prior
            ):
                status = "DUPLICATE"
            else:
                status = "UPDATE"
            canonical = db.execute(
                """SELECT telegram_message_id FROM publication_outbox
                   WHERE opportunity_id=?
                     AND status='published' AND telegram_message_id IS NOT NULL
                   ORDER BY id DESC LIMIT 1""",
                (observation["opportunity_id"],),
            ).fetchone()
            return AuditOpportunityContext(
                status=status,
                canonical_main_message_id=(
                    canonical["telegram_message_id"] if canonical else None
                ),
            )

    def has_observation(self, source: str, message_id: str) -> bool:
        with self._db() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM observations WHERE source=? AND message_id=?",
                    (source, message_id),
                ).fetchone()
            )

    def source_cursor(self, source: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT message_id FROM source_cursors WHERE source=?", (source,)
            ).fetchone()
            return str(row["message_id"]) if row else None

    def bootstrap_source_cursor(self, source: str, message_id: str) -> str:
        message_number = _message_number(message_id)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT OR IGNORE INTO source_cursors(source,message_id) VALUES(?,?)",
                (source, message_number),
            )
            row = db.execute(
                "SELECT message_id FROM source_cursors WHERE source=?", (source,)
            ).fetchone()
            return str(row["message_id"])

    def advance_source_cursor(self, source: str, message_id: str) -> str:
        message_number = _message_number(message_id)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT message_id FROM source_cursors WHERE source=?", (source,)
            ).fetchone()
            if current is None:
                raise KeyError(f"source cursor is not bootstrapped: {source}")
            if message_number <= current["message_id"]:
                raise ValueError("source cursor must move forward")
            db.execute(
                """UPDATE source_cursors
                   SET message_id=?, updated_at=CURRENT_TIMESTAMP WHERE source=?""",
                (message_number, source),
            )
            return str(message_number)

    def capture_source_posts(self, source: str, posts: list[Post]) -> int:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor_row = db.execute(
                "SELECT message_id FROM source_cursors WHERE source=?", (source,)
            ).fetchone()
            if cursor_row is None:
                raise KeyError(f"source cursor is not bootstrapped: {source}")
            current_cursor = int(cursor_row["message_id"])
            highest = current_cursor
            captured = 0
            for post in posts:
                if post.source != source:
                    raise ValueError("captured post source does not match cursor source")
                message_number = _message_number(post.message_id)
                if message_number <= current_cursor:
                    known = db.execute(
                        """SELECT 1 FROM source_backlog
                           WHERE source=? AND message_id=?""",
                        (source, message_number),
                    ).fetchone()
                    if known is None:
                        continue
                raw_payload = json.dumps(
                    {
                        "url": post.url,
                        "text": post.text,
                        "links": post.links,
                        "posted_at": post.posted_at.isoformat() if post.posted_at else None,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                raw_hash = hashlib.sha256(raw_payload.encode()).hexdigest()
                result = db.execute(
                    """INSERT INTO source_backlog(
                           source,message_id,post_url,text,links_json,posted_at,raw_hash
                       ) VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(source,message_id) DO UPDATE SET
                           post_url=excluded.post_url,
                           text=excluded.text,
                           links_json=excluded.links_json,
                           posted_at=excluded.posted_at,
                           raw_hash=excluded.raw_hash,
                           status='pending',
                           updated_at=CURRENT_TIMESTAMP
                       WHERE source_backlog.raw_hash<>excluded.raw_hash""",
                    (
                        source,
                        message_number,
                        post.url,
                        post.text,
                        json.dumps(post.links, ensure_ascii=False),
                        post.posted_at.isoformat() if post.posted_at else None,
                        raw_hash,
                    ),
                )
                captured += max(0, result.rowcount)
                highest = max(highest, message_number)
            if highest > current_cursor:
                db.execute(
                    """UPDATE source_cursors
                       SET message_id=?, updated_at=CURRENT_TIMESTAMP WHERE source=?""",
                    (highest, source),
                )
            return captured

    def pending_source_posts(self, source: str, *, limit: int) -> list[Post]:
        if limit < 1:
            return []
        with self._db() as db:
            rows = db.execute(
                """SELECT * FROM source_backlog
                   WHERE source=? AND status='pending'
                   ORDER BY message_id LIMIT ?""",
                (source, limit),
            ).fetchall()
        return [
            Post(
                row["source"],
                str(row["message_id"]),
                row["post_url"],
                row["text"],
                tuple(json.loads(row["links_json"])),
                datetime.fromisoformat(row["posted_at"]) if row["posted_at"] else None,
            )
            for row in rows
        ]

    def enqueue_audit(
        self, observation_id: int, *, payload_text: str, cycle_id: str
    ) -> AuditOutboxItem:
        if not cycle_id.strip():
            raise ValueError("audit cycle_id is required")
        if not payload_text or len(payload_text) > MAX_CARD_LENGTH:
            raise ValueError("audit payload length is invalid")
        payload_hash = hashlib.sha256(payload_text.encode()).hexdigest()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            observation = db.execute(
                "SELECT source,message_id FROM observations WHERE id=?",
                (observation_id,),
            ).fetchone()
            if observation is None:
                raise KeyError(observation_id)
            backlog = db.execute(
                """SELECT status FROM source_backlog
                   WHERE source=? AND message_id=?""",
                (observation["source"], int(observation["message_id"])),
            ).fetchone()
            if backlog is None:
                raise RuntimeError("audit observation has no captured raw backlog item")
            db.execute(
                """INSERT OR IGNORE INTO audit_outbox(
                       observation_id,source,cycle_id,target_chat_id,payload_text,payload_hash
                   ) VALUES(?,?,?,?,?,?)""",
                (
                    observation_id,
                    observation["source"],
                    cycle_id,
                    self.audit_target,
                    payload_text,
                    payload_hash,
                ),
            )
            row = db.execute(
                "SELECT * FROM audit_outbox WHERE observation_id=?", (observation_id,)
            ).fetchone()
            db.execute(
                """UPDATE source_backlog SET status='processed', updated_at=CURRENT_TIMESTAMP
                   WHERE source=? AND message_id=?""",
                (observation["source"], int(observation["message_id"])),
            )
            return self._audit_outbox(row)

    def claim_next_audit(self, worker_id: str) -> AuditOutboxItem | None:
        if not worker_id.strip():
            raise ValueError("audit worker_id is required")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM audit_outbox
                   WHERE status='pending' AND target_chat_id=? ORDER BY id LIMIT 1""",
                (self.audit_target,)
            ).fetchone()
            if row is None:
                return None
            claim_token = f"{worker_id}:{uuid.uuid4().hex}"
            updated = db.execute(
                """UPDATE audit_outbox
                   SET status='publishing', claim_token=?, claimed_at=CURRENT_TIMESTAMP,
                       attempt_count=attempt_count+1, updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='pending'""",
                (claim_token, row["id"]),
            )
            if updated.rowcount != 1:
                return None
            claimed = db.execute(
                "SELECT * FROM audit_outbox WHERE id=?", (row["id"],)
            ).fetchone()
            return self._audit_outbox(claimed)

    def mark_audit_failed(self, outbox_id: int, claim_token: str, error: str) -> None:
        with self._db() as db:
            updated = db.execute("""UPDATE audit_outbox SET status='failed',last_error=?,
                updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='publishing'
                AND claim_token=? AND target_chat_id=?""",
                (error[:300], outbox_id, claim_token, self.audit_target))
            if updated.rowcount != 1:
                raise RuntimeError('audit claim is stale or not publishing')

    def mark_audit_published(
        self,
        outbox_id: int,
        claim_token: str | None,
        target_chat_id: str,
        telegram_message_id: int,
    ) -> AuditOutboxItem:
        if target_chat_id != self.audit_target:
            raise ValueError("audit receipt target mismatch")
        if (
            not isinstance(telegram_message_id, int)
            or isinstance(telegram_message_id, bool)
            or telegram_message_id < 1
        ):
            raise ValueError("audit telegram_message_id must be a positive integer")
        if not claim_token:
            raise ValueError("audit claim_token is required")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                """UPDATE audit_outbox
                   SET status='published', telegram_message_id=?, published_at=CURRENT_TIMESTAMP,
                       updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='publishing' AND claim_token=?
                     AND target_chat_id=?""",
                (telegram_message_id, outbox_id, claim_token, self.audit_target),
            )
            if updated.rowcount != 1:
                raise RuntimeError("audit claim is stale or not publishing")
            row = db.execute(
                "SELECT * FROM audit_outbox WHERE id=?", (outbox_id,)
            ).fetchone()
            return self._audit_outbox(row)

    def get_observation(self, observation_id: int) -> Observation:
        with self._db() as db:
            row = db.execute("SELECT * FROM observations WHERE id=?", (observation_id,)).fetchone()
            if not row:
                raise KeyError(observation_id)
            return self._observation(row)

    def enqueue_eligible(self, renderer, *, limit: int, require_audit: bool = False):
        """Render immutable snapshots without a SQLite writer lock, then recheck eligibility.

        A concurrent new revision is never rendered inside the insert transaction.
        It is left for the next cycle instead.
        """
        if limit < 1:
            return []
        with self._db() as db:
            rows = db.execute("""SELECT o.* FROM observations o
                JOIN opportunities p ON p.id=o.opportunity_id
                WHERE o.decision='ACCEPT' AND p.blocked_reason IS NULL
                AND NOT EXISTS(SELECT 1 FROM publication_outbox b WHERE b.observation_id=o.id)
                AND o.id=(SELECT x.id FROM observations x WHERE x.opportunity_id=o.opportunity_id
                    ORDER BY CASE WHEN x.posted_at IS NULL THEN 1 ELSE 0 END DESC,
                    datetime(x.posted_at) DESC, x.revision_no DESC LIMIT 1)
                ORDER BY o.opportunity_id LIMIT ?""", (limit,)).fetchall()
        rendered = {}
        for row in rows:
            try:
                rendered[row['id']] = renderer(self._observation(row))
            except ValueError as exc:
                rendered[row['id']] = exc
        def snapshot(observation):
            value = rendered.get(observation.id, ValueError('revision changed during rendering'))
            if isinstance(value, ValueError):
                raise value
            return value
        return self._enqueue_rendered(snapshot, limit=limit, require_audit=require_audit)

    def _enqueue_rendered(
        self,
        renderer: Callable[[Observation], str],
        *,
        limit: int,
        require_audit: bool = False,
    ) -> list[OutboxItem]:
        if limit < 1:
            return []
        queued: list[OutboxItem] = []
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            opportunity_ids = [
                row[0]
                for row in db.execute(
                    """SELECT o.opportunity_id
                       FROM observations o JOIN opportunities p ON p.id=o.opportunity_id
                       WHERE o.decision='ACCEPT' AND p.blocked_reason IS NULL
                         AND (NOT ? OR EXISTS(
                             SELECT 1 FROM audit_outbox a WHERE a.observation_id=o.id
                         ))
                         AND o.id=(
                             SELECT current.id FROM observations current
                             WHERE current.opportunity_id=o.opportunity_id
                             ORDER BY CASE WHEN current.posted_at IS NULL THEN 1 ELSE 0 END DESC,
                                      datetime(current.posted_at) DESC, current.revision_no DESC
                             LIMIT 1
                         )
                       ORDER BY o.opportunity_id""",
                    (int(require_audit),),
                )
            ]
            for opportunity_id in opportunity_ids:
                if len(queued) >= limit:
                    break
                active = db.execute(
                    "SELECT 1 FROM publication_outbox WHERE opportunity_id=? AND status IN ('pending','publishing')",
                    (opportunity_id,),
                ).fetchone()
                if active:
                    continue
                observation_row = db.execute(
                    """SELECT o.*, p.id AS outbox_id FROM observations o
                       LEFT JOIN publication_outbox p ON p.observation_id=o.id
                       WHERE o.opportunity_id=?
                       ORDER BY CASE WHEN o.posted_at IS NULL THEN 1 ELSE 0 END DESC,
                                datetime(o.posted_at) DESC, o.revision_no DESC
                       LIMIT 1""",
                    (opportunity_id,),
                ).fetchone()
                if (
                    not observation_row
                    or observation_row["decision"] != "ACCEPT"
                    or observation_row["outbox_id"] is not None
                ):
                    continue
                prior = db.execute(
                    """SELECT * FROM publication_outbox
                       WHERE opportunity_id=? AND status='published'
                       ORDER BY id DESC LIMIT 1""",
                    (opportunity_id,),
                ).fetchone()
                kind = "update" if prior else "initial"
                reply_to = prior["id"] if prior else None
                if prior:
                    prior_source = db.execute(
                        "SELECT source FROM observations WHERE id=?", (prior["observation_id"],)
                    ).fetchone()
                    if prior_source and prior_source[0] != observation_row["source"]:
                        # The same project from another channel (another
                        # organisation, another form): it never replaces the
                        # card already in Main (the operator, 2026-12-06: no duplicates).
                        db.execute(
                            """INSERT INTO publication_outbox(
                                   opportunity_id,observation_id,kind,reply_to_outbox_id,
                                   target_chat_id,status,payload_text,payload_hash,last_error
                               ) VALUES(?,?,?,?,?,?,?,?,?)""",
                            (opportunity_id, observation_row["id"], kind, reply_to, self.main_target,
                             "failed", "", hashlib.sha256(b"").hexdigest(), "DUPLICATE_OTHER_SOURCE"),
                        )
                        continue
                try:
                    observation = self._observation(observation_row)
                    payload = renderer(observation).strip()
                    if not payload:
                        raise ValueError("publication payload is empty")
                    if len(payload) > MAX_CARD_LENGTH:
                        raise ValueError(f"publication payload exceeds {MAX_CARD_LENGTH} characters")
                except ValueError as exc:
                    # CardValidationError and malformed JSON are ValueErrors.
                    # Keep database operations outside this narrow data/render
                    # boundary: persistence failures must still abort atomically.
                    db.execute(
                        """INSERT INTO delivery_issue(
                               opportunity_id,observation_id,reason_code,error
                           ) VALUES(?,?,?,?)
                           ON CONFLICT(opportunity_id,observation_id) DO UPDATE SET
                               reason_code=excluded.reason_code,error=excluded.error,
                               updated_at=CURRENT_TIMESTAMP,resolved=0,resolved_at=NULL""",
                        (opportunity_id, observation_row["id"],
                         "RENDER_VALIDATION_ERROR", f"{type(exc).__name__}: {exc}"),
                    )
                    continue
                payload_hash = hashlib.sha256(payload.encode()).hexdigest()
                # Resolution is committed atomically with the validated outbox
                # insert (or terminal no-change update), never with a partial card.
                db.execute(
                    """UPDATE delivery_issue SET resolved=1,
                           resolved_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                       WHERE opportunity_id=? AND observation_id=? AND resolved=0""",
                    (opportunity_id, observation.id),
                )
                # A source revision can be material for audit purposes while
                # rendering to exactly the card users already see. Persist a
                # terminal suppressed update for this observation so future
                # cycles do not repeatedly queue the same no-op reply.
                if kind == "update" and prior["payload_hash"] == payload_hash:
                    db.execute(
                        """INSERT INTO publication_outbox(
                               opportunity_id,observation_id,kind,reply_to_outbox_id,
                               target_chat_id,status,payload_text,payload_hash,last_error
                           ) VALUES(?,?,?,?,?,?,?,?,?)""",
                        (
                            opportunity_id,
                            observation.id,
                            kind,
                            reply_to,
                            self.main_target,
                            "failed",
                            payload,
                            payload_hash,
                            "NO_CARD_CHANGE",
                        ),
                    )
                    continue
                replaceable = None
                if kind == "initial":
                    replaceable = db.execute(
                        """SELECT id FROM publication_outbox
                           WHERE opportunity_id=? AND kind='initial' AND status='failed'
                             AND (last_error LIKE 'SUPERSEDED_BY_%'
                                  OR last_error LIKE 'quality_hold:%'
                                  OR last_error='SUPERSEDED_QUALITY_REVIEW'
                                  OR last_error LIKE 'link_validation:%')""",
                        (opportunity_id,),
                    ).fetchone()
                if replaceable:
                    db.execute(
                        """UPDATE publication_outbox
                           SET observation_id=?, target_chat_id=?, status='pending',
                               payload_text=?, payload_hash=?,
                               claim_token=NULL, claimed_at=NULL, last_error=NULL,
                               updated_at=CURRENT_TIMESTAMP
                           WHERE id=?""",
                        (
                            observation.id,
                            self.main_target,
                            payload,
                            payload_hash,
                            replaceable["id"],
                        ),
                    )
                    row = db.execute(
                        "SELECT * FROM publication_outbox WHERE id=?",
                        (replaceable["id"],),
                    ).fetchone()
                else:
                    cursor = db.execute(
                        """INSERT INTO publication_outbox(
                               opportunity_id,observation_id,kind,reply_to_outbox_id,
                               target_chat_id,status,payload_text,payload_hash
                           ) VALUES(?,?,?,?,?,?,?,?)""",
                        (
                            opportunity_id,
                            observation.id,
                            kind,
                            reply_to,
                            self.main_target,
                            "pending",
                            payload,
                            payload_hash,
                        ),
                    )
                    row = db.execute(
                        "SELECT * FROM publication_outbox WHERE id=?", (cursor.lastrowid,)
                    ).fetchone()
                queued.append(self._outbox(row))
        return queued

    def refresh_claimed_payload(self,outbox_id: int,claim_token: str,payload: str) -> OutboxItem | None:
        """Sync an approved card only while its exact claim/source stays eligible."""
        if not isinstance(payload,str) or not payload.strip() or len(payload)>MAX_CARD_LENGTH:
            raise ValueError('invalid approved payload')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            cursor=db.execute('''UPDATE publication_outbox SET payload_text=?,payload_hash=?,
                    updated_at=CURRENT_TIMESTAMP
                WHERE id=? AND claim_token=? AND status='publishing' AND target_chat_id=?
                  AND EXISTS(SELECT 1 FROM opportunities p
                             WHERE p.id=publication_outbox.opportunity_id AND p.blocked_reason IS NULL)
                  AND observation_id=(SELECT o.id FROM observations o
                     WHERE o.opportunity_id=publication_outbox.opportunity_id
                     ORDER BY CASE WHEN o.posted_at IS NULL THEN 1 ELSE 0 END DESC,
                              datetime(o.posted_at) DESC,o.revision_no DESC LIMIT 1)
                  AND EXISTS(SELECT 1 FROM observations o
                     WHERE o.id=publication_outbox.observation_id AND o.decision='ACCEPT')''',
                (payload,hashlib.sha256(payload.encode()).hexdigest(),outbox_id,claim_token,self.main_target))
            if cursor.rowcount!=1:
                return None
            return self._outbox(db.execute('SELECT * FROM publication_outbox WHERE id=?',(outbox_id,)).fetchone())

    def claim_next(
        self,
        worker_id: str,
        *,
        max_total_messages: int | None = None,
        require_audit: bool = False,
    ) -> OutboxItem | None:
        token = f"{worker_id}:{uuid.uuid4().hex}"
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if max_total_messages is not None:
                reserved = db.execute(
                    """SELECT COUNT(*) FROM publication_outbox
                       WHERE status IN ('publishing','published')"""
                ).fetchone()[0]
                if reserved >= max_total_messages:
                    return None
            row = db.execute(
                """SELECT p.* FROM publication_outbox p
                   JOIN opportunities opportunity ON opportunity.id=p.opportunity_id
                   JOIN observations observation ON observation.id=p.observation_id
                   LEFT JOIN publication_outbox parent ON parent.id=p.reply_to_outbox_id
                   WHERE p.status='pending'
                     AND p.target_chat_id=?
                     AND (NOT ? OR EXISTS(
                         SELECT 1 FROM audit_outbox a
                         WHERE a.observation_id=observation.id
                     ))
                     AND opportunity.blocked_reason IS NULL
                     AND observation.decision='ACCEPT'
                     AND observation.id=(
                         SELECT latest.id FROM observations latest
                         WHERE latest.opportunity_id=p.opportunity_id
                         ORDER BY CASE WHEN latest.posted_at IS NULL THEN 1 ELSE 0 END DESC,
                                  datetime(latest.posted_at) DESC, latest.revision_no DESC
                         LIMIT 1
                     )
                     AND (p.kind='initial' OR parent.status='published')
                     AND NOT EXISTS(
                         SELECT 1 FROM card_hold h
                         WHERE h.opportunity_id=p.opportunity_id
                           AND h.held_until>datetime('now')
                           AND h.approved_at IS NULL
                           AND NOT EXISTS(SELECT 1 FROM card_enrichment e
                                          WHERE e.observation_id=p.observation_id)
                     )
                   ORDER BY p.id LIMIT 1""",
                (self.main_target, int(require_audit)),
            ).fetchone()
            if not row:
                return None
            db.execute(
                """UPDATE publication_outbox
                   SET status='publishing', claim_token=?, claimed_at=CURRENT_TIMESTAMP,
                       attempt_count=attempt_count+1, updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='pending'""",
                (token, row["id"]),
            )
            claimed = db.execute("SELECT * FROM publication_outbox WHERE id=?", (row["id"],)).fetchone()
            return self._outbox(claimed)

    def _enqueue_source_reply(self, db: sqlite3.Connection, outbox_id: int) -> None:
        source_row = db.execute(
            """SELECT o.post_url FROM observations o
               JOIN publication_outbox p ON p.observation_id=o.id
               WHERE p.id=? AND p.status='published' AND p.telegram_chat_id=?
                 AND p.telegram_message_id > 0""",
            (outbox_id, self.main_target),
        ).fetchone()
        if source_row is None:
            raise RuntimeError("published parent receipt is missing or invalid")
        source = source_row[0]
        payload_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
        db.execute(
            """INSERT OR IGNORE INTO source_reply_outbox(
                   parent_outbox_id,target_chat_id,source_url,payload_text,payload_hash
               ) VALUES(?,?,?,?,?)""",
            (outbox_id, self.main_target, source, source, payload_hash),
        )

    def mark_published(
        self,
        outbox_id: int,
        claim_token: str | None,
        chat_id: str,
        message_id: int,
    ) -> None:
        if chat_id != self.main_target:
            raise ValueError("publication receipt target mismatch")
        if not claim_token:
            raise ValueError("claim token is required")
        if (
            not isinstance(message_id, int)
            or isinstance(message_id, bool)
            or message_id < 1
        ):
            raise ValueError("Telegram message_id must be a positive integer")
        with self._db() as db:
            edit = db.execute(
                """SELECT parent.status AS parent_status,
                          parent.telegram_chat_id AS parent_chat_id,
                          parent.telegram_message_id AS parent_message_id
                   FROM publication_outbox child
                   LEFT JOIN publication_outbox parent
                     ON parent.id=child.reply_to_outbox_id
                   WHERE child.id=? AND child.status='publishing'
                     AND child.claim_token=?""",
                (outbox_id, claim_token),
            ).fetchone()
            if (
                edit
                and edit["parent_status"] == "published"
                and edit["parent_chat_id"] == chat_id
                and edit["parent_message_id"] != message_id
            ):
                raise ValueError("edit receipt does not match canonical message")
            cursor = db.execute(
                """UPDATE publication_outbox
                   SET status='published', telegram_chat_id=?, telegram_message_id=?,
                       published_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='publishing' AND claim_token=?""",
                (chat_id, message_id, outbox_id, claim_token),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("outbox claim is stale or invalid")

    def claim_next_source_reply(self, worker_id: str) -> SourceReplyOutboxItem | None:
        token = f"{worker_id}:{uuid.uuid4().hex}"
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT child.*, parent.telegram_message_id AS parent_message_id
                   FROM source_reply_outbox child
                   JOIN publication_outbox parent ON parent.id=child.parent_outbox_id
                   WHERE child.status='pending' AND child.target_chat_id=?
                     AND parent.status='published' AND parent.telegram_chat_id=child.target_chat_id
                     AND parent.telegram_message_id > 0
                   ORDER BY child.id LIMIT 1""", (self.main_target,)
            ).fetchone()
            if not row:
                return None
            cursor = db.execute(
                """UPDATE source_reply_outbox SET status='publishing',claim_token=?,
                   claimed_at=CURRENT_TIMESTAMP,attempt_count=attempt_count+1,updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='pending' AND target_chat_id=?""",
                (token, row["id"], self.main_target),
            )
            if cursor.rowcount != 1:
                return None
            claimed = db.execute(
                """SELECT child.*, parent.telegram_message_id AS parent_message_id
                   FROM source_reply_outbox child JOIN publication_outbox parent ON parent.id=child.parent_outbox_id
                   WHERE child.id=?""", (row["id"],)
            ).fetchone()
            return self._source_reply(claimed)

    def mark_source_reply_published(self, reply_id: int, claim_token: str | None, chat_id: str, message_id: int) -> None:
        if chat_id != self.main_target:
            raise ValueError("source reply receipt target mismatch")
        if not claim_token:
            raise ValueError("claim token is required")
        if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id < 1:
            raise ValueError("Telegram message_id must be a positive integer")
        with self._db() as db:
            cursor = db.execute(
                """UPDATE source_reply_outbox SET status='published',telegram_chat_id=?,telegram_message_id=?,
                   published_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='publishing' AND claim_token=? AND target_chat_id=?""",
                (chat_id, message_id, reply_id, claim_token, self.main_target),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("source reply claim is stale or invalid")

    def mark_source_reply_failed(self, reply_id: int, claim_token: str | None, error: str) -> None:
        if not claim_token:
            raise ValueError("claim token is required")
        with self._db() as db:
            cursor = db.execute(
                """UPDATE source_reply_outbox SET status='failed',last_error=?,updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='publishing' AND claim_token=? AND target_chat_id=?""",
                (error[:500], reply_id, claim_token, self.main_target),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("source reply claim is stale or invalid")

    def set_card_enrichment(self, observation_id: int, about_text: str) -> None:
        about = " ".join(about_text.split())
        if not 1 <= len(about) <= 600:
            raise ValueError("about text must be 1..600 characters")
        if self.get_observation(observation_id).decision != "ACCEPT":
            raise ValueError("only ACCEPT observations can be enriched")
        with self._db() as db:
            db.execute(
                """INSERT INTO card_enrichment(observation_id, about_text) VALUES(?, ?)
                   ON CONFLICT(observation_id) DO UPDATE
                   SET about_text=excluded.about_text, updated_at=CURRENT_TIMESTAMP""",
                (observation_id, about),
            )

    def clear_card_enrichment(self, observation_id: int) -> None:
        with self._db() as db:
            db.execute("DELETE FROM card_enrichment WHERE observation_id=?", (observation_id,))

    def card_enrichment(self, observation_id: int) -> str | None:
        with self._db() as db:
            row = db.execute("SELECT about_text FROM card_enrichment WHERE observation_id=?",
                             (observation_id,)).fetchone()
        return row[0] if row else None

    def hold_expired(self, observation_id: int) -> bool:
        """Whether the opportunity's original hold deadline blocks this snapshot.

        A hold belongs to one exact observation. A revision never inherits an
        approval, but it also cannot extend the project's original 24h deadline.
        """
        observation = self.get_observation(observation_id)
        with self._db() as db:
            row = db.execute("""SELECT observation_id, held_until>datetime('now'), approved_at
                FROM card_hold WHERE opportunity_id=?""", (observation.opportunity_id,)).fetchone()
        if row is None:
            return False
        held_observation, still_open, approved_at = row
        if held_observation != observation_id:
            # Another snapshot owns the hold: it cannot approve this revision, yet
            # an already expired project deadline still applies to it.
            return not still_open
        return bool(approved_at is None and not still_open)

    def hold_short_card(self, observation_id: int, *, hours: float) -> str:
        """One hold per project: 'new', 'holding', 'approved' or 'expired'.

        the operator, 2026-12-06: a short card waits in the review channel; with no
        answer in 24h it is not published. A repost of the same project gets
        the same hold, so it is never announced twice.
        """
        if hours <= 0:
            raise ValueError("hold hours must be positive")
        observation = self.get_observation(observation_id)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT held_until>datetime('now'), approved_at IS NOT NULL, observation_id
                   FROM card_hold WHERE opportunity_id=?""",
                (observation.opportunity_id,)).fetchone()
            if row is None:
                db.execute(
                    """INSERT INTO card_hold(opportunity_id, observation_id, held_until)
                       VALUES(?, ?, datetime('now', ?))""",
                    (observation.opportunity_id, observation_id, f"+{int(hours * 60)} minutes"))
                return "new"
            if row[2] != observation_id:
                # Revision approval is never inherited; the project deadline is immutable.
                db.execute("""UPDATE card_hold SET observation_id=?, approved_at=NULL,
                              notified_at=NULL WHERE opportunity_id=?""",
                           (observation_id, observation.opportunity_id))
                return "new" if row[0] else "expired"
            if row[1]:
                return "approved"
            return "holding" if row[0] else "expired"

    def approve_short_card(self, observation_id: int) -> None:
        """Approve exactly the held, latest, unblocked ACCEPT snapshot within 24h."""
        observation = self.get_observation(observation_id)
        if observation.decision != 'ACCEPT':
            raise ValueError('only an ACCEPT card can be approved')
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute("""SELECT 1 FROM opportunities p WHERE p.id=?
                AND p.blocked_reason IS NULL AND ?=(SELECT o.id FROM observations o
                WHERE o.opportunity_id=p.id
                ORDER BY CASE WHEN o.posted_at IS NULL THEN 1 ELSE 0 END DESC,
                         datetime(o.posted_at) DESC, o.revision_no DESC LIMIT 1)""",
                (observation.opportunity_id, observation_id)).fetchone()
            if not latest:
                raise ValueError('approval requires the latest unblocked observation')
            cursor = db.execute(
                """UPDATE card_hold SET approved_at=CURRENT_TIMESTAMP
                   WHERE opportunity_id=? AND observation_id=?
                     AND held_until>datetime('now')""",
                (observation.opportunity_id, observation_id))
            if cursor.rowcount != 1:
                raise ValueError("no open 24h hold for this exact card")

    def mark_hold_notified(self, observation_id: int) -> None:
        observation = self.get_observation(observation_id)
        with self._db() as db:
            db.execute("""UPDATE card_hold SET notified_at=CURRENT_TIMESTAMP
                          WHERE opportunity_id=? AND observation_id=?""",
                       (observation.opportunity_id, observation_id))

    def claim_review_notice(self, observation_id: int) -> bool:
        """True once per project for a ⚠️ post; False for a repost or a project
        that is already in Main, waiting for Main, accepted elsewhere or held."""
        observation = self.get_observation(observation_id)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            opportunity = observation.opportunity_id
            if (db.execute("SELECT 1 FROM review_notice WHERE opportunity_id=?", (opportunity,)).fetchone()
                    or db.execute("SELECT 1 FROM card_hold WHERE opportunity_id=?", (opportunity,)).fetchone()
                    or db.execute("""SELECT 1 FROM publication_outbox WHERE opportunity_id=?
                                     AND status IN ('pending','publishing','published')""",
                                  (opportunity,)).fetchone()
                    or db.execute("""SELECT 1 FROM observations WHERE opportunity_id=?
                                     AND decision='ACCEPT'""", (opportunity,)).fetchone()):
                return False
            db.execute("INSERT INTO review_notice(opportunity_id, observation_id) VALUES(?, ?)",
                       (opportunity, observation_id))
            return True

    def review_notice_open(self, observation_id: int, *, hours: float) -> bool:
        """The ⚠️ post was sent to the review channel less than `hours` ago.

        It gets there either through the audit hook (review_notice) or
        through the 🟡 review delivery (review_outbox, youthscout.review).
        """
        observation = self.get_observation(observation_id)
        since = f"-{int(hours * 60)} minutes"
        with self._db() as db:
            row = db.execute(
                "SELECT sent_at>datetime('now', ?) FROM review_notice WHERE opportunity_id=?",
                (since, observation.opportunity_id)).fetchone()
            if row and row[0]:
                return True
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_outbox'").fetchone():
                return False
            row = db.execute(
                """SELECT 1 FROM review_outbox WHERE opportunity_id=? AND status='published'
                   AND datetime(published_at)>datetime('now', ?)""",
                (observation.opportunity_id, since)).fetchone()
        return bool(row)

    def manual_review_open(self, observation_id: int, *, hours: float = 24) -> bool:
        """This exact observation was shown for review inside the approval window.

        A local queue row counts from ``created_at``; a delivered row counts from
        its Telegram ``published_at``. A notice or queue entry for another
        observation of the same opportunity never authorizes this snapshot.
        """
        if hours <= 0:
            raise ValueError('review window hours must be positive')
        same_opportunity_guard = self.get_observation(observation_id).opportunity_id
        since = f"-{int(hours * 60)} minutes"
        with self._db() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_outbox'").fetchone():
                row = db.execute(
                    """SELECT status,published_at,created_at FROM review_outbox
                       WHERE observation_id=? AND opportunity_id=?""",
                    (observation_id, same_opportunity_guard)).fetchone()
                if row is not None:
                    stamp = row["published_at"] if row["status"] == "published" else row["created_at"]
                    if not stamp:
                        return False
                    fresh = db.execute(
                        "SELECT datetime(?)>datetime('now', ?)", (stamp, since)).fetchone()[0]
                    return bool(fresh)
            return bool(db.execute(
                """SELECT 1 FROM review_notice WHERE observation_id=?
                   AND sent_at>datetime('now', ?)""",
                (observation_id, since)).fetchone())

    def reserve_manual_publication(self, observation_id: int, payload: str, *,
                                   approved_by: str, explicit: bool = False) -> tuple[int, str]:
        """Claim a Main slot for a hand-approved ⚠️ post: (outbox_id, claim_token).

        The opportunity must have no Main message yet (one initial message per
        opportunity), so a second approval or the regular flow can never post
        it twice. Then publish and call mark_published / mark_failed.
        """
        if explicit is not True:
            raise ValueError('manual publication requires explicit approval')
        if not payload.strip() or len(payload) > MAX_CARD_LENGTH or not approved_by.strip():
            raise ValueError('valid payload and approver are required')
        observation = self.get_observation(observation_id)
        from .review import needs_review
        if observation.decision != 'ACCEPT' and not needs_review(
                observation.decision, observation.reason_codes, observation.text):
            raise ValueError('this rejection is not manually overridable')
        if observation.decision != 'ACCEPT' and not self.manual_review_open(observation_id):
            raise ValueError('manual review approval window has expired')
        if self.hold_expired(observation_id):
            raise ValueError('short card hold expired')
        token = f"manual:{uuid.uuid4().hex}"
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            safe = db.execute("""SELECT 1 FROM opportunities p WHERE p.id=?
                AND p.blocked_reason IS NULL AND ?=(SELECT o.id FROM observations o
                WHERE o.opportunity_id=p.id
                ORDER BY CASE WHEN o.posted_at IS NULL THEN 1 ELSE 0 END DESC,
                         datetime(o.posted_at) DESC, o.revision_no DESC LIMIT 1)""",
                (observation.opportunity_id, observation_id)).fetchone()
            if not safe:
                raise ValueError('manual approval requires latest unblocked observation')
            if db.execute("SELECT 1 FROM publication_outbox WHERE opportunity_id=? AND kind='initial'",
                          (observation.opportunity_id,)).fetchone():
                raise ValueError("this opportunity already has a Main card")
            cursor = db.execute(
                """INSERT INTO publication_outbox(opportunity_id, observation_id, kind, status,
                       payload_text, payload_hash, attempt_count, claim_token, claimed_at, target_chat_id)
                   VALUES(?, ?, 'initial', 'publishing', ?, ?, 1, ?, CURRENT_TIMESTAMP, ?)""",
                (observation.opportunity_id, observation_id, payload,
                 hashlib.sha256(payload.encode()).hexdigest(), token, self.main_target),
            )
            db.execute(
                """INSERT INTO manual_approval(observation_id, outbox_id, reason_codes_json, approved_by)
                   VALUES(?, ?, ?, ?)""",
                (observation_id, cursor.lastrowid, json.dumps(list(observation.reason_codes)), approved_by),
            )
            return cursor.lastrowid, token

    def release_claim(self, outbox_id: int, claim_token: str | None) -> None:
        """Put a claimed, unsent item back to pending (nothing was dispatched)."""
        if not claim_token:
            raise ValueError("claim token is required")
        with self._db() as db:
            cursor = db.execute(
                """UPDATE publication_outbox
                   SET status='pending', claim_token=NULL, claimed_at=NULL,
                       attempt_count=MAX(attempt_count-1, 0), updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='publishing' AND claim_token=?""",
                (outbox_id, claim_token),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("outbox claim is stale or invalid")

    def mark_failed(self, outbox_id: int, claim_token: str | None, error: str) -> None:
        if not claim_token:
            raise ValueError("claim token is required")
        with self._db() as db:
            cursor = db.execute(
                """UPDATE publication_outbox
                   SET status='failed', last_error=?, updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status='publishing' AND claim_token=?""",
                (error[:500], outbox_id, claim_token),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("outbox claim is stale or invalid")

    def recover_outbox(
        self,
        outbox_id: int,
        *,
        action: str,
        operator: str,
        reason: str,
        chat_id: str | None = None,
        message_id: int | None = None,
    ) -> dict:
        operator = operator.strip()
        reason = reason.strip()
        if not operator or not reason:
            raise ValueError("recovery operator and reason are required")
        transitions = {
            "retry-failed": ("failed", "pending"),
            "confirm-not-sent": ("publishing", "pending"),
            "confirm-delivered": ("publishing", "published"),
        }
        if action not in transitions:
            raise ValueError("unsupported recovery action")
        if action == "confirm-delivered":
            if chat_id != self.main_target:
                raise ValueError("delivered recovery target mismatch")
            if (
                not isinstance(message_id, int)
                or isinstance(message_id, bool)
                or message_id < 1
            ):
                raise ValueError(
                    "delivered recovery requires a positive integer message_id"
                )
        if action != "confirm-delivered" and (chat_id is not None or message_id is not None):
            raise ValueError("Telegram receipt is only valid for confirm-delivered")

        before_status, after_status = transitions[action]
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT status FROM publication_outbox WHERE id=?", (outbox_id,)
            ).fetchone()
            if not current:
                raise KeyError(outbox_id)
            if current["status"] != before_status:
                raise RuntimeError(
                    f"recovery action {action} requires {before_status} status"
                )
            if action == "confirm-delivered":
                db.execute(
                    """UPDATE publication_outbox
                       SET status='published', telegram_chat_id=?, telegram_message_id=?,
                           published_at=CURRENT_TIMESTAMP,
                           last_error='MANUALLY_RECONCILED_DELIVERED',
                           updated_at=CURRENT_TIMESTAMP
                       WHERE id=?""",
                    (chat_id, message_id, outbox_id),
                )
            else:
                marker = (
                    "MANUALLY_RETRIED_FAILED"
                    if action == "retry-failed"
                    else "MANUALLY_CONFIRMED_NOT_SENT"
                )
                db.execute(
                    """UPDATE publication_outbox
                       SET status='pending', claim_token=NULL, claimed_at=NULL,
                           last_error=?, updated_at=CURRENT_TIMESTAMP
                       WHERE id=?""",
                    (marker, outbox_id),
                )
            cursor = db.execute(
                """INSERT INTO publication_recovery_audit(
                       outbox_id,action,operator,reason,before_status,after_status,
                       telegram_chat_id,telegram_message_id
                   ) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    outbox_id, action, operator, reason, before_status, after_status,
                    chat_id, message_id,
                ),
            )
            row = db.execute(
                "SELECT * FROM publication_recovery_audit WHERE id=?",
                (cursor.lastrowid,),
            ).fetchone()
            return dict(row)

    def recovery_audit(self, outbox_id: int) -> list[dict]:
        with self._db() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT * FROM publication_recovery_audit
                       WHERE outbox_id=? ORDER BY id""",
                    (outbox_id,),
                ).fetchall()
            ]

    def get_outbox(self, outbox_id: int) -> OutboxItem:
        with self._db() as db:
            row = db.execute("SELECT * FROM publication_outbox WHERE id=?", (outbox_id,)).fetchone()
            if not row:
                raise KeyError(outbox_id)
            return self._outbox(row)

    def reply_message_id(self, item: OutboxItem) -> int | None:
        if item.reply_to_outbox_id is None:
            return None
        parent = self.get_outbox(item.reply_to_outbox_id)
        if parent.status != "published" or parent.telegram_message_id is None:
            raise RuntimeError("update parent is not published")
        if parent.telegram_chat_id != item.target_chat_id:
            return None
        return parent.telegram_message_id

    def outbox_count(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM publication_outbox").fetchone()[0]

    def published_count(self) -> int:
        with self._db() as db:
            return db.execute(
                "SELECT COUNT(*) FROM publication_outbox WHERE status='published'"
            ).fetchone()[0]
