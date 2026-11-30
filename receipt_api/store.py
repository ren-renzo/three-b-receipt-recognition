"""Durable queue, catalog selection and publication fence."""
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
import json
import shutil
from pathlib import Path
import sqlite3
from time import time
from uuid import uuid4

from owner_feedback.repository import canonical, digest

from . import catalog
from .config import ServiceError

ACTIVE = ("QUEUED", "PROCESSING", "CANCEL_REQUESTED")
SCHEMA = """
CREATE TABLE IF NOT EXISTS catalogs (
    version TEXT PRIMARY KEY, products TEXT NOT NULL, count INTEGER NOT NULL,
    created REAL NOT NULL, actor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_current (
    id INTEGER PRIMARY KEY CHECK(id=1), version TEXT NOT NULL REFERENCES catalogs
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY, receipt_id TEXT UNIQUE NOT NULL, tenant TEXT NOT NULL,
    image_sha TEXT UNIQUE NOT NULL, request_sha TEXT NOT NULL, source TEXT NOT NULL,
    image_info TEXT NOT NULL, options TEXT NOT NULL, state TEXT NOT NULL,
    catalog_version TEXT NOT NULL REFERENCES catalogs, knowledge_version TEXT NOT NULL,
    engine_version TEXT NOT NULL, model_version TEXT NOT NULL,
    created REAL NOT NULL, started REAL, finished REAL,
    attempt INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL, owner TEXT, lease_until REAL,
    retryable INTEGER NOT NULL DEFAULT 0, error TEXT, result TEXT, metrics TEXT, extraction_fingerprint TEXT
);
CREATE INDEX IF NOT EXISTS queue_order ON jobs(state,created);
CREATE TABLE IF NOT EXISTS idempotency (
    tenant TEXT NOT NULL, key TEXT NOT NULL, request_sha TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES jobs,
    PRIMARY KEY(tenant,key)
);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY, receipt_id TEXT NOT NULL REFERENCES jobs(receipt_id),
    path TEXT UNIQUE NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, kind TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worker (
    id INTEGER PRIMARY KEY CHECK(id=1), owner TEXT NOT NULL, expires REAL NOT NULL,
    models TEXT NOT NULL, restarts INTEGER NOT NULL
);
"""


def new_id():
    return uuid4().hex


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None


class Store:
    def __init__(self, settings):
        self.settings = settings

    @contextmanager
    def tx(self, write=False):
        db = sqlite3.connect(self.settings.jobs, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    def initialize(self):
        s = self.settings
        s.storage.mkdir(mode=0o700, parents=True, exist_ok=True)
        s.jobs.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for folder in ("incoming", "receipts", "attempts"):
            self.path(folder).mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(s.jobs, timeout=10)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        products = catalog.baseline()
        self.baseline = catalog.version(products)
        with self.tx(True) as db:
            self.add_catalog(db, products, "bootstrap")
            db.execute("INSERT OR IGNORE INTO catalog_current VALUES (1,?)", (self.baseline,))

    def path(self, relative):
        root = self.settings.storage.resolve()
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or target == root:
            raise ValueError("Path outside private storage")
        return target

    def relative(self, path):
        return path.resolve().relative_to(self.settings.storage.resolve()).as_posix()

    def add_catalog(self, db, products, actor):
        version = catalog.version(products)
        db.execute("INSERT OR IGNORE INTO catalogs VALUES (?,?,?,?,?)",
                   (version, canonical(products), len(products), time(), actor))
        return version

    def catalogs(self, selected=None):
        with self.tx() as db:
            active = self.active_catalog(db)
            rows = db.execute(
                "SELECT version,count,created,actor FROM catalogs WHERE ? IS NULL OR version=? ORDER BY created DESC",
                (selected, selected))
            return [dict(row) | {"active": row["version"] == active} for row in rows]

    @staticmethod
    def active_catalog(db):
        return db.execute("SELECT version FROM catalog_current WHERE id=1").fetchone()[0]

    def activate_catalog(self, version, actor, expected, reason):
        with self.tx(True) as db:
            old = self.active_catalog(db)
            if expected != old:
                raise ServiceError(409, "stale_catalog_activation")
            self.products(db, version)
            db.execute("UPDATE catalog_current SET version=? WHERE id=1", (version,))
            db.execute("""CREATE TABLE IF NOT EXISTS catalog_audit
                        (old TEXT, new TEXT, actor TEXT, reason TEXT, created REAL)""")
            db.execute("INSERT INTO catalog_audit VALUES (?,?,?,?,?)", (old, version, actor, reason, time()))

    @staticmethod
    def products(db, version):
        data = db.execute("SELECT products FROM catalogs WHERE version=?", (version,)).fetchone()
        if data is None:
            raise ServiceError(404, "catalog_not_found")
        rows = json.loads(data[0])
        if catalog.version(rows) != version:
            raise ServiceError(503, "catalog_integrity_error")
        return rows

    @staticmethod
    def used_bytes(db):
        return db.execute("SELECT COALESCE(SUM(size),0) FROM artifacts").fetchone()[0]

    def capacity(self, db):
        count = db.execute("SELECT COUNT(*) FROM jobs WHERE state IN (?,?,?)", ACTIVE).fetchone()[0]
        return count

    def enqueue(self, image, actor, options, key, knowledge_selector, engine, model, expected_catalog):
        request_sha = digest([image["sha256"], options, expected_catalog])
        destination = None
        try:
            with self.tx(True) as db:
                replay = (db.execute("SELECT * FROM idempotency WHERE tenant=? AND key=?",
                                     (actor.tenant, key)).fetchone() if key else None)
                existing = db.execute("SELECT * FROM jobs WHERE image_sha=?", (image["sha256"],)).fetchone()
                if replay:
                    if replay["request_sha"] != request_sha:
                        raise ServiceError(409, "idempotency_conflict")
                    return self.get(db, actor.tenant, job_id=replay["job_id"]), True
                if existing:
                    if existing["tenant"] != actor.tenant or existing["request_sha"] != request_sha:
                        raise ServiceError(409, "duplicate_image_conflict")
                    job = dict(existing)
                else:
                    if self.capacity(db) >= self.settings.queue_size:
                        raise ServiceError(429, "queue_full")
                    if (self.used_bytes(db) + image["size"] + self.settings.attempt_bytes > self.settings.quota
                            or shutil.disk_usage(self.settings.storage).free <= self.settings.attempt_bytes):
                        raise ServiceError(503, "storage_capacity_exhausted")
                    catalog_version = self.active_catalog(db)
                    if expected_catalog is not None and expected_catalog != catalog_version:
                        raise ServiceError(409, "stale_catalog_reference")
                    knowledge_version = knowledge_selector(catalog_version)
                    receipt_id, job_id = new_id(), new_id()
                    source = "receipts/" + receipt_id + "." + image["extension"]
                    destination = self.path(source)
                    image["path"].replace(destination)
                    fields = {
                        "job_id": job_id, "receipt_id": receipt_id, "tenant": actor.tenant,
                        "image_sha": image["sha256"], "request_sha": request_sha, "source": source,
                        "image_info": canonical({k: image[k] for k in ("format", "width", "height", "size")}),
                        "options": canonical(options), "state": "QUEUED", "catalog_version": catalog_version,
                        "knowledge_version": knowledge_version, "engine_version": engine, "model_version": model,
                        "created": time(), "stage": "queued",
                    }
                    db.execute("""INSERT INTO jobs (job_id,receipt_id,tenant,image_sha,request_sha,source,image_info,
                               options,state,catalog_version,knowledge_version,engine_version,model_version,created,stage)
                               VALUES (:job_id,:receipt_id,:tenant,:image_sha,:request_sha,:source,:image_info,
                               :options,:state,:catalog_version,:knowledge_version,:engine_version,:model_version,:created,:stage)""",
                               fields)
                    self.insert_artifacts(db, receipt_id, [(new_id(), source, image["size"], image["sha256"], "original")])
                    job = self.get(db, actor.tenant, job_id=job_id)
                if key:
                    db.execute("INSERT INTO idempotency VALUES (?,?,?,?)",
                               (actor.tenant, key, request_sha, job["job_id"]))
            return job, existing is not None
        except BaseException:
            if destination is not None:
                destination.unlink(missing_ok=True)
            raise

    @staticmethod
    def get(db, tenant, *, job_id=None, receipt_id=None):
        row = db.execute("SELECT * FROM jobs WHERE tenant=? AND (job_id=? OR receipt_id=?)",
                         (tenant, job_id, receipt_id)).fetchone()
        if row is None:
            raise ServiceError(404, "resource_not_found")
        return dict(row)

    def mutate(self, tenant, job_id, action):
        with self.tx(True) as db:
            job = self.get(db, tenant, job_id=job_id)
            state = job["state"]
            if action == "cancel":
                if state == "QUEUED":
                    db.execute("UPDATE jobs SET state='CANCELLED',stage='cancelled',finished=? WHERE job_id=?",
                               (time(), job_id))
                elif state == "PROCESSING":
                    db.execute("UPDATE jobs SET state='CANCEL_REQUESTED' WHERE job_id=?", (job_id,))
                elif state not in {"CANCELLED", "CANCEL_REQUESTED"}:
                    raise ServiceError(409, "job_not_cancellable")
            else:
                if state != "FAILED" or not job["retryable"] or job["attempt"] >= self.settings.max_attempts:
                    raise ServiceError(409, "job_not_retryable")
                if self.capacity(db) >= self.settings.queue_size:
                    raise ServiceError(429, "queue_full")
                db.execute("""UPDATE jobs SET state='QUEUED',stage='queued',finished=NULL,error=NULL
                           WHERE job_id=?""", (job_id,))
            return self.get(db, tenant, job_id=job_id)

    def worker_heartbeat(self, owner, models, restarts):
        current = time()
        with self.tx(True) as db:
            cursor = db.execute("""INSERT INTO worker VALUES (1,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                                owner=excluded.owner,expires=excluded.expires,models=excluded.models,
                                restarts=excluded.restarts WHERE worker.owner=excluded.owner OR worker.expires<=?""",
                                (owner, current+self.settings.lease, models, restarts, current))
            return bool(cursor.rowcount)

    def expire(self, db, current):
        db.execute("""UPDATE jobs SET state='CANCELLED',stage='cancelled',finished=?,owner=NULL,lease_until=NULL
                    WHERE state='CANCEL_REQUESTED' AND lease_until<=?""", (current, current))
        db.execute("""UPDATE jobs SET state=CASE WHEN attempt<? THEN 'QUEUED' ELSE 'FAILED' END,
                    stage=CASE WHEN attempt<? THEN 'queued' ELSE 'failed' END,
                    finished=CASE WHEN attempt<? THEN NULL ELSE ? END,owner=NULL,lease_until=NULL,
                    retryable=1,error='worker_interrupted'
                    WHERE state='PROCESSING' AND lease_until<=?""",
                   (self.settings.max_attempts, self.settings.max_attempts, self.settings.max_attempts, current, current))

    def claim(self, worker):
        with self.tx(True) as db:
            current = time()
            if db.execute("SELECT 1 FROM worker WHERE owner=? AND expires>?", (worker, current)).fetchone() is None:
                return None
            self.expire(db, current)
            if db.execute("SELECT 1 FROM jobs WHERE state IN ('PROCESSING','CANCEL_REQUESTED')").fetchone():
                return None
            selected = db.execute("SELECT job_id FROM jobs WHERE state='QUEUED' ORDER BY created,job_id LIMIT 1").fetchone()
            if selected is None:
                return None
            job_id, fence = selected["job_id"], new_id()
            db.execute("""UPDATE jobs SET state='PROCESSING',attempt=attempt+1,started=?,stage='claimed',
                       owner=?,lease_until=?,error=NULL,retryable=0 WHERE job_id=?""",
                       (current, fence, current+self.settings.lease, job_id))
            return dict(db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone())

    def lease(self, job, stage):
        with self.tx(True) as db:
            current = time()
            result = db.execute("""UPDATE jobs SET stage=?,lease_until=? WHERE job_id=? AND owner=? AND lease_until>?
                                AND state IN ('PROCESSING','CANCEL_REQUESTED') RETURNING state""",
                                (stage, current+self.settings.lease, job["job_id"], job["owner"], current)).fetchone()
            return result["state"] if result else None

    @staticmethod
    def insert_artifacts(db, receipt_id, artifacts):
        db.executemany("INSERT INTO artifacts VALUES (?,?,?,?,?,?)",
                       [(ident, receipt_id, path, size, sha, kind) for ident, path, size, sha, kind in artifacts])

    def finish(self, job, *, result=None, metrics=None, artifacts=(), error=None, retryable=False,
               automatic=False, guard=None):
        with ExitStack() as locks, self.tx(True) as db:
            current = time()
            row = db.execute("SELECT state FROM jobs WHERE job_id=? AND owner=? AND lease_until>?",
                             (job["job_id"], job["owner"], current)).fetchone()
            if row is None or row["state"] not in ("PROCESSING", "CANCEL_REQUESTED"):
                return None
            if row["state"] == "PROCESSING" and result and guard:
                invalid = locks.enter_context(guard())
                if invalid:
                    result, metrics, error, retryable = None, None, invalid, False
                    artifacts = [record for record in artifacts if record[4] != "extraction"]
            if row["state"] == "CANCEL_REQUESTED":
                state, result, metrics, artifacts, error, retryable = "CANCELLED", None, None, (), None, False
            elif self.used_bytes(db) + sum(artifact[2] for artifact in artifacts) > self.settings.quota:
                state, result, metrics, artifacts, error, retryable = "FAILED", None, None, (), "storage_capacity_exhausted", True
            elif result is not None:
                state = "COMPLETED"
            elif retryable and automatic and job["attempt"] < self.settings.max_attempts:
                state, artifacts = "QUEUED", ()
            else:
                state = "FAILED"
            self.insert_artifacts(db, job["receipt_id"], artifacts)
            db.execute("""UPDATE jobs SET state=?,stage=?,finished=?,owner=NULL,lease_until=NULL,error=?,
                       retryable=?,result=?,metrics=?,extraction_fingerprint=? WHERE job_id=?""",
                       (state, state.lower(), None if state == "QUEUED" else current, error, int(retryable),
                        result, canonical(metrics) if metrics else None,
                        metrics.get("extraction_fingerprint") if metrics else None, job["job_id"]))
            return state

    def health(self):
        with self.tx() as db:
            worker = db.execute("SELECT expires,models,restarts FROM worker WHERE id=1").fetchone()
            return {
                "jobs": dict(db.execute("SELECT state,COUNT(*) FROM jobs GROUP BY state")),
                "queue_depth": self.capacity(db), "capacity": self.settings.queue_size,
                "published_bytes": self.used_bytes(db), "quota_bytes": self.settings.quota,
                "worker_alive": bool(worker and worker["expires"] > time()),
                "models": worker["models"] if worker and worker["expires"] > time() else "unavailable",
                "worker_restarts": worker["restarts"] if worker else 0,
            }

    def artifacts(self, receipt_id):
        with self.tx() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM artifacts WHERE receipt_id=? ORDER BY kind,id", (receipt_id,))]
