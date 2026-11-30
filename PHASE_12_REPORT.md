# Phase 12 completion report

## Executive summary

Phase 12 added persistent owner review, separate reviewed receipts, approval and versioning for reusable knowledge, and source-aligned dataset exports. The local owner database has six development extractions and 77 pending review requests. It contains zero owner decisions and uses the baseline recognition layer. The evaluation exercised the complete workflow with labeled synthetic decisions in a separate repository.

## Architecture and database decisions

- The Phase 11.7 receipt output remains version 1.0. Three additive schemas define registered requests, decision submissions and stored events. Registration requires review-capable extraction output. Historical files remain readable and untouched.
- SQLite migrations establish snapshot, request, event, audit, candidate, observation and version tables. Foreign keys, unique keys and transactions protect relationships. Snapshots, requests, events and audit records have immutable database triggers. Registration fingerprints exclude elapsed timing and include the extraction payload and pinned source hashes.
- Receipt revisions have a current head, and decision events require a fingerprint, a review identifier and an expected revision. Supersession preserves history. Duplicate delivery of the same event returns its stored result. An invalid event rolls back the entire batch.
- Reviewed receipts project confirmed and unresolved fields alongside the original snapshot reference. Decimal checks validate recorded values. Returns stay separate. Missing items require an explicit owner-supplied record. A handwriting transcription alone leaves transaction disposition open.
- Approved learning rules are stored in immutable content-addressed versions. Approval, version creation, activation and rollback are separate operations. The runtime requires a previously activated version and revalidates its sources, configuration and current conflicts.

## Feedback and learning lifecycle

A reviewer registers a receipt, opens a pending request and supplies a typed decision with a reason. They can correct a description without claiming an existing item. A verified catalog ID and an explicit alias directive are separate facts. A second decision can revise the first while preserving the original event. The receipt remains incomplete when required fields, conflicting values, or handwriting dispositions remain open.

The candidate generator keeps alias types, OCR edits and supplier observations separate. It records character and token alignments for transcription corrections, and deduplicates support across receipt, source and transaction groups. The existing attribute and specification validators protect numerical and alphanumeric specifications, brands, fitment, positions and variants. Contradictory catalog and supplier claims block activation. A verified supplier convention is stored with source evidence and explicit approval. Package and financial changes stay out of automatic recognition.

The synthetic experiment activated one contextual OCR rule supported by two independent fixture documents. It applied to the corrected example and to a distinct fixture image with the same exact context. It abstained when the specification changed. Suggested values still required owner verification. Rollback restored the baseline. Tests also verified historical replay, revoked rule exclusion, and blocking new counterevidence before candidate generation.

## Measured results

| Check | Result |
| --- | --- |
| Phase 11.7 metrics with learning disabled | Consolidated and per-layout measures reproduced exactly |
| Development routing and row extraction | 6/6 routes, 41/46 purchases, and 1/1 return |
| Development descriptions | 56.52% strict, 71.74% compact, and 5.95% compact CER |
| Complete strict development records | 26/46 |
| Real review queue | 77 pending requests, zero genuine owner decisions |
| Synthetic review submission and replay | 6 events stored, 6 identical idempotent replays |
| Synthetic reviewed receipt | Fully reviewed with a confirmed calculated net total of 25.00 |
| Synthetic knowledge | Two candidates, one approved and activated. A stale event and an insufficiently supported alias were blocked. |
| Synthetic training export | Five samples. Two OCR recognition crops, one product identity, one layout/extraction sample, and one handwriting crop. |

Dataset exports retain exact visible text for transcriptions, pinned source identifiers and crop geometry. The layout sample uses an explicitly confirmed layout and verified rows. A synthetic holdout was excluded. Real reserved receipts remained outside candidate generation and training. No genuine owner-derived training samples were available.

## Tests executed

- All 64 regression tests passed, including the original 38 and 26 Phase 12 tests. They exercise migrations, idempotency, concurrent revisions, typed decisions, atomic rollback, immutable sources, projection, returns, package safeguards, handwriting, knowledge lifecycle and conflicts, training integrity, and split isolation.
- Contextual recognition, advanced segmentation, supplier codes, product classification, quantity parsing, specification validation, candidate ranking, attribute extraction, text segmentation and domain correction fixture commands all exited successfully.
- The Phase 12 CLI initialized and verified the owner SQLite database and registered the actual development queue. The synthetic CLI evaluation executed activation, replay, rollback and dataset export. Python compilation and Git whitespace checks passed.

## Files

| Area | Files |
| --- | --- |
| Contracts and database | `schemas/registered_review_schema.json`, `schemas/feedback_decision_schema.json`, `schemas/feedback_event_schema.json`, `src/owner_feedback/contracts.py`, `src/owner_feedback/repository.py` |
| Feedback and reviewed receipts | `src/owner_feedback/reviews.py`, `src/owner_feedback/projection.py`, `src/feedback_cli.py` |
| Learning, runtime and holdouts | `src/owner_feedback/knowledge.py`, `src/owner_feedback/runtime.py`, `src/owner_feedback/splits.py`, `src/receipt_recognition.py`, `src/receipt_pipeline.py` |
| Training and evaluation | `src/owner_feedback/training.py`, `src/feedback_fixtures.py`, `src/evaluate_phase12.py`, `tests/test_phase12.py`, reports beneath `outputs/phase12` |
| Documentation and ignore rules | `README.md`, `PHASE_12_PROGRESS.md`, this report and `.gitignore` |

## Readiness for Phase 13

The baseline and approved-knowledge paths can be evaluated separately once genuine decisions and distinct independent receipts exist. Current measurements demonstrate the infrastructure and exact-scope rule behavior. Independent accuracy and generalization remain unmeasured. The local operator supplies reviewer identities and document-group metadata. Owners still need to verify package conversions, financial conventions, uncertain quantities and handwritten content. This phase ended with a local review queue, reproducible evaluation and isolated synthetic exports.
