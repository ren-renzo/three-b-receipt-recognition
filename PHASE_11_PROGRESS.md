# Phase 11 development log

## Baseline reproduced

Re-extracted the three tabular development receipts from saved OCR and reran shared recognition. The 28 matched purchases reproduced 100% compact identity, 75% strict identity, 0.00% compact CER, 82.35% applicable unit accuracy, 100% quantity and monetary accuracy, and 6/6 verified supplier codes with zero unexpected extractions. Thermal reproduced 7/7 rows, 57.14% strict and compact identity, 4.48% compact CER, and zero selected retry readings. Baseline snapshots are in `outputs/phase11`.

The OCR virtual environment pointed at a missing Python installation. An isolated Python 3.11.9 runtime under ignored outputs reused the existing dependencies and local PaddleOCR model cache. The original environment and development evaluation reports were preserved.

## Implemented and verified

| Stage | Work and verification |
| --- | --- |
| 11.1.6 Region recovery | Inspected the existing rectangular crop and neighboring polygons. Added alignment, geometry validation, masking, crop variants, and annotation evidence. Reran CPU OCR before adding a local model-evidence rule. Thermal evaluation selected one additional description and preserved every transaction field. |
| 11.1.7 Thermal footer | Connected spatial label-value association and Decimal checks. Compared field-level results with the verified annotation. Eight footer values were parsed correctly, and seven correction suggestions remain subject to review. |
| 11.2 Complex invoice | Compared saved OCR with the image and annotation. Evaluated structure before applying shared recognition. Six transaction rows matched. Monetary disagreement and uncertain package quantities remain visible. |
| 11.3 Handwritten | Inspected OCR and the form image, then ran the raw HEIC through orientation, OCR and deskew. Both OCR inputs produced seven review groups and zero automatic purchases. |
| 11.4 Layout routing | Routed six development receipts using document features. Synthetic tests exercise conflicting signals, standard tabular layout, and unsupported input. |
| 11.5 Unified extraction | Connected preprocessing, layout extraction, domain recognition, catalog ranking, validation and JSON output. Verified the quotation return remained separate from the four purchases. |
| 11.6 Evaluation and documentation | Ran the Phase 11 regression suite, existing domain fixtures, the schema checks and the development evaluator. Generated per-receipt, per-layout and consolidated reports. |

## Open review work

- Two thermal product names remain uncertain. Pen annotations retain separate spatial and image evidence. The meaning of the unverified printed suffixes remains open.
- The thermal footer includes digit omissions and punctuation errors. The footer requires review despite a computed subtotal that agrees with the annotation.
- The complex invoice needs confirmation of overlapping monetary columns, handwritten notes, missing directly read quantities, and package-to-stock conversion.
- Handwritten entries and total adjustments require manual transcription.
- The evaluation uses development receipts. Reserved samples remain outside tuning and result generation. An independent classification accuracy estimate requires verified catalog matches and review decisions.
