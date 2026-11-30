# Phase 14 implementation report

Completed December 1, 2026.

## Outcome

The 3B Receipt Engine now exposes a local, owner-assisted FastAPI service. It accepts validated receipt images, persists jobs before recognition, runs OCR in a separate process, and serves protected extraction and review evidence. It keeps job completion, extraction outcome, owner review and inventory eligibility distinct. Inventory eligibility remains false for every API representation.

The API is ready for a constrained Phase 15 integration and local workflow testing. Genuine independent recognition accuracy and genuine adaptive learning effectiveness remain unmeasured. The original Phase 13 reserved results still show 12 of 31 expected purchases matched, 0 of 2 exact layout routes and 34 of 34 review requests linked to source evidence. Development and reserved runs used different inputs and recovery options.

## Architecture and lifecycle

- **HTTP and authorization.** FastAPI routes use scoped bearer credentials with constant-time comparison. The configuration maps each credential to a trusted actor and tenant. Receipt and evidence lookups are tenant-bound. Catalog and knowledge administrators have separate scopes. Public health and OpenAPI endpoints expose operational or contract data.
- **Upload and queue.** Multipart data streams into bounded scratch. The API checks actual format, decoded dimensions, file integrity and SHA-256. SQLite transactions handle deduplication, idempotency, catalog selection and enqueue. A server-generated receipt ID and job ID reference the original.
- **Worker.** One supervisor leases pending work and delegates each attempt to one spawned OCR child. Orientation and document models are initialized once per child, and line OCR is initialized on demand. The supervisor tracks actual phases, handles timeouts and cancellations, recovers expired work and fences publication by lease. The child recycles after 25 completed attempts to bound long-running memory growth.
- **Publication and evidence.** The engine writes extraction JSON atomically and validates the existing schema. The queue commits the terminal result and the authorized artifact index together. It preserves original bytes, OCR evidence and derived files. HTTP sends receipt-scoped artifact URLs and sanitized JSON. Quota rejection and expiry preserve published originals and the evidence referenced by reviews, knowledge and training.
- **Catalog and knowledge.** Immutable catalog snapshots live in the job database so activation and job selection share a transaction. Each job pins the selected catalog and its actual knowledge version. Phase 12 verifies the approved knowledge pin before processing and during publication. Imported catalogs use baseline knowledge to avoid applying rules approved against a different identity context.
- **Review.** HTTP adapters call the existing Phase 12 repository and projection. Revisions and event IDs protect transactional writes. Manual review can add purchases and returns even when OCR found zero rows or returned an unsupported layout. Completion requires explicit inspection of missed rows and returns after the other decisions. Package counts and price basis are verified before review completion. Returns stay separate.

A typical job moves through `QUEUED`, `PROCESSING` and `COMPLETED` or `FAILED`. Active cancellation goes through `CANCEL_REQUESTED`, followed by `CANCELLED`. Timeout and transient failure can requeue within the attempt budget. An expired or superseded lease cannot publish an extraction. A normally executed unsupported layout completes with `REVIEW_REQUIRED`.

## Endpoint inventory

All private paths below are under `/api/v1`. The full machine-readable contract is included in the repository. [OpenAPI specification](schemas/receipt_api_openapi.json)

| Area | Methods and paths |
| --- | --- |
| Health and information | `GET /health/live`, `GET /health/ready`, `GET /system/info`, `GET /openapi.json` |
| Recognition | `POST /receipts/analyze` |
| Jobs | `GET /jobs/{job_id}`, `GET /jobs/{job_id}/result`, `POST /jobs/{job_id}/cancel`, `POST /jobs/{job_id}/retry` |
| Receipts and evidence | `GET /receipts/{receipt_id}`, `GET /receipts/{receipt_id}/extraction`, `GET /receipts/{receipt_id}/artifacts`, `GET /receipts/{receipt_id}/artifacts/{artifact_id}` |
| Owner review | `POST /receipts/{receipt_id}/reviews/register`, `GET /receipts/{receipt_id}/reviews`, `GET /receipts/{receipt_id}/reviews/{review_id}`, `POST /receipts/{receipt_id}/reviews/supplemental`, `POST /receipts/{receipt_id}/reviews/decisions`, `GET /receipts/{receipt_id}/reviewed` |
| Catalog | `GET/POST /catalog/versions`, `GET /catalog/versions/{version}`, `POST /catalog/versions/{version}/activate` |
| Knowledge | `POST /knowledge/candidates/generate`, `GET /knowledge/candidates`, `GET /knowledge/candidates/{candidate_id}`, `POST /knowledge/candidates/{candidate_id}/{action}`, `GET/POST /knowledge/versions`, `GET /knowledge/versions/{version}`, `POST /knowledge/versions/{version}/{action}`, `GET /knowledge/active` |

## Verification executed

| Check | Result |
| --- | --- |
| Existing regression suite, before and after | 84 passed, including the Phase 12 and Phase 13 suites |
| API and spawned worker integration suite | 15 passed. Coverage includes authentication, tenant isolation, malformed uploads, idempotency, queue capacity, claim races, lease expiry, child-process exit and recovery, cancellation, retry fencing, evidence, catalog pins, manual completion, review revision conflicts, package rules and knowledge administration. |
| Existing domain fixtures | 10 passed. Attribute extraction, candidate ranking, domain correction, classification, quantity parsing, specification validation, supplier codes, advanced segmentation, contextual recognition and text segmentation. |
| Real CPU review-path verification | Both final HEIC extractions passed the public receipt schema and authorized evidence checks. Registration was idempotent and both reviewed projections remained incomplete without an owner decision. |
| HTTP dependencies and OpenAPI | `pip check` passed in the separate service environment. The generated schema contains 29 paths and 315 resolved local references. |

The service uses a separate environment with the existing Python 3.11.9, PaddleOCR, PaddlePaddle and Pydantic pins. The added HTTP pins were verified against package metadata and exercised in the API and CPU runs. [FastAPI](https://pypi.org/project/fastapi/0.165.0/) · [Starlette](https://pypi.org/project/starlette/1.10.0/) · [Uvicorn](https://pypi.org/project/uvicorn/0.55.0/) · [python-multipart](https://pypi.org/project/python-multipart/0.0.34/)

### Frozen baseline and CLI

The frozen manifest validated with the original source and environment before implementation. The Phase 14 source fingerprint changed when the image entry point gained optional model and stage inputs and owner-feedback interfaces gained service options. The existing CLI defaults continue to use the original path. The workspace retains copies of the five prior Python files and two prior feedback schemas under ignored `outputs/phase14/phase13_source_backup`.

The final checks revalidated the archived original source hashes, models, configuration and dependency set against the original manifest. Both original reserved predictions passed hash and output-schema checks. The six development predictions matched the pre-change outputs after excluding measured timings, and the aggregate and per-layout summaries matched the frozen reproduction. The final development results retained 41 of 46 purchases, 6 of 6 routes, 94.25% row F1 and 26 of 46 strict complete records. The Phase 13 manifest and predictions remain available at their original locations.

~~~powershell
& .\.venv-ocr\Scripts\python.exe src/evaluate_phase11.py --thermal-retry-dir outputs/phase11/recovered_crops --field-recovery-dir outputs/phase11_7/evaluation/field_evidence --output-dir outputs/phase14/baseline_final
& .\.venv-ocr\Scripts\python.exe -m receipt_api.verify_baseline
~~~

The standard Phase 13 verifier expects the original source hashes. To replay that experiment, use an isolated copy containing the original versions of the changed source and schema files and the original data and model configuration. The Phase 14 verification command checks the preserved original files in place. Evidence is under ignored `outputs/phase14/baseline_checks.json`.

## Local CPU benchmark

The loopback benchmark used Python 3.11.9 on Windows 10, an AMD processor with 6 physical cores and 12 logical threads, and 5.87 GiB of host memory. It used the existing CPU model configuration and a single worker. Each final run submitted two jobs concurrently and processed them serially. Model initialization occurred before readiness. Processing time below starts at job claim and ends at publication. Worker RSS is sampled in the OCR child. API RSS is sampled in the HTTP interpreter.

### Original HEIC inputs with both recovery options

Receipt_022 and receipt_011 were 12.19 megapixels each. The thermal image was 3024 × 4032 and 1.67 MB. The invoice was 4032 × 3024 and 1.67 MB. Both completed with `REVIEW_REQUIRED`. Deskew, description recovery and financial recovery were enabled with baseline knowledge and automatic supplier identification.

| Measurement | First job, thermal | Warm job, invoice |
| --- | ---: | ---: |
| Client upload and acceptance | 1.058 s | 1.070 s |
| Server upload and validation | 857 ms | 873 ms |
| Enqueue | 9.3 ms | 37.4 ms |
| Queue wait | 0.16 s | 61.41 s |
| Processing and publication | 61.26 s | 109.04 s |
| Job status retrieval | 8.36 ms | 5.49 ms |
| Result retrieval | 79.06 ms | 108.62 ms |
| Sampled peak OCR child RSS | 643.02 MiB | 463.75 MiB |
| Indexed artifacts, including original | 32.92 MiB | 30.94 MiB |

The API started in 2.04 s. Worker startup to ready took 10.38 s, including 4.41 s in the orientation and document OCR constructors. The second job reused those models and the line recognizer. The API's sampled peak RSS was 179.62 MiB, including concurrent upload validation. The different receipt layouts exercised different recovery workloads.

### Identical decoded pixels with recovery disabled

Two JPEG encodings from the development thermal receipt held the same decoded pixels and differed in metadata bytes. This allowed two independent jobs through byte-level deduplication. Deskew was enabled and both recovery options were disabled. The warm job reused the models. The comparison shows the initialization cost separately from OCR and publication.

| Measurement | First job | Warm job |
| --- | ---: | ---: |
| Client upload and acceptance | 0.261 s | 0.270 s |
| Server upload and validation | 135 ms | 142 ms |
| Enqueue | 12.1 ms | 19.6 ms |
| Queue wait | 0.23 s | 42.41 s |
| Processing and publication | 42.19 s | 40.54 s |
| Job status retrieval | 6.22 ms | 10.94 ms |
| Result retrieval | 38.54 ms | 29.95 ms |
| Sampled peak OCR child RSS | 689.50 MiB | 666.58 MiB |
| Indexed artifacts, including original | 32.96 MiB | 32.96 MiB |

Both images were 3024 × 4032 and 3.28 MB. The API started in 2.05 s, the worker became ready in 8.55 s, and model initialization accounted for 4.12 s. The API's sampled peak RSS was 117.99 MiB. These short local runs support bounded development use. Remote deployment and population-level latency require separate measurements. Raw measurements and private evidence are in ignored `outputs/phase14/cpu_heic_final` and `outputs/phase14/cpu_same_pixels`.

## Implementation inventory

| Files | Purpose |
| --- | --- |
| `receipt_api/app.py`, `contracts.py`, `config.py`, `events.py` | Routes, contract, authorization, configuration and structured events |
| `receipt_api/uploads.py`, `store.py`, `artifacts.py`, `catalog.py` | Streaming validation, durable queue, evidence and catalog persistence |
| `receipt_api/worker.py`, `engine.py`, `feedback.py` | Worker, engine adapter, owner review and knowledge integration |
| `src/receipt_image.py`, `src/owner_feedback/{contracts,reviews,projection,knowledge}.py` | Reusable interfaces for model reuse, typed supplemental review and scoped administrative audit |
| `schemas/{feedback_event_schema,registered_review_schema}.json` | Supplemental review kinds and typed feedback events |
| `tests_api/test_phase14.py`, `receipt_api/{smoke,benchmark,verify_baseline}.py` | Integration tests, smoke requests, CPU benchmark and baseline verification |
| `requirements-api.txt`, `.env.phase14.example`, `.gitignore` | Isolated dependency pins, operator settings and private-file exclusions |
| `README.md`, `PHASE_14_API.md`, `PHASE_14_PROGRESS.md`, `PHASE_14_REPORT.md`, `schemas/receipt_api_openapi.json` | Documentation, configuration examples, progress and API specification |

## Security assumptions and Phase 15 readiness

The deployment boundary is local loopback with a trusted operator, protected model and configuration files, and filesystem access controls on the private root. Service credentials represent trusted backend actors. Cross-tenant receipt and artifact IDs remain private. Catalog and knowledge administration are global within an instance. Duplicate source admission uses exact bytes, so different photographs or encodings of the same paper receipt still need application-level duplicate handling. The imported catalog supports canonical numeric-string IDs for compatibility with the engine.

SQLite and its artifact index support one local worker. The operator must provision backup and retention space because immutable evidence is retained. Remote deployment requires HTTPS, ingress controls, managed credential lifecycle, production monitoring and load measurements. Express will own end-user authentication, authorization mapping, inventory business rules and transactions. The next evaluation requires independent examples and genuine owner decisions before broader automation claims. [Local API guide](PHASE_14_API.md)
