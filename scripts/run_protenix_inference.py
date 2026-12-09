#!/usr/bin/env python3
"""
Run Protenix inference from the repository code path with atom-confidence dumps enabled.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise argparse.ArgumentTypeError(f"Invalid boolean value: {value}")


def _parse_int_list(raw: str | None) -> list[int]:
    values: list[int] = []
    for token in (raw or "").split(","):
        token = token.strip()
        if token:
            values.append(int(token))
    return values or [42]


def _parse_csv(raw: str | None) -> list[str]:
    values: list[str] = []
    for token in (raw or "").split(","):
        token = token.strip()
        if token:
            values.append(token)
    return values


def _install_exact_template_duplicate_allowlist(allowed_pdb_ids: list[str]) -> None:
    normalized = {token.strip().lower() for token in allowed_pdb_ids if token.strip()}
    if not normalized:
        return

    from protenix.data.template import template_utils

    existing = getattr(template_utils.TemplateHitFilter, "_bms_allow_exact_duplicate_pdb_ids", None)
    if existing == normalized:
        return

    original = getattr(template_utils.TemplateHitFilter, "_bms_original_assess_hit", None)
    if original is None:
        original = template_utils.TemplateHitFilter._assess_hit
        template_utils.TemplateHitFilter._bms_original_assess_hit = original

    def _wrapped_assess_hit(
        self,
        hit,
        pdb_code,
        query_seq,
        cutoff,
        max_subseq_ratio: float = 0.95,
        min_align_ratio: float = 0.1,
    ):
        effective_ratio = max_subseq_ratio
        if str(pdb_code).lower() in normalized:
            # Anchored target conditioning needs the exact source template,
            # which Protenix otherwise rejects as a duplicate of the query.
            effective_ratio = max(effective_ratio, 1.01)
        return original(
            self,
            hit,
            pdb_code,
            query_seq,
            cutoff,
            max_subseq_ratio=effective_ratio,
            min_align_ratio=min_align_ratio,
        )

    template_utils.TemplateHitFilter._assess_hit = _wrapped_assess_hit
    original_prefilter = getattr(template_utils.TemplateHitFilter, "_bms_original_prefilter", None)
    if original_prefilter is None:
        original_prefilter = template_utils.TemplateHitFilter.prefilter
        template_utils.TemplateHitFilter._bms_original_prefilter = original_prefilter

    def _prefilter_explicit_source(self, query_seq, hit, max_date):
        try:
            pdb_id, _ = template_utils.get_pdb_id_and_chain(hit)
        except ValueError:
            return original_prefilter(self, query_seq, hit, max_date)
        if pdb_id not in normalized:
            return original_prefilter(self, query_seq, hit, max_date)
        # Explicit staged target coordinates are not a searched PDB-corpus hit.
        # Do not invent a release date for private input. Keep the native
        # alignment/length checks; only corpus-date and duplicate filters differ.
        try:
            self._assess_hit(hit, pdb_id, query_seq, None)
        except template_utils.PrefilterError as exc:
            return template_utils.PrefilterResult(False, warning=str(exc))
        return template_utils.PrefilterResult(True)

    template_utils.TemplateHitFilter.prefilter = _prefilter_explicit_source
    original_read = getattr(template_utils.TemplateHitProcessor, "_bms_original_read", None)
    if original_read is None:
        original_read = template_utils.TemplateHitProcessor._fetch_or_read_cif
        template_utils.TemplateHitProcessor._bms_original_read = original_read

    def _read_source_or_corpus(self, pdb_id):
        # Keep the private source namespace authoritative. Generic hits still
        # read the immutable shared corpus without copying/linking its entries.
        corpus = os.environ.get("BMS_PROTENIX_GENERIC_MMCIF_DIR")
        if corpus and str(pdb_id).lower() not in normalized:
            path = Path(corpus) / f"{pdb_id}.cif"
            if path.is_file():
                return self._read_file(str(path))
        return original_read(self, pdb_id)

    template_utils.TemplateHitProcessor._fetch_or_read_cif = _read_source_or_corpus
    original_process = getattr(template_utils.TemplateHitProcessor, "_bms_original_process", None)
    if original_process is None:
        original_process = template_utils.TemplateHitProcessor.process
        template_utils.TemplateHitProcessor._bms_original_process = original_process

    def _process_explicit_source(self, query_seq, hit, max_date, release_dates, obsolete_pdbs, strict=False):
        pdb_id, _ = template_utils.get_pdb_id_and_chain(hit)
        if pdb_id in normalized:
            from datetime import datetime
            # The native reader also applies a corpus-date filter after loading
            # coordinates. Private exact inputs have no publication date; keep
            # its unknown-date metadata, but do not exclude the requested source
            # or redirect its private identifier through an obsolete-PDB table.
            max_date = datetime.max
            obsolete_pdbs = {key: value for key, value in obsolete_pdbs.items() if key != pdb_id}
        return original_process(self, query_seq, hit, max_date, release_dates, obsolete_pdbs, strict)

    template_utils.TemplateHitProcessor.process = _process_explicit_source
    template_utils.TemplateHitFilter._bms_allow_exact_duplicate_pdb_ids = normalized
    print(
        "[run_protenix_inference] Allowing exact duplicate templates for PDB IDs:",
        ",".join(sorted(normalized)),
    )


def _install_native_bondless_input_support() -> None:
    """Represent a genuinely bond-free native molecule with an empty bond list.

    The pinned native annotation owner copies AtomArray.bonds unconditionally.
    Biotite's None and an empty BondList both mean no bonds; preserve every atom
    and leave all existing covalent connectivity untouched.
    """
    from biotite.structure import BondList
    from protenix.data.inference.json_to_feature import SampleDictToFeatures

    if hasattr(SampleDictToFeatures, "_bms_bondless_original"):
        return
    original = SampleDictToFeatures.build_full_atom_array

    def build(self):
        atoms = original(self)
        if atoms.bonds is None:
            atoms.bonds = BondList(len(atoms))
        return atoms

    SampleDictToFeatures._bms_bondless_original = original
    SampleDictToFeatures.build_full_atom_array = build


def _detect_visible_gpu_compute_capability() -> tuple[int, int] | None:
    # Query visible GPU compute capability via nvidia-smi without importing torch.
    target_gpu: str | None = None
    if 'CUDA_VISIBLE_DEVICES' in os.environ:
        raw_visible = os.environ['CUDA_VISIBLE_DEVICES'].strip()
        tokens = [tok.strip() for tok in raw_visible.split(',') if tok.strip()]
        if not tokens or tokens[0] == '-1' or tokens[0].lower() == 'nodevfiles':
            return None
        target_gpu = tokens[0]
    try:
        proc = subprocess.run(
            ['nvidia-smi', '--query-gpu=index,uuid,compute_cap', '--format=csv,noheader'],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    rows: list[tuple[str, str, tuple[int, int]]] = []
    for line in proc.stdout.splitlines():
        parts = [part.strip() for part in line.split(',')]
        if len(parts) < 3:
            continue
        cap_parts = parts[2].split('.')
        if len(cap_parts) != 2:
            continue
        try:
            cap = (int(cap_parts[0]), int(cap_parts[1]))
        except ValueError:
            continue
        rows.append((parts[0], parts[1], cap))
    if not rows:
        return None
    if target_gpu is None:
        return rows[0][2]
    for idx, gpu_uuid, cap in rows:
        if target_gpu == idx or target_gpu == gpu_uuid or (
            len(target_gpu) >= 8 and gpu_uuid.startswith(target_gpu)
        ):
            return cap
    return None


def _load_jit_cache_module():
    try:
        from lib import jit_cache as mod
        return mod
    except Exception:
        pass
    candidate = Path(__file__).resolve().parent / "lib" / "jit_cache.py"
    if not candidate.is_file():
        return None
    spec = importlib.util.spec_from_file_location("bms_jit_cache", candidate)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _prebuilt_layernorm_metadata_paths() -> list[Path]:
    paths: list[Path] = []
    explicit = os.environ.get('BMS_PROTENIX_LAYERNORM_METADATA', '').strip()
    if explicit:
        paths.append(Path(explicit))
    paths.append(Path('/opt/protenix/fast_layer_norm_archs.json'))
    seen: set[str] = {str(p) for p in paths}
    for entry in sys.path:
        if not entry:
            continue
        cand = Path(entry) / 'protenix' / 'model' / 'layer_norm' / 'fast_layer_norm_archs.json'
        key = str(cand)
        if key not in seen:
            seen.add(key)
            paths.append(cand)
    return paths


def _prebuilt_layernorm_has_verified_cubin(major: int, minor: int) -> bool:
    # Check image-baked prebuild metadata without importing protenix or torch.
    target_sm = f'sm_{major}{minor}'
    for meta_path in _prebuilt_layernorm_metadata_paths():
        try:
            if not meta_path.is_file():
                continue
            payload = json.loads(meta_path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        verified = payload.get('verified_sm_cubins')
        if not isinstance(verified, list) or target_sm not in verified:
            continue
        so_path_raw = payload.get('so_path')
        if isinstance(so_path_raw, str) and so_path_raw.strip():
            if not Path(so_path_raw).is_file():
                continue
        return True
    return False


def _configure_layernorm_for_gpu() -> None:
    # Select PyTorch LayerNorm on CUDA sm_120+ GPUs unless verified prebuilt cubins exist,
    # and scope fallback TORCH_CUDA_ARCH_LIST to the single visible GPU arch.
    if os.environ.get('LAYERNORM_TYPE', '').strip():
        return
    cap = _detect_visible_gpu_compute_capability()
    if cap is None:
        return
    major, minor = cap
    if not os.environ.get('TORCH_CUDA_ARCH_LIST', '').strip():
        os.environ['TORCH_CUDA_ARCH_LIST'] = f'{major}.{minor}'
    if major >= 12 and not _prebuilt_layernorm_has_verified_cubin(major, minor):
        os.environ['LAYERNORM_TYPE'] = 'torch'
        print(
            f'[PROTENIX] Detected CUDA sm_{major}{minor}; setting LAYERNORM_TYPE=torch '
            '(fast_layer_norm_cuda_v2 lacks sm_120+ cubins)'
        )


def _configure_jit_cache() -> dict[str, Any] | None:
    mod = _load_jit_cache_module()
    if mod is None:
        return None
    try:
        ignore = ('/tmp/triton',) if os.environ.get('BMS_JIT_CACHE_ROOT', '').strip() else None
        return mod.apply_jit_cache_env(
            os.environ,
            private_root=Path.cwd().resolve() / '.protenix_cache',
            keys=(
                'TORCH_EXTENSIONS_DIR',
                'TRITON_CACHE_DIR',
                'TORCHINDUCTOR_CACHE_DIR',
                'MPLCONFIGDIR',
            ),
            ignore_existing_values=ignore,
        )
    except Exception:
        return None


def _apply_default_params(args: argparse.Namespace) -> None:
    if not args.use_default_params:
        return
    if args.model_name != "protenix-v2":
        raise RuntimeError("Only the protenix-v2 checkpoint is supported")


def _install_coordinate_ledger(ledger_path: Path, context_path: Path) -> None:
    """Instrument the pinned dumper with runtime seed/sample identities."""

    from runner.dumper import DataDumper

    context = json.loads(context_path.read_text(encoding="utf-8"))
    if context.get("schema_name") != "cm_protenix_coordinate_context" or context.get("schema_version") != 1:
        raise RuntimeError("invalid canonical Protenix coordinate context")
    target_by_pdb_id = context.get("target_by_pdb_id")
    if not isinstance(target_by_pdb_id, dict) or not target_by_pdb_id:
        raise RuntimeError("canonical Protenix coordinate context has no target mapping")
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    original = DataDumper.dump_predictions

    def digest(path: Path) -> tuple[str, int]:
        value = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                value.update(chunk)
                size += len(chunk)
        return value.hexdigest(), size

    def instrumented(self, pred_dict, dump_dir, pdb_id, atom_array, entity_poly_type, seed):
        sorted_indices = list(self._get_ranker_indices(data=pred_dict))
        original(self, pred_dict, dump_dir, pdb_id, atom_array, entity_poly_type, seed)
        target_id = target_by_pdb_id.get(str(pdb_id))
        if not isinstance(target_id, str) or not target_id:
            raise RuntimeError(f"no canonical target mapping for Protenix task {pdb_id!r}")
        records = []
        prediction_root = Path(dump_dir) / "predictions"
        for rank_position, rank_value in enumerate(sorted_indices):
            rank_index = int(rank_value)
            structure = prediction_root / f"{pdb_id}_sample_{rank_index}.cif"
            confidence = prediction_root / f"{pdb_id}_summary_confidence_sample_{rank_index}.json"
            full_data = prediction_root / f"{pdb_id}_full_data_sample_{rank_index}.json"
            artifacts = []
            for role, path in (
                ("authoritative_cif", structure),
                ("confidence_json", confidence),
                ("full_data_json", full_data),
            ):
                if not path.is_file() or path.is_symlink():
                    raise RuntimeError(f"mandatory Protenix output is missing: {path}")
                file_sha256, size_bytes = digest(path)
                artifacts.append(
                    {
                        "semantic_role": role,
                        # Ledger paths are resolved by the CM finalizer against
                        # the declared native runtime root (the ledger parent),
                        # not Protenix's internal base_dir.  Keep one portable,
                        # containment-checked coordinate namespace.
                        "relative_path": path.resolve().relative_to(ledger_path.parent.resolve()).as_posix(),
                        "sha256": file_sha256,
                        "bytes": size_bytes,
                    }
                )
            records.append(
                {
                    "coordinates": {
                        "backend": "protenix_v2_ensemble",
                        "target_id": target_id,
                        "ordered_seed": int(seed),
                        "sample_index": rank_index,
                    },
                    "backend_rank_position": rank_position,
                    "artifacts": artifacts,
                }
            )
        descriptor = os.open(
            ledger_path,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0),
            0o640,
        )
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            for record in records:
                payload = memoryview(
                    (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
                )
                while payload:
                    written = os.write(descriptor, payload)
                    if written <= 0:
                        raise OSError("short write while appending Protenix coordinate ledger")
                    payload = payload[written:]
            os.fsync(descriptor)
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(descriptor)

    DataDumper.dump_predictions = instrumented


def _seal_coordinate_ledger(ledger_path: Path) -> None:
    os.chmod(ledger_path, 0o440)


def materialize_inline_protenix_msa(payload: list[dict], root: Path) -> bool:
    """Bridge native path-only search detection to its inline-first CPU reader.

    Keep inline values (including empty/query-only) authoritative. Materialized
    files are execution artifacts, not shared sequence-cache search results.
    Missing/None roles stay missing; no other chemistry is reconstructed.
    """
    changed = False
    for task_index, task in enumerate(payload):
        for entity_index, wrapper in enumerate(task.get('sequences', [])):
            chain = wrapper.get('proteinChain')
            if not isinstance(chain, dict):
                continue
            for key in ('pairedMsa', 'unpairedMsa'):
                inline = chain.get(key)
                if inline is None:
                    continue
                filename = 'pairing.a3m' if key == 'pairedMsa' else 'non_pairing.a3m'
                path = root / f'task_{task_index}' / f'entity_{entity_index}' / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                # Empty inline means query-only to the native reader. Give the
                # portable A3M validator a real query, while retaining ''.
                path.write_text(inline if inline else f">query\n{chain['sequence']}\n", encoding='utf-8')
                chain[key + 'Path'] = str(path.resolve())
                changed = True
    return changed


def prepare_inline_msa_input(infer_json: str, out_dir: str, *, use_template: bool = False, use_msa: bool = True) -> str:
    """Materialize native search inputs without changing submitted science.

    TemplatesPath is a per-chain hit file, never an mmCIF database directory.
    The installed template search requires pairing.a3m/non_pairing.a3m beside
    its output. Stage supplied alignments privately; when MSA is disabled only,
    a query-only alignment permits the independently requested template search.
    """
    source = Path(infer_json)
    source_bytes = source.read_bytes()
    payload = json.loads(source_bytes)
    root = Path(out_dir) / 'inline_msa' / hashlib.sha256(source_bytes).hexdigest()[:16]
    changed = materialize_inline_protenix_msa(payload, root)
    if use_template:
        import shutil
        for task_index, task in enumerate(payload):
            for entity_index, wrapper in enumerate(task.get('sequences', [])):
                chain = wrapper.get('proteinChain')
                if not isinstance(chain, dict):
                    continue
                if chain.get('templatesPath') and Path(chain['templatesPath']).is_file():
                    continue  # Explicit native hit-file authority wins.
                directory = root / f'task_{task_index}' / f'entity_{entity_index}'
                supplied = False
                for key, filename in [('pairedMsaPath', 'pairing.a3m'), ('unpairedMsaPath', 'non_pairing.a3m')]:
                    source = Path(chain[key]) if chain.get(key) else None
                    if source is None or not source.is_file():
                        continue
                    directory.mkdir(parents=True, exist_ok=True)
                    destination = directory / filename
                    if source.resolve() != destination.resolve():
                        shutil.copyfile(source, destination)
                    chain[key] = str(destination.resolve())
                    supplied = changed = True
                if not supplied and not use_msa:
                    directory.mkdir(parents=True, exist_ok=True)
                    destination = directory / 'non_pairing.a3m'
                    destination.write_text(f">query\n{chain['sequence']}\n", encoding='utf-8')
                    chain['unpairedMsaPath'] = str(destination.resolve())
                    changed = True
    if not changed:
        return infer_json
    derived = root / 'input.json'
    derived.write_text(json.dumps(payload, indent=2), encoding='utf-8')
    return str(derived.resolve())


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Protenix inference with raw confidence dumps enabled.")
    parser.add_argument("--input", required=True, help="Input JSON file or directory.")
    parser.add_argument("--out_dir", default="./output", help="Output directory.")
    parser.add_argument("--seeds", default="101", help="Comma-separated seeds.")
    parser.add_argument("--cycle", type=int, default=10, help="Pairformer cycle number.")
    parser.add_argument("--step", type=int, default=200, help="Diffusion steps.")
    parser.add_argument("--sample", type=int, default=5, help="Number of samples.")
    parser.add_argument("--dtype", default="bf16", help="Inference dtype.")
    parser.add_argument("--model_name", choices=("protenix-v2",), default="protenix-v2", help="Model checkpoint name (V2 only).")
    parser.add_argument("--use_msa", type=_parse_bool, default=True, help="Whether to use MSA for inference.")
    parser.add_argument("--use_default_params", type=_parse_bool, default=False, help="Use recommended default parameters.")
    parser.add_argument("--trimul_kernel", default="cuequivariance", help="Triangle multiplicative update kernel.")
    parser.add_argument("--triatt_kernel", default="cuequivariance", help="Triangle attention kernel.")
    parser.add_argument("--enable_cache", type=_parse_bool, default=True, help="Enable diffusion cache.")
    parser.add_argument("--enable_fusion", type=_parse_bool, default=True, help="Enable efficient fusion.")
    parser.add_argument("--enable_tf32", type=_parse_bool, default=True, help="Enable TF32.")
    parser.add_argument("--msa_server_mode", default="protenix", help="MSA search mode.")
    parser.add_argument("--use_template", type=_parse_bool, default=False, help="Use templates.")
    parser.add_argument("--use_rna_msa", type=_parse_bool, default=False, help="Use RNA MSA.")
    parser.add_argument("--use_seeds_in_json", type=_parse_bool, default=False, help="Use seeds defined in the input JSON.")
    parser.add_argument("--kalign_binary_path", default=None)
    parser.add_argument("--hmmsearch_binary_path", default=None)
    parser.add_argument("--hmmbuild_binary_path", default=None)
    parser.add_argument("--seqres_database_path", default=None)
    parser.add_argument("--nhmmer_binary_path", default=None)
    parser.add_argument("--hmmalign_binary_path", default=None)
    parser.add_argument("--hmmbuild_rna_binary_path", default=None)
    parser.add_argument("--ntrna_database_path", default=None)
    parser.add_argument("--rfam_database_path", default=None)
    parser.add_argument("--rna_central_database_path", default=None)
    parser.add_argument("--nhmmer_n_cpu", type=int, default=None)
    parser.add_argument(
        "--allow_exact_duplicate_template_pdb_ids",
        default="",
        help="Comma-separated PDB IDs whose exact templates should bypass duplicate-query filtering.",
    )
    parser.add_argument("--cm-coordinate-ledger", default=None)
    parser.add_argument("--cm-coordinate-context", default=None)
    args = parser.parse_args()

    _apply_default_params(args)
    _configure_layernorm_for_gpu()
    _configure_jit_cache()

    if args.allow_exact_duplicate_template_pdb_ids:
        _install_exact_template_duplicate_allowlist(
            _parse_csv(args.allow_exact_duplicate_template_pdb_ids)
        )

    _install_native_bondless_input_support()
    from configs.configs_inference import inference_configs
    from runner.batch_inference import get_default_runner, preprocess_input
    from runner.inference import infer_predict

    if bool(args.cm_coordinate_ledger) != bool(args.cm_coordinate_context):
        raise RuntimeError("canonical coordinate ledger and context must be supplied together")
    if args.cm_coordinate_ledger:
        _install_coordinate_ledger(
            Path(args.cm_coordinate_ledger).resolve(),
            Path(args.cm_coordinate_context).resolve(),
        )

    inference_configs["dump_dir"] = args.out_dir
    runner_options = dict(
        seeds=_parse_int_list(args.seeds),
        n_sample=args.sample,
        dtype=args.dtype,
        model_name=args.model_name,
        use_msa=args.use_msa,
        trimul_kernel=args.trimul_kernel,
        triatt_kernel=args.triatt_kernel,
        enable_cache=args.enable_cache,
        enable_fusion=args.enable_fusion,
        enable_tf32=args.enable_tf32,
        use_template=args.use_template,
        use_rna_msa=args.use_rna_msa,
        use_seeds_in_json=args.use_seeds_in_json,
        kalign_binary_path=args.kalign_binary_path,
    )
    if not args.use_default_params:
        runner_options.update(n_cycle=args.cycle, n_step=args.step)
    runner = get_default_runner(**runner_options)
    runner.init_dumper(
        need_atom_confidence=True,
        sorted_by_ranking_score=runner.configs.sorted_by_ranking_score,
    )

    input_path = Path(args.input).expanduser().resolve()
    if input_path.is_dir():
        infer_jsons = sorted(
            str(file) for file in input_path.rglob("*") if file.is_file() and file.suffix == ".json"
        )
    elif input_path.is_file():
        infer_jsons = [str(input_path)]
    else:
        raise RuntimeError(f"Can not read a special file: {input_path}")

    for infer_json in infer_jsons:
        infer_json = prepare_inline_msa_input(infer_json, args.out_dir, use_template=args.use_template, use_msa=args.use_msa)
        runner.configs["input_json_path"] = preprocess_input(
            infer_json,
            out_dir=args.out_dir,
            use_msa=args.use_msa,
            use_template=args.use_template,
            use_rna_msa=args.use_rna_msa,
            msa_server_mode=args.msa_server_mode,
            hmmsearch_binary_path=args.hmmsearch_binary_path,
            hmmbuild_binary_path=args.hmmbuild_binary_path,
            seqres_database_path=args.seqres_database_path,
            nhmmer_binary_path=args.nhmmer_binary_path,
            hmmalign_binary_path=args.hmmalign_binary_path,
            hmmbuild_rna_binary_path=args.hmmbuild_rna_binary_path,
            ntrna_database_path=args.ntrna_database_path,
            rfam_database_path=args.rfam_database_path,
            rna_central_database_path=args.rna_central_database_path,
            nhmmer_n_cpu=args.nhmmer_n_cpu,
        )
        infer_predict(runner, runner.configs)

    if args.cm_coordinate_ledger:
        _seal_coordinate_ledger(Path(args.cm_coordinate_ledger).resolve())


if __name__ == "__main__":
    main()
