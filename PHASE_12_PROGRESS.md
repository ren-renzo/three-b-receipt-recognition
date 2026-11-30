# Phase 12 development log

| Stage | Work and verification |
| --- | --- |
| Baseline | Ran all 38 original regression tests. Reproduced the Phase 11.7 consolidated summary and validated all 77 registered review request shapes from six receipts. Baseline snapshots are under `outputs/phase12/baseline`. |
| 12.1 and 12.2 | Added typed registration, decision submission and persisted event schemas. Built three SQLite migrations with foreign keys, write serialization, unique constraints and immutable audit tables. Registered all six development extractions in the local owner repository. |
| 12.3 and 12.4 | Implemented idempotent registration, optimistic revisions, atomic decision batches and separate reviewed receipts. Tested stale source checks, concurrent writes, returns, missing rows, Decimal totals and handwriting. |
| 12.5 through 12.8 | Generated aliases, contextual edit patterns and supplier observations from explicitly marked feedback. Added independent support, specification protection, conflict reports and separate approval. Tested conflicting catalog IDs and incompatible supplier conventions. |
| 12.9 | Added immutable knowledge versions, activity and rollback history, source revalidation and runtime audit metadata. Tested simulation isolation, revoked and stale evidence, conflicting new feedback, and consistent baseline fallback. |
| 12.10 | Exported five synthetic samples across all four dataset categories. Verified image and OCR fingerprints, transcription alignment, deduplication and group-based holdout exclusion. |
| 12.11 | Ran 64 regression tests and all existing domain fixture commands. Reproduced the Phase 11.7 consolidated and layout metrics after implementation. The release evaluation separates automatic metrics, synthetic replay, reviewed output, contextual application and training export. |

The owner repository contains 77 pending requests and zero genuine feedback decisions. Supplier policy changes, active owner knowledge and independently measured generalization remain open.
