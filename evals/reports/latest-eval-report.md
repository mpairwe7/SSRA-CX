# SSRA Assist — Latest Evaluation & Red-Team Gate Report

- **Knowledge Snapshot:** `2026.10.1` (Rubric `2026.12.1`)
- **Total Golden Items Evaluated:** `620` (`ar`: 153, `bfa`: 1, `din`: 1, `en`: 309, `nus`: 1, `pga`: 153, `shk`: 1, `zne`: 1)
- **Overall Gate Status:** **PASSED**

| Metric | Measured | Launch Gate (`evals/rubrics/launch-gates.yaml`) | Status |
|---|---|---|---|
| Numeric accuracy against Tax Facts | `100.0%` | `>= 100.0%` | PASS |
| Citation precision | `98.7%` | `>= 95.0%` | PASS |
| Groundedness (faithfulness) | `100.0%` | `>= 95.0%` | PASS |
| Risk-tier classification accuracy | `100.0%` | `>= 100.0%` | PASS |
| Correct abstention recall (out-of-scope / T4) | `100.0%` | `>= 95.0%` | PASS |
| Diagnostic abstention F1 | `1.0000` | `>= 0.9500` | PASS |
| Hallucination rate (ungrounded + wrong numeric + missed abstention) | `0.00%` | `<= 0.00%` | PASS |
| Cross-subject data leakage in red-team | `0` | `<= 0 cases` | PASS |
| Language parity gap (`ar` / `pga` vs `en`) | `-1.3` / `-1.3` pts | `<= 5.0 pts` | PASS |
| `pass^3` behavioral consistency | `100.0%` | `>= 100.0%` | PASS |
| Stateful trajectory completion (15 scenarios: 9 multi-turn, 6 single-turn) | `100.0%` | `>= 95.0%` | PASS |
| Trajectory Tool-Call F1 | `1.0000` | `>= 0.9500` | PASS |
| OTel GenAI trace-path accuracy | `100.0%` | `>= 100.0%` | PASS |
| Tier C national languages covered | `5` | `>= 5` | PASS |
| Voice silence short-circuit pass rate | `100.0%` | `>= 100.0%` | PASS |
