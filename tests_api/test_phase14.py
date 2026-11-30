"""Local HTTP, queue and isolated feedback integration tests for Phase 14."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from receipt_api import artifacts, catalog
from receipt_api.app import create_app
from receipt_api.config import Credential, Settings
from receipt_api.engine import InvalidResult
from receipt_api.store import Store
from receipt_api.worker import Worker

from owner_feedback.contracts import validate_schema
from receipt_io import file_digest, write_json
from receipt_pipeline import process_ocr


ENGINE, MODEL = "e" * 64, "a" * 64
OWNER = Credential("fixture-owner", "fixture", frozenset({"recognition", "review"}), b"x" * 43)
OTHER = Credential("fixture-other", "other", frozenset({"recognition", "review"}), b"y" * 43)
ADMIN = Credential("fixture-admin", "admins", frozenset({"catalog_admin", "knowledge_admin"}), b"z" * 43)


def headers(actor=OWNER):
    return {"Authorization": "Bearer " + actor.token.decode()}


def image_bytes(color="white", fmt="PNG", size=(32, 32)):
    output = BytesIO()
    Image.new("RGB", size, color).save(output, format=fmt)
    return output.getvalue()


class MockRecognition:
    init_seconds = .01

    def __init__(self, settings, guard):
        self.store = Store(settings)

    def run(self, job, workspace, on_stage):
        source = self.store.path(job["source"])
        data = {
            "receipt_id": job["receipt_id"], "image_path": str(source),
            "image_provenance": {"original_path": str(source), "original_sha256": job["image_sha"],
                                 "ocr_image_sha256": job["image_sha"]},
            "regions": [{"region_id": 1, "text": "UNREADABLE", "confidence": .80, "bounding_box": [1, 1, 10, 8]}],
        }
        on_stage("mock_evidence")
        ocr = workspace / "ocr.json"
        write_json(ocr, data)
        with self.store.tx() as db:
            selected = self.store.products(db, job["catalog_version"])
        extraction = process_ocr(data, ocr, catalog.context(selected))
        write_json(workspace / "extraction.json", extraction)
        return {"wall_seconds": .02}


class InterruptedRecognition(MockRecognition):
    def run(self, job, workspace, on_stage):
        if job["attempt"] == 1:
            os._exit(77)
        return super().run(job, workspace, on_stage)


class ApiTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.settings = Settings(root, root / "jobs.sqlite3", root / "feedback.sqlite3",
                                 (OWNER, OTHER, ADMIN), max_upload=4096, max_pixels=50_000,
                                 max_dimension=1000, queue_size=3, quota=15*1024**2, attempt_bytes=1024**2)
        self.enterContext(patch("receipt_api.app.provenance", return_value=(ENGINE, MODEL)))
        self.app = create_app(self.settings)
        self.client = self.enterContext(TestClient(self.app))
        self.store = Store(self.settings)
        self.store.initialize()
        self.worker = Worker(self.settings, adapter=MockRecognition)
        self.worker.model_init = .01
        self.store.worker_heartbeat(self.worker.owner, "ready", 0)

    def post_image(self, data=None, *, key=None, actor=OWNER, options=None, expected=None):
        request_headers = headers(actor) | ({"Idempotency-Key": key} if key else {})
        form = {"options": json.dumps(options)} if options is not None else {}
        if expected:
            form["expected_catalog_version"] = expected
        return self.client.post("/api/v1/receipts/analyze", headers=request_headers,
                                files={"file": ("../../path.jpg", data if data is not None else image_bytes(), "image/jpeg")},
                                data=form)

    def claim(self):
        return self.store.claim(self.worker.owner)

    def complete(self, job=None):
        job = job or self.claim()
        work = self.store.path("attempts/" + job["owner"])
        work.mkdir()
        metrics = MockRecognition(self.settings, None).run(job, work, lambda *_: None)
        self.worker.finish(job, work, metrics, None, False, False)
        return job, work

    def test_liveness_readiness_auth_and_openapi(self):
        self.assertEqual(self.client.get("/health/live").status_code, 200)
        self.assertEqual(self.client.get("/health/ready").status_code, 200)
        missing = self.client.get("/api/v1/system/info")
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(missing.json()["error"]["request_id"], missing.headers["x-request-id"])
        self.assertEqual(self.client.get("/api/v1/system/info", headers=headers(ADMIN)).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/knowledge/active", headers=headers()).status_code, 403)
        spec = self.client.get("/api/v1/openapi.json").json()
        self.assertIn("HTTPBearer", spec["components"]["securitySchemes"])
        self.assertIn("Decisions", spec["components"]["schemas"])
        with self.store.tx(True) as db:
            db.execute("DELETE FROM worker")
        self.assertEqual(self.client.get("/health/ready").status_code, 503)

    def test_upload_actual_format_and_idempotency(self):
        accepted = self.post_image(key="request-1")
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual(accepted.headers["location"], accepted.json()["status_url"])
        job = accepted.json()
        receipt = "/api/v1/receipts/" + job["receipt_id"]
        meta = self.client.get(receipt, headers=headers()).json()
        self.assertEqual(meta["source"]["format"], "PNG")
        for key in ("request-1", "request-2", None):
            self.assertEqual(self.post_image(key=key).json()["job_id"], job["job_id"])
        self.assertEqual(self.post_image(image_bytes("red"), key="request-1").status_code, 409)
        self.assertEqual(self.post_image(options={"deskew": False}).status_code, 409)
        self.assertEqual(self.post_image(actor=OTHER).status_code, 409)
        self.assertEqual(self.client.get(job["status_url"], headers=headers(OTHER)).status_code, 404)
        self.assertEqual(self.client.get(job["status_url"] + "/result", headers=headers()).status_code, 409)
        self.assertEqual(list(self.store.path("incoming").iterdir()), [])

    def test_invalid_and_large_images_and_multipart(self):
        cases = [(b"PDF", 415), (b"abcdefgh" * 600, 413), (image_bytes(size=(251, 251)), 413),
                 (image_bytes(fmt="JPEG")[:-20], 422), (image_bytes()[:-20], 422),
                 (image_bytes(fmt="GIF"), 415), (b"", 422)]
        for data, expected in cases:
            with self.subTest(expected=expected, prefix=data[:8]):
                result = self.post_image(data)
                self.assertEqual(result.status_code, expected, result.text)
        raw = self.client.post("/api/v1/receipts/analyze", headers=headers() | {
            "Content-Type": "multipart/form-data; boundary=bad",
        }, content=b'--bad\r\nContent-Disposition: form-data; name="file"; filename="test"\r\n\r\nabc')
        self.assertEqual(raw.status_code, 422)
        for invalid in ({"deskew": 1}, {"supplier_profile": "unknown"}, {"model_path": "C:\\a\\b"}):
            self.assertEqual(self.post_image(options=invalid).status_code, 422)
        self.assertEqual(list(self.store.path("incoming").iterdir()), [])

    def test_concurrent_deduplication_capacity_and_atomic_claim(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda i: self.post_image(key=f"key-{i}"), range(4)))
        self.assertTrue(all(r.status_code == 202 for r in replies), [r.text for r in replies])
        self.assertEqual(len({r.json()["job_id"] for r in replies}), 1)
        for color in ("red", "blue"):
            self.assertEqual(self.post_image(image_bytes(color)).status_code, 202)
        rejected = self.post_image(image_bytes("green"))
        self.assertEqual(rejected.status_code, 429)
        self.assertTrue(rejected.headers["retry-after"])
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = list(pool.map(lambda _: self.claim(), range(4)))
        self.assertEqual(sum(job is not None for job in jobs), 1)
        self.assertFalse(self.store.worker_heartbeat("competing-worker", "ready", 0))

    def test_recovery_stale_fence_and_bounded_retry(self):
        response = self.post_image().json()
        first = self.claim()
        with self.store.tx(True) as db:
            db.execute("UPDATE jobs SET lease_until=?", (time()-1,))
        second = self.claim()
        self.assertEqual(second["attempt"], 2)
        self.assertNotEqual(first["owner"], second["owner"])
        self.assertIsNone(self.store.finish(first, result="fake"))
        self.assertEqual(self.store.finish(second, error="runtime", retryable=True), "FAILED")
        path = response["status_url"]
        self.assertEqual(self.client.post(path + "/retry", headers=headers()).status_code, 202)
        third = self.claim()
        self.assertEqual(third["attempt"], 3)
        self.assertEqual(self.store.finish(third, error="runtime", retryable=True, automatic=True), "FAILED")
        self.assertEqual(self.client.post(path + "/retry", headers=headers()).status_code, 409)
        self.assertEqual(self.client.get(path, headers=headers()).json()["status"], "FAILED")
        restarted = Store(self.settings)
        with restarted.tx() as db:
            self.assertEqual(restarted.get(db, OWNER.tenant, job_id=third["job_id"])["attempt"], 3)

    def test_cancel_queued_and_discard_active_result(self):
        queued = self.post_image().json()
        cancelled = self.client.post(queued["status_url"] + "/cancel", headers=headers()).json()
        self.assertEqual(cancelled["status"], "CANCELLED")
        active = self.post_image(image_bytes("red")).json()
        job = self.claim()
        pending = self.client.post(active["status_url"] + "/cancel", headers=headers()).json()
        self.assertEqual(pending["status"], "CANCEL_REQUESTED")
        self.assertEqual(self.store.finish(job, result="late"), "CANCELLED")
        self.assertEqual(self.client.get(active["status_url"] + "/result", headers=headers()).status_code, 409)

    def test_invalid_extraction_permanent_and_diagnostic(self):
        uploaded = self.post_image().json()
        job = self.claim()
        work = self.store.path("attempts/" + job["owner"])
        work.mkdir()
        write_json(work / "extraction.json", {"secret_path": str(work)})
        self.worker.finish(job, work, {"wall_seconds": .1}, None, False, False)
        state = self.client.get(uploaded["status_url"], headers=headers()).json()
        self.assertEqual(state["error"], {"code": "invalid_extraction_schema", "retryable": False})
        receipt = "/api/v1/receipts/" + job["receipt_id"]
        entries = self.client.get(receipt + "/artifacts", headers=headers()).json()["artifacts"]
        diagnostic = next(item for item in entries if item["kind"] == "diagnostic")
        answer = self.client.get(diagnostic["url"], headers=headers())
        self.assertEqual(answer.json()["code"], "invalid_extraction_schema")
        self.assertNotIn(str(work), answer.text)

    def test_unsupported_immutable_evidence_and_isolation(self):
        uploaded = self.post_image().json()
        job, workspace = self.complete()
        result = self.client.get(uploaded["status_url"] + "/result", headers=headers())
        self.assertEqual(result.status_code, 200, result.text)
        payload = result.json()
        self.assertEqual(payload["extraction_outcome"], "REVIEW_REQUIRED")
        self.assertEqual(payload["extraction"]["layout"], "unsupported")
        self.assertIsNone(payload["extraction"]["purchase_totals"])
        self.assertIsNone(payload["extraction"]["return_totals"])
        self.assertGreater(payload["summary"]["unresolved"], 0)
        self.assertFalse(payload["inventory_import_eligible"])
        validate_schema("receipt_output_schema.json", payload["extraction"])
        receipt = "/api/v1/receipts/" + job["receipt_id"]
        entries = self.client.get(receipt + "/artifacts", headers=headers()).json()["artifacts"]
        original = next(item for item in entries if item["kind"] == "original")
        self.assertEqual(self.client.get(original["url"], headers=headers()).content, image_bytes())
        self.assertEqual(self.client.get(original["url"], headers=headers(OTHER)).status_code, 404)
        self.assertEqual(self.client.get(original["url"]).status_code, 401)
        other = self.post_image(image_bytes("red")).json()
        cross = original["url"].replace(job["receipt_id"], other["receipt_id"])
        self.assertEqual(self.client.get(cross, headers=headers()).status_code, 404)
        self.assertEqual(self.client.get(receipt + "/artifacts/%2e%2e%2fjobs.sqlite3", headers=headers()).status_code, 404)
        self.assertNotIn(str(workspace), result.text)
        with self.assertRaises(ValueError):
            self.store.path("../outside")

    def test_catalog_validation_activation_and_pin(self):
        row = {"product_id": "90001", "name": "Fixture bolt", "product_name": "BOLT 10MM",
               "category": "part", "sku": "unique-sku", "barcode": "fixture-id"}
        url = "/api/v1/catalog/versions"
        posted = self.post_image().json()
        self.assertEqual(self.client.post(url, headers=headers(), json={"products": [row]}).status_code, 403)
        for products in ([row, row | {"product_id": "90002"}], [row | {"product_id": 3}], [row, row]):
            self.assertEqual(self.client.post(url, headers=headers(ADMIN), json={"products": products}).status_code, 422)
        imported = self.client.post(url, headers=headers(ADMIN), json={"products": [row]})
        self.assertEqual(imported.status_code, 201, imported.text)
        ver = imported.json()["version"]
        activate = url + "/" + ver + "/activate"
        self.assertEqual(self.client.post(activate, headers=headers(ADMIN), json={
            "reason": "fixture", "expected_active_version": "0"*64}).status_code, 409)
        self.assertEqual(self.client.post(activate, headers=headers(ADMIN), json={
            "reason": "fixture", "expected_active_version": self.store.baseline}).status_code, 200)
        self.assertEqual(self.client.get(url + "/" + ver, headers=headers(ADMIN)).json()["products"][0]["product_id"], "90001")
        self.assertEqual(self.post_image(image_bytes("red"), expected=self.store.baseline).status_code, 409)
        self.assertEqual(self.post_image(image_bytes("blue")).json()["catalog_version"], ver)
        self.assertEqual(self.claim()["catalog_version"], posted["catalog_version"])

    def test_manual_completion_revisions_returns_and_package_safeguard(self):
        self.post_image()
        job, workspace = self.complete()
        receipt = "/api/v1/receipts/" + job["receipt_id"]
        review_url = receipt + "/reviews"
        register = review_url + "/register"
        first = self.client.post(register, headers=headers())
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(first.json()["created"])
        self.assertFalse(self.client.post(register, headers=headers()).json()["created"])
        fp = first.json()["extraction_fingerprint"]
        before = file_digest(workspace / "extraction.json")

        def add(kind):
            response = self.client.post(review_url + "/supplemental", headers=headers(), json={
                "extraction_fingerprint": fp, "kind": kind, "reason": "Test fixture supplemental entry",
            })
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["review_id"]

        def decide(review_id, event, fields=None, action="CORRECT", revision=0, **extras):
            return self.client.post(review_url + "/decisions", headers=headers(), json={"decisions": [{
                "event_id": event, "review_id": review_id, "extraction_fingerprint": fp,
                "expected_revision": revision, "action": action, "reason": "Isolated integration fixture",
                "fields": {k: {"source": "corrected", "value": v} for k, v in (fields or {}).items()},
                **extras,
            }]})

        kinds = {e["kind"]: e["review_id"] for e in self.client.get(review_url, headers=headers()).json()["requests"]}
        self.assertEqual(decide(kinds["unresolved_row"], "exclude-1", action="REJECT").status_code, 200)
        layout = add("receipt_layout")
        self.assertEqual(decide(layout, "layout-1", {"layout": "unsupported"}, reviewer="spoof").status_code, 422)
        confirmed = decide(layout, "layout-1", {"layout": "unsupported"})
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()["events"][0]["reviewer"], OWNER.actor)
        self.assertEqual(decide(layout, "layout-1", {"layout": "unsupported"}).status_code, 200)
        self.assertEqual(decide(layout, "layout-stale", {"layout": "unsupported"}).status_code, 409)
        purchase, returned = add("missing_product"), add("missing_return")
        stock = {"transaction_type": "purchase", "description": "Fixture bolt", "quantity": 2, "unit": "BOX",
                 "unit_cost": "1.10", "line_total": "2.20"}
        self.assertEqual(decide(purchase, "purchase-1", {"record": stock}).status_code, 200)
        self.assertEqual(decide(returned, "return-1", {"record": stock | {
            "transaction_type": "return", "quantity": 1, "unit": "PC", "line_total": "1.10"}}).status_code, 200)
        inspection = {"inspection_complete": {"missed_rows_inspected": True, "return_sections_inspected": True}}
        self.assertEqual(decide(kinds["receipt_completeness"], "complete-1", inspection).status_code, 200)
        projected = self.client.get(receipt + "/reviewed", headers=headers()).json()
        self.assertEqual(projected["status"], "INCOMPLETE")
        self.assertIsNone(projected["items"][0]["inventory_stock_quantity"])
        fixed = stock | {"cost_basis": "per_purchase_unit", "units_per_package": 10,
                         "stock_quantity": 20, "package_quantity": 2}
        self.assertEqual(decide(purchase, "purchase-2", {"record": fixed}, revision=1).status_code, 200)
        self.assertEqual(self.client.get(receipt + "/reviewed", headers=headers()).json()["status"], "INCOMPLETE")
        self.assertEqual(decide(kinds["receipt_completeness"], "complete-2", inspection, revision=1).status_code, 200)
        projected = self.client.get(receipt + "/reviewed", headers=headers()).json()
        self.assertEqual(projected["status"], "FULLY_REVIEWED", projected)
        self.assertEqual(projected["totals"]["calculated_net_total"], "1.10")
        self.assertIsNone(projected["returns"][0]["inventory_stock_quantity"])
        self.assertFalse(projected["inventory_write_authorized"])
        self.assertFalse(projected["inventory_import_eligible"])
        self.assertEqual(file_digest(workspace / "extraction.json"), before)

    def test_knowledge_admin_and_pin_invalidation(self):
        prefix = "/api/v1/knowledge"
        self.assertEqual(self.client.get(prefix + "/active", headers=headers(ADMIN)).json()["version_id"], "BASELINE")
        self.assertEqual(self.client.post(prefix + "/candidates/generate", headers=headers(ADMIN),
                                          json={"reason": "test"}).json(), {"candidates": []})
        self.assertEqual(self.client.post(prefix + "/versions", headers=headers(ADMIN),
                                          json={"reason": "test"}).status_code, 409)
        self.assertEqual(self.client.post(prefix + "/versions/BASELINE/activate", headers=headers(), json={
            "reason": "unauthorized"}).status_code, 403)
        for verb in ("activate", "rollback"):
            response = self.client.post(prefix + "/versions/BASELINE/" + verb, headers=headers(ADMIN),
                                        json={"reason": "isolated fixture"})
            self.assertEqual(response.status_code, 200, response.text)
        self.post_image()
        job = self.claim()
        self.assertEqual(job["knowledge_version"], "BASELINE")
        _, work = self.complete(job | {"knowledge_version": "b" * 64})
        with self.store.tx() as db:
            row = self.store.get(db, OWNER.tenant, job_id=job["job_id"])
        self.assertEqual(row["error"], "pinned_knowledge_unavailable")
        self.assertTrue((work / "ocr.json").is_file())

    def test_cleanup_only_unreferenced_and_aged(self):
        self.post_image()
        job, work = self.complete()
        old = time() - timedelta(days=10).total_seconds()
        original = self.store.path(job["source"])
        orphan = self.store.path("incoming/upload-fixture0")
        orphan.write_bytes(b"discard")
        for path in (original, work, orphan):
            os.utime(path, (old, old))
        self.assertEqual(artifacts.cleanup(self.store), 1)
        self.assertTrue(original.is_file())
        self.assertTrue((work / "extraction.json").is_file())
        self.assertFalse(orphan.exists())

    def test_spawned_worker_reuses_adapter(self):
        self.assertTrue(self.worker.start_child())
        self.addCleanup(self.worker.close_child)
        self.post_image()
        self.post_image(image_bytes("blue"))
        for expected_reuse in (False, True):
            job = self.claim()
            self.worker.run_job(job, ENGINE, MODEL)
            with self.store.tx() as db:
                row = self.store.get(db, OWNER.tenant, job_id=job["job_id"])
            self.assertEqual(row["state"], "COMPLETED")
            self.assertEqual(json.loads(row["metrics"])["model_reused"], expected_reuse)

    def test_real_child_exit_recovers_and_reprocesses(self):
        self.worker.adapter = InterruptedRecognition
        self.assertTrue(self.worker.start_child())
        self.addCleanup(self.worker.close_child)
        uploaded = self.post_image().json()
        first = self.claim()
        self.worker.run_job(first, ENGINE, MODEL)
        self.assertEqual(self.client.get(uploaded["status_url"], headers=headers()).json()["status"], "QUEUED")
        self.assertTrue(self.store.path(first["source"]).is_file())
        self.assertTrue(self.worker.start_child())
        second = self.claim()
        self.assertEqual(second["attempt"], 2)
        self.assertNotEqual(second["owner"], first["owner"])
        self.worker.run_job(second, ENGINE, MODEL)
        self.assertEqual(self.client.get(uploaded["status_url"], headers=headers()).json()["status"], "COMPLETED")

    def test_environment_rejects_unsafe_or_incompatible_settings(self):
        cases = ({"HOST": "0.0.0.0"}, {"WORKERS": "2"}, {"CREDENTIALS": "[]"}, {"ORIGINS": "*"},
                 {"DEFAULT_OPTIONS": '{"deskew": "yes"}'})
        original = {key: value for key, value in os.environ.items() if not key.startswith("RECEIPT_API_")}
        original["RECEIPT_API_CREDENTIALS"] = json.dumps([{
            "actor": OWNER.actor, "tenant": OWNER.tenant, "scopes": list(OWNER.scopes),
            "token": OWNER.token.decode(),
        }])
        for failure in cases:
            with patch.dict(os.environ, original | {"RECEIPT_API_" + key: value for key, value in failure.items()},
                            clear=True):
                with self.assertRaises(ValueError):
                    Settings.from_env()
