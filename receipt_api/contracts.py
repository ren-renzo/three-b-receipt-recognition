"""HTTP request models and bounded JSON handling."""
import json
from typing import Annotated, Literal

from anyio import fail_after
from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import ClientDisconnect

from receipt_io import reject_constant

from .config import ServiceError
from .uploads import check_length

Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
ReviewID = Annotated[str, Field(pattern=r"^[a-f0-9]{24}$")]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]
Reason = Annotated[str, Field(min_length=1, max_length=4096)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Product(StrictModel):
    product_id: str
    name: str
    description: str | None = None
    product_name: str
    category: str
    sku: str
    barcode: str


class Products(StrictModel):
    products: Annotated[list[Product], Field(min_length=1, max_length=30_000)]


class ReasonBody(StrictModel):
    reason: Reason


class CatalogActivation(ReasonBody):
    expected_active_version: Fingerprint


class SupportRequest(ReasonBody):
    extraction_fingerprint: Fingerprint
    kind: Literal["missing_product", "missing_return", "receipt_layout", "receipt_supplier"]
    region_ids: Annotated[list[Annotated[int, Field(gt=0)]], Field(max_length=200)] = []


class Correction(StrictModel):
    source: Literal["corrected"]
    value: str | int | dict


class Selection(StrictModel):
    source: Literal["observed", "suggested"]


class Alternative(StrictModel):
    source: Literal["alternative"]
    index: Annotated[int, Field(ge=0)]


class Decision(ReasonBody):
    event_id: Identifier
    extraction_fingerprint: Fingerprint
    review_id: ReviewID
    expected_revision: Annotated[int, Field(ge=0, le=1_000_000_000)]
    action: Literal["ACCEPT", "CORRECT", "REJECT", "DEFER"]
    fields: Annotated[dict[str, Correction | Selection | Alternative], Field(max_length=24)] = {}
    learning: dict | None = None
    training: dict | None = None


class Decisions(StrictModel):
    decisions: Annotated[list[Decision], Field(min_length=1, max_length=100)]


class BuildKnowledge(ReasonBody):
    candidate_ids: Annotated[list[Fingerprint], Field(max_length=1000)] = []


class JobResponse(BaseModel):
    job_id: str
    receipt_id: str
    status: Literal["QUEUED", "PROCESSING", "COMPLETED", "FAILED", "CANCEL_REQUESTED", "CANCELLED"]
    stage: str
    status_url: str
    attempts: int
    created_at: str
    started_at: str | None
    completed_at: str | None
    catalog_version: str
    knowledge_version: str
    engine_version: str
    model_version: str
    source_sha256: str
    request_sha256: str
    error: dict | None
    result_url: str | None


class ErrorDetail(BaseModel):
    code: str
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class ExtractionSummary(BaseModel):
    existing: int
    new: int
    review: int
    unresolved: int
    unresolved_basis: Literal["purchase_and_return_ocr_groups"]


class ExtractionResponse(BaseModel):
    receipt_id: str
    job_id: str
    extraction_fingerprint: Fingerprint
    engine_version: Fingerprint
    catalog_version: Fingerprint
    knowledge_version: str
    model_version: Fingerprint
    extraction_outcome: Literal["EXTRACTED", "REVIEW_REQUIRED"]
    requires_owner_confirmation: Literal[True]
    inventory_import_eligible: Literal[False]
    registered_for_review: bool
    summary: ExtractionSummary
    extraction: Annotated[dict, Field(description="Receipt output with protected artifact links and string catalog IDs.")]


class ArtifactEntry(BaseModel):
    artifact_id: str
    kind: str
    size_bytes: int
    source_sha256: Fingerprint
    url: str


class ArtifactList(BaseModel):
    artifacts: list[ArtifactEntry]


class ReviewList(BaseModel):
    registered: bool
    extraction_fingerprint: Fingerprint
    requests: list[dict]


class ReviewedResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    receipt_id: str
    extraction_fingerprint: Fingerprint
    catalog_version: Fingerprint
    status: Literal["SUPERSEDED", "FULLY_REVIEWED", "INCOMPLETE"]
    inventory_import_eligible: Literal[False]
    inventory_write_authorized: Literal[False]
    items: list[dict]
    returns: list[dict]
    totals: dict
    unresolved_reviews: list[dict]


def bounded_body(model, dependency):
    async def read(request: Request, _actor=dependency):
        maximum = request.app.state.settings.max_json
        check_length(request, maximum)
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise ServiceError(415, "json_required")
        if request.headers.get("content-encoding", "identity").lower() != "identity":
            raise ServiceError(415, "content_encoding_unsupported")
        body = bytearray()
        try:
            with fail_after(20):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > maximum:
                        raise ServiceError(413, "body_too_large")
                    body.extend(chunk)
            data = json.loads(body, parse_constant=reject_constant)
            return model.model_validate(data)
        except TimeoutError as error:
            raise ServiceError(408, "request_body_timeout") from error
        except (ClientDisconnect, ValidationError, ValueError, RecursionError) as error:
            raise ServiceError(422, "invalid_json_contract") from error
    return read


def body_doc(model):
    return {"requestBody": {"required": True, "content": {
        "application/json": {"schema": {"$ref": "#/components/schemas/" + model.__name__}}}}}


def install_body_schemas(schema):
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    for model in (Products, CatalogActivation, SupportRequest, Decisions, ReasonBody, BuildKnowledge):
        definition = model.model_json_schema(ref_template="#/components/schemas/{model}")
        components.update(definition.pop("$defs", {}))
        components[model.__name__] = definition
    return schema
