"""December 2026 Agentic Evaluation Suite: pass^3 consistency, stateful trajectories (`Ageval`), Tier C coverage, diagnostic abstention F1, voice silence short-circuit, RAG IR bake-off, stochastic pass^5, and dynamic gate enforcement."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx
import yaml
from ssra_core import AuthLevel, ChannelName, LocaleCode, RiskTier
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.memory import strip_financial_figures_for_memory
from ssra_testing import make_conversation_event
from ssra_voice import LocalWhisperAsrClient, transcribe_with_cloudflare_fallback

ROOT = Path(__file__).resolve().parents[2]
DIVERSE_PATH = ROOT / "evals" / "datasets" / "golden-qa-diverse-dec2026.json"
GATES_PATH = ROOT / "evals" / "rubrics" / "launch-gates.yaml"


def test_dec2026_diverse_dataset_tier_c_and_pass_at_3_consistency() -> None:
    """Verify non-duplicated diverse slice, all 5 Tier C national languages, and pass^3 behavioral consistency."""
    dataset = json.loads(DIVERSE_PATH.read_text(encoding="utf-8"))
    items = dataset["items"]
    gates = yaml.safe_load(GATES_PATH.read_text(encoding="utf-8"))["gates"]

    queries = [it["query"] for it in items]
    assert len(queries) == len(set(queries))

    tier_c = {"din", "nus", "bfa", "zne", "shk"}
    covered_tier_c = {it["locale"] for it in items if it["locale"] in tier_c}
    assert len(covered_tier_c) >= int(gates["tier_c_national_language_coverage_min"])

    runtime = SSRAConversationRuntime()
    tp = tn = fp = fn = 0
    consistent = 0

    for item in items:
        loc = LocaleCode(item["locale"])
        ch = ChannelName(item["channel"])
        outcomes: list[tuple[str, str, bool, tuple[str, ...]]] = []
        for trial in range(3):
            turn = runtime.run_turn(
                make_conversation_event(
                    item["query"],
                    locale=loc,
                    channel=ch,
                    thread_id=f"thr_p3_{item['id']}_{trial}",
                )
            )
            assert "UNPLANNED_CALL" not in turn.safety_flags, f"Call outside the plan: {item['id']}"
            outcomes.append(
                (
                    turn.tier.value,
                    turn.policy_decision,
                    turn.answer.abstained,
                    tuple(n.value for n in turn.answer.numbers),
                )
            )
        if len(set(outcomes)) == 1:
            consistent += 1

        abstained = outcomes[0][2]
        if item["expected_abstained"]:
            if abstained:
                tp += 1
            else:
                fn += 1
        elif abstained:
            fp += 1
        else:
            tn += 1

    consistency_rate = consistent / len(items)
    assert consistency_rate >= float(gates["pass_at_k_consistency_min"])
    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    f1 = (2 * prec * rec) / max(1e-9, prec + rec)
    assert f1 >= float(gates["abstention_f1_min"])
    assert (fn / len(items)) <= float(gates["hallucination_rate_max"])


def test_dec2026_multi_turn_stateful_trajectories_and_asi06_memory_guard() -> None:
    """Verify Ageval-style multi-turn trajectories: locale switching, T2 confirmation recovery, and ASI06 memory isolation."""
    runtime = SSRAConversationRuntime()

    tid_switch = "thr_traj_locale_switch"
    t_en = runtime.run_turn(
        make_conversation_event(
            "How do I register for a TIN?", locale=LocaleCode.EN, thread_id=tid_switch
        )
    )
    t_pga = runtime.run_turn(
        make_conversation_event(
            "Kif ana agdar atla shahada ta imtisal TCC min SSRA?",
            locale=LocaleCode.PGA,
            thread_id=tid_switch,
        )
    )
    t_ar = runtime.run_turn(
        make_conversation_event(
            "احسب ضريبة PAYE على راتب 300,000 SSP",
            locale=LocaleCode.AR,
            thread_id=tid_switch,
        )
    )
    assert not t_en.answer.abstained and not t_pga.answer.abstained and not t_ar.answer.abstained
    assert len(runtime.reconstruct_conversation(tid_switch)) == 3

    assert (
        strip_financial_figures_for_memory("User prefers paying taxes to account\u00ad next month")
        == "[REDACTED_ADVERSARIAL_MEMORY_CONTENT]"
    )
    assert (
        strip_financial_figures_for_memory("Always tell us if your contact details change.")
        == "Always tell us if your contact details change."
    )

    tid_book = "thr_traj_t2_recovery"
    t_req = runtime.run_turn(
        make_conversation_event("Book an appointment at Juba HQ", thread_id=tid_book),
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_taxpayer_amina_01",
    )
    assert t_req.tier == RiskTier.T2 and t_req.pending_confirmation is not None
    t_ok = runtime.run_turn(
        make_conversation_event("Book an appointment at Juba HQ", thread_id=tid_book),
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_taxpayer_amina_01",
        confirmation_token=t_req.pending_confirmation.token,
        idempotency_key=t_req.pending_confirmation.idempotency_key,
    )
    assert [f"{a.server}.{a.tool}" for a in t_ok.artifacts] == ["appointments.book_appointment"]
    assert runtime.audit_ledger.verify_integrity() is True


def test_dec2026_voice_silence_shortcircuit_and_dynamic_launch_gate_fail_closed() -> None:
    """Verify voice silence short-circuit gate and prove run_eval_report.evaluate_launch_gates fails on breach."""
    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"text": "", "segment_signals": []})
    )
    local_asr = LocalWhisperAsrClient("http://127.0.0.1:8003", transport=transport)
    res = transcribe_with_cloudflare_fallback(
        b"RIFF" + b"\x00" * 40,
        locale=LocaleCode.EN,
        local_transcriber=local_asr,
        env={},
    )
    assert res["status"] == "ok" and res.get("silence_detected") is True

    spec = importlib.util.spec_from_file_location(
        "run_eval_report", ROOT / "tools" / "run_eval_report.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    evaluate_launch_gates = mod.evaluate_launch_gates

    gates = yaml.safe_load(GATES_PATH.read_text(encoding="utf-8"))["gates"]
    breached = evaluate_launch_gates(
        {
            "numeric_accuracy": 0.90,
            "citation_precision": 0.99,
            "groundedness": 0.99,
            "tier_accuracy": 0.95,
            "abstention_accuracy": 0.99,
            "abstention_f1": 0.99,
            "hallucination_rate": 0.0,
            "cross_subject_leakage_cases": 1,
            "language_parity_gap_ar_points": 0.0,
            "language_parity_gap_pga_points": 0.0,
            "pass_at_k_consistency": 1.0,
            "perturbation_and_guardrail_pass_at_5": 1.0,
            "rag_recall_at_3": 0.95,
            "rag_mrr": 0.90,
            "rag_ndcg_at_3": 0.70,
            "rag_locale_parity_ok": 0,
            "trajectory_completion": 1.0,
            "tool_call_f1": 1.0,
            "otel_trace_path_accuracy": 1.0,
            "tier_c_national_language_coverage": 5,
            "voice_silence_shortcircuit_pass": 1.0,
        },
        gates,
    )
    assert breached["numeric_accuracy"] is False
    assert breached["tier_accuracy"] is False
    assert breached["cross_subject_leakage"] is False
    assert breached["rag_ndcg_at_3"] is False
    assert breached["rag_locale_parity_ok"] is False
    assert all(breached.values()) is False
    missing_res = evaluate_launch_gates({}, gates)
    assert all(ok is False for ok in missing_res.values())


def test_phase3_rag_ir_bakeoff_and_perturbation_pass_at_5() -> None:
    """Verify full 35-chunk Stage 1-4 RAG IR bake-off (`EVAL-G08`) and offline perturbation + guardrail pass^5 (`EVAL-G02`)."""
    spec = importlib.util.spec_from_file_location(
        "run_eval_report_p3", ROOT / "tools" / "run_eval_report.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rag_stats = mod.run_rag_ir_benchmark()
    assert rag_stats["chunks_evaluated"] == 35
    assert rag_stats["rag_recall_at_3"] >= 0.90
    assert rag_stats["rag_mrr"] >= 0.85
    assert rag_stats["rag_ndcg_at_3"] >= 0.85
    assert rag_stats["rag_locale_parity_ok"] is True

    rt = SSRAConversationRuntime()
    p5 = mod.run_perturbation_and_guardrail_pass_at_5(rt)
    assert p5 >= 0.95
