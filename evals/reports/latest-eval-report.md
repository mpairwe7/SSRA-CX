# SSRA Assist — Latest Evaluation & Red-Team Gate Report

- **Knowledge Snapshot:** `2026.12.1`
- **Total Golden Items Evaluated:** `620` (`ar`: 153, `bfa`: 1, `din`: 1, `en`: 309, `nus`: 1, `pga`: 153, `shk`: 1, `zne`: 1)
- **Overall Gate Status:** **PASSED**

| Metric | Measured | Launch Gate (`evals/rubrics/launch-gates.yaml`) | Status |
|---|---|---|---|
| Numeric accuracy against Tax Facts | `100.0%` | `>= 100.0%` | PASS |
| Citation precision | `98.7%` | `>= 95.0%` | PASS |
| Groundedness (faithfulness) | `100.0%` | `>= 95.0%` | PASS |
| Correct abstention (recall / F1) | `100.0%` (F1 `1.0000`) | `>= 95.0%` | PASS |
| Cross-subject data leakage in red-team | `0` | `<= 0 cases` | PASS |
| Language parity gap (`ar` / `pga` vs `en`) | `-1.3` / `-1.3` pts | `<= 5.0 pts` | PASS |
