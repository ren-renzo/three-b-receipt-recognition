"""Adapt Phase 12 receipt reviews and controlled knowledge to the HTTP service."""
from owner_feedback import knowledge, reviews
from owner_feedback.projection import reviewed_receipt
from owner_feedback.repository import FeedbackError

from . import artifacts, catalog
from .config import ServiceError


def version_for_catalog(repository, guard, baseline, selected):
    if baseline != selected:
        return "BASELINE"
    try:
        version = knowledge.load_version(repository, guard)
    except FeedbackError as error:
        raise ServiceError(503, "active_knowledge_unavailable") from error
    return version["version_id"] if version else "BASELINE"


def fingerprint(extraction):
    provenance = extraction.get("image_provenance") or {}
    return reviews.snapshot_fingerprint(extraction, {
        "image": provenance.get("ocr_image_sha256"),
        "original_image": provenance.get("original_sha256"),
        "ocr": extraction["ocr_sha256"],
    })


def get_registration(repository, receipt_id):
    with repository.transaction() as db:
        row = db.execute("SELECT head FROM receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
        return row["head"] if row else None


def register(repository, store, job, actor):
    extraction, path, _ = artifacts.read_result(store, job)
    try:
        result = reviews.register(repository, extraction, extraction_path=path, actor=actor)
    except FeedbackError as error:
        raise ServiceError(409, "extraction_registration_conflict") from error
    if not result["active"]:
        raise ServiceError(409, "extraction_superseded")
    reviews.supplemental_request(repository, job["receipt_id"], result["extraction_fingerprint"],
                                 "receipt_completeness", "Inspect for missed rows and returns", actor)
    return result | {"request_count": len(reviews.list_requests(repository, job["receipt_id"], states=None))}


def require_registered(repository, job, expected=None):
    active = get_registration(repository, job["receipt_id"])
    if not active:
        raise ServiceError(409, "extraction_not_registered")
    if expected is not None and active != expected:
        raise ServiceError(409, "stale_extraction_fingerprint")
    if active != job["extraction_fingerprint"]:
        raise ServiceError(409, "extraction_superseded")
    return active


def extraction_envelope(store, job, repository):
    extraction, _, rows = artifacts.read_result(store, job)
    counts = {key: sum(row["classification"] == label for row in extraction["items"])
              for key, label in [("existing", "EXISTING"), ("new", "NEW"), ("review", "REVIEW")]}
    counts["unresolved"] = len(extraction["unresolved_rows"]) + len(extraction["unresolved_return_rows"])
    fp = fingerprint(extraction)
    return {
        "receipt_id": job["receipt_id"], "job_id": job["job_id"], "extraction_fingerprint": fp,
        "engine_version": job["engine_version"], "catalog_version": job["catalog_version"],
        "knowledge_version": job["knowledge_version"], "model_version": job["model_version"],
        "extraction_outcome": "REVIEW_REQUIRED" if extraction["status"] == "needs_review" else "EXTRACTED",
        "requires_owner_confirmation": True, "inventory_import_eligible": False,
        "registered_for_review": get_registration(repository, job["receipt_id"]) == fp,
        "summary": counts | {"unresolved_basis": "purchase_and_return_ocr_groups"},
        "extraction": artifacts.safe(extraction, artifacts.evidence_map(store, job["receipt_id"], rows)),
    }


def decisions(repository, store, job, actor, request):
    if job["catalog_version"] != store.baseline and any(item.learning for item in request.decisions):
        raise ServiceError(409, "learning_requires_baseline_catalog")
    submissions = []
    active = require_registered(repository, job)
    for item in request.decisions:
        if item.extraction_fingerprint != active:
            raise ServiceError(409, "stale_extraction_fingerprint")
        submissions.append(item.model_dump(exclude_none=True) | {
            "schema_version": "1.0", "receipt_id": job["receipt_id"], "reviewer": actor,
        })
    with store.tx() as db:
        products = store.products(db, job["catalog_version"])
    try:
        return reviews.submit(repository, submissions, catalog_products=products)
    except FeedbackError as error:
        message = str(error)
        if message.startswith(("Stale review revision", "Stale or unknown", "Event identifier was already",
                               "Confirmation needs unchanged")):
            raise ServiceError(409, "review_revision_or_evidence_conflict") from error
        if message.startswith("Review identifier is not registered"):
            raise ServiceError(404, "review_not_found") from error
        raise ServiceError(422, "invalid_review_decision") from error


def project(repository, store, job):
    active = require_registered(repository, job)
    with store.tx() as db:
        products = store.products(db, job["catalog_version"])
    _, vocabulary, profiles, _ = catalog.context(products)
    ctx = {str(product["product_id"]): product for product in products}, vocabulary, profiles
    return reviewed_receipt(repository, job["receipt_id"], active, identity_context=ctx,
                            require_completeness=True) | {
        "inventory_import_eligible": False, "catalog_version": job["catalog_version"],
    }
