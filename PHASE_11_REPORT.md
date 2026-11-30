# Phase 11 completion report

## Executive summary

Phase 11 adds a unified receipt CLI, automatic layout routing, source-aligned description OCR recovery, thermal footer validation, a complex invoice extractor, and a handwritten review workflow. The six development receipts routed to the expected layouts. The pipeline matched 41 of 46 annotated purchases and kept the annotated return separate. The five unmatched purchases belong to the handwritten slip sent to manual review.

## Architecture and implementation

- Image preprocessing reuses the existing orientation classifier and skew estimator. The saved OCR input path runs without loading OCR models.
- Description recovery rectifies a validated OCR quadrilateral with OpenCV, masks neighboring polygons when spatially safe, and uses a bounded rectangle fallback. Each OCR reading carries its crop path and spatial evidence. The selector considers existing product type, brand, catalog and compatibility evidence, protects recognized specifications, and requires agreement for localized motorcycle-model recovery.
- Thermal footer association uses projected vertical distances and one-to-one matching. A parsed printed value, a computed reference and a suggested correction stay separate. The output retains malformed readings and the footer label and value region IDs.
- The complex extractor uses combined headings, positioned amount lanes, package and amount anchors, and explicit evidence for merged OCR regions. It keeps ambiguous amounts and suggestions for owner review. A package-size reading does not authorize stock conversion.
- The handwritten workflow retains source-linked groups for possible entries and total adjustments. The router falls back to review for ambiguous or unsupported layouts. Tabular returns retain their own rows and cannot enter the purchase classification path.
- All supported purchase extractors feed the same recognition and catalog code. The common JSON contract requires owner confirmation.

## Development results

| Measure | Reproduced baseline | Phase 11 result |
| --- | ---: | ---: |
| Tabular purchases matched | 28/28 | 28/28 |
| Tabular strict identity | 75.00% | 75.00% |
| Tabular compact identity | 100.00% | 100.00% |
| Tabular compact CER | 0.00% | 0.00% |
| Tabular applicable purchase unit accuracy | 82.35% | 82.35% |
| Tabular quantity, unit cost and line total accuracy | 100.00% each | 100.00% each |
| Thermal rows matched | 7/7 | 7/7 |
| Thermal strict and compact description accuracy | 57.14% | 71.43% |
| Thermal compact CER | 4.48% | 3.73% |
| Thermal quantity, unit, unit cost and line total accuracy | 100.00% each | 100.00% each |

The rectangular region 22 crop included the adjacent price. A fresh run on that saved crop returned adjacent and partial text. The rectified crop excluded the neighboring price and separated a possible pen marking for review. Its alternative readings still disagreed on the complete description. One other row passed the new model-evidence rule. The two remaining names stayed unresolved, and isolated pen markings were retained as evidence. Printed suffixes with unconfirmed meanings stayed in the source descriptions.

The thermal body had seven purchases, total purchase quantity 34 and computed subtotal PHP 1,929.00. Eight of the 15 footer fields had parsed values that matched the annotation. Seven separately recorded correction suggestions also matched their annotations. The printed subtotal and sales-exclusive-of-VAT readings remain mismatches. The amount due and other values with malformed thousands separators remain unparsed. The footer status is `needs_review`.

The complex invoice matched 6/6 rows and read 6/6 purchase units. Strict and compact descriptions were 0/6, compact CER was 30.85%, and unit cost and line total were each correct on 3/6 rows. The extractor found four annotated package sizes. It preserved two arithmetically supported quantity suggestions, both correct in this development evaluation. All six directly observed quantities remained unresolved and package-to-stock conversions require confirmation.

The handwritten slip yielded five possible item groups and two possible total or adjustment groups. The raw HEIC run had a 24.347-second image stage, including orientation classification and both OCR passes on that machine. The pipeline created zero automatic purchases. The development summary across layouts was 100% row precision, 89.13% recall, 94.25% F1, 56.52% strict description accuracy, 71.74% compact accuracy and 8.22% compact CER. Complete strict records were 26/46. A matched row can still have unresolved transaction fields.

Supplier codes were reproduced at 6/6 with zero unexpected extractions. Classification fixtures test behavior. Verified catalog IDs and review labels are needed to measure classification accuracy.

## Validation executed

- Phase 11 unittest discovery passed 21 tests covering routing and layout ambiguity, crops and neighboring evidence, OCR retries and stale provenance, footer validation, package quantities, multiline and merged text, return separation, schema validation and malformed inputs.
- Existing contextual recognition passed 19/19, advanced segmentation passed 22/22, supplier code extraction passed 22/22, quantity parsing passed 22/22, and classification passed 28/28. The specification validator, candidate ranker, attribute extractor, text segmenter and domain corrector completed successfully.
- Fresh CPU OCR ran on the legacy rectangle and on seven thermal description regions. Standalone recovery and the unified live retry path produced retained crop evidence. The raw handwriting image also completed the full CLI workflow.
- Development evaluation wrote six per-receipt reports, five per-layout reports and one consolidated report. Python compilation and Git whitespace checks passed. The six generated receipt results validated against the output schema.

## Files

| Area | Files |
| --- | --- |
| OCR and recovery | `src/ocr_engine.py`, `src/orientation_classifier.py`, `src/description_retry.py`, `src/region_recovery.py`, `src/ocr_candidate_selector.py` |
| Layout extraction and validation | `src/thermal_extractor.py`, `src/thermal_footer.py`, `src/invoice_extractor.py`, `src/handwritten_extractor.py`, `src/layout_router.py`, `src/tabular_extractor.py`, `src/receipt_values.py` |
| Orchestration and contract | `src/receipt_pipeline.py`, `src/receipt_image.py`, `src/receipt_io.py`, `src/receipt_recognition.py`, `schemas/receipt_output_schema.json` |
| Evaluation and regression | `src/evaluate_phase11.py`, `src/evaluate_domain_receipts.py`, pre-existing working files `src/evaluate_thermal.py` and `src/evaluate_thermal_domain.py`, `tests/test_phase11.py` |
| Documentation and generated results | `README.md`, `PHASE_11_PROGRESS.md`, this report, and local files under `outputs/phase11` |

The project reused the pinned dependencies. The original OCR virtual environment references a missing Python installation. Verification used a project-local embedded Python 3.11.9 runtime, the installed packages and the local PaddleOCR model cache.

## Limitations and next steps for Phase 12

Routing scores are heuristics from a small development set. Merged OCR can still obscure invoice specifications and prices, and footer line association can stay ambiguous when labels or values drop out. The handwritten review groups assist source inspection and do not establish transcription accuracy. The reserved split was excluded. Existing annotations do not provide independent classification or detailed specification ground truth.

Phase 12 can capture owner-confirmed description corrections, invoice column meanings, package-to-stock rules, printed totals, and handwriting transcriptions. It can retain the original evidence alongside each confirmation. Those labels can inform later changes and establish what the independent evaluation should measure.
