# 3B Receipt Engine

The engine extracts motor-parts purchases from receipt images or saved OCR. It retains the source evidence, proposes catalog identities, and marks every receipt for owner confirmation.

## Run the local recognition API

Phase 14 adds a versioned FastAPI service with a separate CPU OCR worker, persistent jobs, protected evidence, and owner review. Use the separate service environment for HTTP and keep the OCR environment for the CLI and frozen evaluation. [Local setup and API examples](PHASE_14_API.md) · [OpenAPI specification](schemas/receipt_api_openapi.json) · [Implementation and benchmark report](PHASE_14_REPORT.md)

## Set up Python and OCR

Use 64-bit Python 3.11. The development environment was verified with Python 3.11.9, PaddlePaddle 3.2.0 and PaddleOCR 3.3.0. Run these commands from the repository root. If an existing venv points to a missing interpreter, archive that venv under ignored `outputs` before creating it again. Virtual environments retain the absolute path of their base interpreter.

~~~powershell
py -3.11 --version
py -3.11 -m venv .venv-ocr
$receiptPython = '.\.venv-ocr\Scripts\python.exe'
& $receiptPython -m pip install -r requirements-ocr.txt
& $receiptPython -m pip check
~~~

This workspace also has a restored local Python base at `outputs/phase11_7/python311/python.exe` and a wheelhouse containing all 70 pinned packages at `outputs/phase11_7/wheelhouse`. For an offline rebuild here, use the local base in place of `py -3.11` and install with `--no-index --find-links outputs/phase11_7/wheelhouse`. Keep the local base available while the restored venv uses it. The previous venv is archived at `outputs/phase11_7/legacy_venv`. Keep the PaddleX model cache in its existing location so image processing and field recovery can reuse the OCR weights.

## Run the CLI

Use the project OCR environment from the repository root. Python 3.11 and the packages in `requirements-ocr.txt` are required for image input. The CPU workflow uses cached PP-OCRv5 Mobile detection and recognition weights and the existing PP-LCNet document orientation model. Saved OCR can be routed and extracted without initializing PaddleOCR.

~~~powershell
$receiptPython = '.\.venv-ocr\Scripts\python.exe'

# Image input, with orientation correction and deskew estimation
& $receiptPython src/receipt_pipeline.py --image path\receipt.jpg --receipt-id purchase_123 --output outputs\purchase_123.json

# Saved OCR input
& $receiptPython src/receipt_pipeline.py --ocr-json outputs\ocr_corrected\receipt_022_ocr.json --output outputs\thermal_result.json

# Optional OCR recovery using the source image linked in the OCR JSON
& $receiptPython src/receipt_pipeline.py --ocr-json outputs\ocr_corrected\receipt_022_ocr.json --retry-descriptions --output outputs\thermal_retry_result.json
~~~

`--supplier-profile` explicitly selects an owner-verified profile. The layout router derives its decision from document features. `--retry-dir` loads saved retry evidence and is mutually exclusive with `--retry-descriptions`. New retry reports check the receipt ID, source paths, region identity, and SHA-256 fingerprints. `--work-dir` controls where the CLI stores intermediate image and OCR evidence. `--no-deskew` skips deskew estimation during image processing. Use `--help` for the complete interface.

For layered invoices and thermal footers, `--recover-fields` uses the existing line recognition model on source-linked crop windows. The CLI stores the crop images and a `field_recovery.json` file under the receipt's work directory. The cached mode verifies the source OCR, image, crop geometry and crop image fingerprints before reuse.

~~~powershell
& $receiptPython src/receipt_pipeline.py --ocr-json outputs/ocr_corrected/receipt_011_ocr.json --recover-fields --output outputs/invoice_result.json

# Replay already generated field evidence
& $receiptPython src/receipt_pipeline.py --ocr-json outputs/ocr_corrected/receipt_011_ocr.json --field-evidence outputs/phase11_7/evaluation/field_evidence/receipt_011/field_recovery.json --output outputs/invoice_cached.json
~~~

## Pipeline

1. Image input goes through EXIF normalization and model-based orientation correction. The OCR engine reads the corrected image. When the skew estimate passes the existing consistency checks, OCR runs on the deskewed image and retains the earlier OCR for comparison.
2. The router evaluates headings, positions, and transaction structure. It routes standard tables, quotations, delivery receipts, two-line thermal receipts, and complex invoices. Handwritten order slips and unsupported or ambiguous layouts produce review evidence.
3. Layout extractors emit purchase rows, returns, totals, and unresolved OCR evidence. Thermal footer checks associate labels and values spatially and use decimal arithmetic. Invoice package quantities, package size, and stock quantities retain separate fields.
4. Shared recognition applies vocabulary and supplier rules, preserves specifications, ranks catalog candidates, and proposes `EXISTING`, `NEW`, or `REVIEW`. A description OCR retry is an optional input to this stage.
5. The CLI writes the receipt result and its review evidence as JSON. Owner confirmation is always required.

## Output contract

The machine-readable contract is in [receipt_output_schema.json](schemas/receipt_output_schema.json).

| Field | Meaning |
| --- | --- |
| `layout_detection` | Chosen layout, heuristic score, candidate layouts, source region IDs and ambiguity reason. |
| `supplier` | Explicit verified profile and configured name, when available. |
| `ocr_source`, `ocr_sha256`, `image_path`, `image_provenance` | Evidence needed to trace transactions to their OCR and image. |
| `items`, `returns` | Purchase and return records. A return has no purchase classification or incoming stock quantity. |
| `original_description`, `raw_description`, `suggested_description` | Source text joined from OCR, extracted text, and proposed recognition result. |
| `quantity`, `unit`, `package_quantity`, `units_per_package`, `stock_quantity` | Observed purchase measurement, package count and size, and stock measurement where supporting evidence exists. Suggestions have their own fields. |
| `source_regions`, `ocr_retry`, `recognition_provenance` | Row-level OCR and recognition evidence. |
| `product_attributes`, `catalog_candidates`, `classification`, `review_reasons` | Proposed identity and its review context. |
| `purchase_totals`, `return_totals` | Computed totals for observed rows. Missing quantities remain null. Observed row counts indicate how much evidence contributes to each total. |
| `footer_validation`, `footer_validation_status` | Printed OCR, parsed values, arithmetic references, possible corrections and discrepancies. |
| `unresolved_rows`, `unresolved_return_rows`, `discarded_ocr_regions` | Evidence that needs inspection, including low-confidence and malformed readings. |
| `financial_validation` | Directly observed fields, separate suggestions, decimal arithmetic and the status of basis and adjustment assumptions. |
| `cost_basis`, `stock_conversion` | Whether the observed price basis and stock quantity are supported. A package count alone does not authorize stock conversion. |
| `review_requests` | Stable IDs for the current OCR evidence, with original text, image and crop references, competing values and the required confirmation. |
| `timing`, `requires_owner_confirmation` | Recorded processing times and the required review state. |

Amounts are decimal strings, and unknown fields are JSON null. `total_amount` under computed totals sums observed line totals. `observed_line_total_rows` indicates coverage. Printed totals and any proposed corrections remain under footer evidence.

## Reproduce the development evaluation

~~~powershell
& $receiptPython -m unittest discover -s tests
& $receiptPython src/description_retry.py --receipt receipt_022 --layout thermal --recognize-line --output-dir outputs/phase11/recovered_crops
& $receiptPython src/evaluate_phase11.py --thermal-retry-dir outputs/phase11/recovered_crops
~~~

The Phase 11.7 evaluation can use the same thermal description evidence and run invoice and footer recovery with the restored environment. Provide the Phase 11 evaluation directory to generate a before-and-after report. Use `--field-recovery-dir outputs/phase11_7/evaluation/field_evidence` in place of `--recover-fields` to replay those crops.

~~~powershell
& $receiptPython src/evaluate_phase11.py --thermal-retry-dir outputs/phase11/recovered_crops --recover-fields --baseline-dir outputs/phase11/evaluation --output-dir outputs/phase11_7/evaluation
~~~

Evaluation requires verified development annotations and saved OCR. It writes individual, layout and consolidated reports. It reports observed fields and proposed values separately. The reserved split remains outside development evaluation.

See the [Phase 11.7 completion report](PHASE_11_7_REPORT.md), [Phase 11.7 progress log](PHASE_11_7_PROGRESS.md), and [Phase 11 baseline report](PHASE_11_REPORT.md).
## Owner feedback and local learning

Phase 12 registers the Phase 11.7 review requests in a separate SQLite repository. The default repository is `outputs/phase12/feedback.sqlite3`. This workspace already has the six development extractions registered with 77 pending requests. An extraction and its evidence retain their original values as decisions are revised.

~~~powershell
& $receiptPython src/feedback_cli.py init
& $receiptPython src/feedback_cli.py register outputs/phase11_7/evaluation/receipt_022_pipeline.json
& $receiptPython src/feedback_cli.py list --receipt receipt_022 --kind product_identity
& $receiptPython src/feedback_cli.py inspect --receipt receipt_022 --review REVIEW_ID
& $receiptPython src/feedback_cli.py submit path/decisions.json
& $receiptPython src/feedback_cli.py export-reviewed --receipt receipt_022 --output outputs/phase12/reviewed_022.json
~~~

Use `--db PATH` before the command to select another repository. Use `--origin SIMULATED` when initializing a repository solely for experiments. Repository origin is permanent. Use `register --document-group GROUP_ID` to keep pages or images from the same transaction together. A material extraction change requires `register --supersede CURRENT_FINGERPRINT`. Decisions stay scoped to their original revision.

A decision file can hold one object or an array. Copy `review_id`, `extraction_fingerprint`, and `revision` from the current request. The following is a template. Replace the placeholders and use values you verified against the source.

~~~json
{
  "schema_version": "1.0",
  "event_id": "owner-decision-001",
  "receipt_id": "receipt_022",
  "extraction_fingerprint": "COPY_CURRENT_FINGERPRINT",
  "review_id": "COPY_REVIEW_ID",
  "expected_revision": 0,
  "reviewer": "YOUR_LOCAL_REVIEWER_ID",
  "action": "CORRECT",
  "reason": "Verified the printed description in the receipt image",
  "fields": {
    "description": {"source": "corrected", "value": "OWNER_VERIFIED_DESCRIPTION"}
  }
}
~~~

- `ACCEPT` can select the recorded observed value, suggestion, or a typed alternative by its zero-based index. An omitted field map attempts to accept the suggestion for each requested field, or its observed value when a suggestion is absent. `CORRECT` requires explicit typed values. Money is a nonnegative decimal string with two fractional digits.
- `DEFER` leaves a request open. `REJECT` excludes an identity, return, or extraneous row when the request concerns that record. A rejected field remains unresolved. A new revision replaces the effective fields of the preceding decision for that request, and the earlier revision remains in history.
- To confirm additional transaction values when a record has only an identity request, include `quantity`, `unit`, `unit_cost`, and `line_total` in the decision. A description can be confirmed without a catalog ID. Catalog identifiers use strings.
- Use `add-review --kind missing_product` to register a missed purchase and `add-review --kind receipt_layout` to verify the layout for training. Use `inspect` for the original evidence and decision history.

### Approve and activate reusable knowledge

Attach `learning` to a resolved decision only when you intend to propose reusable knowledge. It can declare an alias with a separately confirmed catalog ID, a context-specific OCR correction with an exact source transcription, or an explicit supplier convention. See the [decision schema](schemas/feedback_decision_schema.json) for the input contract.

~~~powershell
& $receiptPython src/feedback_cli.py generate-candidates
& $receiptPython src/feedback_cli.py candidates
& $receiptPython src/feedback_cli.py decide-candidate CANDIDATE_ID approve --reviewer YOUR_LOCAL_REVIEWER_ID --reason "Reviewed the source observations"
& $receiptPython src/feedback_cli.py build-version --reviewer YOUR_LOCAL_REVIEWER_ID
& $receiptPython src/feedback_cli.py activate VERSION_ID --reviewer YOUR_LOCAL_REVIEWER_ID --reason "Use reviewed knowledge"
& $receiptPython src/receipt_pipeline.py --ocr-json path/receipt_ocr.json --knowledge-db outputs/phase12/feedback.sqlite3 --output outputs/new_result.json
& $receiptPython src/feedback_cli.py rollback BASELINE --reviewer YOUR_LOCAL_REVIEWER_ID --reason "Restore baseline"
~~~

Candidates require at least two independent source documents, with receipt, source and transaction-group duplicates excluded from support. A snapshot must be explicitly activated before recognition can use it. `--knowledge-version VERSION_ID` replays a previously activated version after revalidation. Use `--knowledge-version BASELINE` or omit `--knowledge-db` to use the original recognition layer. Runtime aliases and OCR rules have exact text, layout and supplier scope. Their output remains a suggestion requiring owner confirmation. Supplier convention decisions remain available as verified evidence for review.

### Export private training data

For image text labels, enter the visible `exact_transcription` or handwritten `transcription` and attach `"training": {"region_id": 4, "exact_visible_text": true}` using the actual review region. Preserve spelling, spacing and suffixes as printed. A separate verified catalog ID can support a product-identity sample. Layout samples require explicit layout verification and a fully reviewed receipt with region-linked records.

~~~powershell
& $receiptPython src/feedback_cli.py export-training --output outputs/phase12/training_v1
& $receiptPython src/feedback_cli.py evaluate --output-dir outputs/phase12/another_simulation
~~~

The reserved split manifest is required for learning and export. An additional holdout manifest can list receipt IDs, document groups or source hashes through `--reserved-split PATH`. Use a consistent document group for all pages from a transaction. Exports verify source hashes and label alignment, and keep document groups together across dataset splits.

Keep the SQLite repository, its exports, and source images, OCR and crops in private storage. Generated data under `outputs` is ignored by Git. Back up the database using SQLite's online backup operation or a cleanly closed database, and retain the pinned source artifacts with it. Preserve paths or restore the archived evidence to the registered locations before submitting verified decisions or exporting training samples. The CLI records caller-supplied local reviewer identifiers.

See the [Phase 12 completion report](PHASE_12_REPORT.md) and [development log](PHASE_12_PROGRESS.md).

## Phase 13 independent evaluation

The evaluation CLI keeps prediction and scoring separate. It fingerprints the engine, model files, configuration, catalog and dataset before running OCR. Scores are written to new directories. Use the [Phase 13 report](PHASE_13_REPORT.md) for the reserved results, resource measurements and API readiness assessment.

~~~powershell
$receiptPython = '.\.venv-ocr\Scripts\python.exe'
& $receiptPython src/evaluate_phase13.py audit-dataset --output outputs/phase13/new_dataset_audit.json
& $receiptPython src/evaluate_phase13.py predict --category reserved --output outputs/phase13/new_reserved_predictions
& $receiptPython src/evaluate_phase13.py score --predictions outputs/phase13/new_reserved_predictions/prediction_manifest.json --output outputs/phase13/new_reserved_scores
& $receiptPython src/evaluate_phase13.py benchmark --output outputs/phase13/new_benchmark
& $receiptPython src/evaluate_phase13.py owner-status --output outputs/phase13/new_owner_status.json
~~~

These commands use `outputs/phase13/frozen_baseline.json` by default. Run `freeze --output PATH` for a separate future experiment. The default reserved run uses original images when present and records saved OCR fallback separately. Keep the prediction manifest and its referenced files with the report.

### Register and annotate unseen receipts

1. Select receipt images with no prior development, optimization, feedback or training use. Keep all pages from one transaction in one document group. Use an explicit receipt and document identifier for each image.
2. Register the source file and expected future annotation path. Supply the identity of the person attesting prior use.
3. Create the draft annotation with `template`, or use the [independent annotation template](templates/independent_annotation.template.json). Replace the placeholders. Record the visible text as printed, and record an independently verified normalized identity and catalog ID in their separate fields. Leave unknown values null. A second pass should verify quantities, price basis, package counts, totals, returns, and ambiguous characters against the source. Set `verified` and `verified_by` only after verification.
4. Run `validate-annotation` and `audit-dataset`. Review any near-duplicate candidates visually. Record decisions in the registry with both image hashes, the reviewer and a reason. Exact duplicates and cross-split document groups block evaluation. Supply all genuine training export directories using repeated `--training-export` flags.
5. Run `predict --category independent` with the registry, followed by `score` with the same registry. Prediction receives source paths and hashes. Scoring opens the annotations separately against the preserved prediction manifest.

~~~powershell
& $receiptPython src/evaluate_phase13.py register --registry outputs/phase13/collection/independent.json --category independent --receipt fresh_001 --document-id DOC_PAGE_ID --document-group TRANSACTION_ID --image path/image.jpg --annotation path/verified.json --attested-by COLLECTOR_ID
& $receiptPython src/evaluate_phase13.py template --registry outputs/phase13/collection/independent.json --receipt fresh_001 --output path/verified.json
& $receiptPython src/evaluate_phase13.py validate-annotation --registry outputs/phase13/collection/independent.json --receipt fresh_001
~~~

For an adaptive experiment, use separate `adaptive_support` and `adaptive_holdout` registries. Create a Phase 12 exclusion manifest with `protect-splits` before collecting support decisions and building the knowledge version. Pass that same file as `--reserved-split` when operating Phase 12 and when running `compare-knowledge`. The comparison requires a genuine activated knowledge version and scores both arms against identical saved OCR. It can create the shared OCR from holdout images when needed.

Use the existing owner workflow to record genuine decisions. The optional `score-reviewed --receipt ID --output PATH` command grades explicit confirmed values from a development receipt separately. It uses the alignment of the original extraction. A handwritten transcription and a verified catalog identity have different labels and should be recorded separately.

~~~powershell
& $receiptPython src/evaluate_phase13.py protect-splits --registry outputs/phase13/collection/independent.json --registry outputs/phase13/collection/adaptive_holdout.json --output outputs/phase13/holdout_guard.json
& $receiptPython src/evaluate_phase13.py compare-knowledge --registry outputs/phase13/collection/adaptive_support.json --registry outputs/phase13/collection/adaptive_holdout.json --registry outputs/phase13/collection/independent.json --reserved-split outputs/phase13/holdout_guard.json --knowledge-version APPROVED_VERSION_ID --output outputs/phase13/new_adaptive_comparison
~~~
