"""Service adapter for the existing CPU pipeline and immutable engine provenance."""
import json
import os
from time import perf_counter

from owner_feedback.contracts import validate_schema
from owner_feedback.knowledge import load_version
from owner_feedback.repository import FeedbackError, Repository, digest
from phase13_eval.freeze import MODEL_FILES, MODEL_NAMES, source_inventory
from phase13_eval.runner import Measurements
from receipt_io import file_digest, write_json

from . import ROOT
from .catalog import context
from .store import Store


class InvalidResult(Exception):
    pass


def provenance(settings):
    from phase13_eval.freeze import cache_directory
    base = settings.model_cache / "official_models" if settings.model_cache else cache_directory()
    models = {}
    for name in MODEL_NAMES:
        paths = [base / name / item for item in MODEL_FILES]
        if not all(path.is_file() for path in paths):
            return digest(source_inventory()), None
        models[name] = {path.name: file_digest(path) for path in paths}
    configuration = {path.relative_to(ROOT).as_posix(): file_digest(path) for path in
                     sorted((ROOT / "knowledge").rglob("*")) if path.is_file()}
    return digest([source_inventory(), configuration]), digest(models)


class Recognition:
    def __init__(self, settings, guard):
        self.settings = settings
        self.store = Store(settings)
        self.repository = Repository(settings.feedback)
        self.guard = guard
        self.line = None
        os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
        if settings.model_cache is not None:
            os.environ["PADDLE_PDX_CACHE_HOME"] = str(settings.model_cache)
        from receipt_image import initialize_classifier, initialize_ocr
        started = perf_counter()
        self.models = initialize_classifier(), initialize_ocr()
        self.init_seconds = round(perf_counter() - started, 6)

    def line_recognizer(self):
        if self.line is None:
            from description_retry import initialize_line_recognizer
            self.line = initialize_line_recognizer()
        return self.line

    def run(self, job, workspace, on_stage):
        from receipt_image import recognize_image
        from receipt_pipeline import process_ocr
        from description_retry import retry_products
        from field_recovery import crop_evidence_runner

        with Measurements() as measured:
            source = self.store.path(job["source"])
            if file_digest(source) != job["image_sha"]:
                raise InvalidResult("source_integrity_error")
            options = json.loads(job["options"])
            on_stage("loading_pinned_context")
            with self.store.tx() as db:
                products = self.store.products(db, job["catalog_version"])
            prepared = measured.wrap("prepare_catalog", context)(products)
            try:
                knowledge = (load_version(self.repository, self.guard, job["knowledge_version"])
                             if job["knowledge_version"] != "BASELINE" else None)
            except FeedbackError as error:
                raise InvalidResult("pinned_knowledge_unavailable") from error
            on_stage("preprocessing")
            data, ocr, document_model = measured.wrap("image_recognition", recognize_image)(
                source, job["receipt_id"], workspace / "image_work", options["deskew"],
                models=self.models, on_stage=on_stage)

            def retry(extraction):
                on_stage("description_recovery")
                report = measured.wrap("description_recovery", retry_products)(
                    document_model, extraction, data, ocr, workspace / "description_recovery", self.line_recognizer())
                write_json(workspace / "description_recovery" / "report.json", report)
                on_stage("extraction")
                return report

            def recover(requests):
                on_stage("financial_recovery")
                runner = crop_evidence_runner(data, ocr, workspace / "field_recovery", self.line_recognizer())
                report = measured.wrap("financial_recovery", runner)(requests)
                write_json(workspace / "field_recovery" / "report.json", report)
                on_stage("extraction")
                return report

            on_stage("extraction")
            result = measured.wrap("extraction", process_ocr)(
                data, ocr, prepared, options["supplier_profile"],
                retry_runner=retry if options["description_recovery"] else None,
                field_runner=recover if options["financial_recovery"] else None, learned_knowledge=knowledge)
            on_stage("schema_validation")
            try:
                validate_schema("receipt_output_schema.json", result)
            except FeedbackError as error:
                raise InvalidResult("invalid_extraction_schema") from error
            write_json(workspace / "extraction.json", result)
        return measured.report()
