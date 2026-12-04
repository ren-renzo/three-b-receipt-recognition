# 3B Receipt Engine

CPU-based receipt recognition and review for the 3B PartsHub inventory system.

## Overview

3B Receipt Engine turns supplier receipts for motor-parts purchases into structured records for stock intake. It extracts line items, checks quantities and prices, and suggests product matches to reduce manual entry. Owners can compare those suggestions with the original receipt before 3B PartsHub records stock changes.

## Key Features

- **Image preprocessing and OCR** use EXIF normalization, pretrained PP-LCNet orientation correction, deskewing when supported by the image evidence, and pretrained PP-OCRv5 Mobile text recognition.
- **Layout-aware extraction** handles tabular receipts, quotations, delivery receipts, two-line thermal receipts, and complex sales invoices. It extracts descriptions, quantities, units, and prices, and tracks identified returns separately.
- **Catalog matching** normalizes descriptions and ranks candidates using product specifications, supplier codes, and fuzzy text matching. API jobs use a pinned catalog snapshot, which can come from the PartsHub inventory database.
- **Validation and owner review** compare amounts using decimal arithmetic, flag uncertain prices and package-to-stock conversions, and preserve source OCR alongside suggestions. The API stores review decisions with revision history.

## System Architecture

```mermaid
flowchart TD
    API["FastAPI image upload"] --> Queue["SQLite job queue"]
    Queue --> Worker["CPU worker"]
    Worker --> OCR["Image correction and OCR"]
    Image["CLI image input"] --> OCR
    OCR --> Extract["Layout routing and field extraction"]
    Saved["CLI saved OCR input"] --> Extract
    Extract --> Validate["Catalog matching and validation"]
    Catalog["Product catalog"] --> Validate
    Validate --> Result["Structured JSON and review evidence"]
```

The CLI runs the pipeline directly. The API stores job and review state in SQLite and keeps receipt images and OCR artifacts in private file storage. [OpenAPI specification](schemas/receipt_api_openapi.json) · [Extraction schema](schemas/receipt_output_schema.json)

## Technology Stack

| Area | Technologies |
| --- | --- |
| Runtime and API | Python 3.11, FastAPI, Uvicorn |
| OCR and image processing | PaddleOCR, PaddlePaddle, Pillow, OpenCV |
| Product matching | RapidFuzz |
| Service storage | SQLite and local files |

## Project Structure

```text
src/receipt_pipeline.py   Standalone CLI and shared extraction pipeline
src/owner_feedback/      Review decisions and approved recognition rules
receipt_api/             HTTP API, job storage, and OCR worker
knowledge/               Baseline catalog, vocabulary, and supplier rules
schemas/                 API, extraction, and review contracts
tests/ and tests_api/    Pipeline and service regression tests
```

## Getting Started

Use 64-bit Python 3.11 and make sure `python` selects that version. Run these PowerShell commands from the repository root. The first image run needs access to download the pretrained models or an existing PaddleX model cache.

### Install and run the CLI

```powershell
python -m venv .venv-api
$receiptPython = '.\.venv-api\Scripts\python.exe'
& $receiptPython -m pip install -r requirements-api.txt
& $receiptPython src/receipt_pipeline.py --image path/to/receipt.jpg --output outputs/receipt.json
```

For saved OCR from the engine, use `--ocr-json path/to/ocr.json` in place of `--image`. Keep receipt images, extracted data, and review evidence in private storage.

### Run the local API

Start the API after the CLI has populated the model cache, or supply an existing cache. The API binds to `127.0.0.1:8765` by default. Set `RECEIPT_API_MODEL_CACHE` to the directory containing `official_models` if you use a custom cache. Set `RECEIPT_API_STORAGE` to override the default private directory under `outputs/`. Use the same storage and model settings in both terminals. [Environment example](.env.phase14.example)

In the first terminal, generate a local bearer token and start the API.

```powershell
$receiptPython = '.\.venv-api\Scripts\python.exe'
$receiptToken = & $receiptPython -c "import secrets; print(secrets.token_urlsafe(32))"
$env:RECEIPT_API_CREDENTIALS = ConvertTo-Json -Compress -InputObject @(
    @{ actor = 'local-dev'; tenant = 'local'; token = $receiptToken; scopes = @('recognition', 'review') }
)
& $receiptPython -m receipt_api.app
```

In a second terminal, start the OCR worker.

```powershell
& .\.venv-api\Scripts\python.exe -m receipt_api.worker
```

Once `GET /health/ready` reports readiness, send a JPEG, PNG, or single-image HEIC as the multipart `file` field to `POST /api/v1/receipts/analyze`. Use the generated bearer token to submit the upload and poll the returned job URL.

## Integration with 3B PartsHub

The PartsHub Express backend authenticates the owner, syncs active MariaDB products as a versioned catalog, and calls the engine for recognition and review. PartsHub validates the reviewed purchase data before importing stock into MariaDB. Receipts containing returns require separate handling through the stock-out workflow.

Enable the receipt engine integration in PartsHub and apply its receipt-engine database migration. Configure `RECEIPT_ENGINE_URL` and matching service credentials with `recognition`, `review`, and `catalog_admin` scopes. Use a dedicated catalog credential and a separate credential per scope for private deployments.

## Project Status

The CLI, local API, and PartsHub review and import workflow are implemented. Every receipt requires owner confirmation. Handwritten slips and unresolved layouts require manual review. Private deployment tooling supports a single OCR worker, with Linux container deployment still subject to staging validation.
