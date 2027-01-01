#!/usr/bin/env python3
"""Deterministic CycloneDX 1.6 Software + AI/ML-BOM Generator for SSRA Assist (Section 12.4, 15, ISO/IEC 42001, OWASP ASI04)."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
UV_LOCK = ROOT / "uv.lock"
PACKAGE_JSON = ROOT / "package.json"
_TRACKED_TRANSITIVE_PYPI = ("meteorjson",)
ROUTING_YAML = ROOT / "ai" / "routing" / "model-routing.yaml"
SNAPSHOT_MANIFEST = ROOT / "knowledge" / "snapshot-manifest-2026.10.1.json"
OPENAPI_JSON = ROOT / "services" / "api" / "openapi.json"
OUT_SBOM = ROOT / "infra" / "observability" / "cyclonedx-sbom.json"
OUT_SLSA = ROOT / "infra" / "observability" / "slsa-provenance-v1.json"


def build_sbom() -> dict[str, Any]:
    py_data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    js_data = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
    routing_data = yaml.safe_load(ROUTING_YAML.read_text(encoding="utf-8")) or {}
    snap_data = json.loads(SNAPSHOT_MANIFEST.read_text(encoding="utf-8"))

    components: list[dict[str, Any]] = []
    seen_pypi: set[str] = set()
    for dep in py_data.get("project", {}).get("dependencies", []):
        if "==" in dep:
            name, ver = dep.split("==", 1)
            seen_pypi.add(name)
            components.append(
                {
                    "type": "library",
                    "name": name,
                    "version": ver,
                    "purl": f"pkg:pypi/{name}@{ver}",
                }
            )

    if UV_LOCK.is_file():
        uv_lock = tomllib.loads(UV_LOCK.read_text(encoding="utf-8"))
        for pkg in uv_lock.get("package", []):
            name = str(pkg.get("name", ""))
            ver = str(pkg.get("version", ""))
            if name in _TRACKED_TRANSITIVE_PYPI and name not in seen_pypi and ver:
                seen_pypi.add(name)
                components.append(
                    {
                        "type": "library",
                        "name": name,
                        "version": ver,
                        "purl": f"pkg:pypi/{name}@{ver}",
                        "properties": [{"name": "ssra:dependency:scope", "value": "transitive"}],
                    }
                )

    # The model services have packages of their own, which are not in uv.lock.
    used_by: dict[tuple[str, str], list[str]] = {}
    for lock_file in sorted((ROOT / "services").glob("*/requirements.txt")):
        pins = re.findall(
            r"^([a-z0-9][a-z0-9._-]*)==([^\s;\\]+)",
            lock_file.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        for pin in pins:
            used_by.setdefault(pin, []).append(lock_file.parent.name)
    listed = {component["purl"] for component in components}
    for (name, ver), service_names in sorted(used_by.items()):
        purl = f"pkg:pypi/{name}@{ver}"
        if purl not in listed:
            components.append(
                {
                    "type": "library",
                    "name": name,
                    "version": ver,
                    "purl": purl,
                    "properties": [
                        {"name": "ssra:dependency:scope", "value": ", ".join(service_names)}
                    ],
                }
            )

    for name, ver in sorted(js_data.get("devDependencies", {}).items()):
        components.append(
            {
                "type": "library",
                "name": name,
                "version": str(ver),
                "purl": f"pkg:npm/{name}@{ver}",
            }
        )

    # The models that read documents (ADR-058). The reader starts with exactly these files.
    document_models = json.loads(
        (ROOT / "libs/ssra_documents/src/ssra_documents/models.lock.json").read_text(
            encoding="utf-8"
        )
    )["models"]
    for role, model in sorted(document_models.items()):
        components.append(
            {
                "type": "machine-learning-model",
                "name": model["repository"],
                "version": model["revision"],
                "purl": f"pkg:huggingface/{model['repository']}@{model['revision']}",
                "modelCard": {
                    "modelParameters": {
                        "approach": {"type": "supervised"},
                        "task": f"document_reading_{role}",
                        "architectureFamily": "onnxruntime",
                    }
                },
                "licenses": [{"license": {"id": model["license"]}}],
                "hashes": [{"alg": "SHA-256", "content": model["files"]["inference.onnx"]}],
            }
        )

    # CycloneDX 1.6 ML-BOM: Include models and their SHA-256 artifact digests when available.
    hf_models = routing_data.get("hf_cache", {}).get("models", {})
    for model_key, cfg in sorted(hf_models.items()):
        if not isinstance(cfg, dict):
            continue
        repo_id = cfg.get("repo_id")
        revision = str(cfg.get("revision") or "unknown")
        if repo_id:
            model_component: dict[str, Any] = {
                "type": "machine-learning-model",
                "name": str(repo_id),
                "version": revision,
                "purl": f"pkg:huggingface/{repo_id}@{revision}",
                "modelCard": {
                    "modelParameters": {
                        "approach": {"type": "supervised"},
                        "task": model_key,
                        "architectureFamily": str(cfg.get("engine", "vllm")),
                    }
                },
            }
            license_id = cfg.get("license")
            if isinstance(license_id, str) and license_id:
                model_component["licenses"] = [{"license": {"id": license_id}}]
            sha256 = cfg.get("sha256")
            if isinstance(sha256, str) and sha256:
                model_component["hashes"] = [{"alg": "SHA-256", "content": sha256}]
            components.append(model_component)
        checkpoints = cfg.get("checkpoints_by_locale")
        rev_map = cfg.get("revisions_by_checkpoint") or {}
        if isinstance(checkpoints, dict):
            for ck_repo in sorted(set(checkpoints.values())):
                ck_rev = str(rev_map.get(ck_repo) or revision)
                components.append(
                    {
                        "type": "machine-learning-model",
                        "name": str(ck_repo),
                        "version": ck_rev,
                        "purl": f"pkg:huggingface/{ck_repo}@{ck_rev}",
                        "modelCard": {
                            "modelParameters": {
                                "approach": {"type": "supervised"},
                                "task": "tts_mms",
                                "architectureFamily": "hf-vits-offline",
                            }
                        },
                    }
                )

    # CycloneDX 1.6 Data-BOM: Include immutable KnowledgeSnapshot & TaxFacts manifest with ISO 42001 A.7 metadata
    data_gov = snap_data.get("data_governance") or {}
    components.append(
        {
            "type": "data",
            "name": "ssra-knowledge-snapshot",
            "version": str(snap_data.get("snapshot_version", "2026.10.1")),
            "hashes": [
                {
                    "alg": "SHA-256",
                    "content": str(snap_data.get("checksum_sha256", "")),
                }
            ],
            "data": [
                {
                    "type": "dataset",
                    "name": "SSRA Official Public Statutory Corpus",
                    "classification": "PUBLIC_STATUTORY",
                    "governance": {
                        "owners": [
                            {
                                "organization": {
                                    "name": str(
                                        snap_data.get(
                                            "approved_by",
                                            "SSRA Legal & Tax Policy Directorate",
                                        )
                                    )
                                }
                            }
                        ]
                    },
                    "contents": {
                        "properties": [
                            {
                                "name": "ssra:data:approval_state",
                                "value": str(snap_data.get("approval_state", "PUBLISHED")),
                            },
                            {
                                "name": "ssra:data:published_at",
                                "value": str(snap_data.get("published_at", "")),
                            },
                            {
                                "name": "ssra:data:locales_covered",
                                "value": ",".join(snap_data.get("locales_covered", [])),
                            },
                            {
                                "name": "ssra:data:ragshield_conflict_free",
                                "value": str(
                                    bool(snap_data.get("ragshield_conflict_free", False))
                                ).lower(),
                            },
                            {
                                "name": "ssra:data:iso42001_annex_a7_verified",
                                "value": str(
                                    bool(data_gov.get("iso42001_annex_a7_verified", False))
                                ).lower(),
                            },
                            {
                                "name": "ssra:data:pii_free_public_chunks",
                                "value": str(data_gov.get("pii_free_public_chunks", 0)),
                            },
                            {
                                "name": "ssra:data:steganography_free_chunks",
                                "value": str(data_gov.get("steganography_free_chunks", 0)),
                            },
                        ]
                    },
                }
            ],
        }
    )
    tax_facts_path = ROOT / "knowledge" / "tax-facts" / "seed-2026.10.1.yaml"
    if tax_facts_path.is_file():
        components.append(
            {
                "type": "data",
                "name": "ssra-tax-facts-registry",
                "version": str(snap_data.get("snapshot_version", "2026.10.1")),
                "hashes": [
                    {
                        "alg": "SHA-256",
                        "content": hashlib.sha256(tax_facts_path.read_bytes()).hexdigest(),
                    }
                ],
                "data": [
                    {
                        "type": "dataset",
                        "name": "SSRA Deterministic TaxFacts Registry",
                        "classification": "PUBLIC_STATUTORY_RATES",
                        "governance": {
                            "owners": [
                                {"organization": {"name": "SSRA Legal & Domestic Tax Directorate"}}
                            ]
                        },
                    }
                ],
            }
        )

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "name": "ssra-cx",
                "version": "0.1.0",
            },
            "properties": [
                {
                    "name": "ssra:ai_governance:standard",
                    "value": "ISO/IEC 42001:2023 & NIST AI 600-1",
                },
                {"name": "ssra:sovereign_hosting", "value": "NCA South Sudan (In-Country)"},
            ],
        },
        "components": components,
    }


def main() -> None:
    """Write deterministic CycloneDX 1.6 SBOM + ML-BOM and SLSA v1.0 provenance statement."""
    sbom = build_sbom()
    OUT_SBOM.parent.mkdir(parents=True, exist_ok=True)
    sbom_bytes = (json.dumps(sbom, indent=2, sort_keys=True) + "\n").encode("utf-8")
    OUT_SBOM.write_bytes(sbom_bytes)
    sbom_sha256 = hashlib.sha256(sbom_bytes).hexdigest()
    snap_sha256 = hashlib.sha256(SNAPSHOT_MANIFEST.read_bytes()).hexdigest()
    openapi_sha256 = hashlib.sha256(OPENAPI_JSON.read_bytes()).hexdigest()

    from ssra_core import SCHEMA_BUNDLE_SHA256

    slsa_statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [
            {
                "name": "infra/observability/cyclonedx-sbom.json",
                "digest": {"sha256": sbom_sha256},
            },
            {
                "name": "knowledge/snapshot-manifest-2026.10.1.json",
                "digest": {"sha256": snap_sha256},
            },
            {
                "name": "services/api/openapi.json",
                "digest": {"sha256": openapi_sha256},
            },
            {
                "name": "packages/contracts/schemas",
                "digest": {"sha256": SCHEMA_BUNDLE_SHA256},
            },
        ],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {
            "buildDefinition": {
                "buildType": "https://ssra.gov.ss/slsa/taskfile-build/v1",
                "externalParameters": {
                    "workflow": ".github/workflows/ci.yml",
                    "entryPoint": "task gen",
                    "cooldownMinimumReleaseAgeMinutes": 10080,
                },
            },
            "runDetails": {
                "builder": {
                    "id": "https://github.com/mpairwe7/SSRA-CX/.github/workflows/ci.yml@refs/heads/main"
                }
            },
        },
    }
    OUT_SLSA.write_text(
        json.dumps(slsa_statement, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    comps = sbom["components"]
    assert isinstance(comps, list)
    print(
        f"Generated CycloneDX 1.6 SBOM + ML-BOM ({len(comps)} pinned components) & SLSA v1.0 provenance -> {OUT_SBOM.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    main()
