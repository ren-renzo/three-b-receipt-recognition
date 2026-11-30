# Phase 11.7 stabilization report

## Executive summary

The project now runs through the restored `.venv-ocr` under Python 3.11.9 with the pinned OCR dependencies. Complex invoice crop recovery reduced compact description character error from 30.85% to 15.43% and improved directly observed line totals from 3/6 to 4/6. All measured tabular and thermal purchase baselines held. The engine now emits source-linked confirmation requests for unresolved fields. Owner confirmation is required on every receipt.

## Root causes and changes

- The old venv pointed to an unavailable base interpreter. A full project-local Python 3.11.9 base and a fresh venv now use all 70 pinned wheels recovered from the local pip cache. The previous venv and PaddleX model cache were retained. The temporary embedded runtime was used to reproduce the baseline before the rebuild.
- The complex invoice has overlapping printed headings, handwritten marks and OCR boxes spanning multiple columns. Reliable single-field readings establish monetary lanes. Source-linked perspective crops provide independent readings at those lanes. Repeated crop evidence can identify a description boundary while preserving the full original OCR and specification text. An initial experiment produced a plausible but incorrect price, which led to a conflict check that keeps the observed price null when original and crop evidence disagree.
- Financial checks use Decimal. The engine keeps observed amounts, proposed corrections and computed transaction references separate. Package pricing has an unverified basis unless supported. Existing verified supplier rules are retained for direct piece interpretation. A recognized package size alone leaves stock quantity unresolved.
- Thermal footer association now retains competing values and labels. Expanded, rectified amount crops help inspect missing leading digits. Discount and explicitly printed additional VAT are reconciled with the subtotal. Punctuation normalization remains separately identified as a suggestion.
- Review requests carry stable identifiers for the same OCR source, a confirmation type, original region content, image and crop references, and computed or conflicting values as applicable. Initial OCR, inferred values and crop reads remain traceable. The handwriting fallback produces review groups, and returns stay in their own transaction path.

## Development measurements

| Unified measure | Phase 11 | Phase 11.7 |
| --- | ---: | ---: |
| Layout routes correct | 6/6 | 6/6 |
| Matched purchases | 41/46 | 41/46 |
| Row precision / recall / F1 | 100% / 89.13% / 94.25% | 100% / 89.13% / 94.25% |
| Strict / compact description accuracy | 56.52% / 71.74% | 56.52% / 71.74% |
| Compact description CER | 8.22% | 5.95% |
| Direct line total accuracy | 38/46 | 39/46 |
| Complete strict records | 26/46 | 26/46 |
| Matched returns | 1/1 | 1/1 |

Tabular retained 28/28 purchases, 75% strict and 100% compact identity, 0% CER, 82.35% unit accuracy, and 100% quantity, unit cost and line total accuracy. Thermal retained 7/7 purchases, 71.43% strict and compact identity, 3.73% CER, and 100% quantity, unit and monetary accuracy.

| Complex invoice measure | Phase 11 | Phase 11.7 |
| --- | ---: | ---: |
| Matched rows | 6/6 | 6/6 |
| Strict and compact descriptions | 0/6 each | 0/6 each |
| Compact CER after recognition | 30.85% | 15.43% |
| Direct quantity | 0/6 | 0/6 |
| Purchase unit | 6/6 | 6/6 |
| Direct unit cost | 3/6 | 3/6 |
| Direct line total | 3/6 | 4/6 |
| Annotated package size | 4/6 | 4/6 |
| Quantity suggestions correct among issued | 2/2 | 3/3 |
| Unit cost suggestions correct among issued | None issued | 1/1 |
| Line total suggestions correct among issued | None issued | 1/1 |

The original complex invoice OCR remained unchanged. The description gain comes from source-linked boundary suggestions. Direct quantities are still unavailable because the overprinted quantity heading falls above a monetary lane and adjacent handwriting is unreliable. Correct suggestion counts describe the few proposals issued on this development invoice.

Initial thermal OCR still parsed 8/15 footer fields correctly. The seven original correction suggestions still agree with the annotations. One directly parsed crop reading independently recovered the subtotal, and four additional footer crops supported correct punctuation suggestions. Those results retain separate evidence fields. The footer status remains `needs_review`.

All 77 confirmation requests on this development set link to the image used for OCR. Of these, 76 have original region text, and the document orientation request links to the receipt image for review. Thirty-four have crop references. The earlier phase retained raw evidence and review reasons, and the new request counts measure their structured coverage.

The measured live crop stages took 24.424 seconds for the invoice and 8.203 seconds for the footer, using the available CPU. Those times exclude model initialization. The evaluation replay reused the crop files and checked their hashes. Its per-receipt timings distinguish historical document OCR, crop generation, and current extraction.

## Tests executed

- All 38 Phase 11 and Phase 11.7 unit tests passed on the rebuilt environment. Coverage includes merged crop evidence, competing prices, Decimal arithmetic, stock conversion, footer recovery, unresolved review evidence, handwriting, return separation, malformed input, schema and stale evidence.
- Existing contextual recognition passed 19/19, advanced segmentation 22/22, supplier rules 22/22, quantity parsing 22/22, classification 28/28 and specification validation 16/16. Ranking, attribute extraction, segmentation and domain correction fixtures completed successfully.
- Dependency verification passed. PaddlePaddle executed a CPU tensor calculation. Cached PP-OCRv5 Mobile detection, recognition and document orientation initialized. A separate saved OCR run processed seven thermal items without importing PaddlePaddle or PaddleOCR.
- Live crop generation and cached replay completed. All six current development outputs passed schema validation. Compilation and whitespace checks passed.

## Files

| Area | Phase 11.7 changes |
| --- | --- |
| Crop recovery | `src/field_recovery.py`, `src/invoice_recovery.py`, `src/footer_recovery.py` |
| Extraction and validation | `src/invoice_extractor.py`, `src/thermal_footer.py`, `src/receipt_values.py`, `src/transaction_validation.py` |
| Pipeline and review | `src/receipt_pipeline.py`, `src/review_evidence.py`, `schemas/receipt_output_schema.json` |
| Evaluation and tests | `src/evaluate_phase11.py`, `tests/test_phase11_7.py`, local reports under `outputs/phase11_7/evaluation` |
| Documentation | `README.md`, `PHASE_11_7_PROGRESS.md`, this report |

## Readiness for Phase 12

The source-linked output is ready for an owner review workflow. Invoice purchase counts, some amounts, price bases, and package conversion rules still need owner decisions. Handwriting remains a manual transcription task. The reserved split was excluded, and independently verified classification accuracy remains unmeasured. This phase implemented review evidence only, with owner decisions left for Phase 12.
