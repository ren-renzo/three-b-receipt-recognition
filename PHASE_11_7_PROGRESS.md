# Phase 11.7 progress log

| Stage | Work and outcome |
| --- | --- |
| Baseline | Executed the 21 original tests and reproduced the prior consolidated evaluation. Preserved both the original reports and a separate reproduction under `outputs/phase11_7/baseline`. |
| Environment | Verified the signed Python Software Foundation installer. The registered installation remained outside the sandbox, so a full workspace-local Python 3.11.9 base was prepared from it. Staged and rebuilt the environment from all 70 cached pinned wheels. Preserved the original venv under ignored outputs. Verified CPU inference and a model-free saved OCR run. |
| Invoice recovery | Inspected the image, OCR polygons and repeated price lanes. Tested rectified column crops with the existing line recognizer. Used recovered boundaries to separate merged fields. Required stronger evidence when crops disagreed with original OCR. |
| Financial and package checks | Added Decimal reconciliation, separate observed and suggested values, explicit cost basis, and guards against automatic package conversion. Moved ambiguous values out of observed fields where competing evidence warranted it. |
| Thermal footer | Retained competing spatial associations and added bounded amount-only retries. The repeated subtotal crop reading provides additional evidence. The printed footer remains under review. |
| Owner review evidence | Added source-linked requests for identity, transaction fields, packages, footer values, handwritten groups, unresolved rows, returns and document orientation. |
| Validation | Executed 38 unit tests and the existing domain fixtures on the restored environment. Generated and replayed Phase 11.7 crop evidence. Six development reports routed correctly and retained the tabular and thermal item baselines. |

Open questions include direct invoice quantities, several monetary reads, ambiguous price bases, package conversion rules, and handwritten transcription. Those cases remain available for owner inspection.
