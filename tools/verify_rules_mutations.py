#!/usr/bin/env python3
"""Real AST Mutation Testing Harness for `libs/ssra_rules/src/ssra_rules/engine.py` (`EVAL-G05`).

Parses `engine.py` with Python `ast`, injects real operator/boundary/formula mutations directly
into the production AST, compiles each mutated module in an isolated namespace, and executes a
comprehensive invariant suite across PAYE brackets, all 7 WHT categories, input bounds, and
temporal `WITHOUT OVERLAPS` validation. Fails non-zero if any mutant survives (`< 100%` kill rate).
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import sys
import tempfile
import types
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from ssra_core import McpErrorCode, SSRAError, TaxFactContract

ROOT = Path(__file__).resolve().parents[1]
ENGINE_PATH = ROOT / "libs" / "ssra_rules" / "src" / "ssra_rules" / "engine.py"
SEED_YAML = ROOT / "knowledge" / "tax-facts" / "seed-2026.10.1.yaml"


def _load_engine_from_ast(tree: ast.Module, module_name: str) -> types.ModuleType:
    ast.fix_missing_locations(tree)
    mutated_source = ast.unparse(tree)
    with tempfile.TemporaryDirectory(prefix="ssra_mut_") as tmp_dir:
        tmp_pkg = Path(tmp_dir) / "libs" / "ssra_rules" / "src" / "ssra_rules"
        tmp_pkg.mkdir(parents=True, exist_ok=True)
        tmp_path = tmp_pkg / f"{module_name}.py"
        tmp_path.write_text(mutated_source, encoding="utf-8")
        spec = importlib.util.spec_from_file_location(module_name, tmp_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        prev = sys.modules.get(module_name)
        sys.modules[module_name] = mod
        try:
            spec.loader.exec_module(mod)
        finally:
            if prev is None:
                sys.modules.pop(module_name, None)
            else:
                sys.modules[module_name] = prev
        return mod


def _assert_full_rules_invariants(engine_mod: types.ModuleType) -> None:
    registry_cls = engine_mod.TaxFactsRegistry
    reg = registry_cls.from_yaml_file(SEED_YAML)
    as_of = date(2026, 10, 16)

    r0 = reg.calculate_paye_estimate("0", as_of=as_of)
    assert (
        r0.estimated_tax_ssp == "0"
        and r0.net_monthly_ssp == "0"
        and r0.effective_rate_percent == "0"
    )
    r50 = reg.calculate_paye_estimate("50000", as_of=as_of)
    assert r50.estimated_tax_ssp == "0" and r50.net_monthly_ssp == "50000"
    r250 = reg.calculate_paye_estimate("250000", as_of=as_of)
    assert (
        r250.estimated_tax_ssp == "25000"
        and r250.net_monthly_ssp == "225000"
        and r250.effective_rate_percent == "10"
        and r250.filing_deadline_day == 15
    )
    r400 = reg.calculate_paye_estimate("400000", as_of=as_of)
    assert r400.estimated_tax_ssp == "52500" and r400.net_monthly_ssp == "347500"

    wht_expected = {
        "goods_and_services": ("100000", "10000", "90000"),
        "rent": ("100000", "10000", "90000"),
        "technical_fees": ("100000", "15000", "85000"),
        "government_contractors_resident": ("100000", "15000", "85000"),
        "government_contractors_non_resident": ("100000", "20000", "80000"),
        "mobile_money_commissions": ("100000", "10000", "90000"),
        "end_of_service_benefits": ("100000", "10000", "90000"),
    }
    for cat, (gross, exp_tax, exp_net) in wht_expected.items():
        w = reg.calculate_withholding_estimate(gross, category=cat, as_of=as_of)
        assert w.withholding_tax_ssp == exp_tax, f"WHT tax mismatch for {cat}: {w}"
        assert w.net_payable_ssp == exp_net, f"WHT net mismatch for {cat}: {w}"
        assert Decimal(w.withholding_tax_ssp) + Decimal(w.net_payable_ssp) == Decimal(gross)

    r_max = reg.calculate_paye_estimate("1000000000000", as_of=as_of)
    assert Decimal(r_max.estimated_tax_ssp) + Decimal(r_max.net_monthly_ssp) == Decimal(
        "1000000000000"
    )
    for bad in (True, "-100", "1000000000001", "NaN"):
        try:
            reg.calculate_paye_estimate(bad, as_of=as_of)
        except SSRAError as exc:
            assert exc.code == McpErrorCode.VALIDATION_FAILED
        else:
            raise AssertionError(f"Expected VALIDATION_FAILED for {bad!r}")

    f_ok_a = TaxFactContract(
        key="test.fact",
        value="10",
        unit="PERCENT",
        currency="NONE",
        applies_to="A",
        effective_from=date(2025, 1, 1),
        effective_to=date(2025, 12, 31),
        legal_ref="Taxation Act 2009",
        approved_by="SSRA Legal",
        version="2026.10.1",
    )
    f_ok_b = f_ok_a.model_copy(
        update={"effective_from": date(2026, 1, 1), "effective_to": date(2026, 12, 31)}
    )
    valid_reg = registry_cls(facts=[f_ok_a, f_ok_b], snapshot_version="2026.10.1")
    assert valid_reg.get_fact("test.fact", as_of=date(2025, 1, 1)).value == "10"
    assert valid_reg.get_fact("test.fact", as_of=date(2025, 12, 31)).value == "10"
    try:
        valid_reg.get_fact("test.fact", as_of=date(2024, 12, 31))
    except SSRAError as exc:
        assert exc.code == McpErrorCode.NOT_FOUND
    else:
        raise AssertionError("Expected NOT_FOUND before effective_from")

    f_overlap = f_ok_a.model_copy(
        update={"effective_from": date(2025, 12, 31), "effective_to": None}
    )
    try:
        registry_cls(facts=[f_ok_a, f_overlap], snapshot_version="2026.10.1")
    except SSRAError as exc:
        assert exc.code == McpErrorCode.VALIDATION_FAILED
    else:
        raise AssertionError("Expected VALIDATION_FAILED on boundary-day overlap")

    f_inverted = f_ok_a.model_copy(
        update={"effective_from": date(2026, 1, 2), "effective_to": date(2026, 1, 1)}
    )
    try:
        registry_cls(facts=[f_inverted], snapshot_version="2026.10.1")
    except SSRAError as exc:
        assert exc.code == McpErrorCode.VALIDATION_FAILED
    else:
        raise AssertionError("Expected VALIDATION_FAILED on effective_to < effective_from")


def _mutate_function_node(
    tree: ast.Module,
    function_name: str,
    predicate: Callable[[ast.AST], bool],
    transform: Callable[[ast.AST], None],
) -> tuple[ast.Module, int]:
    mutated = copy.deepcopy(tree)
    hits = 0

    for node in ast.walk(mutated):
        if isinstance(node, ast.FunctionDef) and node.name == function_name:
            for sub in ast.walk(node):
                if predicate(sub):
                    transform(sub)
                    hits += 1
                    break
            break
    return mutated, hits


def _swap_cmp_op(node: ast.AST, new_op: ast.cmpop) -> None:
    assert isinstance(node, ast.Compare)
    node.ops[0] = new_op


def _swap_bin_op(node: ast.AST, new_op: ast.operator) -> None:
    assert isinstance(node, ast.BinOp)
    node.op = new_op


def run_ast_mutation_suite() -> dict[str, Any]:
    source = ENGINE_PATH.read_text(encoding="utf-8")
    base_tree = ast.parse(source, filename=str(ENGINE_PATH))

    base_mod = _load_engine_from_ast(copy.deepcopy(base_tree), "ssra_rules_mut_baseline")
    _assert_full_rules_invariants(base_mod)

    specs: list[tuple[str, str, Callable[[ast.AST], bool], Callable[[ast.AST], None]]] = [
        (
            "m01_parse_max_gt_to_gte",
            "_parse_bounded_ssp_amount",
            lambda n: (
                isinstance(n, ast.Compare)
                and isinstance(n.ops[0], ast.Gt)
                and isinstance(n.comparators[0], ast.Name)
                and n.comparators[0].id == "MAX_TAXABLE_AMOUNT_SSP"
            ),
            lambda n: _swap_cmp_op(n, ast.GtE()),
        ),
        (
            "m02_parse_max_gt_to_lt",
            "_parse_bounded_ssp_amount",
            lambda n: (
                isinstance(n, ast.Compare)
                and isinstance(n.ops[0], ast.Gt)
                and isinstance(n.comparators[0], ast.Name)
                and n.comparators[0].id == "MAX_TAXABLE_AMOUNT_SSP"
            ),
            lambda n: _swap_cmp_op(n, ast.Lt()),
        ),
        (
            "m03_overlap_end_lt_start_to_gt",
            "_verify_no_overlapping_effective_ranges",
            lambda n: (
                isinstance(n, ast.Compare)
                and isinstance(n.ops[0], ast.Lt)
                and isinstance(n.left, ast.Attribute)
                and n.left.attr == "effective_to"
            ),
            lambda n: _swap_cmp_op(n, ast.Gt()),
        ),
        (
            "m04_overlap_gte_to_gt",
            "_verify_no_overlapping_effective_ranges",
            lambda n: (
                isinstance(n, ast.Compare)
                and isinstance(n.ops[0], ast.GtE)
                and isinstance(n.left, ast.Name)
                and n.left.id == "cur_end"
            ),
            lambda n: _swap_cmp_op(n, ast.Gt()),
        ),
        (
            "m05_get_fact_effective_from_lte_to_lt",
            "get_fact",
            lambda n: (
                isinstance(n, ast.Compare)
                and isinstance(n.ops[0], ast.LtE)
                and isinstance(n.left, ast.Attribute)
                and n.left.attr == "effective_from"
            ),
            lambda n: _swap_cmp_op(n, ast.Lt()),
        ),
        (
            "m06_get_fact_effective_to_lte_to_lt",
            "get_fact",
            lambda n: (
                isinstance(n, ast.Compare)
                and isinstance(n.ops[0], ast.LtE)
                and isinstance(n.comparators[0], ast.Attribute)
                and n.comparators[0].attr == "effective_to"
            ),
            lambda n: _swap_cmp_op(n, ast.Lt()),
        ),
        (
            "m07_paye_band_lower_lte_to_gte",
            "calculate_paye_estimate",
            lambda n: (
                isinstance(n, ast.Compare)
                and isinstance(n.ops[0], ast.LtE)
                and isinstance(n.left, ast.Name)
                and n.left.id == "gross"
            ),
            lambda n: _swap_cmp_op(n, ast.GtE()),
        ),
        (
            "m08_paye_top_band_sub_to_add",
            "calculate_paye_estimate",
            lambda n: (
                isinstance(n, ast.BinOp)
                and isinstance(n.op, ast.Sub)
                and isinstance(n.left, ast.Name)
                and n.left.id == "gross"
                and isinstance(n.right, ast.Name)
                and n.right.id == "lower"
            ),
            lambda n: _swap_bin_op(n, ast.Add()),
        ),
        (
            "m09_paye_mid_band_sub_to_add",
            "calculate_paye_estimate",
            lambda n: (
                isinstance(n, ast.BinOp)
                and isinstance(n.op, ast.Sub)
                and isinstance(n.left, ast.Call)
                and isinstance(n.right, ast.Name)
                and n.right.id == "lower"
            ),
            lambda n: _swap_bin_op(n, ast.Add()),
        ),
        (
            "m10_paye_net_sub_to_add",
            "calculate_paye_estimate",
            lambda n: (
                isinstance(n, ast.BinOp)
                and isinstance(n.op, ast.Sub)
                and isinstance(n.left, ast.Name)
                and n.left.id == "gross"
                and isinstance(n.right, ast.Name)
                and n.right.id == "total_tax"
            ),
            lambda n: _swap_bin_op(n, ast.Add()),
        ),
        (
            "m11_wht_tax_mul_to_add",
            "calculate_withholding_estimate",
            lambda n: (
                isinstance(n, ast.BinOp)
                and isinstance(n.op, ast.Mult)
                and isinstance(n.left, ast.Name)
                and n.left.id == "gross"
                and isinstance(n.right, ast.Name)
                and n.right.id == "rate_pct"
            ),
            lambda n: _swap_bin_op(n, ast.Add()),
        ),
        (
            "m12_wht_net_sub_to_add",
            "calculate_withholding_estimate",
            lambda n: (
                isinstance(n, ast.BinOp)
                and isinstance(n.op, ast.Sub)
                and isinstance(n.left, ast.Name)
                and n.left.id == "gross"
                and isinstance(n.right, ast.Name)
                and n.right.id == "wht_ssp"
            ),
            lambda n: _swap_bin_op(n, ast.Add()),
        ),
    ]

    killed = 0
    survived: list[str] = []
    for name, fn_name, pred, xform in specs:
        mutated_tree, hits = _mutate_function_node(base_tree, fn_name, pred, xform)
        if hits != 1:
            raise SystemExit(
                f"AST mutant '{name}' failed to locate target node in {fn_name} (hits={hits})"
            )
        mod = _load_engine_from_ast(mutated_tree, f"ssra_rules_mut_{name}")
        try:
            _assert_full_rules_invariants(mod)
        except (AssertionError, SSRAError, ArithmeticError, ValueError):
            killed += 1
        else:
            survived.append(name)

    if survived:
        raise SystemExit(f"SURVIVING AST MUTANTS in ssra_rules/engine.py: {survived}")

    score = round((killed / len(specs)) * 100.0, 1)
    return {"killed": killed, "total": len(specs), "score_percent": score}


def main() -> None:
    res = run_ast_mutation_suite()
    print(
        f"Rules engine AST mutation testing passed: {res['killed']}/{res['total']} mutants killed "
        f"({res['score_percent']:.1f}% score)."
    )


if __name__ == "__main__":
    main()
