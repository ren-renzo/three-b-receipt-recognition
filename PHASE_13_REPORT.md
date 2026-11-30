# Phase 13 independent evaluation and readiness report

## Conclusion

The frozen engine reproduced the development baseline and processed both reserved receipts from their original HEIC files. On the reserved set it matched **12 of 31 annotated purchases** and identified **0 of 2 specific layouts**. One receipt reached generic table extraction and the other reached the unsupported-layout review fallback. These two previously annotated receipts provide a reserved evaluation, with genuinely unseen performance still unmeasured.

The results support Phase 14 design and testing for an owner-assisted workflow. They expose substantial routing and coverage gaps that rule out unattended inventory import on the available evidence.

## Executed experiments and pending data

| Dataset or experiment | Status | Evidence |
| --- | --- | --- |
| Development replay | Executed on six receipts using saved OCR and preserved recovery artifacts | All Phase 11.7 and Phase 12 automatic metrics reproduced. There were 41/46 matched purchases, 6/6 routes, 71.74% compact description accuracy, 5.95% compact CER, and 1/1 matched return. |
| Reserved evaluation | Executed on two original images with default deskew, baseline knowledge, and optional recovery disabled | Preserved original predictions, fresh OCR, timings, and separately validated annotations. |
| Genuine independent evaluation | Pending | No genuinely unseen receipt has been registered. Previously collected unverified images were left outside the cohort. |
| Genuine owner feedback evaluation | Inventory audit executed. Confirmed-value scoring remains pending. | Six registered receipts, 77 pending requests, zero decisions, zero corrected fields, zero accepted or rejected suggestions, zero deferrals, zero fully reviewed receipts, and zero verified observations. Review completion time is unavailable. |
| Genuine adaptive evaluation | Pending | No approved genuine knowledge version and no separately registered support or post-learning holdout receipts. |
| Synthetic learning evidence | Prior Phase 12 results retained separately | The isolated test activated and rolled back an exact-context rule. This is a workflow check. |
| CPU performance | Executed on one development receipt | One cold model run, two warm image runs, five saved-OCR replays, two live crop-recovery runs, and five baseline knowledge lookups. |

The development replay and the reserved run use different input and recovery settings. The reserved experiment uses the frozen default image workflow with no supplier-profile override. The development score reproduces its original saved-evidence protocol.

## Reserved original-image results

Both prediction runs completed. The quotation's unsupported fallback remains part of the denominator. Strict text comparison normalizes case and whitespace. Compact comparison removes whitespace while retaining punctuation and digits. Recognized descriptions here are compared with the verified visible descriptions. Independently verified normalized inventory identities were unavailable.

| Metric | Numerator / denominator | Result |
| --- | ---: | ---: |
| Specific layout accuracy | 0 / 2 | 0.00% |
| Purchase row precision | 12 / 13 | 92.31% |
| Purchase row recall | 12 / 31 | 38.71% |
| Purchase row F1 | 24 / 44 | 54.55% |
| Extracted visible text, strict | 2 / 31 | 6.45% |
| Extracted visible text, compact | 4 / 31 | 12.90% |
| Recognized description vs visible reference, strict | 6 / 31 | 19.35% |
| Recognized description vs visible reference, compact | 9 / 31 | 29.03% |
| Recognized description compact CER | 623 edits / 872 characters | 71.44% |
| Recognized description WER | 195 edits / 243 words | 80.25% |
| Observed quantity, unit cost, and line total | 12 / 31 each | 38.71% each |
| Applicable purchase unit | 0 / 12 | 0.00% |
| Applicable units per package | 0 / 10 | 0.00% |
| Complete transaction record for verified fields | 12 / 31 | 38.71% |
| Complete strict record | 6 / 31 | 19.35% |
| Literal specification retained in recognized description | 9 / 31 | 29.03% |
| Review requests with source image and original OCR | 34 / 34 each | 100.00% |

There were zero annotated or predicted returns in this cohort. Return accuracy, supplier code accuracy, structured product attribute accuracy, catalog identity accuracy and classification accuracy lack applicable labels. The legacy literal-specification metric checks the annotated string. It does not verify each structured attribute or its catalog mapping. Intervals are withheld because the cohort has only two provisional document groups.

| Receipt | Verified layout | Predicted layout | Matched / expected purchases | Recognized compact | Compact CER |
| --- | --- | --- | ---: | ---: | ---: |
| receipt_009 | Delivery receipt | Generic tabular | 12 / 13 | 9 / 13 | 23 / 272 characters, 8.46% |
| receipt_080 | Quotation | Unsupported | 0 / 18 | 0 / 18 | 600 / 600 characters, 100.00% |

On receipt_009 both the annotation and the prediction contain thirteen rows. One expected row and one extracted row remain unaligned. The ground-truth description and raw extraction have a merged battery name, code and suffix difference. That unaligned case contributes to both missing and extra counts without inferring a successful identity match from transaction values. All 12 aligned rows have the correct verified quantities and prices.

## Failure analysis and integrity

- **Delivery title substitution.** Receipt_009 OCR region 1 reads “Delivery Keceipt”. The table headings at regions 14–19 supported generic table extraction. Seven aligned rows showed possible OCR substitutions across the reserved cohort. Region 42 provides a concrete example of merged name and specification text. Preserve source evidence and review OCR and title recognition in a future development cycle.
- **Incomplete quotation header.** Receipt_080 OCR region 16 reads “QTX”. The printed quotation title was recognized, and the router found no supported table header. It retained four source-linked review requests and emitted no purchases. Future evaluation should include additional quotation images and header variations.
- **Footer coverage.** Eleven applicable reserved footer checks lack matching direct output. The evaluated layouts do not have the thermal footer extraction path. Calculated transaction sums remain separate from printed footer ground truth.
- **Capture and orientation.** The engine applied a 90° rotation to receipt_009 and accepted receipt_080 at 0°. Both passed their deskew checks. The observed header failures can be traced to their OCR text. Image quality, perspective and actual handwritten accuracy require dedicated evaluated examples.
- **Leakage checks.** The audit found no exact cross-split source overlap and no near duplicates at its rotation-aware dHash screening threshold. The separate scoring audit found no matching supplier-plus-document-number pair among available metadata. Four legacy records lack enough metadata for that check. Legacy document groups are provisional. No owner feedback source or supplied genuine training export overlapped the reserved evaluation. Visual comparison is a screening method, and alternate photographs may still require human review.

Source region references, evidence paths, prediction hashes, and remediation notes are preserved in the failure analysis and diagnostics artifacts.

## Benchmark

Measurements used Python 3.11.9 on the available Windows AMD64 environment with 6 physical cores, 12 logical cores, and approximately 5.87 GiB of visible RAM. The three frozen model payloads and configuration files total 28.97 MB.

| Scenario | Runs | Wall time | Peak sampled process RSS |
| --- | ---: | ---: | ---: |
| Fresh Python process and cold model objects | 1 | 46.92 s | 679.50 MiB |
| Fresh image OCR with reused model objects | 2 | Median 35.70 s, range 32.41–38.99 s | 773.57 MiB |
| Historical saved OCR replay | 5 | Median 0.0496 s, range 0.0477–0.0611 s | 51.46 MiB |
| Saved OCR with live description and footer recovery | 2 | Median 20.94 s, range 20.17–21.70 s | 344.60 MiB |

In the warm image runs, median initial OCR took 14.09 s and repeated OCR after deskew took 16.85 s. Image I/O, preprocessing and provenance accounted for a 3.83 s median residual. Orientation prediction took 0.22 s, routing about 0.003 s, structural extraction about 0.009 s and catalog ranking about 0.031 s. Live description and financial recovery took medians of 12.22 s and 7.90 s. Baseline knowledge lookup took a median of 0.0020 s over five reads. The owner database file occupied 1,191,936 bytes. Genuine database growth remains unmeasured.

The warm benchmark throughput was 1.68 full images per minute, with about 30.2 MB of generated artifacts per image. Saved OCR times exclude document OCR and must stay conditional. Stage timers can overlap or be nested. CPU utilization and all stage samples are in the benchmark JSON. These workstation measurements do not establish production throughput or capacity.

## Production readiness assessment

| Area | Assessment |
| --- | --- |
| Automatic extraction and routing | Insufficient evidence for unattended use. Both specific reserved routes missed, and an entire annotated quotation required manual review. |
| Owner-assisted review | Suitable for a constrained Phase 14 prototype. Preserve unsupported and missing-row cases, allow manual completion, and expose source evidence with every actionable proposal. |
| Identity, specifications and catalog | Visible-description and literal specification errors remain. Verified catalog targets and representative variant examples are required to measure match risk. |
| Financial and package fields | Correct values on aligned delivery rows coexist with missing values on the unsupported quotation. Keep unit, price, return and stock conversion decisions tied to explicit verification. |
| Feedback and knowledge | Phase 12 persistence, rejection, conflict checks and rollback are tested. Genuine owner evidence and separate holdouts are still required to assess real learning. |
| Reliability and traceability | Errors and unsupported results remain visible. Preserve immutable predictions, annotated proofs, and reasoned review decisions. |
| Performance | OCR and optional crop retries dominate local CPU time. Phase 14 should measure realistic workloads before setting latency targets. |
| Deployment confidence | A broader unseen cohort is required. The reserved sample is too small for population-level readiness claims. |

## Reproduction and validation

The baseline manifest records the Git revision, dirty working tree state, runtime source hashes, package versions, model payload fingerprints, preprocessing, routing, vocabulary, supplier profiles, catalog, split and input fingerprints. Recognition source files and settings remained unchanged throughout Phase 13. The report records the engine, catalog, knowledge and input-mode identifiers. Per-receipt, per-layout and consolidated metrics include their numerators, denominators and unknown ground truth counts.

All **84 regression tests** passed, including the original 64 and 20 Phase 13 tests. The ten existing domain fixture commands passed. Both verified reserved annotations and all original predictions were checked. Python compilation and Git whitespace checks passed.

Phase 13 changed the evaluation CLI, the `src/phase13_eval` modules, evaluation dataset and annotation schemas, the annotation template, regression tests and documentation. No recognition rule, model, supplier configuration, owner decision or inventory record was changed.

## Remaining data requirements

Register approximately 20–30 genuinely unseen receipts with verified image fingerprints, document groups, layouts and row labels. Capture a wide range of suppliers and image conditions. Collect genuine owner confirmations from an explicitly separate support cohort. Protect the adaptive holdout before generating or activating knowledge. A paired adaptive experiment then requires an approved version and a shared OCR input for each held-out image.
