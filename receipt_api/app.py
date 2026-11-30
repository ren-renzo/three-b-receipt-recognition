"""FastAPI entry point. OCR is owned by the independent worker."""
from collections import defaultdict, deque
from contextlib import asynccontextmanager
import json
import sqlite3
from threading import Lock
from time import monotonic, perf_counter

from anyio import CapacityLimiter, WouldBlock, to_thread
from fastapi import APIRouter, Depends, FastAPI, Request, Response, Security
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.exceptions import HTTPException

from owner_feedback import knowledge, reviews
from owner_feedback.repository import FeedbackError, Repository
from owner_feedback.splits import SplitGuard
from receipt_io import read_json

from . import VERSION, artifacts, catalog, feedback
from .config import IDENTIFIER, ServiceError, Settings
from .contracts import (ArtifactList, BuildKnowledge, CatalogActivation, Decisions, ErrorResponse,
                        ExtractionResponse, Fingerprint, JobResponse, Products, ReasonBody,
                        ReviewedResponse, ReviewID, ReviewList, SupportRequest, body_doc,
                        bounded_body, install_body_schemas)
from .engine import provenance
from .events import configure, log
from .store import Store, new_id, timestamp
from .uploads import receive_image

PREFIX = "/api/v1"
BEARER = HTTPBearer(auto_error=False)
UPLOAD_DOC = {
    "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"], "properties": {
            "file": {"type": "string", "format": "binary"},
            "options": {"type": "string", "description": "JSON object with deskew, description_recovery, "
                                                      "financial_recovery or verified supplier_profile"},
            "expected_catalog_version": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        }}}}},
    "parameters": [{"in": "header", "name": "Idempotency-Key", "schema": {"type": "string"}}],
}


def access(*scopes):
    def check(request: Request, token: HTTPAuthorizationCredentials | None = Security(BEARER)):
        settings = request.app.state.settings
        actor = settings.authenticate(f"Bearer {token.credentials}" if token else "", None)
        if not actor.scopes.intersection(scopes):
            raise ServiceError(403, "scope_required")
        request.app.state.charge(actor.actor)
        request.state.actor = actor.actor
        return actor
    return Depends(check)


recognition = access("recognition")
read_receipt = access("recognition", "review")
review = access("review")
catalog_admin = access("catalog_admin")
knowledge_admin = access("knowledge_admin")


def job_body(job):
    base = f"{PREFIX}/jobs/{job['job_id']}"
    return {
        "job_id": job["job_id"], "receipt_id": job["receipt_id"], "status": job["state"],
        "stage": job["stage"], "status_url": base, "attempts": job["attempt"],
        "source_sha256": job["image_sha"], "request_sha256": job["request_sha"],
        "created_at": timestamp(job["created"]), "started_at": timestamp(job["started"]),
        "completed_at": timestamp(job["finished"]),
        "engine_version": job["engine_version"], "model_version": job["model_version"],
        "catalog_version": job["catalog_version"], "knowledge_version": job["knowledge_version"],
        "error": {"code": job["error"], "retryable": bool(job["retryable"])} if job["error"] else None,
        "result_url": base + "/result" if job["state"] == "COMPLETED" else None,
    }


def create_app(settings=None):
    settings = settings or Settings.from_env()
    configure(settings.log_level)
    store = Store(settings)
    repository = Repository(settings.feedback)
    counters = defaultdict(deque)
    counter_lock = Lock()

    def charge(actor):
        now = monotonic()
        with counter_lock:
            bucket = counters[actor]
            while bucket and bucket[0] <= now - 60:
                bucket.popleft()
            if len(bucket) >= settings.requests_per_minute:
                raise ServiceError(429, "credential_rate_limited")
            bucket.append(now)

    @asynccontextmanager
    async def lifespan(app):
        started = perf_counter()
        await to_thread.run_sync(store.initialize)
        await to_thread.run_sync(repository.initialize, "OWNER")
        app.state.guard = await to_thread.run_sync(SplitGuard.load)
        app.state.engine, app.state.model = await to_thread.run_sync(provenance, settings)
        app.state.upload_slots = CapacityLimiter(settings.upload_slots)
        log("api_ready", engine_version=app.state.engine, startup_seconds=round(perf_counter() - started, 6))
        yield
        log("api_stopped")

    app = FastAPI(title="3B Receipt Engine API", version=VERSION,
                  description="Private owner-assisted receipt recognition service.",
                  lifespan=lifespan, docs_url=None, openapi_url=PREFIX + "/openapi.json",
                  redoc_url=None, swagger_ui_oauth2_redirect_url=None)
    app.state.settings = settings
    app.state.charge = charge
    if settings.origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.origins),
                           allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
                           expose_headers=["Location", "Retry-After", "X-Request-ID"],
                           allow_methods=["GET", "POST"])

    def error_response(request, status, code):
        request.state.error = code
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
        if status == 429:
            headers["Retry-After"] = "5" if code != "credential_rate_limited" else "60"
        return JSONResponse({"error": {"code": code, "request_id": request.state.request_id}},
                            status_code=status, headers=headers)

    @app.middleware("http")
    async def audit(request, call_next):
        request.state.request_id = new_id()
        start = perf_counter()
        try:
            response = await call_next(request)
        except (sqlite3.Error, OSError):
            response = error_response(request, 503, "storage_or_database_unavailable")
        except FeedbackError:
            response = error_response(request, 409, "feedback_operation_conflict")
        except Exception:
            response = error_response(request, 500, "internal_service_error")
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        route = request.scope.get("route")
        log("http_request", request_id=request.state.request_id, method=request.method,
            route=getattr(route, "path", None), status=response.status_code, actor=getattr(request.state, "actor", None),
            error_category=getattr(request.state, "error", None), engine_version=getattr(app.state, "engine", None),
            seconds=round(perf_counter() - start, 6))
        return response

    @app.exception_handler(ServiceError)
    async def expected_error(request, error):
        return error_response(request, error.status, error.code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, _error):
        return error_response(request, 422, "invalid_request")

    @app.exception_handler(HTTPException)
    async def routing_error(request, error):
        return error_response(request, error.status_code,
                              "resource_not_found" if error.status_code == 404 else "http_request_error")

    @app.get("/health/live", tags=["health"])
    def liveness():
        return {"status": "live"}

    @app.get("/health/ready", tags=["health"])
    def readiness(response: Response):
        import shutil
        checks = {"database": False, "storage": False, "worker": False, "models": False, "capacity": False}
        try:
            state = store.health()
            with repository.transaction() as db:
                db.execute("SELECT 1").fetchone()
            checks["database"] = True
            checks["storage"] = (store.path("incoming").is_dir()
                                 and shutil.disk_usage(settings.storage).free > settings.attempt_bytes)
            checks["worker"] = state["worker_alive"]
            checks["models"] = state["models"] == "ready" and app.state.model is not None
            checks["capacity"] = (state["queue_depth"] < state["capacity"]
                                  and state["published_bytes"] + settings.attempt_bytes < settings.quota)
        except (OSError, sqlite3.Error, FeedbackError):
            pass
        ready = all(checks.values())
        if not ready:
            response.status_code = 503
        return {"status": "ready" if ready else "not_ready", "checks": checks}

    common_errors = {code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 413, 415, 422, 429, 500, 503)}
    router = APIRouter(prefix=PREFIX, responses=common_errors)

    def lookup(actor, **identifier):
        with store.tx() as db:
            return store.get(db, actor.tenant, **identifier)

    def present(job, data):
        receipt_id = job["receipt_id"]
        mapping = artifacts.evidence_map(store, receipt_id, store.artifacts(receipt_id))
        return artifacts.safe(data, mapping)

    @router.get("/system/info", tags=["system"])
    def system(_actor=read_receipt):
        with store.tx() as db:
            active = store.active_catalog(db)
        return {"service_version": VERSION, "engine_version": app.state.engine,
                "model_version": app.state.model, "catalog_version": active, "queue": store.health(),
                "inventory_import_eligible": False, "formats": settings.formats, "mode": settings.mode}

    @router.post("/receipts/analyze", status_code=202, response_model=JobResponse,
                 openapi_extra=UPLOAD_DOC, tags=["recognition"])
    async def analyze(request: Request, response: Response, actor=recognition):
        key = request.headers.get("idempotency-key")
        if key is not None and not IDENTIFIER.fullmatch(key):
            raise ServiceError(422, "invalid_idempotency_key")
        if request.headers.get("content-encoding", "identity").lower() != "identity":
            raise ServiceError(415, "content_encoding_unsupported")
        if app.state.model is None:
            raise ServiceError(503, "models_unavailable")
        limiter = app.state.upload_slots
        try:
            limiter.acquire_nowait()
        except WouldBlock as error:
            raise ServiceError(429, "upload_slots_full") from error
        image = None
        try:
            began = perf_counter()
            image, options, expected_catalog = await receive_image(request, store)
            validated = perf_counter()
            job, replay = await to_thread.run_sync(
                store.enqueue, image, actor, options, key,
                lambda selected: feedback.version_for_catalog(repository, app.state.guard, store.baseline, selected),
                app.state.engine, app.state.model, expected_catalog)
            result = job_body(job)
            response.headers["Location"] = result["status_url"]
            response.headers["Retry-After"] = "2"
            validation_seconds = validated - began
            enqueue_seconds = perf_counter() - validated
            response.headers["Server-Timing"] = (
                f"upload;dur={validation_seconds*1000:.3f}, enqueue;dur={enqueue_seconds*1000:.3f}")
            log("job_accepted", request_id=request.state.request_id, job_id=job["job_id"], receipt_id=job["receipt_id"],
                actor=actor.actor, replay=replay, engine_version=job["engine_version"],
                validation_seconds=round(validation_seconds, 6), enqueue_seconds=round(enqueue_seconds, 6))
            return result
        finally:
            if image is not None:
                image["path"].unlink(missing_ok=True)
            limiter.release()

    @router.get("/jobs/{job_id}", response_model=JobResponse, tags=["jobs"])
    def status(job_id: str, actor=recognition):
        return job_body(lookup(actor, job_id=job_id))

    @router.get("/jobs/{job_id}/result", response_model=ExtractionResponse, tags=["jobs"])
    def result(job_id: str, actor=recognition):
        job = lookup(actor, job_id=job_id)
        return feedback.extraction_envelope(store, job, repository)

    @router.post("/jobs/{job_id}/cancel", response_model=JobResponse, status_code=202, tags=["jobs"])
    def cancel(job_id: str, actor=recognition):
        return job_body(store.mutate(actor.tenant, job_id, "cancel"))

    @router.post("/jobs/{job_id}/retry", response_model=JobResponse, status_code=202, tags=["jobs"])
    def retry(job_id: str, actor=recognition):
        return job_body(store.mutate(actor.tenant, job_id, "retry"))

    @router.get("/receipts/{receipt_id}", tags=["receipts"])
    def metadata(receipt_id: str, actor=read_receipt):
        job = lookup(actor, receipt_id=receipt_id)
        registered = (job["state"] == "COMPLETED" and
                      feedback.get_registration(repository, receipt_id) == job["extraction_fingerprint"])
        review_state = (feedback.project(repository, store, job)["status"] if registered else "UNREGISTERED")
        metrics = json.loads(job["metrics"]) if job["metrics"] else None
        return job_body(job) | {"source": json.loads(job["image_info"]), "options": json.loads(job["options"]),
                                "processing": metrics, "owner_review_status": review_state,
                                "extraction_outcome": metrics.get("outcome") if metrics else None,
                                "requires_owner_confirmation": True, "inventory_import_eligible": False}

    @router.get("/receipts/{receipt_id}/extraction", response_model=ExtractionResponse, tags=["receipts"])
    def extraction(receipt_id: str, actor=read_receipt):
        return feedback.extraction_envelope(store, lookup(actor, receipt_id=receipt_id), repository)

    @router.get("/receipts/{receipt_id}/artifacts", response_model=ArtifactList, tags=["evidence"])
    def artifact_list(receipt_id: str, actor=read_receipt):
        lookup(actor, receipt_id=receipt_id)
        return {"artifacts": [{"artifact_id": row["id"], "kind": row["kind"], "size_bytes": row["size"],
                               "source_sha256": row["sha256"], "url": artifacts.url(receipt_id, row["id"])}
                              for row in store.artifacts(receipt_id)]}

    @router.get("/receipts/{receipt_id}/artifacts/{artifact_id}", tags=["evidence"])
    def artifact(receipt_id: str, artifact_id: str, actor=read_receipt):
        lookup(actor, receipt_id=receipt_id)
        rows = store.artifacts(receipt_id)
        row = next((entry for entry in rows if entry["id"] == artifact_id), None)
        if row is None:
            raise ServiceError(404, "artifact_not_found")
        path = artifacts.checked_path(store, row)
        if path.suffix == ".json":
            return artifacts.safe(read_json(path), artifacts.evidence_map(store, receipt_id, rows))
        return FileResponse(path, media_type=artifacts.MIME[path.suffix], filename=artifact_id + path.suffix)

    @router.post("/receipts/{receipt_id}/reviews/register", tags=["reviews"])
    def register(receipt_id: str, actor=review):
        return feedback.register(repository, store, lookup(actor, receipt_id=receipt_id), actor.actor)

    @router.get("/receipts/{receipt_id}/reviews", response_model=ReviewList, tags=["reviews"])
    def review_list(receipt_id: str, actor=read_receipt):
        job = lookup(actor, receipt_id=receipt_id)
        if job["state"] != "COMPLETED":
            raise ServiceError(409, "result_unavailable")
        if not feedback.get_registration(repository, receipt_id):
            result = feedback.extraction_envelope(store, job, repository)
            return {"registered": False, "extraction_fingerprint": result["extraction_fingerprint"],
                    "requests": result["extraction"]["review_requests"]}
        fp = feedback.require_registered(repository, job)
        return {"registered": True, "extraction_fingerprint": fp, "requests": present(
            job, reviews.list_requests(repository, receipt_id, states=None, fingerprint=fp))}

    @router.get("/receipts/{receipt_id}/reviews/{review_id}", tags=["reviews"])
    def inspect(receipt_id: str, review_id: ReviewID, actor=review):
        job = lookup(actor, receipt_id=receipt_id)
        active = feedback.require_registered(repository, job)
        try:
            return present(job, reviews.inspect_request(repository, receipt_id, review_id, active))
        except FeedbackError as error:
            raise ServiceError(404, "review_not_found") from error

    @router.post("/receipts/{receipt_id}/reviews/supplemental", openapi_extra=body_doc(SupportRequest), tags=["reviews"])
    def supplemental(receipt_id: str, actor=review, data=Depends(bounded_body(SupportRequest, review))):
        job = lookup(actor, receipt_id=receipt_id)
        active = feedback.require_registered(repository, job, data.extraction_fingerprint)
        try:
            return present(job, reviews.supplemental_request(repository, receipt_id, active, data.kind,
                                                           data.reason, actor.actor, data.region_ids))
        except FeedbackError as error:
            raise ServiceError(422, "invalid_supplemental_request") from error

    @router.post("/receipts/{receipt_id}/reviews/decisions", openapi_extra=body_doc(Decisions), tags=["reviews"])
    def decisions(receipt_id: str, actor=review, data=Depends(bounded_body(Decisions, review))):
        job = lookup(actor, receipt_id=receipt_id)
        return {"events": present(job, feedback.decisions(repository, store, job, actor.actor, data))}

    @router.get("/receipts/{receipt_id}/reviewed", response_model=ReviewedResponse, tags=["reviews"])
    def reviewed(receipt_id: str, actor=review):
        job = lookup(actor, receipt_id=receipt_id)
        return present(job, feedback.project(repository, store, job))

    @router.get("/catalog/versions", tags=["catalog"])
    def catalog_versions(_actor=catalog_admin):
        return {"versions": store.catalogs()}

    @router.post("/catalog/versions", status_code=201, openapi_extra=body_doc(Products), tags=["catalog"])
    def import_catalog(actor=catalog_admin, data=Depends(bounded_body(Products, catalog_admin))):
        products = catalog.snapshot(data.model_dump()["products"])
        with store.tx(True) as db:
            version = store.add_catalog(db, products, actor.actor)
        return {"version": version, "products": len(products)}

    @router.get("/catalog/versions/{version}", tags=["catalog"])
    def catalog_version(version: Fingerprint, _actor=catalog_admin):
        with store.tx() as db:
            products = store.products(db, version)
        return store.catalogs(version)[0] | {"products": [
            {key: str(value) if key == "product_id" else value for key, value in product.items()
             if key in catalog.REQUIRED_COLUMNS} for product in products]}

    @router.post("/catalog/versions/{version}/activate", openapi_extra=body_doc(CatalogActivation), tags=["catalog"])
    def activate_catalog(version: Fingerprint, actor=catalog_admin,
                         data=Depends(bounded_body(CatalogActivation, catalog_admin))):
        store.activate_catalog(version, actor.actor, data.expected_active_version, data.reason)
        log("catalog_activated", actor=actor.actor, catalog_version=version)
        return {"active_version": version}

    @router.post("/knowledge/candidates/generate", openapi_extra=body_doc(ReasonBody), tags=["knowledge"])
    def generate_candidates(actor=knowledge_admin, data=Depends(bounded_body(ReasonBody, knowledge_admin))):
        candidates = knowledge.generate(repository, app.state.guard, actor=actor.actor, reason=data.reason)
        return {"candidates": artifacts.safe(candidates)}

    @router.get("/knowledge/candidates", tags=["knowledge"])
    def list_candidates(_actor=knowledge_admin):
        return {"candidates": artifacts.safe(knowledge.candidate_reports(repository, app.state.guard))}

    @router.get("/knowledge/candidates/{candidate_id}", tags=["knowledge"])
    def inspect_candidate(candidate_id: Fingerprint, _actor=knowledge_admin):
        candidates = knowledge.candidate_reports(repository, app.state.guard)
        for candidate in candidates:
            if candidate["candidate_id"] == candidate_id:
                return artifacts.safe(candidate)
        raise ServiceError(404, "candidate_not_found")

    @router.post("/knowledge/candidates/{candidate_id}/{action}", openapi_extra=body_doc(ReasonBody), tags=["knowledge"])
    def decide_candidate(candidate_id: Fingerprint, action: str, actor=knowledge_admin,
                         data=Depends(bounded_body(ReasonBody, knowledge_admin))):
        if action not in {"approve", "reject", "revoke"}:
            raise ServiceError(404, "unknown_action")
        return artifacts.safe(knowledge.decide_candidate(repository, app.state.guard, candidate_id,
                                                        action, actor.actor, data.reason))

    @router.post("/knowledge/versions", status_code=201, openapi_extra=body_doc(BuildKnowledge), tags=["knowledge"])
    def build_version(actor=knowledge_admin, data=Depends(bounded_body(BuildKnowledge, knowledge_admin))):
        result = knowledge.build_version(repository, app.state.guard, actor.actor, data.candidate_ids, reason=data.reason)
        return artifacts.safe(result)

    @router.get("/knowledge/versions", tags=["knowledge"])
    def list_versions(_actor=knowledge_admin):
        with repository.transaction() as db:
            rows = [dict(row) for row in db.execute(
                "SELECT version_id,created_at,actor FROM knowledge_versions ORDER BY created_at DESC")]
        return {"versions": rows}

    @router.get("/knowledge/versions/{version}", tags=["knowledge"])
    def inspect_version(version: Fingerprint, _actor=knowledge_admin):
        with repository.transaction() as db:
            row = db.execute("SELECT payload FROM knowledge_versions WHERE version_id=?", (version,)).fetchone()
            if row is None:
                raise ServiceError(404, "knowledge_version_not_found")
            return {"version_id": version, "previously_activated": knowledge.was_activated(db, version),
                    "provenance": artifacts.safe(json.loads(row["payload"]))}

    @router.get("/knowledge/active", tags=["knowledge"])
    def active_knowledge(_actor=knowledge_admin):
        try:
            version = knowledge.load_version(repository, app.state.guard)
        except FeedbackError as error:
            raise ServiceError(503, "active_knowledge_unavailable") from error
        return artifacts.safe(version) if version else {"version_id": "BASELINE"}

    @router.post("/knowledge/versions/{version}/{action}", openapi_extra=body_doc(ReasonBody), tags=["knowledge"])
    def activate_knowledge(version: str, action: str, actor=knowledge_admin,
                           data=Depends(bounded_body(ReasonBody, knowledge_admin))):
        if action not in {"activate", "rollback"} or (version != "BASELINE" and
                (len(version) != 64 or not all(char in "0123456789abcdef" for char in version))):
            raise ServiceError(404, "unknown_action_or_version")
        result = knowledge.activate(repository, app.state.guard, version, actor.actor, data.reason, action)
        log("knowledge_" + action, actor=actor.actor, knowledge_version=version)
        return result

    app.include_router(router)
    default_openapi = app.openapi
    app.openapi = lambda: install_body_schemas(default_openapi())
    return app


def main():
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port,
                access_log=False, proxy_headers=False, limit_concurrency=40, timeout_keep_alive=5)


if __name__ == "__main__":
    main()
