#!/usr/bin/env python3
"""Invoke pinned native La-Proteina in a private configuration/output namespace."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from lib.laproteina_contract import (
    MOTIF_CONTROLS, RUNTIME_RELEASE, SOURCE_REVISION, apply_controls, resolve_profile,
)
from lib.portable_inputs import bind_native_document, resolve_input_path


def _load_jit_cache_module():
    candidate = Path(__file__).resolve().parent / "lib" / "jit_cache.py"
    if not candidate.is_file():
        return None
    spec = importlib.util.spec_from_file_location("bms_jit_cache", candidate)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _apply_laproteina_jit_cache_env(env: dict[str, str], private_root: Path):
    jit_mod = _load_jit_cache_module()
    if jit_mod is None:
        return None
    ignore = ("/tmp/triton", "/cache/triton") if (env.get("BMS_JIT_CACHE_ROOT") or "").strip() else None
    try:
        updates, report = jit_mod.resolve_jit_cache_env(
            env,
            private_root=private_root,
            keys=("TRITON_CACHE_DIR", "TORCH_EXTENSIONS_DIR", "TORCHINDUCTOR_CACHE_DIR", "CUEQ_TRITON_CACHE_DIR"),
            ignore_existing_values=ignore,
        )
        env.update(updates)
        return report
    except Exception:
        return None


def _sanitize_name(value: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in str(value)).strip("_") or "pcad"


def _configure_laproteina(request: dict, output_dir: Path) -> dict:
    from hydra import compose, initialize_config_dir
    from omegaconf import OmegaConf

    upstream = Path(os.environ.get("LAPROTEINA_REPO", "/opt/laproteina")).resolve()
    settings = request["laproteina"]
    profile = resolve_profile(settings["preset"])
    if request["task"] != profile["task"]:
        raise ValueError(f"La-Proteina preset {settings['preset']} is for {profile['task']}, not {request['task']}")
    output_dir.mkdir(parents=True, exist_ok=True)
    attempt = Path(tempfile.mkdtemp(prefix="invocation_", dir=output_dir)).resolve()
    config_root = attempt / "configs"
    # Copy only small native configs, including inference_base and all transitive
    # groups. Never copy the source tree/checkpoints or mutate an installed SIF.
    shutil.copytree(upstream / "configs", config_root)
    with initialize_config_dir(config_dir=str(config_root), version_base="1.3"):
        cfg = compose(config_name=profile["config_name"])
    cfg.ckpt_path = str(Path(settings.get("checkpoint_dir") or upstream / "checkpoints_laproteina").resolve())
    cfg.ckpt_name = profile["ld"]
    cfg.autoencoder_ckpt_path = str(Path(cfg.ckpt_path) / profile["ae"])
    apply_controls(cfg, settings)
    if profile["task"] == "unconditional":
        cfg.generation.dataset.nlens_cfg.nres_lens = request["target_lengths"]
        cfg.generation.dataset.nsamples = settings["samples_per_length"]
    else:
        cfg.generation.dataset.nsamples = request["num_designs"]
        motif_name = settings.get("motif_task_name") or "BMS_CUSTOM"
        cfg.generation.dataset.motif_task_name = motif_name
        if settings.get("motif_pdb"):
            motif = {"motif_pdb_path": settings["motif_pdb"], "motif_only": True,
                     "motif_min_length": min(request["target_lengths"]),
                     "motif_max_length": max(request["target_lengths"]),
                     "segment_order": "A", "atom_selection_mode": "all_atom"}
            for key in MOTIF_CONTROLS:
                explicit = key in request.get("native_settings_fields", {}).get("laproteina", [])
                if key in settings and (explicit or (settings[key] is not None and settings[key] != "")):
                    motif[key] = settings[key]
            OmegaConf.update(cfg, "generation.dataset.motif_dict_cfg." + motif_name, motif, merge=False, force_add=True)
        elif motif_name not in cfg.generation.dataset.motif_dict_cfg:
            raise ValueError(f"La-Proteina motif task not found: {motif_name}")
        else:
            # Only sparse authored native fields override a named task. Historical
            # primary UI defaults are not evidence of an authored override.
            motif = OmegaConf.to_container(cfg.generation.dataset.motif_dict_cfg[motif_name], resolve=False)
            for key in request.get("native_settings_fields", {}).get("laproteina", []):
                if key in MOTIF_CONTROLS and key in settings:
                    motif[key] = settings[key]
            OmegaConf.update(cfg, "generation.dataset.motif_dict_cfg." + motif_name, motif, merge=False, force_add=True)
    # Native defaults and LD3 overrides are already composed; explicit controls
    # therefore win over profile values rather than being shadowed by _self_.
    config_name = "inference_bms"
    OmegaConf.save(cfg, config_root / (config_name + ".yaml"))
    from lib.laproteina_motif_custody import retain_motif_references
    retain_motif_references(config_root / (config_name + ".yaml"), config_root / (config_name + ".yaml"))
    env = os.environ.copy()
    env["PYTHONPATH"] = str(upstream) + os.pathsep + env.get("PYTHONPATH", "")
    env["LAPROTEINA_MOTIF_FEATURE"] = profile["feature_mode"]
    if settings.get("data_path"):
        env["DATA_PATH"] = settings["data_path"]
    _apply_laproteina_jit_cache_env(env, attempt / ".cache")
    # hydra.initialize resolves relative to the absolute generate.py, not cwd.
    # A relative traversal points at this attempt without modifying native code.
    config_subdir = os.path.relpath(config_root, upstream / "configs")
    cmd = [sys.executable, str(upstream / "proteinfoundation/generate.py"),
           "--config_name", config_name, "--config_subdir", config_subdir]
    inference_root = attempt / "inference" / (
        config_name if profile["task"] == "unconditional"
        else config_name + "_" + cfg.generation.dataset.motif_task_name)
    receipt = {"profile": profile, "requested": settings, "command": cmd,
               "cwd": str(attempt), "config_root": str(config_root),
               "inference_root": str(inference_root),
               "effective_config": OmegaConf.to_container(cfg, resolve=False),
               "runtime_release": RUNTIME_RELEASE, "source_revision": SOURCE_REVISION}
    installed_receipt = upstream / "bms-runtime.json"
    receipt["installed_runtime"] = json.loads(installed_receipt.read_text()) if installed_receipt.exists() else None
    (attempt / "invocation.json").write_text(json.dumps(receipt, indent=2))
    return {"attempt": attempt, "inference_root": inference_root, "command": cmd, "env": env,
            "receipt": receipt}


def collect_outputs(request: dict, invocation: dict, output_dir: Path, native_returncode: int = 0) -> list[dict]:
    """Receive only native writer-indexed final samples, never directory guesses."""
    root = invocation["inference_root"]
    index_path = root / "sample_index.jsonl"
    records = [json.loads(line) for line in index_path.read_text().splitlines() if line] if index_path.exists() else []
    raw_pdb = output_dir / "raw/pdbs"
    raw_meta = output_dir / "raw/metadata"
    raw_pdb.mkdir(parents=True, exist_ok=True)
    raw_meta.mkdir(parents=True, exist_ok=True)
    manifest = []
    def relative(path):
        return str(Path(path).relative_to(output_dir))
    prefix = _sanitize_name(request["job_name"])
    for record in records:
        native_id = record["native_sample_id"]
        design_id = f"{prefix}_laproteina_{invocation['attempt'].name}_{_sanitize_name(native_id)}"
        source = root / record["structure_path"]
        target = raw_pdb / f"{design_id}.pdb"
        if source.is_file():
            shutil.copy2(source, target)
        sequence = record["sequence"]
        metadata_path = raw_meta / f"generator_{design_id}.json"
        trajectory = invocation["attempt"] / "native_trajectories" / f"batch_{record['batch_index']}.pt"
        metadata = {"design_id": design_id, "designed_sequence": sequence,
                    "source": "laproteina", "source_model": "La-Proteina",
                    "generator_family": "protein_cad_experimental", "generator_mode": request["task"],
                    "length": len(sequence), "native_sample": record,
                    "structure_present": source.is_file(),
                    "source_sample_dir": relative(source.parent),
                    "invocation_path": relative(invocation["attempt"] / "invocation.json"),
                    "trajectory_path": relative(trajectory) if trajectory.exists() else None,
                    "trajectory_sample_index": record["sample_index"]}
        metadata_path.write_text(json.dumps(metadata, indent=2))
        manifest.append({"design_id": design_id, "sequence": sequence,
                         "structure_path": relative(target) if source.is_file() else None,
                         "metadata_path": relative(metadata_path), "source_sample_dir": relative(source.parent),
                         "native_sample_id": native_id,
                         "invocation_id": invocation["attempt"].name})
    (output_dir / "design_manifest.json").write_text(json.dumps(manifest, indent=2))
    (output_dir / "laproteina_publication.json").write_text(json.dumps({
        "schema": "laproteina_native_v1", "native_returncode": native_returncode,
        "execution_failed": native_returncode != 0, "emitted_sample_count": len(manifest),
        "manifest": "design_manifest.json", "invocation": relative(invocation["attempt"] / "invocation.json"),
        "sample_index": relative(index_path) if index_path.is_file() else None,
    }, indent=2))
    return manifest


def evaluate_native(request: dict, output_dir: Path, *, prepare_only=False):
    """Separate native evaluation of retained outputs; never invokes generation.

    Preserve native filenames and motif tables in a private copy, because the
    native evaluator creates per-sample folding directories beside its inputs.
    """
    import hashlib
    from omegaconf import OmegaConf
    from lib.laproteina_contract import EVALUATION_CONTROLS
    source = Path(request['source_directory']).resolve()
    config_path = Path(request['config_path']).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    attempt = Path(tempfile.mkdtemp(prefix='evaluation_', dir=output_dir)).resolve()
    samples = attempt / 'samples'
    shutil.copytree(source, samples)
    shutil.copy2(config_path, attempt / 'original_config.yaml')
    cfg = OmegaConf.load(config_path)
    from lib.laproteina_motif_custody import retain_motif_references
    retained = retain_motif_references(config_path, attempt / 'original_config.yaml')
    for task, binding in retained.items():
        cfg.generation.dataset.motif_dict_cfg[task].motif_pdb_path = str(attempt / binding['path'])
    for key, value in request.get('metrics', {}).items():
        if key not in EVALUATION_CONTROLS:
            raise ValueError(f'Unsupported native evaluation control: {key}')
        OmegaConf.update(cfg, 'generation.metric.' + key, value, merge=False, force_add=True)
    OmegaConf.save(cfg, attempt / 'effective_config.yaml')
    receipt = {'operation': 'evaluate', 'source_revision': SOURCE_REVISION,
               'requested': request, 'effective_config': OmegaConf.to_container(cfg, resolve=False),
               'source_config_sha256': hashlib.sha256(config_path.read_bytes()).hexdigest(),
               'source_directory': str(source), 'consumed_directory': str(samples),
               'execution_status': 'prepared'}
    receipt_path = attempt / 'evaluation.json'
    receipt_path.write_text(json.dumps(receipt, indent=2))
    if prepare_only:
        return receipt
    # Use the actual native function, not CLI main's compute_designability-only
    # dispatch (which leaves df undefined for codesignability-only requests).
    upstream = Path(os.environ.get('LAPROTEINA_REPO', '/opt/laproteina')).resolve()
    sys.path.insert(0, str(upstream))
    # Native ProteinMPNN uses a cwd-relative executable and script-relative weights.
    # Bind the existing selected checkpoint layout without changing its CLI defaults.
    previous_cwd = Path.cwd()
    cache_keys = ('CACHE_DIR', 'HF_HUB_CACHE', 'TRANSFORMERS_CACHE')
    jit_keys = ('TRITON_CACHE_DIR', 'TORCH_EXTENSIONS_DIR', 'TORCHINDUCTOR_CACHE_DIR', 'CUEQ_TRITON_CACHE_DIR')
    previous_cache = {key: os.environ.get(key) for key in (*cache_keys, *jit_keys)}
    hf_view = attempt / '.cache' / 'hf-evaluators'
    try:
        jit_env = os.environ.copy()
        _apply_laproteina_jit_cache_env(jit_env, attempt / '.cache')
        for key in jit_keys:
            if key in jit_env:
                os.environ[key] = jit_env[key]
        metric = cfg.generation.metric
        folding_models = set()
        if metric.get('compute_designability'):
            folding_models.update(metric.get('designability_folding_models', ['esmfold']))
        if metric.get('compute_codesignability'):
            folding_models.update(metric.get('codesignability_folding_models', ['esmfold']))
        from bms_complexa.hf_cache import prepare_hf_view
        cache = prepare_hf_view(hf_view, previous_cache['CACHE_DIR'] or previous_cache['HF_HUB_CACHE'],
                                ['facebook/esmfold_v1'] if 'esmfold' in folding_models else [])
        if cache is not None:
            os.environ.update({key: str(cache) for key in cache_keys})
        if metric.get('compute_designability') or metric.get('compute_co_sequence_recovery'):
            mpnn = attempt / 'ProteinMPNN'
            mpnn.mkdir()
            for name in ('protein_mpnn_run.py', 'protein_mpnn_utils.py'):
                shutil.copyfile(upstream / 'ProteinMPNN' / name, mpnn / name)
            weights = Path(os.environ.get('LAPROTEINA_PROTEINMPNN_WEIGHTS',
                str(upstream / 'ProteinMPNN/vanilla_model_weights'))).resolve()
            (mpnn / 'vanilla_model_weights').symlink_to(weights, target_is_directory=True)
            receipt['proteinmpnn_weights'] = str(weights)
        os.chdir(attempt)
        from proteinfoundation import evaluate
        try:
            from proteinfoundation.metrics import designability as _la_designability
        except ImportError:
            _la_designability = None
        _orig_run_proteinmpnn = getattr(_la_designability, 'run_proteinmpnn', None) if _la_designability else None
        _patched_mpnn = False
        if (callable(_orig_run_proteinmpnn)
                and (attempt / 'ProteinMPNN/vanilla_model_weights').exists()
                and not (attempt / 'ProteinMPNN/ca_model_weights').exists()):
            def _vanilla_default_run_proteinmpnn(*args, **kwargs):
                kwargs.setdefault('ca_only', False)
                return _orig_run_proteinmpnn(*args, **kwargs)
            _la_designability.run_proteinmpnn = _vanilla_default_run_proteinmpnn
            _patched_mpnn = True
        evaluate.cfg = cfg
        evaluate.root_path = str(samples)
        paths = evaluate.split_by_job(cfg, request['job_id'], is_des=True)
        try:
            frame = evaluate.compute_traditional_metrics(cfg.generation.metric, paths,
                                                         request['job_id'], request['ncpus'])
        finally:
            if _patched_mpnn:
                _la_designability.run_proteinmpnn = _orig_run_proteinmpnn
        result = attempt / 'results.csv'
        frame.to_csv(result, index=False)
        receipt.update(execution_status='completed', result_path=str(result), sample_count=len(paths))
    except Exception:
        receipt['execution_status'] = 'failed'
        raise
    finally:
        os.chdir(previous_cwd)
        for key, value in previous_cache.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if hf_view.exists():
            shutil.rmtree(hf_view)
        # Runtime weights are mounted dependencies, never publication artifacts.
        (attempt / 'ProteinMPNN/vanilla_model_weights').unlink(missing_ok=True)
        receipt_path.write_text(json.dumps(receipt, indent=2))
        publish_evaluation(output_dir, attempt, receipt)
    return receipt


def evaluation_metric_descriptors(row):
    """Scalar columns emitted by pinned compute_traditional_metrics, not CSV guesses."""
    modes = ('ca', 'bb3o', 'all_atom')
    rmsd_columns = {f'_res_{prefix}scRMSD_{mode}_esmfold'
        for prefix in ('', 'co_', 'des_motif_', 'co_motif_') for mode in modes}
    rmsd_columns.update(f'_res_motif_rmsd_{mode}' for mode in modes)
    recovery_columns = {'_res_co_seq_rec', '_res_motif_seq_rec',
        '_res_des_motif_seq_rec_esmfold', '_res_co_motif_seq_rec_esmfold'}
    result = {}
    for column in row:
        rmsd = column in rmsd_columns
        if rmsd or column in recovery_columns:
            result[column] = {'value_type': 'number', 'unit': 'angstrom' if rmsd else 'fraction',
                'source': 'proteinfoundation.evaluate.compute_traditional_metrics:' + column,
                'source_revision': SOURCE_REVISION,
                'description': 'Native La-Proteina scalar CSV column ' + column}
    return result


def publish_evaluation(output_dir, attempt, receipt):
    """Register native table observations without inventing structures or scores."""
    import csv
    records = []
    result = attempt / 'results.csv'
    if result.is_file():
        with result.open(newline='') as stream:
            for index, row in enumerate(csv.DictReader(stream)):
                # CSV values stay native strings; blanks are not zero scores.
                records.append({'population': 'observation', 'native_row_index': index,
                    'metrics': row, 'native_record': row, 'metric_descriptors': evaluation_metric_descriptors(row),
                    'result_table': result.relative_to(output_dir).as_posix()})
    manifest = {'contract': 'laproteina_evaluation_v1', 'model_id': 'laproteina',
        'records': records, 'execution_status': receipt['execution_status'],
        'population_completeness': None, 'observation_errors': [], 'receipt': receipt,
        'scientific_metrics_available': False if not records else None,
        'artifacts': [{'path': p.relative_to(output_dir).as_posix()}
            for p in sorted(attempt.rglob('*')) if p.is_file()]}
    (output_dir / 'manifest.json').write_text(json.dumps(manifest, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--prepare-only", action="store_true", help="CPU-only native Hydra composition; no weights loaded")
    parser.add_argument("--evaluate", action="store_true", help="Evaluate retained native outputs; no generation")
    args = parser.parse_args()
    request_path = resolve_input_path(args.request)
    if args.evaluate:
        evaluation = bind_native_document(json.loads(request_path.read_text()), 'laproteina-evaluation', owner=request_path)
        print(json.dumps(evaluate_native(evaluation,
                                        Path(args.output_dir).resolve(), prepare_only=args.prepare_only)))
        return
    request = bind_native_document(json.loads(request_path.read_text()), "protein-cad", owner=request_path)
    output_dir = Path(args.output_dir).resolve()
    invocation = _configure_laproteina(request, output_dir)
    if args.prepare_only:
        print(json.dumps(invocation["receipt"], indent=2))
        return
    with (output_dir / "laproteina.log").open("w") as log:
        result = subprocess.run(invocation["command"], cwd=invocation["attempt"], env=invocation["env"],
                                check=False, stdout=log, stderr=subprocess.STDOUT)
    # Retain emitted partial output even if native generation later failed.
    collect_outputs(request, invocation, output_dir, result.returncode)
    result.check_returncode()


if __name__ == "__main__":
    main()
