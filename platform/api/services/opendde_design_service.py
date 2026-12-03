'''OpenDDE v2-CO masked backbone design service.

Provides pure validation, contig/motif/binder task compilation, model-owned
generation-settings discovery schema, and manifest/publication reading for
OpenDDE v2-CO (opendde_v2_co.pt).

Standing rules enforced:
- Strictly v2-CO only: rejects opendde_v1 and non-CO checkpoints everywhere.
- Zero bespoke local cohort aggregation or derived math: returns only raw
  model-native per-design scores, coordinates/paths, and custody metadata.
- Dual Vast + Colab compatible: local MSA search forbidden, --use_template false,
  --use_rna_msa false.
'''
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SCRIPTS_DIR = REPO_ROOT / 'scripts'
for _p in (str(API_ROOT), str(SCRIPTS_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import opendde_backbone_design as design_engine
from opendde_chemistry import (
    CODE_LICENSE,
    Component,
    CovalentBond,
    DistanceConstraint,
    MAX_DISTANCE_CONSTRAINT_ANGSTROM,
    MODEL_VERSION,
    TfgConstraint,
    WEIGHTS_LICENSE,
    validate_chemistry,
)

OPENDDE_DESIGN_BACKEND = design_engine.DESIGN_BACKEND
OPENDDE_DESIGN_CHECKPOINT = design_engine.DESIGN_CHECKPOINT
OPENDDE_DESIGN_CHECKPOINT_FILENAME = design_engine.DESIGN_CHECKPOINT_FILENAME
OPENDDE_DESIGN_PUBLICATION_SCHEMA = design_engine.DESIGN_PUBLICATION_SCHEMA
OPENDDE_DESIGN_TASKS = design_engine.ALLOWED_DESIGN_TASKS
OPENDDE_BINDER_POLYMER_TYPES = design_engine.ALLOWED_POLYMER_TYPES


class MotifRangeItem(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    chain: Annotated[StrictStr, Field(min_length=1)]
    start: Annotated[StrictInt, Field(gt=0)]
    end: Annotated[StrictInt, Field(gt=0)]
    pad_left: Annotated[StrictInt, Field(ge=0)] = 0
    pad_right: Annotated[StrictInt, Field(ge=0)] = 0

    @model_validator(mode='after')
    def check_bounds(self) -> 'MotifRangeItem':
        if self.end < self.start:
            raise ValueError('motif_ranges end must be >= start')
        return self


class MaskedChainItem(BaseModel):
    model_config = ConfigDict(extra='forbid')

    sequence: Annotated[StrictStr, Field(min_length=1)]
    polymer_type: Literal['protein', 'rna', 'dna'] = 'protein'
    count: Annotated[StrictInt, Field(ge=1, le=8)] = 1
    name: str | None = None
    copy_ids: list[str] | None = None


class OpenDDEBackboneDesignSettings(BaseModel):
    '''Typed OpenDDE v2-CO masked backbone design settings contract.'''

    model_config = ConfigDict(extra='forbid')

    opendde_checkpoint: Literal['opendde_v2_co'] = Field(
        default='opendde_v2_co',
        title='OpenDDE v2-CO checkpoint',
        description='Pinned OpenDDE v2-CO checkpoint (v2-only; opendde_v1 is excluded).',
    )
    opendde_design_task: Literal['unconditional', 'motif_scaffolding', 'binder_design'] = Field(
        default='unconditional',
        title='Backbone design task',
        description='Masked design task: unconditional, motif_scaffolding, or target-conditioned binder_design.',
    )
    opendde_target_lengths: str = Field(
        default='100',
        title='Target lengths',
        description='Comma-separated designed polymer lengths (e.g. 80,120).',
    )
    opendde_masked_sequence: str | None = Field(
        default=None,
        title='Masked sequence',
        description='Explicit wildcard sequence (X for protein, N for RNA/DNA) with optional fixed motif/framework residues.',
    )
    opendde_masked_chains: list[MaskedChainItem] | None = Field(
        default=None,
        title='Multi-chain masked design',
        description='Ordered list of designed masked chains (e.g. paired VH CDR-H3 + VL CDR-L3 redesign).',
    )
    opendde_binder_polymer_type: Literal['protein', 'rna', 'dna'] = Field(
        default='protein',
        title='Designed polymer type',
        description='Designed chain polymer chemistry (protein uses X -> UNK; RNA/DNA use N).',
    )
    opendde_binder_count: int = Field(
        default=1, ge=1, le=8,
        title='Designed chain copy count',
        description='Number of copies of the designed masked chain.',
    )
    opendde_motif_structure_path: str | None = Field(
        default=None,
        title='Motif structure (PDB/mmCIF)',
        description='Managed PDB/mmCIF structure for motif_scaffolding contig extraction.',
    )
    opendde_motif_model_number: int | None = Field(
        default=None,
        ge=1,
        title='Motif structure model number',
        description='Explicit 1-based MODEL number to extract from motif structure (defaults to MODEL 1).',
    )
    opendde_motif_contig: str | None = Field(
        default=None,
        title='Motif contig',
        description='Scaffold/motif contig specification (e.g. 10-20/A1-12/8-15/A20-28/10).',
    )
    opendde_motif_ranges: list[MotifRangeItem] | None = Field(
        default=None,
        title='Motif ranges',
        description='Structured motif residue spans with left/right masked scaffold padding.',
    )
    opendde_target_structure_path: str | None = Field(
        default=None,
        title='Target structure (PDB/mmCIF)',
        description='Managed PDB/mmCIF target structure for target-conditioned binder_design.',
    )
    opendde_target_model_number: int | None = Field(
        default=None,
        ge=1,
        title='Target structure model number',
        description='Explicit 1-based MODEL number to extract from target structure (defaults to MODEL 1).',
    )
    opendde_target_chains: str | None = Field(
        default=None,
        title='Target chains',
        description='Comma-separated chain IDs to extract from target_structure_path.',
    )
    opendde_target_sequence: str | None = Field(
        default=None,
        title='Target protein sequence',
        description='Optional fixed target protein sequence for binder_design.',
    )
    opendde_target_dna_sequence: str | None = Field(
        default=None,
        title='Target DNA sequence',
        description='Optional fixed target DNA sequence for binder_design.',
    )
    opendde_target_rna_sequence: str | None = Field(
        default=None,
        title='Target RNA sequence',
        description='Optional fixed target RNA sequence for binder_design.',
    )
    opendde_target_ligand_smiles: str | None = Field(
        default=None,
        title='Target ligand SMILES',
        description='Optional small-molecule target ligand SMILES string.',
    )
    opendde_target_ligand_ccd: str | None = Field(
        default=None,
        title='Target ligand CCD',
        description='Optional target ligand CCD identifier (e.g. CCD_ATP).',
    )
    opendde_target_ligand_sdf: str | None = Field(
        default=None,
        title='Target ligand file',
        description='Optional managed SDF/MOL/MOL2/PDB ligand file.',
    )
    opendde_target_ion: str | None = Field(
        default=None,
        title='Target ion',
        description='Optional target ion code (e.g. ZN, MG, CA).',
    )
    complex_components: list[Component] | None = Field(
        default=None,
        title='Ordered target components',
        description='Ordered OpenDDE v2 target entities (protein, dna, rna, ligand, ion).',
    )
    covalent_bonds: list[CovalentBond] | None = Field(
        default=None,
        title='Covalent bonds',
        description='Optional 1-based entity/copy/position/atom covalent bonds.',
    )
    distance_constraint: DistanceConstraint | None = Field(
        default=None,
        title='Native distance constraints (<= 32 A)',
        description='Optional trunk site/pair distance constraints up to 32 A.',
    )
    constraint: TfgConstraint | None = Field(
        default=None,
        title='TFG guidance constraints',
        description='Optional Training-Free Guidance movable_chains, contact, or epitope constraints.',
    )
    opendde_emit_poly_gly_pdb: bool = Field(
        default=True,
        title='Emit UNK->GLY inverse-folding PDBs',
        description='Convert UNK residues to GLY N/CA/C/O PDBs for ProteinMPNN/LigandMPNN/FAMPNN/Caliby while preserving raw UNK CIFs.',
    )
    opendde_preserve_original_unk_cif: bool = Field(
        default=True,
        title='Preserve original raw UNK CIFs',
        description='Always retain untouched raw UNK mmCIF outputs in original/ and native_raw/.',
    )
    opendde_use_msa: bool = Field(
        default=False,
        title='Use controller-prepared MSA for fixed target chains',
        description='Use controller-prepared target MSAs while upstream masks UNK tokens; local search is disabled.',
    )
    opendde_msa_backend: Literal['none', 'auto', 'colabfold_api', 'neurosnap_api'] = Field(
        default='none',
        title='MSA backend',
        description='Controller-owned MSA backend (local search disabled).',
    )
    opendde_use_template: bool = Field(
        default=False,
        title='Use supplied templates',
        description='Enable user-supplied templatesPath (.hhr/.a3m) on fixed target chains without local database search.',
    )
    opendde_use_rna_msa: bool = Field(
        default=False,
        title='Use supplied RNA MSA',
        description='Enable user-supplied RNA MSA on fixed target RNA chains (requires opendde_use_msa=true).',
    )
    opendde_layernorm_type: Literal['torch', 'fast_layernorm'] = Field(
        default='torch',
        title='LayerNorm backend',
        description='LayerNorm backend (torch default; fast_layernorm falls back to torch if CUDA extension is unavailable).',
    )
    opendde_seeds: str = Field(
        default='101',
        title='Random seeds',
        description='Comma-separated integer model seeds.',
    )
    opendde_n_sample: int = Field(
        default=5, ge=1, le=32,
        title='Diffusion samples per seed',
        description='Number of diffusion backbone samples generated per seed.',
    )
    opendde_n_step: int = Field(
        default=200, ge=1, le=1000,
        title='Diffusion steps',
        description='Number of denoising steps (200 recommended full quality; 25 for fast exploration).',
    )
    opendde_n_cycle: int = Field(
        default=10, ge=1, le=20,
        title='Recycling cycles',
        description='Number of Pairformer trunk recycling cycles.',
    )
    opendde_dtype: Literal['bf16', 'fp32'] = Field(
        default='bf16',
        title='Inference precision',
        description='Numerical precision (bf16 default; fp32 full precision).',
    )
    opendde_enable_cache: bool = Field(default=True, title='Enable diffusion cache')
    opendde_enable_fusion: bool = Field(default=True, title='Enable kernel fusion')
    opendde_enable_tf32: bool = Field(default=True, title='Enable TF32')
    opendde_deterministic: bool = Field(default=False, title='Deterministic mode')
    opendde_kernel_mode: Literal['auto', '1', '0'] = Field(default='auto', title='OpenDDE-Kernel mode')
    opendde_low_memory: bool = Field(default=False, title='Low-memory kernel mode')
    opendde_numeric_mode: Literal['default', 'compat'] = Field(default='default', title='Kernel numeric mode')
    opendde_triatt_kernel: Literal['auto', 'cuequivariance', 'torch'] = Field(default='auto', title='Triangle attention kernel')
    opendde_trimul_kernel: Literal['auto', 'cuequivariance', 'torch'] = Field(default='auto', title='Triangle multiplication kernel')
    opendde_use_tfg_guidance: bool = Field(default=False, title='Enable TFG guidance')
    opendde_tfg_rigid: list[str] = Field(default_factory=list, title='TFG rigid overrides')
    opendde_need_atom_confidence: bool = Field(default=True, title='Emit atom confidence and PAE')
    opendde_cp_size: int = Field(default=1, ge=1, le=8, title='Context-parallel GPU count')


def parameter_schema() -> dict[str, Any]:
    schema = OpenDDEBackboneDesignSettings.model_json_schema()
    schema['$schema'] = 'https://json-schema.org/draft/2020-12/schema'
    schema['schema_name'] = 'opendde_backbone_design'
    schema['schema_version'] = 1
    return schema


def generation_settings_inventory(task: str = 'unconditional') -> dict[str, Any]:
    '''Discovery inventory compatible with /api/models/.../generation-settings.'''
    return {
        'model_id': OPENDDE_DESIGN_BACKEND,
        'mode': 'design_backbone',
        'task': task,
        'checkpoint': OPENDDE_DESIGN_CHECKPOINT,
        'checkpoint_filename': OPENDDE_DESIGN_CHECKPOINT_FILENAME,
        'model_version': MODEL_VERSION,
        'v2_only': True,
        'weights_license': WEIGHTS_LICENSE,
        'code_license': CODE_LICENSE,
        'use_template': False,
        'use_rna_msa': False,
        'request_field': 'pcad_opendde_co_settings_json',
        'parameter_schema': parameter_schema(),
    }


def _canonicalize_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = copy.deepcopy(raw or {})
    nested = src.get('pcad_opendde_co_settings_json') or src.get('opendde_co_settings')
    if isinstance(nested, str) and nested.strip():
        nested = json.loads(nested)
    merged = dict(src)
    if isinstance(nested, dict):
        merged.update(nested)

    alias_map = {
        'opendde_design_task': 'design_task',
        'pcad_task': 'design_task',
        'design_task': 'design_task',
        'task': 'design_task',
        'opendde_target_lengths': 'target_lengths',
        'pcad_target_lengths': 'target_lengths',
        'opendde_masked_sequence': 'masked_sequence',
        'opendde_masked_chains': 'masked_chains',
        'opendde_binder_polymer_type': 'binder_polymer_type',
        'opendde_binder_count': 'binder_count',
        'opendde_motif_structure_path': 'motif_structure_path',
        'opendde_motif_model_number': 'motif_model_number',
        'opendde_motif_contig': 'motif_contig',
        'opendde_motif_ranges': 'motif_ranges',
        'opendde_target_structure_path': 'target_structure_path',
        'opendde_target_model_number': 'target_model_number',
        'opendde_target_chains': 'target_chains',
        'opendde_target_sequence': 'target_sequence',
        'opendde_target_dna_sequence': 'target_dna_sequence',
        'opendde_target_rna_sequence': 'target_rna_sequence',
        'opendde_target_ligand_smiles': 'target_ligand_smiles',
        'opendde_target_ligand_ccd': 'target_ligand_ccd',
        'opendde_target_ligand_sdf': 'target_ligand_sdf',
        'opendde_target_ion': 'target_ion',
    }
    normalized: dict[str, Any] = dict(merged)
    for src_key, dest_key in alias_map.items():
        if src_key in merged and merged[src_key] is not None and (dest_key not in normalized or normalized[dest_key] is None):
            normalized[dest_key] = merged[src_key]
    if 'opendde_design_task' in merged and merged['opendde_design_task'] is not None:
        normalized['design_task'] = merged['opendde_design_task']
    if 'opendde_target_lengths' in merged and merged['opendde_target_lengths'] is not None:
        normalized['target_lengths'] = merged['opendde_target_lengths']
    return normalized


def validate_backbone_design_params(params: dict[str, Any] | None) -> list[str]:
    '''Pure validation for OpenDDE v2-CO masked backbone design parameters.'''
    errors: list[str] = []
    spec = _canonicalize_params(params)

    try:
        design_engine.validate_design_checkpoint(spec.get('opendde_checkpoint'))
    except ValueError as exc:
        errors.append(str(exc))

    task = str(spec.get('design_task') or 'unconditional').strip().lower()
    if task not in OPENDDE_DESIGN_TASKS:
        errors.append(
            f'Unsupported opendde_design_task {task!r}; expected one of {list(OPENDDE_DESIGN_TASKS)}.'
        )

    poly = str(spec.get('binder_polymer_type') or 'protein').strip().lower()
    if poly not in OPENDDE_BINDER_POLYMER_TYPES:
        errors.append(
            f'Unsupported opendde_binder_polymer_type {poly!r}; expected one of {list(OPENDDE_BINDER_POLYMER_TYPES)}.'
        )

    msa_backend = str(spec.get('opendde_msa_backend') or 'none').strip().lower()
    if msa_backend == 'local':
        errors.append('OpenDDE local MSA search is forbidden; use colabfold_api, neurosnap_api, auto, or none.')
    elif msa_backend not in {'none', 'auto', 'colabfold_api', 'neurosnap_api'}:
        errors.append(f'Unsupported opendde_msa_backend {msa_backend!r}.')

    try:
        design_engine.parse_seeds(spec.get('opendde_seeds', '101'))
    except ValueError as exc:
        errors.append(str(exc))

    try:
        design_engine.parse_tfg_rigid_list(spec.get('opendde_tfg_rigid'))
    except ValueError as exc:
        errors.append(str(exc))

    int_bounds = [
        ('opendde_n_sample', 1, 32, 5),
        ('opendde_n_step', 1, 1000, 200),
        ('opendde_n_cycle', 1, 20, 10),
        ('opendde_cp_size', 1, 8, 1),
        ('binder_count', 1, 8, 1),
    ]
    for field, lo, hi, default_val in int_bounds:
        raw_val = spec.get(field, default_val)
        if raw_val is None:
            continue
        if isinstance(raw_val, bool) or not isinstance(raw_val, int):
            try:
                if isinstance(raw_val, bool):
                    raise ValueError()
                val = int(raw_val)
            except (TypeError, ValueError):
                errors.append(f'{field} must be an integer between {lo} and {hi}.')
                continue
        else:
            val = raw_val
        if val < lo or val > hi:
            errors.append(f'{field} must be between {lo} and {hi}; got {val}.')

    kernel_mode = str(spec.get('opendde_kernel_mode') or 'auto').strip().lower()
    if kernel_mode not in {'auto', '1', '0'}:
        errors.append(f'Unsupported opendde_kernel_mode {kernel_mode!r}; expected auto, 1, or 0.')
    try:
        cp_size = int(spec.get('opendde_cp_size') or 1)
    except (TypeError, ValueError):
        cp_size = 1
    if cp_size > 1 and kernel_mode == '0':
        errors.append('Multi-GPU context parallelism (opendde_cp_size > 1) requires opendde_kernel_mode != 0.')

    dtype = str(spec.get('opendde_dtype') or 'bf16').strip().lower()
    if dtype not in {'bf16', 'fp32'}:
        errors.append(f'Unsupported opendde_dtype {dtype!r}; expected bf16 or fp32.')

    numeric_mode = str(spec.get('opendde_numeric_mode') or 'default').strip().lower()
    if numeric_mode not in {'default', 'compat'}:
        errors.append(f'Unsupported opendde_numeric_mode {numeric_mode!r}; expected default or compat.')

    for kname in ('opendde_triatt_kernel', 'opendde_trimul_kernel'):
        kval = str(spec.get(kname) or 'auto').strip().lower()
        if kval not in {'auto', 'cuequivariance', 'torch'}:
            errors.append(f'Unsupported {kname} {kval!r}; expected auto, cuequivariance, or torch.')

    layernorm_type = str(spec.get('opendde_layernorm_type') or 'torch').strip().lower()
    if layernorm_type not in {'torch', 'fast_layernorm'}:
        errors.append(f'Unsupported opendde_layernorm_type {layernorm_type!r}; expected torch or fast_layernorm.')

    use_msa_flag = design_engine.parse_bool(spec.get('opendde_use_msa'), default=False) and msa_backend != 'none'
    use_rna_msa_flag = design_engine.parse_bool(spec.get('opendde_use_rna_msa'), default=False)
    if use_rna_msa_flag and not use_msa_flag:
        errors.append('opendde_use_rna_msa=true requires opendde_use_msa=true and opendde_msa_backend != none.')

    if spec.get('opendde_preserve_original_unk_cif') is False:
        errors.append('Raw UNK mmCIF preservation is mandatory and cannot be disabled.')

    if not errors:
        # Validate task-specific structure, masked sequence(s), and chemistry/constraints
        try:
            raw_masked_chains = spec.get('masked_chains') if spec.get('masked_chains') is not None else spec.get('opendde_masked_chains')
            masked_chains = design_engine.normalize_masked_chains(raw_masked_chains, default_polymer_type=poly)
            if task == 'unconditional':
                raw_masked = str(spec.get('masked_sequence') or '').strip()
                if masked_chains:
                    if not any(design_engine.wildcard_char_for_polymer(mc['polymer_type']) in mc['sequence'] for mc in masked_chains):
                        errors.append('Unconditional masked_chains must contain at least one wildcard position.')
                elif raw_masked:
                    seq = design_engine.normalize_masked_sequence(raw_masked, poly)
                    wc = design_engine.wildcard_char_for_polymer(poly)
                    if wc not in seq:
                        errors.append(f'Unconditional masked_sequence must contain wildcard {wc!r}.')
                else:
                    lengths = design_engine.parse_target_lengths(spec.get('target_lengths') or '100')
                    if not lengths:
                        errors.append('Unconditional design requires target_lengths, masked_sequence, or masked_chains.')
            elif task == 'motif_scaffolding':
                raw_masked = str(spec.get('masked_sequence') or '').strip()
                has_struct = bool(str(spec.get('motif_structure_path') or '').strip())
                has_contig = bool(str(spec.get('motif_contig') or '').strip()) or bool(spec.get('motif_ranges'))
                if masked_chains:
                    has_wc = any(design_engine.wildcard_char_for_polymer(mc['polymer_type']) in mc['sequence'] for mc in masked_chains)
                    has_fix = any(any(ch != design_engine.wildcard_char_for_polymer(mc['polymer_type']) for ch in mc['sequence']) for mc in masked_chains)
                    if not (has_wc and has_fix):
                        errors.append('Motif scaffolding masked_chains must mix fixed residues and wildcard scaffold spans.')
                elif raw_masked:
                    seq = design_engine.normalize_masked_sequence(raw_masked, poly)
                    wc = design_engine.wildcard_char_for_polymer(poly)
                    if wc not in seq or all(ch == wc for ch in seq):
                        errors.append(f'Motif scaffolding masked_sequence must mix fixed residues and {wc!r} scaffold spans.')
                elif not (has_struct and has_contig):
                    errors.append('Motif scaffolding requires masked_chains, masked_sequence, or motif_structure_path + motif_contig/motif_ranges.')
            elif task == 'binder_design':
                has_target = any([
                    bool(str(spec.get('target_structure_path') or '').strip()),
                    bool(spec.get('complex_components')),
                    bool(spec.get('target_components')),
                    bool(str(spec.get('target_sequence') or '').strip()),
                    bool(str(spec.get('target_dna_sequence') or '').strip()),
                    bool(str(spec.get('target_rna_sequence') or '').strip()),
                    bool(str(spec.get('target_ligand_smiles') or '').strip()),
                    bool(str(spec.get('target_ligand_ccd') or '').strip()),
                    bool(str(spec.get('target_ligand_sdf') or '').strip()),
                    bool(str(spec.get('target_ion') or '').strip()),
                ])
                if not has_target:
                    errors.append('Binder design requires at least one target structure, component, sequence, ligand, or ion.')
                raw_masked = str(spec.get('masked_sequence') or '').strip()
                if masked_chains:
                    if not any(design_engine.wildcard_char_for_polymer(mc['polymer_type']) in mc['sequence'] for mc in masked_chains):
                        errors.append('Binder masked_chains must contain at least one wildcard position.')
                elif raw_masked:
                    seq = design_engine.normalize_masked_sequence(raw_masked, poly)
                    wc = design_engine.wildcard_char_for_polymer(poly)
                    if wc not in seq:
                        errors.append(f'Binder masked_sequence must contain wildcard {wc!r}.')
                else:
                    lengths = design_engine.parse_target_lengths(spec.get('target_lengths') or '80')
                    if not lengths:
                        errors.append('Binder design requires target_lengths, masked_sequence, or masked_chains.')
        except ValueError as exc:
            errors.append(str(exc))

    # Validate constraints when concrete component list is supplied inline
    if not errors and any(spec.get(k) is not None for k in ('covalent_bonds', 'distance_constraint', 'constraint')):
        # Only run full chemistry cross-check if structure files aren't deferred paths
        motif_path = str(spec.get('motif_structure_path') or '').strip()
        target_path = str(spec.get('target_structure_path') or '').strip()
        can_compile = (not motif_path or Path(motif_path).is_file()) and (not target_path or Path(target_path).is_file())
        if can_compile:
            try:
                design_engine.compile_backbone_design_tasks(spec)
            except (ValueError, FileNotFoundError) as exc:
                errors.append(str(exc))
        else:
            # Still validate distance_constraint <= 32 A and TFG shape independently
            try:
                if spec.get('distance_constraint') is not None:
                    from opendde_chemistry import DistanceConstraint as _DC
                    _DC.model_validate(spec['distance_constraint'])
                if spec.get('constraint') is not None:
                    from opendde_chemistry import TfgConstraint as _TC
                    _TC.model_validate(spec['constraint'])
            except Exception as exc:
                errors.append(str(exc))

    return errors


def build_backbone_design_tasks(params: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    '''Compile validated OpenDDE v2-CO masked tasks and task metadata.'''
    spec = _canonicalize_params(params)
    errs = validate_backbone_design_params(spec)
    if errs:
        raise ValueError('; '.join(errs))
    tasks, metas = design_engine.compile_backbone_design_tasks(spec)
    return design_engine.strip_msa_from_fully_masked_chains(tasks), metas


def _safe_relative(path_str: str) -> PurePosixPath:
    rel = PurePosixPath(path_str)
    if not path_str or chr(92) in path_str or rel.is_absolute() or any(part in ('', '.', '..') for part in path_str.split('/')):
        raise ValueError(f'Publication path escapes native root: {path_str!r}')
    return rel


def _resolve_native_root(output_dir: Path | str) -> Path:
    root = Path(output_dir).resolve()
    cad_native = root / 'collected' / 'protein_cad_native'
    if (cad_native / 'opendde_co_publication.json').is_file():
        return cad_native
    if (root / 'opendde_co_publication.json').is_file():
        return root
    raise FileNotFoundError(f'opendde_co_publication.json not found under {root}')


def read_opendde_design_publication(output_dir: Path | str) -> dict[str, Any]:
    '''Read and validate opendde_co_publication.json + per-design manifest (zero local stats).'''
    native_root = _resolve_native_root(output_dir)
    pub_path = native_root / 'opendde_co_publication.json'
    publication = json.loads(pub_path.read_text(encoding='utf-8'))
    if publication.get('schema') != OPENDDE_DESIGN_PUBLICATION_SCHEMA:
        raise ValueError(
            f'Unexpected OpenDDE CO publication schema: {publication.get("schema")!r}; '
            f'expected {OPENDDE_DESIGN_PUBLICATION_SCHEMA!r}'
        )
    if publication.get('v2_only') is not True or publication.get('checkpoint_name') != OPENDDE_DESIGN_CHECKPOINT:
        raise ValueError('OpenDDE CO publication failed v2-CO provenance check')

    manifest_rel = _safe_relative(str(publication.get('manifest') or 'design_manifest.json'))
    manifest_path = (native_root / manifest_rel).resolve()
    if not manifest_path.is_relative_to(native_root) or not manifest_path.is_file():
        raise FileNotFoundError(f'OpenDDE CO design_manifest.json missing at {manifest_path}')
    rows = json.loads(manifest_path.read_text(encoding='utf-8'))
    if not isinstance(rows, list):
        raise ValueError('design_manifest.json must be a JSON list')

    designs: list[dict[str, Any]] = []
    for row in rows:
        entry = copy.deepcopy(row)
        for path_key in ('structure_path', 'original_cif_path', 'native_structure_path', 'inverse_fold_pdb_path', 'metadata_path'):
            val = entry.get(path_key)
            if val:
                rel = _safe_relative(str(val))
                resolved = (native_root / rel).resolve()
                if not resolved.is_relative_to(native_root):
                    raise ValueError(f'Design artifact path escapes native root: {val!r}')
        meta_val = entry.get('metadata_path')
        if meta_val:
            meta_path = (native_root / _safe_relative(str(meta_val))).resolve()
            if meta_path.is_file():
                entry['native_record'] = json.loads(meta_path.read_text(encoding='utf-8'))
        designs.append(entry)

    return {
        'native_root': str(native_root),
        'publication': publication,
        'designs': designs,
    }


def read_opendde_design_manifest(output_dir: Path | str) -> list[dict[str, Any]]:
    '''Return per-design manifest rows with model-native scores and custody paths.'''
    return read_opendde_design_publication(output_dir)['designs']
