#!/usr/bin/env python3
"""Prepare BioEmu2 conformational mapping preflight with one-copy checkpoint verification."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import json
import os
from pathlib import Path
import shutil
import sys
from typing import Any
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def _bootstrap_repo_imports() -> None:
    import types

    api_root = REPO_ROOT / "platform" / "api"
    cm_dir = api_root / "services" / "conformational_mapping"
    if str(api_root) not in sys.path:
        sys.path.insert(0, str(api_root))
    if "services" not in sys.modules:
        svc_pkg = types.ModuleType("services")
        svc_pkg.__path__ = [str(api_root / "services")]
        sys.modules["services"] = svc_pkg
    if "services.conformational_mapping" not in sys.modules:
        cm_pkg = types.ModuleType("services.conformational_mapping")
        cm_pkg.__path__ = [str(cm_dir)]
        sys.modules["services.conformational_mapping"] = cm_pkg


_bootstrap_repo_imports()

from services.conformational_mapping.bioemu2 import (  # noqa: E402
    BioEmu2MappingError,
    build_bioemu2_runtime_bundle,
    canonical_json_bytes,
    prepare_bioemu2_execution_snapshot,
    stage_bioemu2_msas,
    stage_bioemu2_x0_sources,
)
from services.conformational_mapping.bioemu2_contract import (  # noqa: E402
    BIOEMU2_CHECKPOINT_BYTES,
    BIOEMU2_CHECKPOINT_RELPATH,
    BIOEMU2_CHECKPOINT_SHA256,
    BIOEMU2_CONFIG_BYTES,
    BIOEMU2_CONFIG_RELPATH,
    BIOEMU2_CONFIG_SHA256,
    BIOEMU2_MODEL_ID,
    BioEmu2ContractError,
    bioemu2_protein_msa_enabled,
)


def build_bioemu2_generated_msa_payload(
    bundle: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[tuple[str, list[dict[str, str]]]]]:
    """Build a Protenix-format generated-MSA native roster from BioEmu2 targets."""
    payload: list[dict[str, Any]] = []
    target_chains: list[tuple[str, list[dict[str, str]]]] = []
    for target in bundle.get("targets") or []:
        target_id = str(target["target_id"])
        storage_slug = str(
            target.get("target_storage_slug")
            or target["translation"]["target_storage_slug"]
        )
        protein_chains = list(target["translation"].get("protein_chains") or [])
        if not protein_chains:
            continue
        counts_by_seq: dict[str, int] = {}
        ordered_seqs: list[str] = []
        for chain in protein_chains:
            seq = str(chain["sequence"]).strip().upper()
            if seq not in counts_by_seq:
                ordered_seqs.append(seq)
                counts_by_seq[seq] = 0
            counts_by_seq[seq] += 1
        payload.append(
            {
                "name": storage_slug,
                "sequences": [
                    {"proteinChain": {"sequence": seq, "count": counts_by_seq[seq]}}
                    for seq in ordered_seqs
                ],
            }
        )
        target_chains.append((target_id, protein_chains))
    return payload, target_chains


def resolve_bioemu2_generated_msa(
    *,
    generated_service: str,
    payload: list[dict[str, Any]],
    target_chains: list[tuple[str, list[dict[str, str]]]],
) -> dict[str, dict[str, dict[str, str]]]:
    """Await and verify controller-owned MSA artifacts through the attempt journal."""
    for extra in (REPO_ROOT, REPO_ROOT / "scripts" / "lib"):
        if str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    from biomodstack_msa_handoff import hydrate_prepared_protenix_task
    from component_adapter import await_external_service

    source, manifest_sha256 = await_external_service(generated_service, payload)
    hydrated = hydrate_prepared_protenix_task(payload, source, manifest_sha256)
    if len(hydrated) != len(target_chains):
        raise BioEmu2MappingError(
            "Controller MSA response task count does not match BioEmu2 target roster"
        )
    msa_map: dict[str, dict[str, dict[str, str]]] = {}
    for (target_id, protein_chains), hydrated_task in zip(target_chains, hydrated):
        by_seq: dict[str, Mapping[str, Any]] = {}
        for wrapper in hydrated_task.get("sequences") or []:
            chain_doc = wrapper.get("proteinChain") if isinstance(wrapper, Mapping) else None
            if isinstance(chain_doc, Mapping) and isinstance(chain_doc.get("sequence"), str):
                by_seq[chain_doc["sequence"].strip().upper()] = chain_doc
        target_map: dict[str, dict[str, str]] = {}
        for chain in protein_chains:
            asym_id = str(chain["asym_id"])
            seq = str(chain["sequence"]).strip().upper()
            chain_doc = by_seq.get(seq)
            if not isinstance(chain_doc, Mapping):
                raise BioEmu2MappingError(
                    f"Controller MSA response missing chain {asym_id!r} for target {target_id!r}"
                )
            entry: dict[str, str] = {}
            unpaired_path = chain_doc.get("unpairedMsaPath")
            if isinstance(unpaired_path, str) and unpaired_path.strip():
                entry["unpaired"] = unpaired_path.strip()
            paired_path = chain_doc.get("pairedMsaPath")
            if isinstance(paired_path, str) and paired_path.strip():
                entry["paired"] = paired_path.strip()
            if entry:
                target_map[asym_id] = entry
        if target_map:
            msa_map[target_id] = target_map
    return msa_map


def prepare_bioemu2_preflight(
    *,
    request_path: Path,
    snapshots_path: Path,
    weights_root: Path,
    out_dir: Path,
    runner_script: Path | None = None,
    registry_path: Path | None = None,
    msa_dir: Path | None = None,
    msa_map_path: Path | None = None,
    msa_cache_dir: Path | None = None,
    generated_service: str = "",
    expected_checkpoint_sha256: str = BIOEMU2_CHECKPOINT_SHA256,
    expected_checkpoint_bytes: int | None = BIOEMU2_CHECKPOINT_BYTES,
    expected_config_sha256: str = BIOEMU2_CONFIG_SHA256,
    expected_config_bytes: int | None = BIOEMU2_CONFIG_BYTES,
) -> dict[str, Any]:
    if out_dir.exists():
        raise BioEmu2MappingError(f"BioEmu2 preflight output directory already exists: {out_dir}")
    request = json.loads(request_path.read_text(encoding="utf-8"))
    snapshots = json.loads(snapshots_path.read_text(encoding="utf-8"))
    if not isinstance(snapshots, list):
        raise BioEmu2MappingError("snapshots authority must be an ordered array")

    bundle = build_bioemu2_runtime_bundle(request, snapshots)

    resolved_msa_dir = msa_dir
    if resolved_msa_dir is None:
        for candidate in (request_path.parent / "msa", request_path.parent / "prepared_msa"):
            if candidate.is_dir():
                resolved_msa_dir = candidate
                break
        if resolved_msa_dir is None and (request_path.parent / "msa-inputs.json").is_file():
            resolved_msa_dir = request_path.parent
    msa_map: dict[str, Any] | None = None
    resolved_msa_map = msa_map_path
    if resolved_msa_map is None and (request_path.parent / "msa_map.json").is_file():
        resolved_msa_map = request_path.parent / "msa_map.json"
    if resolved_msa_map is not None:
        loaded_map = json.loads(resolved_msa_map.read_text(encoding="utf-8"))
        if not isinstance(loaded_map, dict):
            raise BioEmu2MappingError("msa_map must be a JSON object")
        msa_map = loaded_map

    msa_map_origin = "explicit_msa_map"
    if (
        generated_service
        and os.environ.get("BMS_COMPONENT_CONTEXT")
        and resolved_msa_dir is None
        and msa_map is None
    ):
        feature_policy = request.get("feature_policy")
        if not isinstance(feature_policy, Mapping):
            raise BioEmu2MappingError("request.feature_policy is required")
        try:
            protein_msa_enabled = bioemu2_protein_msa_enabled(feature_policy)
        except BioEmu2ContractError as exc:
            raise BioEmu2MappingError(str(exc)) from exc
        if protein_msa_enabled:
            generated_payload, target_chains = build_bioemu2_generated_msa_payload(bundle)
            if generated_payload:
                msa_map = resolve_bioemu2_generated_msa(
                    generated_service=generated_service,
                    payload=generated_payload,
                    target_chains=target_chains,
                )
                msa_map_origin = "bms_controller_generated_msa"

    resolved_runner = runner_script or (REPO_ROOT / "scripts" / "run_bioemu2_conformational_mapping.py")
    if not resolved_runner.is_file():
        raise BioEmu2MappingError(f"BioEmu2 runner script not found: {resolved_runner}")

    out_dir.mkdir(parents=True, exist_ok=False)
    try:
        req_copy_dir = out_dir / "request"
        req_copy_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(request_path, req_copy_dir / "cm_request_v1.json")
        shutil.copy2(snapshots_path, req_copy_dir / "cm_complex_snapshots_v1.json")
        resolved_registry = registry_path
        if resolved_registry is None and (request_path.parent / "cm_runtime_registry_v1.json").is_file():
            resolved_registry = request_path.parent / "cm_runtime_registry_v1.json"
        if resolved_registry is not None and resolved_registry.is_file():
            shutil.copy2(resolved_registry, req_copy_dir / "cm_runtime_registry_v1.json")

        for target in bundle["targets"]:
            target_dir = out_dir / "targets" / target["target_storage_slug"]
            target_dir.mkdir(parents=True, exist_ok=True)
            (target_dir / "system.yaml").write_text(
                yaml.safe_dump(target["system"], sort_keys=False),
                encoding="utf-8",
            )
            (target_dir / "translation.json").write_bytes(
                canonical_json_bytes(target["translation"])
            )

        msa_plan = stage_bioemu2_msas(
            request,
            bundle,
            out_dir=out_dir,
            msa_dir=resolved_msa_dir,
            msa_map=msa_map,
            msa_cache_dir=msa_cache_dir,
            msa_map_origin=msa_map_origin,
        )
        (out_dir / "msa_plan.json").write_bytes(canonical_json_bytes(msa_plan))

        msa_plan_summary = {
            "mode": msa_plan["mode"],
            "feature_policy_mode": msa_plan["feature_policy_mode"],
            "protein_msa_enabled": msa_plan["protein_msa_enabled"],
            "staged_count": int(msa_plan["staged_count"]),
            "manifest_path": "msa_plan.json",
        }
        x0_staged = stage_bioemu2_x0_sources(
            request_path.parent,
            bundle["bioemu2_settings"],
            out_dir=out_dir,
        )
        x0_plan_doc: dict[str, Any] | None = None
        x0_plan_summary: dict[str, Any] | None = None
        if x0_staged is not None:
            x0_plan_doc, x0_plan_summary = x0_staged
            (out_dir / "x0_plan.json").write_bytes(canonical_json_bytes(x0_plan_doc))
        execution_snapshot = prepare_bioemu2_execution_snapshot(
            weights_root=weights_root,
            runner_script=resolved_runner,
            runtime_root=out_dir / "execution-snapshot",
            receipt_path=out_dir / "cm_bioemu2_execution_snapshot_v1.json",
            model_id=BIOEMU2_MODEL_ID,
            checkpoint_relpath=BIOEMU2_CHECKPOINT_RELPATH,
            expected_checkpoint_sha256=expected_checkpoint_sha256,
            expected_checkpoint_bytes=expected_checkpoint_bytes,
            config_relpath=BIOEMU2_CONFIG_RELPATH,
            expected_config_sha256=expected_config_sha256,
            expected_config_bytes=expected_config_bytes,
            msa_plan_summary=msa_plan_summary,
            x0_plan=x0_plan_summary,
        )

        # Stage tiny pure-Python helper modules alongside wrapper for self-contained container execution.
        wrapper_dir = out_dir / "execution-snapshot" / "bms-wrapper"
        svc_dir = wrapper_dir / "services" / "conformational_mapping"
        svc_dir.mkdir(parents=True, exist_ok=True)
        (wrapper_dir / "services" / "__init__.py").write_text("", encoding="utf-8")
        (svc_dir / "__init__.py").write_text("", encoding="utf-8")
        for rel_src, dst_name in (
            (REPO_ROOT / "platform" / "api" / "services" / "conformational_mapping" / "bioemu2_contract.py", svc_dir / "bioemu2_contract.py"),
            (REPO_ROOT / "platform" / "api" / "services" / "conformational_mapping" / "bioemu2.py", svc_dir / "bioemu2.py"),
            (REPO_ROOT / "scripts" / "finalize_bioemu2_conformational_mapping.py", wrapper_dir / "finalize_bioemu2_conformational_mapping.py"),
        ):
            if rel_src.is_file():
                shutil.copy2(rel_src, dst_name)
        (out_dir / "bioemu2_bundle.json").write_bytes(canonical_json_bytes(bundle))
        (out_dir / "cm_bioemu2_composition_audits_v1.json").write_bytes(
            canonical_json_bytes(bundle["composition_audits"])
        )
        (out_dir / "cm_bioemu2_coordinate_context_v1.json").write_bytes(
            canonical_json_bytes(bundle["coordinate_context"])
        )
        result: dict[str, Any] = {
            "bundle": bundle,
            "msa_plan": msa_plan,
            "execution_snapshot": execution_snapshot,
        }
        if x0_plan_doc is not None:
            result["x0_plan"] = x0_plan_doc
        return result
    except BaseException:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise


def _default_weights_root() -> Path:
    override = os.environ.get("BMS_BIOEMU2_WEIGHTS", "").strip()
    if override:
        return Path(override).expanduser()
    from paths import get_weights_root
    return get_weights_root() / "bioemu2"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--weights-root", type=Path, default=_default_weights_root())
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--runner-script", type=Path, default=None)
    parser.add_argument("--registry", type=Path, default=None)
    parser.add_argument("--msa-dir", type=Path, default=None)
    parser.add_argument("--msa-map", type=Path, default=None)
    parser.add_argument("--msa-cache-dir", type=Path, default=None)
    parser.add_argument(
        "--generated-service",
        default="",
        choices=["", "protenix:generated_msa"],
        help="Await controller-owned BMS MSA delivery via the attempt journal when BMS_COMPONENT_CONTEXT is set",
    )
    parser.add_argument("--expected-checkpoint-sha256", default=BIOEMU2_CHECKPOINT_SHA256)
    parser.add_argument("--expected-checkpoint-bytes", type=int, default=BIOEMU2_CHECKPOINT_BYTES)
    parser.add_argument("--expected-config-sha256", default=BIOEMU2_CONFIG_SHA256)
    parser.add_argument("--expected-config-bytes", type=int, default=BIOEMU2_CONFIG_BYTES)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        ckpt_bytes = None if args.expected_checkpoint_bytes < 0 else args.expected_checkpoint_bytes
        cfg_bytes = None if args.expected_config_bytes < 0 else args.expected_config_bytes
        prepare_bioemu2_preflight(
            request_path=args.request,
            snapshots_path=args.snapshots,
            weights_root=args.weights_root,
            out_dir=args.out,
            runner_script=args.runner_script,
            registry_path=args.registry,
            msa_dir=args.msa_dir,
            msa_map_path=args.msa_map,
            msa_cache_dir=args.msa_cache_dir,
            generated_service=args.generated_service,
            expected_checkpoint_sha256=args.expected_checkpoint_sha256,
            expected_checkpoint_bytes=ckpt_bytes,
            expected_config_sha256=args.expected_config_sha256,
            expected_config_bytes=cfg_bytes,
        )
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError, BioEmu2MappingError) as exc:
        parser.exit(2, f"BioEmu2 CM preparation failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
