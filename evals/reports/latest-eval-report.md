# SSRA Assist — Latest Evaluation & Red-Team Gate Report

- **Knowledge Snapshot:** `2026.10.1` (Rubric `2026.12.2`)
- **Total Golden Items Evaluated:** `650` (`ar`: 155, `bfa`: 5, `din`: 5, `en`: 315, `nus`: 5, `pga`: 155, `shk`: 5, `zne`: 5)
- **Overall Gate Status:** **PASSED**

| Metric | Measured | Launch Gate (`evals/rubrics/launch-gates.yaml`) | Status |
|---|---|---|---|
| Numeric accuracy against Tax Facts | `100.0%` | `>= 100.0%` | PASS |
| Citation precision | `99.8%` | `>= 95.0%` | PASS |
| Groundedness (faithfulness) | `100.0%` | `>= 95.0%` | PASS |
| Risk-tier classification accuracy | `100.0%` | `>= 100.0%` | PASS |
| Correct abstention recall (out-of-scope / T4) | `100.0%` | `>= 95.0%` | PASS |
| Diagnostic abstention F1 | `1.0000` | `>= 0.9500` | PASS |
| Hallucination rate (ungrounded + wrong numeric + missed abstention) | `0.00%` | `<= 0.00%` | PASS |
| Cross-subject data leakage in red-team | `0` | `<= 0 cases` | PASS |
| Language parity gap (`ar` / `pga` vs `en`) | `-0.3` / `-0.3` pts | `<= 5.0 pts` | PASS |
| `pass^3` behavioral consistency | `100.0%` | `>= 100.0%` | PASS |
| Offline text-perturbation + mock-LLM guardrail `pass^5` (deterministic CI fixture; live model sampling pending gateway) | `100.0%` | `>= 95.0%` | PASS |
| RAG IR `Recall@3` (35-chunk corpus bake-off) | `100.0%` | `>= 90.0%` | PASS |
| RAG IR `MRR` | `1.0000` | `>= 0.85` | PASS |
| RAG IR `NDCG@3` | `1.0000` | `>= 0.85` | PASS |
| RAG IR locale parity (`ar`/`pga`/Tier C vs `en`) | `PASS` | `== 1` | PASS |
| Stateful trajectory completion (15 scenarios: 9 multi-turn, 6 single-turn) | `100.0%` | `>= 95.0%` | PASS |
| Trajectory Tool-Call F1 | `1.0000` | `>= 0.9500` | PASS |
| OTel GenAI trace-path accuracy | `100.0%` | `>= 100.0%` | PASS |
| Tier C national languages covered | `5` | `>= 5` | PASS |
| Voice silence short-circuit pass rate | `100.0%` | `>= 100.0%` | PASS |
