# Phase 14 local API guide

The receipt service accepts private receipt images, runs recognition on one CPU worker, and exposes the extraction and its evidence for owner review. Express will own future inventory validation and writes. The API always returns `inventory_import_eligible: false`, including for a fully reviewed receipt.

## Install and start

From the repository root, use the separate Python 3.11 environment for the service. Keep the existing OCR environment for frozen Phase 13 verification.

~~~powershell
py -3.11 -m venv .venv-api
$receiptApiPython = '.\.venv-api\Scripts\python.exe'
& $receiptApiPython -m pip install -r requirements-api.txt
& $receiptApiPython -m pip check
~~~

For an offline rebuild in this workspace, the base interpreter is `outputs/phase11_7/python311/python.exe`. Install with `--no-index --find-links outputs/phase11_7/wheelhouse --find-links outputs/phase14/wheelhouse`. Retain any local base interpreter associated with a virtual environment.

The worker uses the cached PP-OCRv5 Mobile detection and recognition models and the PP-LCNet document orientation model. Set `RECEIPT_API_MODEL_CACHE` to the directory containing `official_models` if you moved the cache. The default is the configured PaddleX cache or the user's `.paddlex` directory. The service checks the required files and their fingerprints. See the existing OCR setup in the README to provision the cache and keep the same engine configuration while a service instance is running. [README](README.md)

In the API terminal, generate credentials or supply regular service credentials through your operator environment. The demonstration creates a recognition and review token and a separate admin token. Save credentials in your local secret store if they must survive a terminal restart.

~~~powershell
$credentials = @'
import json, secrets
print(json.dumps([
    {"actor":"local-owner","tenant":"local","scopes":["recognition","review"],"token":secrets.token_urlsafe(32)},
    {"actor":"local-admin","tenant":"local","scopes":["catalog_admin","knowledge_admin"],"token":secrets.token_urlsafe(32)}
]))
'@ | & $receiptApiPython -
$env:RECEIPT_API_CREDENTIALS = $credentials
$env:RECEIPT_API_SMOKE_TOKEN = ($credentials | ConvertFrom-Json)[0].token
& $receiptApiPython -m receipt_api.app
~~~

In a second terminal, start the worker. In both terminals, use the same storage, database and model cache environment overrides. Only the API terminal needs credentials. Application startup initializes and checks the job database and Phase 12 feedback database. Both processes are stopped with Ctrl+C.

~~~powershell
& .\.venv-api\Scripts\python.exe -m receipt_api.worker
~~~

`GET /health/live` checks the HTTP process. `GET /health/ready` checks both databases, available storage, the worker lease, warmed models and queue capacity. It returns 503 until the worker is ready or when capacity is exhausted. An admitted job can remain queued during a worker restart. Both paths are public and return operational status only. [OpenAPI specification](schemas/receipt_api_openapi.json)

The API binds to loopback by default. It requires an explicitly permitted loopback IP literal when the host is configured. The settings example lists request, image, queue, runtime, retry, storage and logging controls. Supply environment variables through the shell or your service manager. [Example configuration](.env.phase14.example)

## Recognize an image

Use a third shell, or an equivalent client, with the recognition token from the API terminal set as `RECEIPT_API_SMOKE_TOKEN`. The smoke command uploads, polls, retrieves the extraction and checks artifact listing. Add `--register` if the same token has `review` scope and the extraction should enter the review workflow.

~~~powershell
& .\.venv-api\Scripts\python.exe -m receipt_api.smoke '.\path\receipt.heic' --register
~~~

For individual calls, use the following PowerShell pattern.

~~~powershell
$base = 'http://127.0.0.1:8765'
$headers = @{ Authorization = "Bearer $env:RECEIPT_API_SMOKE_TOKEN" }
curl.exe -sS -H "Authorization: $($headers.Authorization)" -H "Idempotency-Key: parts-123" -F "file=@C:\path\receipt.jpg" "$base/api/v1/receipts/analyze"
$jobPath = '/api/v1/jobs/<job_id>'
$job = Invoke-RestMethod -Headers $headers -Uri "$base$jobPath"
# Repeat the status call until the job reaches a terminal state.
if ($job.status -eq 'COMPLETED') {
    $result = Invoke-RestMethod -Headers $headers -Uri "$base$($job.result_url)"
}
~~~

The analyze request takes one multipart `file` part and optional text parts `options` and `expected_catalog_version`. Supply options as a JSON object with boolean `deskew`, `description_recovery`, `financial_recovery` and an optional configured `supplier_profile`. An explicit supplier profile should reflect verified supplier information. The server recognizes JPEG, PNG and single-image HEIC by their decoded format. The response gives an HTTP 202, job and receipt IDs, and a relative status resource in `Location`. Replay with the same tenant, image bytes and options returns the same job. Reusing a key for a different request or reusing identical bytes in a conflicting context returns 409. A supplied expected catalog version must match the active catalog for newly admitted jobs.

`QUEUED` and `PROCESSING` are technical states. `COMPLETED` means a schema-valid extraction was published. `REVIEW_REQUIRED` includes unsupported layouts and zero automatic rows. `EXTRACTED` still requires owner confirmation. `summary.existing`, `summary.new` and `summary.review` count proposed purchase records by classification. `summary.unresolved` counts OCR groups across purchases and returns. Unresolved groups may correspond to zero or multiple products. Purchase and return records are separate. Money fields are decimal strings and unknown amounts stay null. Catalog identifiers are strings.

Cancelling a queued job makes it terminal immediately. An active job enters `CANCEL_REQUESTED` until the supervisor observes it and discards any late result. Native OCR may run until the supervisor terminates the child. Expired attempts can be reclaimed. Transient failures and execution timeouts are retried within the configured budget. For other eligible failures, `POST /api/v1/jobs/{job_id}/retry` requeues the same job and retains its versions. `FAILED` and `CANCELLED` are terminal until an eligible retry is requested.

## Review and export

Authorized recognition and review clients can read a receipt and its published evidence within their tenant. The original image, OCR and derived files are listed through `GET /api/v1/receipts/{receipt_id}/artifacts`. Use the returned artifact URLs and authorization header. Binary downloads are attachments. JSON artifacts return a sanitized representation, so the listed SHA-256 refers to the stored source bytes. JSON evidence links resolve only within the same receipt.

Register the completed extraction, then read the requests. Repeating registration is safe and repairs a missing completeness request after an interruption. The initial extraction remains immutable.

~~~powershell
$receipt = "$base/api/v1/receipts/$($job.receipt_id)"
$registration = Invoke-RestMethod -Method Post -Headers $headers -Uri "$receipt/reviews/register"
$reviews = Invoke-RestMethod -Headers $headers -Uri "$receipt/reviews"
$review = $reviews.requests | Where-Object { $_.kind -eq 'receipt_completeness' }
~~~

Submit a decision batch to `POST {receipt}/reviews/decisions`. Each decision carries a unique `event_id`, the current `extraction_fingerprint`, the `review_id`, its `expected_revision`, the action and a reason. Supported actions are `ACCEPT`, `CORRECT`, `REJECT` and `DEFER`. Use `{"source":"observed"}`, `{"source":"suggested"}`, `{"source":"alternative","index":0}` or `{"source":"corrected","value":...}` as permitted for the request's typed fields. The authenticated credential supplies the reviewer. Retry a decision with the same event ID and exact body. Submit a new event ID and the current revision to revise a decision.

Use `POST {receipt}/reviews/supplemental` with `extraction_fingerprint`, `kind`, `reason` and optional `region_ids` for a `missing_product`, `missing_return`, `receipt_layout` or `receipt_supplier` request. A manual record uses `transaction_type`, `description`, positive `quantity`, canonical `unit`, and decimal-string `unit_cost` and `line_total`. Include `catalog_product_id` when the owner has confirmed an existing identity. The owner can confirm `unsupported` as the layout and resolve or reject the source groups when manually reconstructing a receipt. For package records, the reviewed projection checks the confirmed package count, units per package, equivalent piece count and price basis. A return never provides incoming stock.

After resolving the other requests and inspecting the receipt for missing purchase and return rows, submit completeness. This example illustrates the request contract. Use it only for an inspection the authenticated owner performed.

~~~powershell
$body = @{
    decisions = @(@{
        event_id = [guid]::NewGuid().ToString('N')
        extraction_fingerprint = $registration.extraction_fingerprint
        review_id = $review.review_id
        expected_revision = $review.revision
        action = 'CORRECT'
        reason = 'Checked the original receipt for missed purchases and returns'
        fields = @{
            inspection_complete = @{
                source = 'corrected'
                value = @{ missed_rows_inspected = $true; return_sections_inspected = $true }
            }
        }
    })
} | ConvertTo-Json -Depth 10
Invoke-RestMethod -Method Post -Headers $headers -ContentType 'application/json' -Uri "$receipt/reviews/decisions" -Body $body
Invoke-RestMethod -Headers $headers -Uri "$receipt/reviewed"
~~~

`GET {receipt}/reviewed` is the reviewed JSON export. It includes confirmed values, exclusions, unresolved requirements, reviewed totals and event references. Completing the review requires a current completeness decision and all required record and document decisions. Later reviews invalidate prior completeness until the owner confirms it again. If the service opens a Phase 12 database, its historical records and CLI remain available locally. HTTP access requires a Phase 14 receipt in the authenticated tenant.

## Catalog and knowledge administration

Catalog and knowledge endpoints use separate scopes. Catalog snapshots are global to a service instance and stored in its configured job database. Import with `POST /api/v1/catalog/versions` and a JSON `products` array. Each product carries a canonical positive numeric-string `product_id`, `name`, `product_name`, `category`, `sku`, `barcode` and optional `description`. Identifiers can be kept as strings in TypeScript even when they exceed its safe integer range. A snapshot rejects duplicate IDs, case-insensitive SKUs and barcodes. Read a version back to inspect the snapshot. Activate with `POST /api/v1/catalog/versions/{version}/activate` and `expected_active_version` plus `reason`. Jobs keep the version pinned at admission, including during later catalog activation. Existing specification checks apply when ranking and reviewing product identities.

Knowledge is administered in the Phase 12 feedback database. Use the following sequence with a `knowledge_admin` credential and a reason on writes.

1. Generate candidates with `POST /api/v1/knowledge/candidates/generate`.
2. List and inspect candidates and their independent support or conflicts under `GET /api/v1/knowledge/candidates`.
3. Approve, reject or revoke with `POST /api/v1/knowledge/candidates/{candidate_id}/{action}`.
4. Build an immutable version with `POST /api/v1/knowledge/versions` and optionally select specific `candidate_ids`.
5. Inspect version provenance and activate it through `POST /api/v1/knowledge/versions/{version}/activate`. Read `GET /api/v1/knowledge/active`.
6. Roll back a previous valid version, or restore `BASELINE`, with `POST /api/v1/knowledge/versions/{version}/rollback`.

An ordinary correction changes review state only. Version verification uses the existing split exclusions, distinct supporting documents and conflict checks. Jobs on an imported catalog use `BASELINE` knowledge because approvals are tied to the bundled catalog. Active jobs on that bundled catalog retain their pinned knowledge if it remains valid. A stale or revoked pin fails without publishing a result. Training exports remain local administrative operations.

## Errors, operations and Express integration

Private HTTP responses carry `X-Request-ID` and `Cache-Control: no-store`. For example, a stale decision returns HTTP 409 with `{"error":{"code":"review_revision_or_evidence_conflict","request_id":"..."}}`. Use request IDs to match the structured service logs. Access errors use 401 or 403, inaccessible resources use 404, conflicts and unfinished results use 409, exceeded bounds use 413, unsupported media uses 415, and invalid typed input uses 422. Capacity and credential rate limits return 429 with `Retry-After`. Dependency and disk availability failures use 503. Durable execution failures appear in the job status response with a safe error category.

The default queue admits 12 active or waiting jobs. The 15 MiB upload limit, 20 megapixel decoded limit, four concurrent upload slots, 4 GiB indexed evidence quota, 196 MiB per-attempt limit and 240-second worker execution timeout are operator-configurable. Published originals and indexed evidence remain protected. The worker removes eligible unpublished scratch after the configured retention window, which defaults to seven days. The quota counts indexed artifacts. Allow disk headroom for scratch and SQLite sidecars. Set operating-system filesystem permissions on the storage directory, configured database locations and logs, especially on Windows.

For a consistent backup, stop both processes and back up the private root and both databases together, including any configured external database paths and their SQLite WAL sidecars. Record the process settings, catalog and knowledge versions and model cache fingerprints. Restore files to their prior paths so Phase 12 pinned evidence continues to resolve. Verify file hashes and both health endpoints after restoration.

When readiness reports a problem, check the relevant database, worker or model cache first. If a job is interrupted, restart the worker with the same local configuration and allow the lease to expire. For storage pressure, increase the quota and disk headroom or archive the entire service store through an operator-managed migration. Review and knowledge history refer to retained evidence.

For Phase 15, Express should authenticate users, map their role and tenant to trusted service credentials, generate stable idempotency keys, and forward authorized uploads and evidence through its backend. Keep the recognition token server-side. Use a separately authorized review identity or approved backend delegation for decisions. Pin decisions to extraction fingerprints and revisions, display unresolved groups explicitly, and preserve decimal strings end to end. Express owns its inventory validation and transaction execution. Remote rollout requires HTTPS, managed credential rotation, network access controls, production monitoring and measured capacity.

## Local validation

~~~powershell
& .\.venv-ocr\Scripts\python.exe -m unittest discover -s tests
& .\.venv-api\Scripts\python.exe -m unittest discover -s tests_api
& .\.venv-api\Scripts\python.exe -m receipt_api.benchmark --output outputs/phase14/local_benchmark --image '.\path\first.heic' --image '.\path\second.heic' --recover
~~~

The benchmark requires a new output directory and uses its own databases, generated credentials, service processes and worker. Use development or other authorized inputs. Store its private evidence under an ignored directory. [Phase 14 report](PHASE_14_REPORT.md)
