"""Untouched colabfold-cuda RFD4-Proteina (cf-rfd4p) generation adapter.

Invokes `cf-rfd4p --job=<spec> --int8=/cf_weights/model-rfd4p-int8 --designs=<N> --out=<out.cif>
--metrics=<metrics.json>` directly on read-only (:ro) int8 weights (passing --int8= skips fetch.h
entirely) and publishes an exact `rfd4_proteina_v1` manifest.json compatible with
`rfd4_proteina_results.py` with zero modifications.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from lib.rfd4_proteina_contract import (
    MODEL_ID,
    RESULT_CONTRACT,
    SOURCE_REVISION,
    normalize_request,
    request_identity,
    selected_dependencies,
)
from bms_rfd4.metric_definitions import descriptors as metric_descriptors

COLABFOLD_CUDA_UPSTREAM_COMMIT = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
COLABFOLD_CUDA_PATCH_SET_SHA256 = "b0beef8af34d9975c4a3e6e8da8036f9febaaedebb7a7103df5ded7f21fbb150"
DEFAULT_PROVENANCE_PATH = Path("/opt/colabfold-cuda/BUILD_PROVENANCE.json")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

_THREE_TO_ONE_PROTEIN = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C",
    "GLN": "Q", "GLU": "E", "GLY": "G", "HIS": "H", "ILE": "I",
    "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F", "PRO": "P",
    "SER": "S", "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V",
    "MSE": "M", "SEC": "U", "PYL": "O", "UNK": "X",
}
_DNA_TO_ONE = {"DA": "A", "DC": "C", "DG": "G", "DT": "T", "DU": "U", "DN": "N"}
_RNA_TO_ONE = {"A": "A", "C": "C", "G": "G", "U": "U", "N": "N"}


def rfd4_cf_fallback_reasons(
    request: Mapping[str, Any],
    *,
    oracle_runtime: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return non-empty list of reasons if this RFD4 request must run on PyTorch rfd4_proteina.sif."""
    req = normalize_request(request)
    reasons: list[str] = []

    if req.get("mode") != "generate":
        reasons.append(f"rfd4p_mode_requires_pytorch:{req.get('mode')}")

    if req.get("guidance"):
        reasons.append("rfd4p_guidance_model_requires_pytorch")
    groups = req.get("groups") or {}
    if groups.get("guidance"):
        reasons.append(f"rfd4p_guidance_group_requires_pytorch:{groups['guidance']}")
    if req.get("resume_slot") is not None:
        reasons.append("rfd4p_search_resume_requires_pytorch")
    if req.get("adapter_slot") is not None:
        reasons.append("rfd4p_adapter_requires_pytorch")
    if req.get("metric_extensions"):
        reasons.append("rfd4p_metric_extensions_require_pytorch")

    settings = req.get("settings") or {}
    search = settings.get("search") or {}
    if search.get("checkpoints") or search.get("save_states") or search.get("save_rollouts"):
        reasons.append("rfd4p_beam_search_requires_pytorch")

    gen = settings.get("generation") or {}
    gen_args = gen.get("args") or {}
    gw = gen_args.get("guidance_w")
    if gw is not None and not isinstance(gw, bool):
        try:
            if abs(float(gw) - 1.0) > 1e-6:
                reasons.append("rfd4p_cfg_guidance_requires_pytorch")
        except (TypeError, ValueError):
            reasons.append("rfd4p_cfg_guidance_requires_pytorch")
    if int(gen_args.get("save_trajectory_every") or 0) > 0:
        reasons.append("rfd4p_trajectory_saving_requires_pytorch")

    oracle_family = str(req.get("oracle_parameter_family") or "").strip().lower()
    if oracle_family in ("protenix", "af3"):
        reasons.append(f"rfd4p_{oracle_family}_oracle_requires_pytorch")

    providers = req.get("providers") or {}
    refold_profile = str((providers.get("refolding_oracles") or {}).get("profile") or "").strip().lower()
    if refold_profile in ("protenix", "af3", "af2") and (req.get("settings") or {}).get("metrics_tags"):
        reasons.append(f"rfd4p_{refold_profile}_oracle_requires_pytorch")

    deps = selected_dependencies(req)
    active_oracles = list(deps.get("active_oracle_profiles") or [])
    if active_oracles:
        reasons.append(f"rfd4p_external_refold_oracle_requires_pytorch:{','.join(active_oracles)}")

    inline_profile = str((providers.get("inline_metrics") or {}).get("profile") or "").strip().lower()
    if inline_profile in ("developability_metrics",):
        reasons.append(f"rfd4p_external_evaluator_profile_requires_pytorch:{inline_profile}")
    metrics_tags = set(settings.get("metrics_tags") or [])
    for tag in sorted(metrics_tags):
        t_low = str(tag).lower()
        if any(tok in t_low for tok in ("rosetta", "foldseek", "cath", "developability")):
            reasons.append(f"rfd4p_external_evaluator_tag_requires_pytorch:{tag}")
    if oracle_runtime and any(k in oracle_runtime for k in ("protenix", "af3", "af2", "foldseek")):
        reasons.append("rfd4p_external_oracle_runtime_requires_pytorch")

    inp = req.get("input") or {}
    if inp.get("kind") == "condition_spec":
        for ex in inp.get("examples") or []:
            if ex.get("pair_conditions"):
                reasons.append("rfd4p_pair_conditions_require_pytorch")
                break
        ga = inp.get("global_args") or {}
        asm = str(ga.get("assembly_id") or ga.get("input_assembly") or "1").strip()
        if asm and asm != "1":
            reasons.append(f"rfd4p_non_unit_assembly_requires_pytorch:{asm}")

    return reasons


def validate_colabfold_cuda_rfd4p_provenance(prov: Any) -> dict[str, Any]:
    if not isinstance(prov, Mapping):
        raise ValueError("colabfold_cuda BUILD_PROVENANCE.json must be an object")
    if prov.get("schema") != "bms.colabfold_cuda.build_provenance.v1":
        raise ValueError(f"unexpected colabfold_cuda provenance schema: {prov.get('schema')!r}")
    if str(prov.get("upstream_commit") or "").lower() != COLABFOLD_CUDA_UPSTREAM_COMMIT:
        raise ValueError("colabfold_cuda BUILD_PROVENANCE upstream_commit mismatch")
    mod = prov.get("upstream_modified")
    if mod is True:
        if str(prov.get("bms_patch_set_sha256") or "").lower() != COLABFOLD_CUDA_PATCH_SET_SHA256:
            raise ValueError("colabfold_cuda BUILD_PROVENANCE requires upstream_modified=False or pinned bms_patch_set_sha256")
    elif mod is not False:
        raise ValueError("colabfold_cuda BUILD_PROVENANCE requires upstream_modified=False or pinned bms_patch_set_sha256")
    binaries = prov.get("binary_sha256")
    if not isinstance(binaries, Mapping):
        raise ValueError("colabfold_cuda BUILD_PROVENANCE missing binary_sha256")
    for req_bin in ("cf-rfd4p", "rfd4p-featurise"):
        digest = binaries.get(req_bin)
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise ValueError(f"colabfold_cuda BUILD_PROVENANCE missing valid digest for {req_bin}")
    return dict(prov)


def _sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def _tokenize_cif_row(line: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        while i < n and line[i] in " \t":
            i += 1
        if i >= n:
            break
        if line[i] in ("'", '"'):
            q = line[i]
            i += 1
            start = i
            while i < n and not (line[i] == q and (i + 1 == n or line[i + 1] in " \t")):
                i += 1
            tokens.append(line[start:i])
            i += 1
        else:
            start = i
            while i < n and line[i] not in " \t":
                i += 1
            tokens.append(line[start:i])
    return tokens


def parse_cif_positions_and_sequences(cif_path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract residue positions and per-chain 1-letter sequences from an emitted cf-rfd4p mmCIF."""
    lines = cif_path.read_text(encoding="utf-8", errors="replace").splitlines()
    positions: list[dict[str, Any]] = []
    seen_last: tuple[str, int, str] | None = None
    idx = 0
    n = len(lines)
    while idx < n:
        if lines[idx].strip() == "loop_":
            idx += 1
            cols: list[str] = []
            while idx < n and lines[idx].strip().startswith("_"):
                cols.append(lines[idx].strip())
                idx += 1
            if any(c.startswith("_atom_site.") for c in cols):
                col_map = {c: pos for pos, c in enumerate(cols)}
                group_i = col_map.get("_atom_site.group_PDB")
                chain_i = col_map.get("_atom_site.auth_asym_id", col_map.get("_atom_site.label_asym_id"))
                seq_i = col_map.get("_atom_site.auth_seq_id", col_map.get("_atom_site.label_seq_id"))
                comp_i = col_map.get("_atom_site.auth_comp_id", col_map.get("_atom_site.label_comp_id"))
                ins_i = col_map.get("_atom_site.pdbx_PDB_ins_code")
                if chain_i is None or seq_i is None or comp_i is None:
                    break
                while idx < n:
                    s = lines[idx].strip()
                    if not s or s.startswith("#") or s.startswith("_") or s == "loop_" or s.startswith("data_"):
                        break
                    row = _tokenize_cif_row(s)
                    if len(row) >= len(cols):
                        chain_id = row[chain_i]
                        try:
                            res_id = int(row[seq_i])
                        except ValueError:
                            idx += 1
                            continue
                        ins_code = ""
                        if ins_i is not None and row[ins_i] not in (".", "?"):
                            ins_code = row[ins_i]
                        key = (chain_id, res_id, ins_code)
                        if key != seen_last:
                            comp = row[comp_i].upper()
                            group_pdb = row[group_i] if group_i is not None else "ATOM"
                            positions.append(
                                {
                                    "chain_id": chain_id,
                                    "res_id": res_id,
                                    "ins_code": ins_code,
                                    "component_id": comp,
                                    "chain_type": 6 if group_pdb == "ATOM" else None,
                                }
                            )
                            seen_last = key
                    idx += 1
                break
        idx += 1

    sequences: list[dict[str, Any]] = []
    for chain_id in dict.fromkeys(p["chain_id"] for p in positions):
        residues = [p for p in positions if p["chain_id"] == chain_id]
        comps = [p["component_id"] for p in residues]
        if all(c in _DNA_TO_ONE for c in comps):
            seq = "".join(_DNA_TO_ONE[c] for c in comps)
            chain_type_name = "DNA"
        elif all(c in _RNA_TO_ONE for c in comps):
            seq = "".join(_RNA_TO_ONE[c] for c in comps)
            chain_type_name = "RNA"
        elif any(c in _THREE_TO_ONE_PROTEIN for c in comps):
            seq = "".join(_THREE_TO_ONE_PROTEIN.get(c, "X") for c in comps)
            chain_type_name = "POLYPEPTIDE_L"
        else:
            continue
        sequences.append(
            {
                "chain_id": chain_id,
                "chain_type": chain_type_name,
                "sequence": seq,
                "canonical_sequence": seq,
                "positions": residues,
            }
        )
    return positions, sequences


def _sanitize_json_numbers(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _sanitize_json_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_json_numbers(v) for v in value]
    return value


def _build_cf_job_specs(
    request: Mapping[str, Any],
    bindings: Mapping[str, str],
    prepared_dir: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build per-example cf-rfd4p flat job specs and retain copied original inputs."""
    originals = prepared_dir / "originals"
    originals.mkdir(parents=True, exist_ok=True)
    inp = request["input"]
    settings = request.get("settings") or {}
    groups = request.get("groups") or {}
    gen = settings.get("generation") or {}
    gen_args = gen.get("args") or {}

    shared_job_opts: dict[str, Any] = {}
    if gen_args.get("nsteps") is not None:
        shared_job_opts["nsteps"] = int(gen_args["nsteps"])
    else:
        shared_job_opts["nsteps"] = 60

    recycle_group = groups.get("recycle_strategy")
    if isinstance(recycle_group, str) and recycle_group.strip():
        shared_job_opts["recycleSchedule"] = recycle_group.strip()
    elif gen.get("n_recycle") is not None and not gen.get("n_recycle_schedule"):
        n_rec = int(gen["n_recycle"])
        if n_rec <= 0:
            shared_job_opts["recycleSchedule"] = "none"
        elif n_rec == 1:
            shared_job_opts["recycleSchedule"] = "thinking_low"
        elif n_rec == 2:
            shared_job_opts["recycleSchedule"] = "thinking_medium"
        else:
            shared_job_opts["recycleSchedule"] = "thinking_high"

    for src_key, dst_key in (
        ("partial_trajectory_fraction_steps", "partial_trajectory_fraction_steps"),
        ("partial_t_backbone", "partial_t_backbone"),
        ("partial_t_latent", "partial_t_latent"),
        ("couple_partial_t", "couple_partial_t"),
    ):
        val = gen_args.get(src_key)
        if val is not None and val is not False:
            shared_job_opts[dst_key] = val

    if gen_args.get("inverse_folding") or groups.get("generation") == "inverse_folding":
        shared_job_opts["inverse_folding"] = True

    if isinstance(gen.get("model"), Mapping) and gen["model"]:
        shared_job_opts["sampling"] = dict(gen["model"])

    if settings.get("metrics_tags"):
        shared_job_opts["metrics_tags"] = list(settings["metrics_tags"])

    # Copy bound source files into prepared/originals for publication provenance
    slot_paths: dict[str, Path] = {}
    if inp["kind"] == "annotated":
        slots = list(inp.get("slots") or [])
    elif inp["kind"] == "condition_spec":
        slots = [s["slot"] for e in (inp.get("examples") or []) for s in (e.get("sources") or [])]
    else:
        slots = []
    for n, slot in enumerate(dict.fromkeys(slots)):
        src = Path(bindings[slot])
        dst = originals / f"{n:04d}_{src.name}"
        shutil.copyfile(src, dst)
        slot_paths[slot] = dst.resolve()

    jobs: list[dict[str, Any]] = []
    input_identity: list[dict[str, Any]] = []

    if inp["kind"] == "unconditional":
        chains = list(inp["chains"])
        contig = ",/0,".join(f"{int(c['min_length'])}-{int(c['max_length'])}" for c in chains)
        spec = {**shared_job_opts, "contig": contig}
        name = str(inp["name"])
        jobs.append({"name": name, "spec": spec, "input_files": []})
        input_identity.append(
            {
                "example_id": name,
                "representation": "colabfold_cuda_unconditional_contig",
                "contig": contig,
                "chains": chains,
            }
        )
    elif inp["kind"] == "annotated":
        for n, slot in enumerate(inp["slots"]):
            src_copy = slot_paths[slot]
            name = src_copy.stem
            if name.endswith(".cif"):
                name = Path(name).stem
            spec = {**shared_job_opts, "input": str(src_copy), "input_as_annotated_cif": True}
            jobs.append({"name": name, "spec": spec, "input_files": [src_copy]})
            input_identity.append(
                {
                    "slot": slot,
                    "original": str(src_copy),
                    "native": str(src_copy),
                    "representation": "unchanged_annotated",
                }
            )
    else:
        # condition_spec
        global_args = dict(inp.get("global_args") or {})
        subset = settings.get("subset_to_examples")
        subset_set: set[str] | None = None
        if isinstance(subset, str):
            subset_set = {subset}
        elif isinstance(subset, list):
            subset_set = {str(x) for x in subset}

        seen_names: dict[str, int] = {}
        for ordinal, example in enumerate(inp["examples"]):
            ex_name = str(example["name"])
            if subset_set is not None and ex_name not in subset_set:
                continue
            count = seen_names.get(ex_name, 0)
            seen_names[ex_name] = count + 1
            unique_name = ex_name if count == 0 else f"{ex_name}_{ordinal:04d}"

            sources = list(example.get("sources") or [])
            input_files = [slot_paths[s["slot"]] for s in sources]
            policies = {
                bool(s.get("input_as_annotated_cif", global_args.get("input_as_annotated_cif", False)))
                for s in sources
            }
            if len(policies) > 1:
                raise ValueError("Native condition_spec requires one input_as_annotated_cif policy per example")
            as_annotated = policies.pop() if policies else bool(global_args.get("input_as_annotated_cif", False))

            spec: dict[str, Any] = dict(shared_job_opts)
            if input_files:
                spec["input"] = str(input_files[0]) if len(input_files) == 1 else [str(p) for p in input_files]
            spec["input_as_annotated_cif"] = as_annotated
            contig = example.get("contig", global_args.get("contig"))
            if contig is not None:
                spec["contig"] = contig
            conditions = example.get("conditions", global_args.get("conditions"))
            if conditions is not None:
                spec["conditions"] = conditions

            jobs.append({"name": unique_name, "spec": spec, "input_files": input_files})
            input_identity.append(
                {
                    "example_id": ex_name,
                    "input_id": unique_name,
                    "example_index": ordinal,
                    "sources": [s["slot"] for s in sources],
                    "native": str(input_files[0]) if input_files else None,
                    "representation": "annotated_derivative" if as_annotated else "fresh_cleaned_derivative",
                }
            )

    (prepared_dir / "input_identity.json").write_text(
        json.dumps(input_identity, indent=2) + "\n", encoding="utf-8"
    )
    return jobs, input_identity


def _design_output_path(base_path: Path, design_index_1based: int) -> Path:
    if design_index_1based == 1:
        return base_path
    return base_path.with_name(f"{base_path.stem}_{design_index_1based}{base_path.suffix}")


def _flatten_cf_metrics(metrics_path: Path) -> dict[str, Any]:
    if not metrics_path.is_file():
        return {}
    raw = json.loads(metrics_path.read_text(encoding="utf-8"))
    flat: dict[str, Any] = {}
    metrics_map = raw.get("metrics")
    if isinstance(metrics_map, Mapping):
        for k, v in metrics_map.items():
            clean = _sanitize_json_numbers(v)
            if clean is not None:
                flat[str(k)] = clean
    pre_oracle = raw.get("preOracle")
    if isinstance(pre_oracle, Mapping):
        if "pass" in pre_oracle:
            flat["pre_oracle.pass"] = bool(pre_oracle["pass"])
        filters = pre_oracle.get("filters")
        if isinstance(filters, Mapping):
            for fname, fobj in filters.items():
                if isinstance(fobj, Mapping) and "pass" in fobj:
                    flat[f"pre_oracle.filter.{fname}.pass"] = bool(fobj["pass"])
    return flat


def run_cf(
    request: Mapping[str, Any],
    bindings: Mapping[str, str],
    output: Path | str,
    *,
    int8_dir: Path | str,
    runtime_identity: Mapping[str, Any] | None = None,
    provenance_path: Path | str = DEFAULT_PROVENANCE_PATH,
    ccd_path: Path | str | None = None,
    cf_rfd4p_bin: str = "cf-rfd4p",
) -> dict[str, Any]:
    """Execute untouched cf-rfd4p on :ro int8 weights and publish exact rfd4_proteina_v1 manifest."""
    req = normalize_request(request)
    fallback_reasons = rfd4_cf_fallback_reasons(req)
    if fallback_reasons:
        raise ValueError(
            f"RFD4 request requires PyTorch rfd4_proteina.sif ({', '.join(fallback_reasons)})"
        )

    int8_path = Path(int8_dir).resolve(strict=True)
    manifest_wt = int8_path / "manifest.json"
    config_wt = int8_path / "config.json"
    if not manifest_wt.is_file() or not config_wt.is_file():
        raise FileNotFoundError(f"colabfold_cuda RFD4P int8 bundle incomplete at {int8_path}")
    manifest_wt_sha, _ = _sha256_file(manifest_wt)
    config_wt_sha, _ = _sha256_file(config_wt)

    prov_file = Path(provenance_path)
    if not prov_file.is_file():
        raise FileNotFoundError(f"colabfold_cuda BUILD_PROVENANCE.json missing at {prov_file}")
    build_provenance = validate_colabfold_cuda_rfd4p_provenance(
        json.loads(prov_file.read_text(encoding="utf-8"))
    )

    root = Path(output).resolve()
    root.mkdir(parents=True, exist_ok=True)
    prepared_dir = root / "prepared"
    native_dir = root / "native"
    designs_dir = native_dir / "designs"
    metrics_dir = native_dir / "inference_metrics"
    scratch_dir = root / ".cf_rfd4p_scratch"
    for d in (prepared_dir, designs_dir, metrics_dir, scratch_dir):
        d.mkdir(parents=True, exist_ok=True)
    ccd_cache = scratch_dir / "ccd_cache"
    ccd_cache.mkdir(parents=True, exist_ok=True)

    settings = req.get("settings") or {}
    num_designs = max(1, int(settings.get("num_replicates") or 1))
    seed = int(settings["seed"]) if settings.get("seed") is not None else 0

    receipt: dict[str, Any] = {
        "request_identity": request_identity(req),
        "reviewed_source_revision": SOURCE_REVISION,
        "runtime_backend": "colabfold_cuda",
        "runtime_identity": {
            **(dict(runtime_identity) if isinstance(runtime_identity, Mapping) else {}),
            "runtime_backend": "colabfold_cuda",
            "upstream_repo": build_provenance.get("upstream_repo"),
            "upstream_commit": build_provenance["upstream_commit"],
            "upstream_modified": build_provenance["upstream_modified"],
            "cf_rfd4p_sha256": build_provenance["binary_sha256"]["cf-rfd4p"],
            "rfd4p_featurise_sha256": build_provenance["binary_sha256"]["rfd4p-featurise"],
        },
        "build_provenance": build_provenance,
        "int8_weights_dir": str(int8_path),
        "int8_manifest_sha256": manifest_wt_sha,
        "int8_config_sha256": config_wt_sha,
        "resolved_seed": seed,
        "execution_status": "running",
    }

    records: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    observation_errors: list[str] = []
    effective_jobs: list[dict[str, Any]] = []

    try:
        jobs, input_identity = _build_cf_job_specs(req, bindings, prepared_dir)
        receipt["input_identity"] = input_identity
        (root / "requested.json").write_text(json.dumps(req, indent=2) + "\n", encoding="utf-8")

        effective_ccd_dir = ccd_cache
        if ccd_path is not None and Path(ccd_path).is_dir():
            effective_ccd_dir = Path(ccd_path).resolve()

        for job_idx, job_entry in enumerate(jobs):
            ex_name = job_entry["name"]
            spec = job_entry["spec"]
            spec_file = prepared_dir / f"cf_job_{job_idx:04d}_{ex_name}.json"
            spec_file.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
            work_dir = scratch_dir / f"work_{job_idx:04d}_{ex_name}"
            ex_design_dir = designs_dir / ex_name
            ex_metrics_dir = metrics_dir / ex_name
            ex_design_dir.mkdir(parents=True, exist_ok=True)
            ex_metrics_dir.mkdir(parents=True, exist_ok=True)

            out_cif_base = ex_design_dir / f"{ex_name}.cif"
            out_metrics_base = ex_metrics_dir / f"{ex_name}_metrics.json"
            # Upstream cf-rfd4p only accepts --ccd-dir= (passing --ccd=<file> exits 1).
            cmd = [
                cf_rfd4p_bin,
                f"--job={spec_file}",
                f"--int8={int8_path}",
                f"--work-dir={work_dir}",
                f"--designs={num_designs}",
                f"--seed={seed}",
                f"--out={out_cif_base}",
                f"--metrics={out_metrics_base}",
                f"--ccd-dir={effective_ccd_dir}",
            ]

            effective_jobs.append({"name": ex_name, "spec": spec, "command": cmd})
            proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(
                    f"cf-rfd4p failed (exit {proc.returncode}) for example {ex_name!r}: {proc.stderr[-1500:]}"
                )

            input_relations = [
                {
                    "role": "input",
                    "producer_field": "prepared_original",
                    "native_path": str(inp_file),
                    "document": inp_file.relative_to(root).as_posix(),
                    "availability": "stored" if inp_file.is_file() else "not_retained",
                }
                for inp_file in job_entry["input_files"]
            ]

            for design_num in range(1, num_designs + 1):
                cif_file = _design_output_path(out_cif_base, design_num)
                metrics_file = _design_output_path(out_metrics_base, design_num)
                if not cif_file.is_file():
                    raise RuntimeError(f"cf-rfd4p did not emit expected design CIF: {cif_file}")

                design_id = ex_name if num_designs == 1 else f"{ex_name}_{design_num}"
                rel_doc = cif_file.relative_to(root).as_posix()
                positions, sequences = parse_cif_positions_and_sequences(cif_file)
                flat_metrics = _flatten_cf_metrics(metrics_file)
                desc = metric_descriptors(flat_metrics)

                record: dict[str, Any] = {
                    "event": "native_writer",
                    "example_id": design_id,
                    "native_example_id": design_id,
                    "population": "generated",
                    "document": rel_doc,
                    "emitted": True,
                    "availability": "stored",
                    "orig_batch_idx": design_num - 1,
                    "positions": positions,
                    "sequences": sequences,
                    "metrics": flat_metrics,
                    "metric_descriptors": desc,
                    "relations": list(input_relations),
                    "relation_observation": {
                        "input": "observed" if input_relations else "not_observed_in_publication",
                        "refold": "not_observed_in_publication",
                        "trajectory": "not_observed_in_publication",
                        "sampling_state": "not_observed_in_publication",
                    },
                }
                records.append(record)
                events.append(
                    {
                        "event": "native_writer",
                        "example_id": design_id,
                        "native_example_id": design_id,
                        "population": "generated",
                        "path": str(cif_file),
                        "orig_batch_idx": design_num - 1,
                    }
                )
        receipt["execution_status"] = "completed"
    except BaseException as exc:
        receipt["execution_status"] = "failed"
        receipt["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        shutil.rmtree(scratch_dir, ignore_errors=True)
        effective_payload = {
            "runtime_backend": "colabfold_cuda",
            "seed": seed,
            "num_replicates": num_designs,
            "int8_weights_dir": str(int8_path),
            "jobs": effective_jobs,
        }
        (root / "effective_config.json").write_text(
            json.dumps(effective_payload, indent=2) + "\n", encoding="utf-8"
        )
        receipt["effective_config"] = "effective_config.json"
        (root / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

        artifacts: list[dict[str, Any]] = []
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.name == "manifest.json":
                continue
            relative = p.relative_to(root).as_posix()
            role = (
                "metrics"
                if "/inference_metrics/" in "/" + relative
                else "input"
                if relative.startswith("prepared/")
                else "native_artifact"
            )
            sha, size_bytes = _sha256_file(p)
            artifacts.append(
                {
                    "path": relative,
                    "role": role,
                    "relations": [],
                    "size_bytes": size_bytes,
                    "sha256": sha,
                }
            )
        manifest = {
            "contract": RESULT_CONTRACT,
            "producer": "BMS",
            "model_id": MODEL_ID,
            "mode": req["mode"],
            "producer_root": str(root),
            "request": req,
            "receipt": receipt,
            "records": records,
            "artifacts": artifacts,
            "events": events,
            "observation_errors": observation_errors,
            "population_completeness": (
                "partial"
                if observation_errors
                else "observed_native_returns"
                if (events or records)
                else "unobserved"
            ),
            "execution_status": receipt["execution_status"],
        }
        (root / "manifest.json").write_text(
            json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    parser.add_argument("--bindings", required=True)
    parser.add_argument("--int8-dir", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--ccd", default=None)
    parser.add_argument("--provenance", default=str(DEFAULT_PROVENANCE_PATH))
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.request).read_text(encoding="utf-8"))
    base = Path(args.bindings).resolve().parent
    raw_bindings = json.loads(Path(args.bindings).read_text(encoding="utf-8"))
    bindings = {
        slot: str((base / path).resolve()) if not Path(path).is_absolute() else path
        for slot, path in raw_bindings.items()
    }
    run_cf(
        payload.get("request", payload),
        bindings,
        args.output,
        int8_dir=args.int8_dir,
        runtime_identity=payload.get("runtime_identity"),
        provenance_path=args.provenance,
        ccd_path=args.ccd,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
