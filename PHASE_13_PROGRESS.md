# Phase 13 development log

| Stage | Status and evidence |
| --- | --- |
| Baseline reproduction | Reproduced all 64 existing tests and every consolidated Phase 12 automatic development metric. Preserved the earlier reports and the new reproduction. |
| Freeze | Recorded Git and worktree state, the actual source hashes, all runtime packages, the three cached model fingerprints, catalog and supplier files, split and source hashes, runtime settings and evaluation thresholds. |
| Reserved prediction | Executed the frozen original-image pipeline on both reserved receipts before opening their annotations for scoring. Saved source-linked OCR, original predictions and execution metadata. |
| Dataset infrastructure | Added registration, verified annotation templates, exact and visual duplicate checks, source membership audits, and holdout manifests compatible with Phase 12. |
| Scoring infrastructure | Added ordered alignment with explicit ambiguity, typed field comparisons, separate suggestion coverage, per-layout and per-mode aggregation, and failure reports. |
| Resource benchmark | Executed repeated CPU measurements on a development receipt using the frozen image workflow, saved OCR replay, and live crop recovery. |
| Genuine feedback and learning | Read the existing owner queue without edits. Independent and adaptive evaluations are pending source receipts, verified ground truth, and approved genuine learning evidence. |

The reserved findings are diagnostic evaluation results. The engine, recognition thresholds, vocabulary, supplier rules and catalog remained frozen.
- Final validation passed 84 tests and all ten domain fixture commands. The frozen manifest revalidated the current runtime source, configuration and local models. The original-image reserved scores and source diagnostics are preserved under `outputs/phase13`.
