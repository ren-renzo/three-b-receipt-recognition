"""One warm OCR child with a persistent SQLite queue and fenced publication."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
import multiprocessing as mp
import os
import shutil
import signal
import sqlite3
from threading import Event, Thread
from time import monotonic

from owner_feedback.contracts import validate_schema
from owner_feedback.knowledge import verified_version, was_activated
from owner_feedback.repository import FeedbackError, Repository
from owner_feedback.splits import SplitGuard
from receipt_io import read_json, write_json

from .artifacts import cleanup, collect
from .config import Settings
from .engine import InvalidResult, Recognition, provenance
from .events import configure, log
from .feedback import fingerprint
from .store import Store, new_id


def child_main(settings, guard, pipe, adapter):
    parent = mp.parent_process()
    os.environ.pop("RECEIPT_API_CREDENTIALS", None)

    def watch_supervisor():
        while parent.is_alive():
            Event().wait(1)
        os._exit(70)

    Thread(target=watch_supervisor, daemon=True).start()
    # The engine's CLI diagnostics can contain raw receipt text and local paths.
    with open(os.devnull, "w", encoding="utf-8") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
        serve_child(settings, guard, pipe, adapter)


def serve_child(settings, guard, pipe, adapter):
    try:
        engine = adapter(settings, guard)
        pipe.send(("ready", engine.init_seconds))
        while True:
            message = pipe.recv()
            if message is None:
                return
            job, workspace = message
            try:
                metrics = engine.run(job, workspace, lambda stage: pipe.send(("stage", stage)))
                pipe.send(("result", metrics))
            except InvalidResult as error:
                pipe.send(("error", (str(error), False)))
            except (OSError, RuntimeError, MemoryError):
                pipe.send(("error", ("recognition_runtime_failure", True)))
            except Exception:
                pipe.send(("error", ("recognition_failed", False)))
    except (EOFError, BrokenPipeError):
        return
    except Exception:
        pipe.send(("startup_error", None))
    finally:
        pipe.close()


@contextmanager
def publication_guard(repository, guard, version):
    if version == "BASELINE":
        yield None
        return
    with repository.transaction(write=True) as db:
        try:
            verified_version(db, repository, guard, version)
            if not was_activated(db, version):
                raise FeedbackError("Pinned version was never activated")
            problem = None
        except FeedbackError:
            problem = "pinned_knowledge_unavailable"
        yield problem


class Worker:
    def __init__(self, settings, adapter=Recognition):
        self.settings, self.adapter = settings, adapter
        self.store = Store(settings)
        self.repository = Repository(settings.feedback)
        self.guard = SplitGuard.load()
        self.owner = new_id()
        self.process = self.pipe = None
        self.restarts = 0
        self.jobs_in_child = 0
        self.model_init = None
        self.stop = Event()

    def start_child(self):
        context = mp.get_context("spawn")
        self.pipe, child = context.Pipe()
        child_settings = replace(self.settings, credentials=())
        self.process = context.Process(target=child_main, args=(child_settings, self.guard, child, self.adapter))
        self.process.start()
        child.close()
        deadline = monotonic() + self.settings.timeout
        while not self.stop.is_set() and monotonic() < deadline and self.process.is_alive():
            if not self.store.worker_heartbeat(self.owner, "starting", self.restarts):
                break
            if self.pipe.poll(.5):
                try:
                    kind, value = self.pipe.recv()
                except EOFError:
                    break
                if kind == "ready":
                    self.jobs_in_child = 0
                    self.model_init = value
                    log("worker_ready", model_init_seconds=value, restarts=self.restarts)
                    return True
                break
        self.close_child()
        return False

    def close_child(self):
        if self.process is not None:
            if self.process.is_alive():
                self.process.terminate()
            self.process.join(4)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(2)
            self.process.close()
            self.pipe.close()
            self.process = self.pipe = None

    def finish(self, job, workspace, metrics, error, retryable, automatic):
        result = None
        if metrics is not None:
            path = workspace / "extraction.json"
            try:
                extraction = read_json(path)
                validate_schema("receipt_output_schema.json", extraction)
                if extraction["receipt_id"] != job["receipt_id"]:
                    raise ValueError("Receipt identifier mismatch")
            except (ValueError, KeyError, FeedbackError, OSError):
                error, retryable, metrics = "invalid_extraction_schema", False, None
            else:
                result = self.store.relative(path)
                metrics = metrics | {"model_init_seconds": self.model_init if not self.jobs_in_child else 0,
                                     "model_reused": self.jobs_in_child > 0,
                                     "review_required": True, "layout": extraction["layout"],
                                     "outcome": "REVIEW_REQUIRED" if extraction["status"] == "needs_review" else "EXTRACTED",
                                     "extraction_fingerprint": fingerprint(extraction)}
        if error is not None:
            write_json(workspace / "diagnostic.json", {"code": error, "attempt": job["attempt"]})
        artifacts = collect(self.store, workspace)
        if not result:
            artifacts = [item for item in artifacts if item[4] != "extraction"]
        if sum(item[2] for item in artifacts) > self.settings.attempt_bytes:
            result, metrics, artifacts, error, retryable = None, None, (), "attempt_storage_exhausted", False
        guard = (lambda: publication_guard(self.repository, self.guard, job["knowledge_version"])) if result else None
        state = self.store.finish(job, result=result, metrics=metrics, artifacts=artifacts, error=error,
                                  retryable=retryable, automatic=automatic, guard=guard)
        if state in {"QUEUED", "CANCELLED"} and workspace.resolve().parent == self.store.path("attempts"):
            shutil.rmtree(workspace)
        log("job_finished", job_id=job["job_id"], receipt_id=job["receipt_id"], attempt=job["attempt"],
            engine_version=job["engine_version"], stage=state, error_category=error,
            wall_seconds=metrics.get("wall_seconds") if metrics else None)

    def run_job(self, job, engine, model):
        directory = self.store.path("attempts/" + job["owner"])
        directory.mkdir(mode=0o700)
        log("job_claimed", job_id=job["job_id"], receipt_id=job["receipt_id"], attempt=job["attempt"],
            engine_version=job["engine_version"], stage="claimed")
        stage = "claimed"
        if (job["engine_version"], job["model_version"]) != (engine, model):
            self.finish(job, directory, None, "pinned_engine_unavailable", False, False)
            return
        deadline = monotonic() + self.settings.timeout
        try:
            self.pipe.send((job, directory))
            while not self.stop.is_set():
                if not self.store.worker_heartbeat(self.owner, "ready", self.restarts):
                    break
                state = self.store.lease(job, stage)
                if state is None:
                    break
                if state == "CANCEL_REQUESTED":
                    self.close_child()
                    self.finish(job, directory, None, None, False, False)
                    return
                if monotonic() >= deadline:
                    self.close_child()
                    self.finish(job, directory, None, "execution_timeout", True, True)
                    return
                if sum(path.stat().st_size for path in directory.rglob("*") if path.is_file()) > self.settings.attempt_bytes:
                    self.close_child()
                    self.finish(job, directory, None, "attempt_storage_exhausted", False, False)
                    return
                if self.pipe.poll(.35):
                    kind, value = self.pipe.recv()
                    if kind == "stage":
                        stage = value
                        log("job_stage", job_id=job["job_id"], receipt_id=job["receipt_id"], attempt=job["attempt"],
                            engine_version=job["engine_version"], stage=stage)
                    elif kind == "result":
                        self.finish(job, directory, value, None, False, False)
                        self.jobs_in_child += 1
                        return
                    elif kind == "error":
                        error, retryable = value
                        if retryable:
                            self.close_child()
                        self.finish(job, directory, None, error, retryable, retryable)
                        return
        except (EOFError, BrokenPipeError, OSError):
            self.close_child()
            self.finish(job, directory, None, "worker_interrupted", True, True)
            return
        self.close_child()
        self.finish(job, directory, None, "worker_interrupted", True, True)

    def run(self):
        self.store.initialize()
        self.repository.initialize("OWNER")
        last_cleanup = float("-inf")
        started_once = False
        try:
            while not self.stop.is_set():
                try:
                    model_state = "ready" if self.process and self.process.is_alive() else "starting"
                    if not self.store.worker_heartbeat(self.owner, model_state, self.restarts):
                        self.stop.wait(1)
                        continue
                    if monotonic() - last_cleanup >= 600:
                        log("retention_cleanup", removed=cleanup(self.store))
                        last_cleanup = monotonic()
                    if model_state != "ready":
                        self.close_child()
                        engine, model = provenance(self.settings)
                        if model is None or not self.start_child():
                            self.store.worker_heartbeat(self.owner, "unavailable", self.restarts)
                            self.stop.wait(2)
                            continue
                        self.restarts += int(started_once)
                        started_once = True
                    job = self.store.claim(self.owner)
                    if job:
                        self.run_job(job, engine, model)
                    if self.jobs_in_child >= 25:
                        self.close_child()
                    if not job:
                        self.stop.wait(.25)
                except (sqlite3.Error, OSError):
                    log("worker_operational_failure", error_category="database_or_storage_unavailable")
                    self.close_child()
                    self.stop.wait(1)
        finally:
            self.close_child()
            try:
                with self.store.tx(True) as db:
                    db.execute("DELETE FROM worker WHERE owner=?", (self.owner,))
            except sqlite3.Error:
                pass


def main():
    settings = Settings.from_env(require_auth=False)
    configure(settings.log_level)
    worker = Worker(settings)
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: worker.stop.set())
    worker.run()


if __name__ == "__main__":
    main()
