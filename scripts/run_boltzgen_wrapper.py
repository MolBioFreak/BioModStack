import argparse
import os
import sys
import yaml
import shutil
from pathlib import Path
import json
try:
    from scripts.lib.boltzgen_native import protocol_from_entities, selected_checkpoint_members
except ModuleNotFoundError:
    # Direct CLI inside /scripts; package imports use the same source helper.
    from lib.boltzgen_native import protocol_from_entities, selected_checkpoint_members
try:
    import gemmi
except ImportError:
    gemmi = None

# BoltzGen wrapper script for BioModStack pipeline
# Uses the `boltzgen run` CLI

# =============================================================================
# STAGE PROGRESS REPORTING
# 6-stage indicator per Ariax.bio BoltzGen workflow
# =============================================================================
BOLTZGEN_STAGES = [
    ("design", "Design", "Generating candidate binder backbones"),
    ("inverse_folding", "Inverse Folding", "Designing sequences for structures"),
    ("design_folding", "Design Folding", "Validating sequence-structure compatibility"),
    ("folding", "Folding", "Predicting complex structures with Boltz-2"),
    ("affinity", "Affinity & Analysis", "Scoring predicted binding interactions"),
    ("filtering", "Filtering", "Ranking and selecting top candidates"),
]

API_BASE_URL = os.environ.get("API_BASE_URL", "http://localhost:8000")

def report_stage(stage: str, status: str, job_id: str = None, message: str = None):
    """
    Report BoltzGen stage progress to the API.
    
    Args:
        stage: Stage ID (design, inverse_folding, etc.)
        status: Status (starting, running, complete, error)
        job_id: Optional job ID for API reporting
        message: Optional status message
    """
    # Find stage info
    stage_info = next((s for s in BOLTZGEN_STAGES if s[0] == stage), None)
    stage_name = stage_info[1] if stage_info else stage
    stage_desc = stage_info[2] if stage_info else ""
    
    # Console output with stage indicator
    stage_idx = next((i for i, s in enumerate(BOLTZGEN_STAGES) if s[0] == stage), 0)
    total_stages = len(BOLTZGEN_STAGES)
    progress_bar = f"[{stage_idx + 1}/{total_stages}]"
    
    status_emoji = {"starting": "🔄", "running": "⚡", "complete": "✅", "error": "❌"}.get(status, "▶")
    
    print(f"\n{progress_bar} {status_emoji} {stage_name}: {message or stage_desc}")
    
    # Report to API if job_id provided
    if job_id and job_id != 'unknown':
        try:
            import requests
            requests.post(
                f"{API_BASE_URL}/api/jobs/{job_id}/stage",
                json={
                    "stage": stage,
                    "stage_name": stage_name,
                    "status": status,
                    "message": message or stage_desc,
                    "stage_index": stage_idx,
                    "total_stages": total_stages
                },
                timeout=5
            )
        except Exception:
            pass  # Non-critical, don't fail on reporting errors


def cif_to_pdb(cif_path: Path, pdb_path: Path):
    """Convert CIF to PDB using Gemmi (robust) or Biopython (fallback)."""
    # Try Gemmi first (Robust)
    if gemmi:
        try:
            st = gemmi.read_structure(str(cif_path))
            st.write_pdb(str(pdb_path))
            return True
        except Exception as e:
            print(f"Warning: Gemmi conversion failed for {cif_path}: {e}")

    # Fallback to Biopython (Fragile)
    try:
        from Bio.PDB import MMCIFParser, PDBIO
        parser = MMCIFParser(QUIET=True)
        structure = parser.get_structure("design", str(cif_path))
        io = PDBIO()
        io.set_structure(structure)
        io.save(str(pdb_path))
        return True
    except Exception as e:
        print(f"Warning: Fallback CIF to PDB conversion failed for {cif_path}: {e}")
        return False

def create_metadata_json(
    csv_path: Path,
    output_dir: Path,
    known_design_ids: set[str] | None = None,
    batch_prefix: str = "",
    core_protein_scientific_contract=None,
    producer_identity=None,
    filter_from_inverse_folded=None,
):
    """Convert BoltzGen metrics CSV to JSON metadata files."""
    if core_protein_scientific_contract == 1:
        from lib.filtering.evidence import csv_metadata
        return csv_metadata(csv_path, output_dir, known_design_ids, batch_prefix, producer_identity, filter_from_inverse_folded)
    try:
        import pandas as pd
        df = pd.read_csv(csv_path)
        for _, row in df.iterrows():
            base_id = str(row.get('id', row.get('file_name', 'unknown'))).replace('.cif', '')
            file_name = str(row.get('file_name', '')).replace('.cif', '')
            final_rank = row.get('final_rank', None)

            # BoltzGen final-ranked CIFs are typically named rank{N}_{base}.cif.
            candidate_ids = []
            if final_rank is not None and str(final_rank) not in {"", "nan", "None"}:
                try:
                    rank_num = int(float(final_rank))
                    rank_base = file_name or base_id
                    candidate_ids.append(f"rank{rank_num}_{rank_base}")
                except Exception:
                    pass

            if file_name:
                candidate_ids.append(file_name)
            candidate_ids.append(base_id)

            # De-duplicate while preserving order.
            deduped = []
            for cid in candidate_ids:
                if cid not in deduped:
                    deduped.append(cid)
            candidate_ids = deduped

            design_id = None
            for cid in candidate_ids:
                prefixed = f"{batch_prefix}{cid}" if batch_prefix else cid
                if known_design_ids and prefixed in known_design_ids:
                    design_id = prefixed
                    break
            if design_id is None:
                fallback = candidate_ids[0] if candidate_ids else base_id
                design_id = f"{batch_prefix}{fallback}" if batch_prefix else fallback

            metadata = {
                'design_id': design_id,
                'designed_sequence': row.get('designed_sequence', ''),
                'affinity_probability': float(row.get('affinity_probability_binary1', 0)),
                'design_ptm': float(row.get('design_ptm', 0)),
                'filter_rmsd': float(row.get('filter_rmsd', 0)),
                'source': 'boltzgen'
            }
            # Start with confidence_ prefix for Ingester compatibility
            json_path = output_dir / f"confidence_{design_id}.json"
            with open(json_path, 'w') as f:
                json.dump(metadata, f, indent=2)
        return True
    except Exception as e:
        print(f"Warning: Metadata JSON creation failed: {e}")
        return False


def extract_metrics_from_npz(batch_dir: Path, output_dir: Path, core_protein_scientific_contract=None, known_design_ids=None, batch_prefix="", producer_identity=None) -> int:
    """
    Extract confidence metrics from BoltzGen NPZ files.
    
    This is a fallback when the analysis step fails and no CSV is generated.
    NPZ files contain: iptm, ptm, protein_iptm, design_ptm, plddt (per-residue), etc.
    
    Returns: number of designs processed
    """
    if core_protein_scientific_contract == 1:
        from lib.filtering.evidence import npz_metadata
        return npz_metadata(batch_dir, output_dir, known_design_ids, batch_prefix, producer_identity)
    import numpy as np
    
    processed = 0
    
    # Search for NPZ files in intermediate outputs
    search_paths = [
        batch_dir / "intermediate_designs_inverse_folded" / "fold_out_npz",
        batch_dir / "intermediate_designs_inverse_folded",
        batch_dir / "final_ranked_designs",
        batch_dir
    ]
    
    for search_dir in search_paths:
        if not search_dir.exists():
            continue
            
        for npz_path in search_dir.glob("*.npz"):
            try:
                npz = np.load(npz_path)
                design_id = npz_path.stem
                
                # Extract key metrics (take mean across samples if multi-sample)
                def safe_mean(arr):
                    """Get scalar mean, handling NaN and multi-sample arrays."""
                    if arr is None or arr.size == 0:
                        return 0.0
                    val = np.nanmean(arr)
                    return float(val) if not np.isnan(val) else 0.0
                
                # Core confidence metrics
                iptm = safe_mean(npz.get('iptm'))
                ptm = safe_mean(npz.get('ptm'))
                protein_iptm = safe_mean(npz.get('protein_iptm'))
                design_ptm = safe_mean(npz.get('design_ptm'))
                design_iptm = safe_mean(npz.get('design_iptm'))
                target_ptm = safe_mean(npz.get('target_ptm'))
                
                # pLDDT requires special handling - it's per-residue
                # BoltzGen stores confidence as pLDDT-like values (0-100 scale)
                # Approximate pLDDT from ptm (typical correlation: pLDDT ≈ ptm * 100)
                # Or if per-residue plddt exists, use mean
                if 'plddt' in npz.files:
                    plddt = safe_mean(npz.get('plddt'))
                    if plddt < 1:  # Normalized 0-1 scale
                        plddt = plddt * 100
                else:
                    # Estimate from design_ptm (reasonable approximation)
                    plddt = design_ptm * 100 if design_ptm > 0 else ptm * 100
                
                metadata = {
                    'design_id': design_id,
                    'plddt': round(plddt, 2),
                    'iptm': round(iptm, 4),
                    'ptm': round(ptm, 4),
                    'protein_iptm': round(protein_iptm, 4),
                    'design_ptm': round(design_ptm, 4),
                    'design_iptm': round(design_iptm, 4),
                    'target_ptm': round(target_ptm, 4),
                    'source': 'boltzgen',
                    'metrics_source': 'npz'
                }
                
                json_path = output_dir / f"confidence_{design_id}.json"
                with open(json_path, 'w') as f:
                    json.dump(metadata, f, indent=2)
                
                processed += 1
                print(f"Extracted metrics from NPZ: {design_id} (pLDDT={plddt:.1f}, iPTM={iptm:.3f})")
                
            except Exception as e:
                print(f"Warning: Failed to extract metrics from {npz_path}: {e}")
                continue
        
        # If we found NPZ files in this directory, don't search others
        if processed > 0:
            break
    
    return processed


def auto_detect_protocol(config_path: str) -> str:
    """
    Auto-detect the appropriate BoltzGen protocol based on entity types in the YAML.
    
    Protocols:
    - protein-anything: For DNA, RNA, or protein targets
    - protein-small_molecule: For small molecule/ligand targets
    """
    try:
        with open(config_path, 'r') as f:
            config = yaml.safe_load(f)
        
        protocol = protocol_from_entities(config.get('entities', []))
        print(f"Auto-detected protocol: {protocol}")
        return protocol
        
    except Exception as e:
        print(f"Warning: Protocol auto-detection failed: {e}, using default")
        return "protein-small_molecule"

def run_with_native_identity(command, *, reuse=False):
    """Observe installed source around the existing invocation, not a version stamp."""
    from lib.boltzgen_native import observe_source, unavailable_identity
    before = observe_source()
    # Activate an in-memory, pinned import hook in native CLI subprocesses.
    # Unsupported source runs unchanged; this never adds an execution gate.
    import shlex
    import tempfile
    hook, observed = None, command
    try:
        tokens = shlex.split(command)
        if not reuse and '--output' in tokens:
            directory = Path(tokens[tokens.index('--output') + 1]) / 'source_correspondence'
            hook = tempfile.TemporaryDirectory(prefix='boltzgen-observer-')
            Path(hook.name, 'sitecustomize.py').write_text(
                'import boltzgen_source_correspondence as _bms\n_bms.install()\n')
            pythonpath = os.pathsep.join([hook.name, str(Path(__file__).resolve().parent),
                                         os.environ.get('PYTHONPATH', '')])
            observed = ('BMS_BOLTZGEN_CORRESPONDENCE_DIR=' + shlex.quote(str(directory.resolve()))
                        + ' PYTHONPATH=' + shlex.quote(pythonpath) + ' ' + command)
    except (OSError, ValueError, IndexError):
        observed = command
    try:
        code = os.system(observed)
    finally:
        if hook is not None:
            try:
                hook.cleanup()
            except OSError:
                pass
    after = observe_source()
    if reuse or code != 0 or before != after:
        return code, unavailable_identity('reused_failed_or_changed_producer')
    return code, after


def main():
    parser = argparse.ArgumentParser(description="Run BoltzGen Wrapper")
    parser.add_argument("--core-protein-scientific-contract", type=int, choices=[1], default=None)
    parser.add_argument("--config", type=str, help="Path to single design spec YAML (backward compat)")
    parser.add_argument("--configs", type=str, nargs='+', help="Paths to multiple design spec YAMLs for batch processing")
    parser.add_argument("--out_dir", type=str, required=True, help="Output directory")
    parser.add_argument("--num_designs", type=int, default=10, help="Number of designs to generate per config")
    parser.add_argument("--diffusion_batch_size", type=int, default=None,
                        help="Number of diffusion samples per BoltzGen trunk run")
    parser.add_argument("--batch_size", type=int, default=None,
                        help=argparse.SUPPRESS)
    parser.add_argument("--protocol", type=str, default="auto", 
                        help="BoltzGen protocol (auto, protein-anything, protein-small_molecule, etc)")
    
    # Diffusion parameters
    parser.add_argument("--step_scale", type=float, default=None, help="Fixed step scale (e.g., 1.8)")
    parser.add_argument("--noise_scale", type=float, default=None, help="Fixed noise scale (e.g., 0.98)")
    
    # Inverse folding parameters
    parser.add_argument("--inverse_fold_avoid", type=str, default=None, 
                        help="Disallowed residues (e.g., 'C' or 'KEC')")
    parser.add_argument("--inverse_fold_num_sequences", type=int, default=None,
                        help="Number of sequences per backbone")
    
    # Checkpoint paths are runtime placement, not scientific overrides.
    parser.add_argument("--design_checkpoints", nargs='+', default=None)
    parser.add_argument("--inverse_fold_checkpoint", default=None)
    parser.add_argument("--folding_checkpoint", default=None)
    parser.add_argument("--affinity_checkpoint", default=None)
    parser.add_argument("--moldir", default=None)
    # Checkpoint and pipeline control parameters (new)
    parser.add_argument("--checkpoint_mode", type=str, default=None,
                        choices=['diverse', 'adherence'],
                        help="Use single checkpoint (diverse or adherence) instead of both")
    parser.add_argument("--skip_inverse_folding", action="store_true",
                        help="Skip inverse folding step")
    parser.add_argument("--reuse", action="store_true",
                        help="Reuse existing results (resume interrupted run)")
    
    # Job tracking for progress reporting
    parser.add_argument("--job_id", type=str, default=None,
                        help="Job ID for progress reporting to API")
    
    args, unknown = parser.parse_known_args()
    
    # Collect config files (support both single and batch modes)
    config_files = []
    if args.configs:
        config_files = args.configs
    elif args.config:
        config_files = [args.config]
    else:
        print("Error: Must provide --config or --configs")
        sys.exit(1)

    if args.diffusion_batch_size is None and args.batch_size is not None:
        args.diffusion_batch_size = args.batch_size
    
    print(f"Processing {len(config_files)} config file(s) in batch mode")
    
    os.makedirs(args.out_dir, exist_ok=True)
    
    # Report stage 1: Design starting
    report_stage("design", "starting", args.job_id, f"Processing {len(config_files)} configs, {args.num_designs} designs each")
    
    # Process each config in the batch
    successful_configs = 0
    failed_configs = 0
    producer_identities = {}

    for i, config_path in enumerate(config_files):
        config_name = Path(config_path).stem
        batch_out_dir = Path(args.out_dir) / f"batch_{i}_{config_name}"
        preexisting_outputs = batch_out_dir.exists() and any(batch_out_dir.iterdir())
        batch_out_dir.mkdir(exist_ok=True)
        
        print(f"\n[{i+1}/{len(config_files)}] Processing: {config_path}")
        
        # Copy config for reproducibility
        shutil.copy(config_path, batch_out_dir / "run_config.yaml")
        
        # Auto-detect protocol if set to 'auto'
        if args.protocol == 'auto':
            protocol = auto_detect_protocol(config_path)
        else:
            protocol = args.protocol
        
        # BoltzGen CLI: boltzgen run <design_spec.yaml> --output <dir> --num_designs N --protocol X
        import shlex
        cmd = shlex.join(['boltzgen', 'run', str(config_path), '--output', str(batch_out_dir),
                          '--num_designs', str(args.num_designs), '--protocol', protocol])

        if args.diffusion_batch_size:
            cmd += f" --diffusion_batch_size {args.diffusion_batch_size}"

        # Add diffusion parameters if specified
        if args.step_scale is not None:
            cmd += f" --step_scale {args.step_scale}"
        if args.noise_scale is not None:
            cmd += f" --noise_scale {args.noise_scale}"
        
        # Add inverse folding parameters if specified
        if args.inverse_fold_avoid:
            cmd += ' --inverse_fold_avoid ' + shlex.quote(args.inverse_fold_avoid)
        if args.inverse_fold_num_sequences:
            cmd += f" --inverse_fold_num_sequences {args.inverse_fold_num_sequences}"
        
        # Explicit placement must not be combined with a second mode selector.
        import shlex
        if args.design_checkpoints and args.checkpoint_mode:
            parser.error('--design_checkpoints and --checkpoint_mode are mutually exclusive')
        active_members = selected_checkpoint_members(
            protocol, args.checkpoint_mode or 'both', args.skip_inverse_folding)
        if args.design_checkpoints:
            cmd += ' --design_checkpoints ' + shlex.join(args.design_checkpoints)
        elif args.checkpoint_mode:
            # Preserve the existing direct-wrapper mode aliases.
            checkpoint_map = {
                'diverse': 'huggingface:boltzgen/boltzgen1_diverse:boltzgen1_diverse.ckpt',
                'adherence': 'huggingface:boltzgen/boltzgen1_adherence:boltzgen1_adherence.ckpt'
            }
            cmd += f" --design_checkpoints {checkpoint_map[args.checkpoint_mode]}"
        for option, member in (
            ('inverse_fold_checkpoint', 'boltzgen1_ifold.ckpt'),
            ('folding_checkpoint', 'boltz2_conf_final.ckpt'),
            ('affinity_checkpoint', 'boltz2_aff.ckpt'),
            ('moldir', None),
        ):
            value = getattr(args, option)
            if value and (member is None or member in active_members):
                cmd += f' --{option} ' + shlex.quote(value)
        
        # Skip inverse folding if requested
        if args.skip_inverse_folding:
            cmd += " --skip_inverse_folding"
        
        # Reuse existing results (resume)
        if args.reuse:
            cmd += " --reuse"
        
        # Add any extra args passed through
        if unknown:
            cmd += " " + " ".join(unknown)
        
        print(f"Executing: {cmd}")
        if args.core_protein_scientific_contract == 1:
            ret, producer_identities[str(batch_out_dir)] = run_with_native_identity(cmd, reuse=args.reuse or bool(unknown) or preexisting_outputs)
        else:
            ret = os.system(cmd)
        
        if ret != 0:
            failed_configs += 1
            report_stage("design", "error", args.job_id, f"Config {i+1} failed (code {ret})")
            print(f"Warning: BoltzGen failed for {config_path} (code {ret}), continuing with next...")
        else:
            successful_configs += 1
            report_stage("design", "complete", args.job_id, f"Config {i+1} complete")

    if successful_configs == 0:
        msg = f"All {failed_configs} BoltzGen config(s) failed"
        report_stage("design", "error", args.job_id, msg)
        raise SystemExit(msg)
        
    # Stage 2-4 happen inside BoltzGen CLI (inverse_folding, design_folding, folding)
    # Report completion of internal BoltzGen stages
    report_stage("inverse_folding", "complete", args.job_id, "Sequence design completed")
    report_stage("design_folding", "complete", args.job_id, "Stability validation completed")
    report_stage("folding", "complete", args.job_id, "Complex structure prediction completed")
    
    # Stage 5: Affinity & Analysis (post-processing)
    report_stage("affinity", "starting", args.job_id, "Running post-processing analysis")
        
    # Post-processing: Consolidate outputs from all batch directories
    print("\n=== Post-processing: Consolidating outputs ===")
    designs_dir = Path(args.out_dir) / "designs"
    designs_dir.mkdir(exist_ok=True)
    
    # Collect all batch output directories
    batch_dirs = list(Path(args.out_dir).glob("batch_*"))
    if not batch_dirs:
        # Fallback: single config mode, outputs directly in out_dir
        batch_dirs = [Path(args.out_dir)]
    
    cif_converted = 0
    converted_design_ids = set()
    
    for batch_dir in batch_dirs:
        # Prefer final ranked outputs; fallback to intermediate outputs.
        # Stop at the highest-priority directory containing ranked CIFs so
        # 1-based final_*_designs and 0-based intermediate_ranked_*_designs
        # mirrors of the same structures are never double-converted.
        ranked_dir = batch_dir / "final_ranked_designs"
        extra_final = (
            sorted(p for p in ranked_dir.glob("final_*_designs") if p.is_dir() and p.name != "final_30_designs")
            if ranked_dir.exists() else []
        )
        extra_inter = (
            sorted(p for p in ranked_dir.glob("intermediate_ranked_*_designs") if p.is_dir() and p.name != "intermediate_ranked_10_designs")
            if ranked_dir.exists() else []
        )
        preferred_globs = [
            ranked_dir / "final_30_designs",
            *extra_final,
            ranked_dir / "intermediate_ranked_10_designs",
            *extra_inter,
        ]
        fallback_globs = [
            batch_dir / "intermediate_designs_inverse_folded",
            batch_dir / "intermediate_designs",
            batch_dir,
        ]

        candidate_cifs = []
        for search_dir in preferred_globs:
            if search_dir.exists():
                found = [p for p in sorted(search_dir.rglob("*.cif")) if "/before_refolding/" not in str(p)]
                if found:
                    candidate_cifs = found
                    break

        if not candidate_cifs:
            for search_dir in fallback_globs:
                if search_dir.exists():
                    found = [p for p in sorted(search_dir.rglob("*.cif")) if "/before_refolding/" not in str(p)]
                    if found:
                        candidate_cifs = found
                        break

        if not candidate_cifs:
            continue

        # Remove duplicate paths and "before_refolding" mirrors.
        unique_paths = []
        seen_paths = set()
        for cif in candidate_cifs:
            if "/before_refolding/" in str(cif):
                continue
            key = str(cif.resolve())
            if key not in seen_paths:
                unique_paths.append(cif)
                seen_paths.add(key)

        batch_prefix = batch_dir.name.replace("batch_", "b") + "_" if len(batch_dirs) > 1 else ""

        for cif in unique_paths:
            out_stem = f"{batch_prefix}{cif.stem}" if batch_prefix else cif.stem

            # Ensure uniqueness if same stem appears multiple times.
            suffix = 1
            unique_stem = out_stem
            while unique_stem in converted_design_ids:
                suffix += 1
                unique_stem = f"{out_stem}_{suffix}"

            pdb_name = f"{unique_stem}.pdb"
            pdb_path = designs_dir / pdb_name

            # Copy original CIF for zero data loss (Viewer prefers this for complexes)
            cif_dest_name = f"{unique_stem}.cif"
            shutil.copy(cif, designs_dir / cif_dest_name)

            if cif_to_pdb(cif, pdb_path):
                print(f"Converted: {cif.name} -> {pdb_name}")
                cif_converted += 1
                converted_design_ids.add(unique_stem)
                if args.core_protein_scientific_contract == 1:
                    try:
                        from boltzgen_source_correspondence import retain_converted
                    except ImportError:
                        pass  # Historical/staged runtimes without the observer still run.
                    else:
                        retain_converted(batch_dir / 'source_correspondence', cif, pdb_path, unique_stem)
    
    if cif_converted == 0:
        print("Warning: No CIF files converted to PDB")
    else:
        print(f"Converted {cif_converted} CIF files to PDB across {len(batch_dirs)} batch(es)")
    
    # Convert metrics CSVs to JSON metadata from all batches
    # Fall back to NPZ extraction if CSV not available (analysis step failed)
    csv_found = False
    for batch_dir in batch_dirs:
        for loc in [batch_dir / "final_ranked_designs" / "all_designs_metrics.csv",
                    batch_dir / "intermediate_designs_inverse_folded" / "metrics.csv"]:
            if loc.exists():
                batch_prefix = batch_dir.name.replace("batch_", "b") + "_" if len(batch_dirs) > 1 else ""
                create_metadata_json(
                    loc,
                    designs_dir,
                    known_design_ids=converted_design_ids,
                    batch_prefix=batch_prefix,
                    core_protein_scientific_contract=args.core_protein_scientific_contract,
                    producer_identity=producer_identities.get(str(batch_dir)),
                    filter_from_inverse_folded=None if unknown else not args.skip_inverse_folding,
                )
                print(f"Created JSON metadata from {loc}")
                csv_found = True
                break
    
    # Fallback: Extract metrics from NPZ files if no CSV found
    if not csv_found:
        print("No metrics CSV found - extracting from NPZ files (analysis step may have failed)")
        npz_extracted = 0
        for batch_dir in batch_dirs:
            npz_extracted += extract_metrics_from_npz(
                batch_dir, designs_dir, core_protein_scientific_contract=args.core_protein_scientific_contract,
                producer_identity=producer_identities.get(str(batch_dir)),
                known_design_ids=converted_design_ids,
                batch_prefix=batch_dir.name.replace("batch_", "b") + "_" if len(batch_dirs) > 1 else "",
            )
        if npz_extracted > 0:
            print(f"Extracted metrics from {npz_extracted} NPZ files")
    
    # Create minimal JSON for any PDBs still without metadata
    for pdb in designs_dir.glob("*.pdb"):
        json_path = designs_dir / f"confidence_{pdb.stem}.json"
        if not json_path.exists():
            with open(json_path, 'w') as f:
                metadata = {'design_id': pdb.stem, 'source': 'boltzgen'}
                if args.core_protein_scientific_contract == 1:
                    from lib.filtering.evidence import metric_evidence, CORE
                    metadata.update(core_protein_scientific_contract=1, metric_evidence={k: metric_evidence(k, None) for k in CORE})
                    from lib.filtering.evidence import correspondence_metadata
                    metadata.update(correspondence_metadata(designs_dir, pdb.stem))
                json.dump(metadata, f, allow_nan=False)
    
    report_stage("affinity", "complete", args.job_id, f"Processed {cif_converted} design metrics")
    
    # Stage 6: Filtering complete
    report_stage("filtering", "complete", args.job_id, f"{cif_converted} designs ready for analysis")
    
    print(f"BoltzGen batch execution completed. {cif_converted} designs in {designs_dir}")

if __name__ == "__main__":
    main()
