#!/usr/bin/env python3
"""Deterministic IT Commissioner MVP Audit Evidence Pack Generator.

Assembles a zero-secret, machine-verifiable governance & security evidence dossier for
technical cross-examination by the IT Commissioner of South Sudan, SSRA Legal/SecOps,
the National Communication Authority (NCA), and the National Audit Chamber.

Usage:
    python3 tools/generate_commissioner_audit_pack.py --output /tmp/opencode/ssra-audit-pack.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _sha256_file(path: Path) -> str:
    if not path.exists():
        return "MISSING"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_head_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return out.strip()
    except Exception:
        return "UNKNOWN"


def _git_head_commit_timestamp() -> str:
    try:
        out = subprocess.check_output(
            ["git", "show", "-s", "--format=%cI", "HEAD"],  # noqa: S607
            cwd=ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return out.strip()
    except Exception:
        return datetime.now(tz=UTC).isoformat()


def _parse_open_questions(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Required governance open-questions register is missing: {path}")
    open_ids: list[str] = []
    closed_ids: list[str] = []
    row_re = re.compile(
        r"^\|\s*\*\*(OQ-\d{3})\*\*\s*\|.*?\|\s*(🔴\s*Open[^|]*|✅\s*Closed[^|]*)\s*\|"
    )
    for line in path.read_text(encoding="utf-8").splitlines():
        m = row_re.match(line.strip())
        if not m:
            continue
        oq_id, status = m.group(1), m.group(2)
        if "Closed" in status:
            closed_ids.append(oq_id)
        else:
            open_ids.append(oq_id)
    if not (open_ids or closed_ids):
        raise RuntimeError(f"Failed to parse any OQ rows from {path}")
    return {
        "open": open_ids,
        "closed": closed_ids,
        "open_count": len(open_ids),
        "closed_count": len(closed_ids),
    }


def _summarize_sarif(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"present": False, "error_count": -1, "warning_count": -1, "sha256": "MISSING"}
    data = json.loads(path.read_text(encoding="utf-8"))
    errors = 0
    warnings = 0
    for run in data.get("runs", []):
        for result in run.get("results", []):
            level = str(result.get("level", "")).lower()
            if level == "error":
                errors += 1
            elif level == "warning":
                warnings += 1
    return {
        "present": True,
        "error_count": errors,
        "warning_count": warnings,
        "sha256": _sha256_file(path),
    }


def _summarize_sbom(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"present": False, "component_count": 0, "sha256": "MISSING"}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        "present": True,
        "bom_format": data.get("bomFormat"),
        "spec_version": data.get("specVersion"),
        "component_count": len(data.get("components", [])),
        "sha256": _sha256_file(path),
    }


def _summarize_eval(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"present": False, "sha256": "MISSING"}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        "present": True,
        "dataset_total_items": data.get("dataset_total_items"),
        "metrics": data.get("metrics", {}),
        "sha256": _sha256_file(path),
    }


def build_commissioner_audit_pack(generated_at_utc: str | None = None) -> dict[str, Any]:
    """Assemble the complete, deterministic, zero-secret IT Commissioner audit evidence pack."""
    sbom_path = ROOT / "infra" / "observability" / "cyclonedx-sbom.json"
    slsa_path = ROOT / "infra" / "observability" / "slsa-provenance-v1.json"
    sarif_path = ROOT / "infra" / "observability" / "sast-dast-sarif-v2.1.0.json"
    eval_path = ROOT / "evals" / "reports" / "latest-eval-report.json"
    snap_path = ROOT / "knowledge" / "snapshot-manifest-2026.10.1.json"
    oq_path = ROOT / "docs" / "open-questions.md"

    oq_summary = _parse_open_questions(oq_path)
    adr_count = len(list((ROOT / "docs" / "adr").glob("00*.md")))

    body: dict[str, Any] = {
        "schema_version": "ssra-commissioner-audit-pack-v1.0",
        "generated_at_utc": generated_at_utc or _git_head_commit_timestamp(),
        "jurisdiction": "Republic of South Sudan (Africa/Juba UTC+02:00)",
        "authority": "South Sudan Revenue Authority (SSRA / NRA)",
        "git_commit_sha": _git_head_sha(),
        "standards_baseline": [
            "OAuth 2.1 draft-17 / RFC 10017 (BCP 212) / RFC 9700 (BCP 240) / RFC 9207 / RFC 9449",
            "NIST SP 800-63-4 (AAL2/AAL3)",
            "OWASP ASVS 5.0 (L2 Web / L3 Console) & OWASP API5:2023 BFLA",
            "OWASP Top 10 for Agentic Applications 2026 (ASI01-ASI10)",
            "ISO/IEC 42001:2023 & NIST AI RMF 1.0 / AI 600-1",
            "EU AI Act Art. 12 / Art. 50 & OECD Tax Administration 3.0",
            "SLSA v1.0 & CycloneDX 1.6 SBOM/ML-BOM",
        ],
        "artifacts": {
            "cyclonedx_sbom_mlbom": _summarize_sbom(sbom_path),
            "slsa_provenance_v1": {
                "present": slsa_path.exists(),
                "sha256": _sha256_file(slsa_path),
            },
            "sarif_sast_dast": _summarize_sarif(sarif_path),
            "golden_evaluation": _summarize_eval(eval_path),
            "knowledge_snapshot_manifest": {
                "present": snap_path.exists(),
                "sha256": _sha256_file(snap_path),
            },
            "adr_count": adr_count,
        },
        "open_questions_disclosure": oq_summary,
        "production_readiness_verdict": (
            "BLOCKED_BY_OPEN_QUESTIONS"
            if oq_summary["open_count"] > 0
            else "READY_FOR_GATE_REVIEW"
        ),
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    body["evidence_manifest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return body


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate SSRA IT Commissioner audit pack")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional JSON output path; prints to stdout when omitted.",
    )
    parser.add_argument(
        "--generated-at",
        type=str,
        default=None,
        help="Optional explicit ISO-8601 UTC timestamp (defaults to git HEAD commit timestamp).",
    )
    args = parser.parse_args()
    pack = build_commissioner_audit_pack(generated_at_utc=args.generated_at)
    rendered = json.dumps(pack, indent=2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
