"""Versioned SQLite storage for receipt feedback and its audit trail."""
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from receipt_io import encode_value


class FeedbackError(ValueError):
    """A rejected feedback operation that did not commit changes."""


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'), default=encode_value)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


MIGRATIONS = (
    """
    CREATE TABLE repository (id INTEGER PRIMARY KEY CHECK (id = 1),
        origin TEXT NOT NULL CHECK (origin IN ('OWNER', 'SIMULATED')));
    CREATE TABLE receipts (receipt_id TEXT PRIMARY KEY, head TEXT REFERENCES snapshots(fingerprint),
        document_group TEXT NOT NULL);
    CREATE TABLE snapshots (
        fingerprint TEXT PRIMARY KEY, receipt_id TEXT NOT NULL REFERENCES receipts(receipt_id),
        supersedes TEXT REFERENCES snapshots(fingerprint), payload TEXT NOT NULL, source_path TEXT,
        image_sha TEXT, original_image_sha TEXT, ocr_sha TEXT, source_manifest TEXT NOT NULL,
        created_at TEXT NOT NULL);
    CREATE INDEX snapshots_by_receipt ON snapshots(receipt_id);
    CREATE INDEX snapshots_sources ON snapshots(image_sha, original_image_sha, ocr_sha);
    CREATE TABLE requests (
        fingerprint TEXT NOT NULL REFERENCES snapshots(fingerprint), review_id TEXT NOT NULL,
        kind TEXT NOT NULL, record_id TEXT, payload TEXT NOT NULL,
        PRIMARY KEY (fingerprint, review_id));
    CREATE INDEX requests_by_kind ON requests(kind);
    CREATE TABLE events (
        event_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, review_id TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK (revision > 0),
        prior_event_id TEXT REFERENCES events(event_id),
        state TEXT NOT NULL CHECK (state IN ('PENDING', 'RESOLVED', 'DEFERRED', 'REJECTED')),
        payload TEXT NOT NULL, input_digest TEXT NOT NULL,
        FOREIGN KEY (fingerprint, review_id) REFERENCES requests(fingerprint, review_id),
        UNIQUE (fingerprint, review_id, revision));
    CREATE TABLE audit (id INTEGER PRIMARY KEY, action TEXT NOT NULL, actor TEXT,
        created_at TEXT NOT NULL, details TEXT NOT NULL);
    CREATE TRIGGER snapshots_no_update BEFORE UPDATE ON snapshots
        BEGIN SELECT RAISE(ABORT, 'extraction snapshots are immutable'); END;
    CREATE TRIGGER snapshots_no_delete BEFORE DELETE ON snapshots
        BEGIN SELECT RAISE(ABORT, 'extraction snapshots are immutable'); END;
    CREATE TRIGGER review_events_no_update BEFORE UPDATE ON events
        BEGIN SELECT RAISE(ABORT, 'feedback events are immutable'); END;
    CREATE TRIGGER review_events_no_delete BEFORE DELETE ON events
        BEGIN SELECT RAISE(ABORT, 'feedback events are immutable'); END;
    """,
    """
    CREATE TABLE candidates (candidate_id TEXT PRIMARY KEY, rule_key TEXT NOT NULL,
        kind TEXT NOT NULL, rule TEXT NOT NULL, lifecycle TEXT NOT NULL
        CHECK (lifecycle IN ('CANDIDATE','PENDING_VALIDATION','APPROVED','REJECTED','ACTIVE','SUPERSEDED','REVOKED')),
        approval TEXT, report TEXT NOT NULL);
    CREATE INDEX candidate_rule_key ON candidates(rule_key);
    CREATE TABLE observations (
        candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id),
        event_id TEXT NOT NULL REFERENCES events(event_id),
        details TEXT NOT NULL, PRIMARY KEY (candidate_id, event_id));
    CREATE TABLE knowledge_versions (version_id TEXT PRIMARY KEY, payload TEXT NOT NULL,
        created_at TEXT NOT NULL, created_by TEXT NOT NULL);
    CREATE TABLE active_knowledge (id INTEGER PRIMARY KEY CHECK (id = 1),
        version_id TEXT REFERENCES knowledge_versions(version_id));
    INSERT INTO active_knowledge(id) VALUES (1);
    CREATE TRIGGER knowledge_no_update BEFORE UPDATE ON knowledge_versions
        BEGIN SELECT RAISE(ABORT, 'knowledge snapshots are immutable'); END;
    CREATE TRIGGER knowledge_no_delete BEFORE DELETE ON knowledge_versions
        BEGIN SELECT RAISE(ABORT, 'knowledge snapshots are immutable'); END;
    """,
    """
    CREATE TRIGGER requests_no_update BEFORE UPDATE ON requests
        BEGIN SELECT RAISE(ABORT, 'registered requests are immutable'); END;
    CREATE TRIGGER requests_no_delete BEFORE DELETE ON requests
        BEGIN SELECT RAISE(ABORT, 'registered requests are immutable'); END;
    CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
        BEGIN SELECT RAISE(ABORT, 'audit history is immutable'); END;
    CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
        BEGIN SELECT RAISE(ABORT, 'audit history is immutable'); END;
    """,
)

LATEST_EVENT = """
    SELECT e.* FROM events e
    WHERE e.fingerprint = ? AND e.review_id = ?
    ORDER BY e.revision DESC LIMIT 1
"""

EFFECTIVE_EVENTS = """
    SELECT e.payload AS event, e.event_id, s.payload AS extraction, s.source_manifest,
           s.image_sha, s.original_image_sha, s.ocr_sha, r.document_group
    FROM events e
    JOIN snapshots s ON e.fingerprint = s.fingerprint
    JOIN receipts r ON s.fingerprint = r.head
    WHERE e.state = 'RESOLVED'
      AND e.revision = (SELECT MAX(previous.revision) FROM events previous
                        WHERE previous.fingerprint=e.fingerprint AND previous.review_id=e.review_id)
    ORDER BY e.event_id
"""


class Repository:
    """Each operation owns its connection and commits as a unit."""

    def __init__(self, path):
        self.path = Path(path)

    def _connect(self):
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys = ON')
        return connection

    @contextmanager
    def transaction(self, write=False):
        if not self.path.is_file():
            raise FeedbackError('Feedback repository is missing. Run init first.')
        connection = self._connect()
        try:
            connection.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            if connection.execute('PRAGMA user_version').fetchone()[0] != len(MIGRATIONS):
                raise FeedbackError('Feedback repository requires a supported migration. Run init.')
            yield connection
            connection.commit()
        except sqlite3.Error as error:
            connection.rollback()
            raise FeedbackError(f'Feedback repository operation failed: {error}') from error
        finally:
            connection.close()

    def initialize(self, origin=None):
        if origin not in {None, 'OWNER', 'SIMULATED'}:
            raise FeedbackError('Invalid repository origin')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            connection.execute('PRAGMA journal_mode = WAL')
            connection.execute('BEGIN IMMEDIATE')
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            if version > len(MIGRATIONS):
                raise FeedbackError('Repository schema is newer than this release')
            for index in range(version, len(MIGRATIONS)):
                statement = ''
                for line in MIGRATIONS[index].splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        connection.execute(statement)
                        statement = ''
                connection.execute(f'PRAGMA user_version = {index + 1}')
            row = connection.execute('SELECT origin FROM repository WHERE id=1').fetchone()
            if row is None:
                connection.execute('INSERT INTO repository(id,origin) VALUES (1,?)', (origin or 'OWNER',))
            elif origin and row['origin'] != origin:
                raise FeedbackError('Repository origin cannot be changed')
            connection.commit()
        except sqlite3.Error as error:
            connection.rollback()
            raise FeedbackError(f'Feedback migration failed: {error}') from error
        finally:
            connection.close()
        return {'schema_version': len(MIGRATIONS), 'origin': row['origin'] if row else origin or 'OWNER'}

    @staticmethod
    def origin(connection):
        return connection.execute('SELECT origin FROM repository WHERE id=1').fetchone()['origin']

    @staticmethod
    def audit(connection, action, actor, details):
        connection.execute('INSERT INTO audit(action,actor,created_at,details) VALUES (?,?,?,?)',
                           (action, actor, now(), canonical(details)))

    @staticmethod
    def effective_events(connection):
        for row in connection.execute(EFFECTIVE_EVENTS):
            yield dict(row) | {key: json.loads(row[key]) for key in ('event', 'extraction', 'source_manifest')}
