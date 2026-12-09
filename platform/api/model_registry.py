"""
Model Registry - Dynamic model/tool configuration system.

Loads model definitions from YAML config files, enabling new models
to be added without code changes.
"""

import os
import re
import json
import math
import yaml
from pathlib import Path
from typing import Dict, List, Optional, Any
from pydantic import BaseModel, Field, field_validator
from functools import lru_cache

from services.md.feature_gate import MD_MODEL_ID, molecular_dynamics_feature_enabled


KNOWN_INTEGRATION_WORKFLOW_IDS = frozenset({
    "antibody_design",
    "boltz_cp_experimental",
    "complex_prediction",
    "conformational_mapping",
    "protein_design",
    "structure_prediction",
})

INTEGRATION_STAGE_PARAMETER_ALLOWLIST = {
    "pytorch_frustratometer": frozenset({"run_frustratometer"}),
}


class ModelParameter(BaseModel):
    """Definition of a model parameter."""
    name: str
    type: str  # string, integer, number, boolean, file, directory, text
    description: str
    required: bool = False
    default: Optional[Any] = None
    enum: Optional[List[str]] = None
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    pattern: Optional[str] = None
    hidden: bool = False  # Advanced params hidden by default
    preset_type: Optional[str] = None  # pdb, sequence, ligand - for enhanced UI
    file_type: Optional[str] = None  # pdb, sdf, cif - file extension hint
    # Discovery-only presentation; not additional scientific admission rules.
    accepted_types: Optional[List[str]] = None
    label: Optional[str] = None
    units: Optional[str] = None
    group: Optional[str] = None
    ui_control: Optional[str] = None
    step: Optional[float] = None
    applicability: Optional[Dict[str, Any]] = None
    required_when: Optional[Dict[str, Any]] = None
    nullable_when: Optional[Dict[str, Any]] = None
    # Protein partial-flow native compiler metadata, shared by UI and agents.
    protein_native_cli: Optional[str] = None
    protein_native_path: Optional[str] = None
    protein_default: Optional[Any] = None
    defaults_by_task: Optional[Dict[str, Any]] = None
    read_only: bool = False
    authority: Optional[str] = None
    fixed_reason: Optional[str] = None


class ModelMode(BaseModel):
    """A mode/workflow within a model."""
    id: str
    name: str
    description: str
    params: List[str] = []  # Parameter names required for this mode
    selected_only: bool = False  # Launched from an owned Design selection, not a manual Job draft.
    compatibility_only: bool = False  # Retained requests, not a fresh capability; never an admission gate.


class NTPTemplate(BaseModel):
    """Pre-configured nucleotide template for LigandMPNN."""
    id: str
    name: str
    smiles: str
    description: str


class WorkflowIntegration(BaseModel):
    """Workflow-specific presentation and default for an optional model stage."""
    default_enabled: bool = False
    enabled_summary: str


class ModelIntegration(BaseModel):
    """Shared operator contract used when one model is embedded in many workflows."""
    stage_parameter: str
    operator_label: str
    checkpoint_label: Optional[str] = None
    model_summary: str
    semantic_roles: List[str] = Field(default_factory=list)
    workflows: Dict[str, WorkflowIntegration] = Field(default_factory=dict)


class RuntimeDependencyRef(BaseModel):
    """Trusted managed-storage binding, never an operator path or download URL."""
    model_config = {"extra": "forbid", "frozen": True}
    kind: str = Field(pattern=r"^(image|weights|runtime_data)$")
    # Nested managed members are resolved by the existing contained-root owner.
    # Reject empty/dot/traversal segments rather than normalizing their spelling.
    relative_path: str = Field(pattern=r"^[A-Za-z0-9_@.-]+(?:/[A-Za-z0-9_@.-]+)*$")

    @field_validator('relative_path')
    @classmethod
    def managed_relative_member(cls, value: str) -> str:
        if any(part in {'.', '..'} for part in value.split('/')):
            raise ValueError('Managed runtime members cannot contain dot segments')
        return value


# Managed scientific assets shared by independent provisioning and selected
# native workflows. These are logical bindings; the existing image/runtime
# owners bind immutable bytes. A model's composed workflow may select more.
INDEPENDENT_RUNTIME_MODELS = frozenset({
    "protenix", "opendde", "esmfold2", "fampnn",
    "boltz2", "proteinmpnn", "protein_modification_experimental",
    "caliby_binder", "caliby_experimental", "ligandmpnn", "bindcraft2", "protonpottsmpnn",
    # Fold-CP uses its own image with the native BoltzCP shared Boltz tree.
    "boltz_cp_experimental", "rfd4_proteina", "complexa", "laproteina",
    "family_msa_protein", "family_msa_nucleic", "pytorch_frustratometer",
    "conformational_mapping",
})


# Image-only selection does not promise the model's selected weights/stages.
# These public launcher entries already bind the named image in native plans.
INDEPENDENT_RUNTIME_IMAGES = (INDEPENDENT_RUNTIME_MODELS - {"conformational_mapping"}) | frozenset({
    'boltzgen', 'molecular_dynamics',
})


def model_image_dependencies(model_id: str) -> tuple[RuntimeDependencyRef, ...]:
    model = get_registry().get_model(model_id)
    if model is None or not model.enabled or model_id not in INDEPENDENT_RUNTIME_IMAGES:
        raise ValueError('Independent image binding is not available for this model')
    return (RuntimeDependencyRef(kind='image', relative_path=model.container),)


def model_runtime_dependencies(model_id: str, *, internal: bool = False) -> tuple[RuntimeDependencyRef, ...]:
    """Known managed bindings, not proof of the entire selected workflow closure.

    Trusted parent descriptors may resolve an embedded internal model; ordinary
    model provision callers retain public/enabled admission. Boltz uses its
    native semantic name, never an unproven qualified-file equivalence.
    """
    registry = get_registry()
    model = (registry.get_internal_model_definition(model_id) if internal
             else registry.get_model(model_id))
    known = INDEPENDENT_RUNTIME_MODELS | ({'boltzgen'} if internal else set())
    if model is None or not model.enabled or model_id not in known:
        raise ValueError("Independent runtime closure is not available for this model")
    if model_id == 'protein_modification_experimental':
        return _denovo_runtime_dependencies()
    if model_id == 'conformational_mapping':
        return workflow_pack_dependencies('conformational_mapping')
    refs = [RuntimeDependencyRef(kind="image", relative_path=model.container)]
    if model_id == 'rfd4_proteina':
        refs.append(RuntimeDependencyRef(kind='weights', relative_path='rfd4-proteina'))
    if model_id == 'laproteina':
        refs.append(RuntimeDependencyRef(kind='weights', relative_path='laproteina'))
    if model_id == 'complexa':
        from scripts.lib.complexa_contract import PROFILES
        refs.extend(RuntimeDependencyRef(kind=ref.kind, relative_path=ref.relative_path)
                    for task in PROFILES for ref in native_checkpoint_dependencies('RunComplexa', {
                        'complexa_request': {'task': task, 'task_name': 'preparation', 'operation': 'generate'}})[0])
    if model_id == 'bindcraft2':
        # Native campaign bind in scripts/run_bindcraft2.py; image-owned MPNN
        # plus the selected AlphaFold parameter tree.
        refs.append(RuntimeDependencyRef(kind='weights', relative_path='alphafold/params'))
    if model_id == 'caliby_experimental':
        from services.caliby_native import SUPPORTED_MODES, selected_assets
        # Union of the two public native tasks' declared default checkpoints;
        # a configured request still selects only its chosen checkpoint.
        for mode in sorted(SUPPORTED_MODES):
            selected = selected_assets(mode, {})
            refs.append(RuntimeDependencyRef(kind='weights',
                relative_path=selected['model_params_subdir'] + '/' + selected['checkpoint']))
    if model_id == 'caliby_binder':
        # Independent model preparation uses the same declared default as launch.
        # Exact nondefault requests use the existing configured-workflow preview.
        defaults = {field.name: field.default for field in model.params if field.default is not None}
        selected, _ = native_checkpoint_dependencies('RunCalibyBinder', defaults)
        refs.extend(RuntimeDependencyRef(kind=item.kind, relative_path=item.relative_path)
                    for item in selected)
    weights = {"protenix": "protenix", "opendde": "opendde", "esmfold2": "esmfold2",
               "boltz2": "boltz", "boltz_cp_experimental": "boltz"}
    if model_id in weights:
        refs.append(RuntimeDependencyRef(kind="weights", relative_path=weights[model_id]))
    # Native preparation/filter stages are part of these models, not optional
    # remote additions (modules/{fampnn,proteinmpnn}.nf).
    if model_id in {"fampnn", "proteinmpnn"}:
        refs.append(RuntimeDependencyRef(kind="image", relative_path="pyrosetta_tools.sif"))
    return tuple(refs)


def _denovo_runtime_dependencies() -> tuple[RuntimeDependencyRef, ...]:
    """Built-in family preload only, never a selected scientific launch recipe.

    Reuse native asset owners without manufacturing requests. Operator runtime
    overrides belong to selected-request preparation, not these defaults.
    """
    from native_components import LABEL_ASSETS

    refs = []
    for label in ('Foundry', 'DISCO', 'LaProteina', 'RFD4Proteina'):
        image, _, weights, _ = LABEL_ASSETS[label]
        refs.append(RuntimeDependencyRef(kind='image', relative_path=image))
        if weights:
            refs.append(RuntimeDependencyRef(kind='weights', relative_path=weights))
    # Family preload retains the complete managed DISCO, RFD4, and Complexa trees.
    refs.append(RuntimeDependencyRef(kind='weights', relative_path='disco'))
    refs.append(RuntimeDependencyRef(kind='weights', relative_path='rfd4-proteina'))
    refs.extend(model_runtime_dependencies('complexa'))
    for peer in ('fampnn', 'proteinmpnn', 'esmfold2'):
        refs.extend(model_runtime_dependencies(peer))
    refs.extend(model_image_dependencies('caliby_experimental'))
    refs.extend(model_image_dependencies('protenix'))
    refs.extend(model_image_dependencies('opendde'))
    refs.extend(model_image_dependencies('boltz2'))
    for process in ('RunLaProteina', 'RunCalibyResequence', 'RunBoltz', 'ProtenixPredict'):
        dependencies, _ = native_checkpoint_dependencies(process, {})
        refs.extend(RuntimeDependencyRef(kind=dep.kind, relative_path=dep.relative_path)
                    for dep in dependencies)
    dependencies, _ = native_checkpoint_dependencies('OpenDDEPredict', {'opendde_checkpoint': 'both'})
    refs.extend(RuntimeDependencyRef(kind=dep.kind, relative_path=dep.relative_path)
                for dep in dependencies)
    return tuple(dict.fromkeys(refs))


WORKFLOW_PACK_IDS = (
    "structure_prediction",
    "antibody_denovo",
    "de_novo_design",
    "nanopore",
    "conformational_mapping",
    "molecular_dynamics",
)


def workflow_pack_weight_groups(workflow_id: str) -> dict[str, tuple[str, ...]]:
    """Input-free consumer layouts; preparation never selects scientific settings.

    ESMFold fast/full share the managed tree (including its HF assets). Binder
    validation uses Protenix without generic template search; its target-anchored
    mode constructs a task-local CIF, not a bulk mmCIF corpus.
    PyTorch Frustratometer checkpoints are image-owned and add no shared weight members.
    """
    if workflow_id == 'de_novo_design':
        from scripts.lib.complexa_contract import PROFILES
        groups = {'generators': tuple(ref.relative_path for ref in _denovo_runtime_dependencies()
                                      if ref.kind == 'weights'),
                  'rfd4_proteina': ('rfd4-proteina',),
                  'disco': ('disco',),
                  'laproteina': tuple(ref.relative_path for ref in
                                      native_checkpoint_dependencies('RunLaProteina', {})[0]),
                  'complexa': tuple(ref.relative_path for ref in model_runtime_dependencies('complexa')
                                    if ref.kind == 'weights')}
        for model_id in ('boltz2', 'esmfold2', 'caliby_experimental'):
            groups[model_id] = tuple(ref.relative_path for ref in model_runtime_dependencies(model_id)
                                     if ref.kind == 'weights')
        groups['protenix'] = tuple(ref.relative_path for ref in
            native_checkpoint_dependencies('ProtenixPredict', {})[0])
        groups['opendde'] = tuple(ref.relative_path for ref in
            native_checkpoint_dependencies('OpenDDEPredict', {'opendde_checkpoint': 'both'})[0])
        return groups
    if workflow_id == 'antibody_denovo':
        from services.ppiflow_generation import MODES
        boltzgen, blockers = native_checkpoint_dependencies('RunBoltzGen', {
            'boltzgen_checkpoint_mode': 'both', 'boltzgen_protocol': 'protein-small_molecule'})
        if blockers:
            raise ValueError('Native BoltzGen pack dependencies are unresolved')
        groups = {
            'bindcraft2': ('alphafold/params',),
            'boltzgen': tuple(dep.relative_path for dep in boltzgen),
            'caliby_binder': tuple(dep.relative_path for dep in
                native_checkpoint_dependencies('RunCalibyBinder', {})[0]),
            'antifold': ('antifold',),
            'boltz2': ('boltz',),
            'esmfold2': ('esmfold2',),
        }
        groups.update({'ppiflow_' + mode: ('ppiflow/' + fields[2],)
                       for mode, fields in MODES.items()})
        groups['protenix'] = tuple(dep.relative_path for dep in
            native_checkpoint_dependencies('ProtenixPredict', {})[0])
        groups['opendde'] = tuple(dep.relative_path for dep in
            native_checkpoint_dependencies('OpenDDEPredict', {'opendde_checkpoint': 'both'})[0])
        return groups
    if workflow_id == 'nanopore':
        from native_components import ngs_dorado_model_dependencies

        dorado = tuple(dep.relative_path for dep in ngs_dorado_model_dependencies({}, 'ont_basecall_dna') if dep.relative_path)
        return {'dorado': dorado} if dorado else {}
    if workflow_id == 'conformational_mapping':
        return {
            'openfold3': ('openfold3/of3-p2-155k.pt',),
            'protenix': tuple(dep.relative_path for dep in native_checkpoint_dependencies('ProtenixPredict', {})[0]),
            'opendde': tuple(dep.relative_path for dep in native_checkpoint_dependencies('OpenDDEPredict', {})[0]),
            'bioemu2': tuple(dep.relative_path for dep in native_checkpoint_dependencies('CanonicalBioEmu2Ensemble', {})[0]),
        }
    if workflow_id == 'molecular_dynamics':
        return {}
    if workflow_id != 'structure_prediction':
        raise ValueError('Workflow pack binding is not available')
    boltz, _ = native_checkpoint_dependencies('RunBoltz', {})
    native_boltz = tuple(d.relative_path for d in boltz)
    groups = {'boltz': ('boltz',), 'fold_cp': ('boltz',),
              'boltz_native': native_boltz,
              'esmfold2_fast': ('esmfold2',), 'esmfold2_full': ('esmfold2',),
              'opendde': tuple(d.relative_path for d in native_checkpoint_dependencies('OpenDDEPredict', {'opendde_checkpoint': 'both'})[0])}
    for name, process, settings in (
        ('protenix', 'ProtenixPredict', {'protenix_use_template': False}),
        ('protenix_anchored', 'ProtenixFromComplex', {
            'protenix_anchor_target': True, 'protenix_use_template': False}),
    ):
        dependencies, _ = native_checkpoint_dependencies(process, settings)
        members = tuple(d.relative_path for d in dependencies)
        groups[name] = members
        groups['boltz_' + name] = ('boltz', *members)
        groups['boltz_native_' + name] = (*native_boltz, *members)
    return groups


def workflow_pack_weight_owners(workflow_id: str) -> dict[str, str]:
    """Keep acquisition ownership when projecting a multi-model pack's union.

    Consumer layout names are not always model IDs (and combined layouts are
    not acquisition owners). Use the native leaf groups, including optional
    Protenix members, without changing the pack's dependency selection.
    """
    if workflow_id in {'de_novo_design', 'nanopore', 'conformational_mapping', 'molecular_dynamics'}:
        # Heterogeneous/domain packs preserve declared-layout acquisition-owner resolution.
        return {}
    groups = workflow_pack_weight_groups(workflow_id)
    owners = (
        {group: ('ppiflow' if group.startswith('ppiflow_') else group) for group in groups}
        if workflow_id == 'antibody_denovo'
        else {
            'boltz': 'boltz2', 'esmfold2_fast': 'esmfold2',
            'protenix_anchored': 'protenix', 'opendde': 'opendde',
        }
    )
    return {member: owner for group, owner in owners.items()
            for member in groups[group]}


# De novo design preparation leaves: (component id, label, prepared by default). The ids select what is sent to a
# worker; they do not change inference settings. The default is the usual loop (RFD4 generation, the common
# sequence models, PyTorch Frustratometer, Protenix); the rest are added when a run needs them.
DENOVO_PACK_COMPONENTS = (
    ('rfd4_proteina', 'RFD4 (Proteina)', True),
    ('disco', 'DISCO', False),
    ('laproteina', 'La-Proteina', False),
    ('complexa', 'Complexa', False),
    ('proteinmpnn', 'ProteinMPNN', True),
    ('fampnn', 'FAMPNN', True),
    ('ligandmpnn', 'LigandMPNN', False),
    ('protonpottsmpnn', 'ProtonPottsMPNN', False),
    ('caliby_experimental', 'Caliby', False),
    ('pytorch_frustratometer', 'PyTorch Frustratometer', True),
    ('protenix', 'Protenix v2', True),
    ('opendde', 'OpenDDE v2', False),
    ('boltz2', 'Boltz-2', False),
    ('esmfold2', 'ESMFold2', False),
    ('molecular_dynamics', 'Molecular dynamics', False),
)


def _denovo_component_dependencies(component_id: str) -> tuple[RuntimeDependencyRef, ...]:
    """One de novo component's images and weights, from the same owners the full pack unions."""
    from native_components import LABEL_ASSETS

    def image(label):
        return RuntimeDependencyRef(kind='image', relative_path=LABEL_ASSETS[label][0])

    def native(process, settings=None):
        deps, _ = native_checkpoint_dependencies(process, settings or {})
        return [RuntimeDependencyRef(kind=d.kind, relative_path=d.relative_path) for d in deps]

    if component_id == 'rfd4_proteina':
        refs = [image('RFD4Proteina'), RuntimeDependencyRef(kind='weights', relative_path='rfd4-proteina')]
    elif component_id == 'disco':
        refs = [image('DISCO'), RuntimeDependencyRef(kind='weights', relative_path='disco')]
    elif component_id == 'laproteina':
        refs = [image('LaProteina'), *native('RunLaProteina')]
    elif component_id == 'complexa':
        refs = list(model_runtime_dependencies('complexa'))
    elif component_id in {'proteinmpnn', 'fampnn', 'boltz2', 'esmfold2', 'caliby_experimental', 'pytorch_frustratometer'}:
        refs = list(model_runtime_dependencies(component_id))
        if component_id == 'boltz2':
            refs.extend(native('RunBoltz'))
    elif component_id in {'ligandmpnn', 'protonpottsmpnn'}:
        refs = list(model_runtime_dependencies(component_id, internal=True))
    elif component_id == 'protenix':
        refs = [*model_image_dependencies('protenix'), *native('ProtenixPredict')]
    elif component_id == 'opendde':
        refs = [*model_image_dependencies('opendde'), *native('OpenDDEPredict', {'opendde_checkpoint': 'both'})]
    elif component_id == 'molecular_dynamics':
        refs = [image('MolecularDynamicsPreparation'), image('MolecularDynamicsGromacs'),
                image('MolecularDynamicsConstantPhPhbuilder'), image('MolecularDynamicsConstantPhFmm'),
                image('MolecularDynamicsAnalysis'),
                RuntimeDependencyRef(kind='runtime_data', relative_path='md-preparation/env-v2-explicit.txt')]
    else:
        raise ValueError('Unknown workflow preparation component')
    return tuple(refs)


def workflow_pack_components(workflow_id: str):
    """Selectable preparation leaves, not inference settings or dependency copies."""
    if workflow_id == 'de_novo_design':
        return tuple({'model_id': component_id, 'label': label, 'selected_by_default': default}
                     for component_id, label, default in DENOVO_PACK_COMPONENTS)
    if workflow_id != 'structure_prediction':
        return ()
    registry = get_registry()
    return tuple({'model_id': model_id, 'label': registry.get_internal_model_definition(model_id).name,
                  'selected_by_default': model_id in {'protenix', 'pytorch_frustratometer'}}
                 for model_id in ('protenix', 'opendde', 'pytorch_frustratometer', 'esmfold2', 'boltz2', 'boltz_cp_experimental'))


def workflow_pack_dependencies(workflow_id: str, component_ids=None):
    """Input-free union; omission retains historical whole-pack preparation."""
    if component_ids is not None:
        available = {item['model_id'] for item in workflow_pack_components(workflow_id)}
        if set(component_ids) - available:
            raise ValueError('Unknown workflow preparation component')
        if workflow_id == 'de_novo_design':
            return tuple({(ref.kind, ref.relative_path): ref for component_id in component_ids
                          for ref in _denovo_component_dependencies(component_id)}.values())
        refs = []
        for model_id in component_ids:
            if model_id == 'protenix':
                refs.extend(model_image_dependencies(model_id))
                refs.extend(native_checkpoint_dependencies('ProtenixFromComplex', {
                    'protenix_anchor_target': True, 'protenix_use_template': False})[0])
            elif model_id == 'opendde':
                refs.extend(model_image_dependencies(model_id))
                refs.extend(RuntimeDependencyRef(kind=item.kind, relative_path=item.relative_path)
                            for item in native_checkpoint_dependencies('OpenDDEPredict', {'opendde_checkpoint': 'both'})[0])
            else:
                refs.extend(model_runtime_dependencies(model_id))
        return tuple({(ref.kind, ref.relative_path): ref for ref in refs}.values())
    groups = workflow_pack_weight_groups(workflow_id)  # closed supported identity
    if workflow_id == 'de_novo_design':
        from native_components import LABEL_ASSETS
        refs = list(_denovo_runtime_dependencies())
        for label in ('RFD4Proteina', 'Complexa', 'MolecularDynamicsPreparation',
                      'MolecularDynamicsGromacs', 'MolecularDynamicsConstantPhPhbuilder',
                      'MolecularDynamicsConstantPhFmm', 'MolecularDynamicsAnalysis'):
            refs.append(RuntimeDependencyRef(kind='image', relative_path=LABEL_ASSETS[label][0]))
        for model_id in ('ligandmpnn', 'protonpottsmpnn'):
            refs.extend(model_runtime_dependencies(model_id, internal=True))
        refs.extend(model_runtime_dependencies('pytorch_frustratometer'))
        refs.append(RuntimeDependencyRef(kind='runtime_data',
            relative_path='md-preparation/env-v2-explicit.txt'))
        refs.extend(RuntimeDependencyRef(kind='weights', relative_path=member)
                    for members in groups.values() for member in members)
        return tuple(dict.fromkeys(refs))
    if workflow_id == 'antibody_denovo':
        from native_components import LABEL_ASSETS
        registry = get_registry()
        bindcraft2 = registry.get_model('bindcraft2')
        if bindcraft2 is None or not bindcraft2.enabled:
            raise ValueError('BindCraft2 runtime binding is unavailable')
        # All other labels are the native nextflow.config process bindings.
        images = {bindcraft2.container}
        images.update(LABEL_ASSETS[label][0] for label in (
            'BoltzGen', 'PPIFlow', 'MPNN', 'FAMPNN', 'Caliby', 'Antiberty',
            'pyrosetta_tools', 'Foundry', 'MolecularDynamicsPreparation',
            'MolecularDynamicsGromacs', 'MolecularDynamicsConstantPhPhbuilder',
            'MolecularDynamicsConstantPhFmm', 'MolecularDynamicsAnalysis'))
        images.update(ref.relative_path for model_id in ('protenix', 'opendde', 'boltz2', 'esmfold2')
                      for ref in model_image_dependencies(model_id))
        images.update(ref.relative_path for ref in model_runtime_dependencies('pytorch_frustratometer')
                      if ref.kind == 'image')
        refs = [RuntimeDependencyRef(kind='image', relative_path=path) for path in sorted(images)]
        refs.append(RuntimeDependencyRef(kind='runtime_data',
            relative_path='md-preparation/env-v2-explicit.txt'))
        refs.extend(RuntimeDependencyRef(kind='weights', relative_path=member)
                    for members in groups.values() for member in members)
        return tuple(dict.fromkeys(refs))
    if workflow_id == 'nanopore':
        from native_components import LABEL_ASSETS

        refs = [RuntimeDependencyRef(kind='image', relative_path=LABEL_ASSETS['dorado_gpu'][0])]
        refs.extend(RuntimeDependencyRef(kind='weights', relative_path=member)
                    for members in groups.values() for member in members)
        return tuple(dict.fromkeys(refs))
    if workflow_id == 'conformational_mapping':
        from native_components import LABEL_ASSETS

        refs = [
            RuntimeDependencyRef(kind='image', relative_path=LABEL_ASSETS['ConforNetsCanonical'][0]),
            RuntimeDependencyRef(kind='image', relative_path=LABEL_ASSETS['Protenix'][0]),
            RuntimeDependencyRef(kind='image', relative_path=LABEL_ASSETS['OpenDDE'][0]),
            RuntimeDependencyRef(kind='image', relative_path=LABEL_ASSETS['BioEmu2'][0]),
            *(ref for ref in model_runtime_dependencies('pytorch_frustratometer', internal=True) if ref.kind == 'image'),
        ]
        refs.extend(RuntimeDependencyRef(kind='weights', relative_path=member)
                    for members in groups.values() for member in members)
        return tuple(dict.fromkeys(refs))
    if workflow_id == 'molecular_dynamics':
        return _denovo_component_dependencies('molecular_dynamics')
    return workflow_pack_dependencies(workflow_id, [item['model_id']
        for item in workflow_pack_components(workflow_id)])


def _native_metadata_bytes(root, relative):
    """Read one bounded managed text member without following links or SDK imports."""
    import stat
    if not root or not Path(str(root)).is_absolute():
        raise FileNotFoundError('Trusted weights_root binding is missing')
    descriptor = os.open(str(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = Path(relative).parts
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        try:
            before = os.fstat(leaf)
            if not stat.S_ISREG(before.st_mode) or before.st_size > 1024 * 1024:
                raise ValueError('Native metadata must be a regular file of at most 1 MiB')
            with os.fdopen(os.dup(leaf), 'rb') as stream:
                data = stream.read(1024 * 1024 + 1)
            after = os.fstat(leaf)
            if len(data) > 1024 * 1024 or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError('Native metadata changed during read')
            return data
        finally:
            os.close(leaf)
    finally:
        os.close(descriptor)


def native_checkpoint_dependencies(process: str, params: dict):
    """Read native checkpoint selections, never approve bytes or sweep caches.

    This is shared selected-plan metadata, not another acquisition catalog.
    Missing installed upstream defaults remain distinct from known member names
    whose host placement is not yet bound. Download approval still belongs to
    model_acquisition_plan / services.runtime_acquisition; a native URL or alias
    is not an approved immutable acquisition manifest.
    """
    from component_runtime import SelectedDependency, UnresolvedField

    dependencies, blockers = [], []

    def require(key, authority, reason, *, member=None, release=None):
        dependencies.append(SelectedDependency(key, 'weights', member, authority,
            semantic_release=release,
            compatibility_authority='model_acquisition_plan; scripts/lib/pinned_weight_layout.py'))
        blockers.append(UnresolvedField(key, 'dependency_closure', authority, reason))

    from services.colabfold_cuda_policy import is_colabfold_cuda_enabled_for
    _cf_owner = 'services.colabfold_cuda_policy:native_checkpoint_dependencies'

    if (
        process in {'ProtenixPredict', 'ProtenixFromComplex', 'BatchProtenixValidation',
                    'CanonicalProtenixEnsemble', 'PrepareProtenixExecution'}
        and is_colabfold_cuda_enabled_for('protenix', params)
    ):
        dependencies.append(SelectedDependency('weights:colabfold_cuda:af3am-protenix2', 'weights',
            'colabfold_cuda/af3am-protenix2', _cf_owner, selector='colabfold_cuda_weights',
            selector_subpath='af3am-protenix2'))
        dependencies.append(SelectedDependency('weights:protenix:common/components.cif', 'weights',
            'protenix/common/components.cif', _cf_owner, selector='protenix_weights',
            selector_subpath='common/components.cif'))
        return tuple(dependencies), tuple(blockers)

    if (
        process in {'OpenDDEPredict', 'OpenDDEFromComplex', 'BatchOpenDDEValidation',
                    'CanonicalOpenDDEEnsemble', 'PrepareOpenDDEExecution'}
        and is_colabfold_cuda_enabled_for('opendde', params)
    ):
        _opendde_cp = int(params.get('opendde_cp_size') or 1)
        if _opendde_cp <= 1 and isinstance(params.get('cm_request'), dict):
            _cm_od = params['cm_request'].get('opendde')
            if isinstance(_cm_od, dict) and _cm_od.get('cp_size') is not None:
                try:
                    _opendde_cp = max(_opendde_cp, int(_cm_od['cp_size']))
                except (TypeError, ValueError):
                    pass
        if _opendde_cp <= 1:
            dependencies.append(SelectedDependency('weights:colabfold_cuda:af3am-opendde_v2', 'weights',
                'colabfold_cuda/af3am-opendde_v2', _cf_owner, selector='colabfold_cuda_weights',
                selector_subpath='af3am-opendde_v2'))
            dependencies.append(SelectedDependency('weights:opendde:common/components.cif', 'weights',
                'opendde/common/components.cif', _cf_owner, selector='opendde_weights',
                selector_subpath='common/components.cif'))
            return tuple(dependencies), tuple(blockers)

    if (
        process in {'RunBoltz', 'BoltzFromSequenceTask', 'BoltzFromSequenceWithMSATask',
                    'BoltzFromComplex', 'BatchBoltzValidation', 'PredictTargetComplex'}
        and is_colabfold_cuda_enabled_for('boltz2', params)
    ):
        dependencies.append(SelectedDependency('weights:colabfold_cuda:af3am-boltz2', 'weights',
            'colabfold_cuda/af3am-boltz2', _cf_owner, selector='colabfold_cuda_weights',
            selector_subpath='af3am-boltz2'))
        dependencies.append(SelectedDependency('weights:protenix:common/components.cif', 'weights',
            'protenix/common/components.cif', _cf_owner, selector='protenix_weights',
            selector_subpath='common/components.cif'))
        return tuple(dependencies), tuple(blockers)

    if (
        process in {'ESMFold2Predict', 'ESMFold2MSAPredict', 'BatchESMFold2Validation',
                    'ESMFold2FromPdb', 'BinderBlindPoseESMFold2'}
        and is_colabfold_cuda_enabled_for('esmfold2', params)
    ):
        _ef2_variant = str(
            params.get('esmfold2_validation_variant')
            or params.get('esmf_model_variant')
            or params.get('model_variant')
            or 'fast'
        ).strip().lower()
        _ef2_bundle = (
            'af3am-esmfold2_1'
            if _ef2_variant in {'full', 'ef2.1', 'biohub/esmfold2.1'}
            else 'af3am-esmfold2_1_fast'
        )
        dependencies.append(SelectedDependency(f'weights:colabfold_cuda:{_ef2_bundle}', 'weights',
            f'colabfold_cuda/{_ef2_bundle}', _cf_owner, selector='colabfold_cuda_weights',
            selector_subpath=_ef2_bundle))
        dependencies.append(SelectedDependency('weights:colabfold_cuda:af3am-esmc', 'weights',
            'colabfold_cuda/af3am-esmc', _cf_owner, selector='colabfold_cuda_weights',
            selector_subpath='af3am-esmc'))
        dependencies.append(SelectedDependency('weights:protenix:common/components.cif', 'weights',
            'protenix/common/components.cif', _cf_owner, selector='protenix_weights',
            selector_subpath='common/components.cif'))
        return tuple(dependencies), tuple(blockers)

    if (
        process in {'CanonicalBioEmu2Ensemble', 'PrepareBioEmu2Execution'}
        and is_colabfold_cuda_enabled_for('bioemu2', params)
    ):
        dependencies.append(SelectedDependency('weights:colabfold_cuda:af3am-bioemu2', 'weights',
            'colabfold_cuda/af3am-bioemu2', _cf_owner, selector='colabfold_cuda_weights',
            selector_subpath='af3am-bioemu2'))
        return tuple(dependencies), tuple(blockers)

    if process == 'RunRFD4Proteina' and is_colabfold_cuda_enabled_for('rfd4_proteina', params):
        dependencies.append(SelectedDependency('image:colabfold_cuda.sif', 'image',
            'colabfold_cuda.sif', _cf_owner, selector='colabfold_cuda_container_path'))
        dependencies.append(SelectedDependency('weights:colabfold_cuda:model-rfd4p-int8', 'weights',
            'colabfold_cuda/model-rfd4p-int8', _cf_owner, selector='colabfold_cuda_weights',
            selector_subpath='model-rfd4p-int8'))
        return tuple(dependencies), tuple(blockers)

    if process == 'RunRFD4Proteina':
        dependencies.append(SelectedDependency('weights:rfd4-proteina', 'weights', 'rfd4-proteina',
            'scripts.lib.rfd4_proteina_contract:selected_dependencies', selector='rfd4_proteina_bundle'))
        rfd4_request = params.get('rfd4_request')
        if isinstance(rfd4_request, dict):
            from services.rfd4_proteina import selected_oracle_assets
            for asset in selected_oracle_assets(rfd4_request.get('mode', 'generate'), params):
                dependencies.append(SelectedDependency(asset['kind'] + ':' + asset['relative_path'],
                    asset['kind'], asset['relative_path'], 'services.rfd4_proteina:selected_oracle_assets'))
    elif process == 'RunComplexa':
        from scripts.lib.complexa_contract import Request, PROFILES
        request = Request.model_validate(params['complexa_request'])
        pair = PROFILES[request.task][1]
        for suffix in ('.ckpt', '_ae.ckpt'):
            member = pair + suffix
            dependencies.append(SelectedDependency('weights:complexa:' + member, 'weights',
                'complexa/' + member, 'scripts/bms_complexa/config.py:compose_request',
                selector='complexa_weights_dir', selector_subpath=member))
        from scripts.bms_complexa.config import selected_dependencies
        external = {
            'af2': ('alphafold/params',),
            'rf3': ('foundry/checkpoints/rf3_foundry_01_24_latest_remapped.ckpt',),
            'esmfold': ('huggingface/models--facebook--esmfold_v1',),
            'esm': ('huggingface/models--facebook--esm2_t33_650M_UR50D',),
            'protein_mpnn': ('complexa-evaluators/ProteinMPNN/ca_model_weights/v_48_020.pt',),
            'ligand_mpnn': ('complexa-evaluators/LigandMPNN/model_params/ligandmpnn_v_32_010_25.pt',),
            'soluble_mpnn': ('complexa-evaluators/LigandMPNN/model_params/solublempnn_v_48_020.pt',),
            'novelty_pdb': ('complexa/foldseek_db/pdb_db',),
            'novelty_afdb_rep_v4': ('complexa/foldseek_db/afdb_rep_v4_db',),
            'novelty_afdb_rep_v4_geniefilters_maxlen512': ('complexa/foldseek_db/afdb_rep_v4_geniefilters_maxlen512',),
        }
        for selected in selected_dependencies(request):
            for member in external.get(selected, ()):
                dependencies.append(SelectedDependency('weights:' + member, 'weights', member,
                    'scripts/bms_complexa/config.py:selected_dependencies'))
        if params.get('complexa_autoguidance_checkpoint'):
            dependencies.append(SelectedDependency('weights:complexa_autoguidance_checkpoint',
                'weights', None, 'modules/complexa.nf:RunComplexa',
                selector='complexa_autoguidance_checkpoint'))
    elif process in {'PrepCanonicalConforNetsRequest', 'RunCanonicalConforNets'}:
        dependencies.append(SelectedDependency('weights:openfold3:checkpoint', 'weights',
            'openfold3/of3-p2-155k.pt', 'cm_request.confornets.checkpoint',
            selector='cn_checkpoint_path', semantic_release=(params.get('cm_request') or {}).get(
                'confornets', {}).get('checkpoint', {}).get('sha256')))
    elif process in {'RunCaliby', 'RunCalibyBinder'}:
        from scripts.caliby_runtime import resolve_expected_caliby_checkpoint
        root = Path('/weights/caliby/model_params')
        selected = resolve_expected_caliby_checkpoint(
            params.get('caliby_model_name') or 'soluble_caliby_v1', root)
        members = [selected.relative_to(root).as_posix()]
        if params.get('caliby_run_self_consistency_eval') in (True, 'true'):
            members.append('af2')
        for member in members:
            relative = 'caliby/model_params/' + member
            dependencies.append(SelectedDependency('weights:' + relative, 'weights', relative,
                'scripts/caliby_runtime.py:resolve_expected_caliby_checkpoint; MODEL_PARAMS_DIR'))
    elif process == 'RunCalibyResequence':
        import json
        from services.caliby_native import selected_assets
        # The loop keeps the caller's model choice in the designer template file, not in job params.
        template = params.get('plr_designer_template') or params.get('designer_template')
        name = None
        if template:
            try:
                name = json.loads(Path(str(template)).read_text()).get('model_name')
            except (OSError, ValueError, AttributeError):
                name = None
        assets = selected_assets('ensemble_design', {'model_name': name} if name else {})
        relative = assets['model_params_subdir'] + '/' + assets['checkpoint']
        dependencies.append(SelectedDependency('weights:' + relative, 'weights', relative,
            'services.caliby_native:selected_assets; MODEL_PARAMS_DIR'))
    elif process == 'RunCalibyNative':
        from services.caliby_native import selected_assets
        assets = selected_assets(params['task'], params)
        relative = assets['model_params_subdir'] + '/' + assets['checkpoint']
        dependencies.append(SelectedDependency('weights:' + relative, 'weights', relative,
            'services.caliby_native:selected_assets; MODEL_PARAMS_DIR'))
    elif process in {'ProtenixPredict', 'ProtenixFromComplex', 'BatchProtenixValidation',
                   'CanonicalProtenixEnsemble', 'PrepareProtenixExecution'}:
        # Installed Protenix 85767b811c40ed46e73a9b39519cf6bfca8701ba:
        # runner/inference.py:download_inference_cache,load_checkpoint and
        # configs/configs_data.py,configs_inference.py. These are native input
        # members, not an acquisition allowlist or generated kernel/font caches.
        owner = ('Protenix:runner/inference.py:download_inference_cache,load_checkpoint; '
                 'configs/configs_data.py; configs/configs_inference.py; '
                 'scripts/run_protenix_inference.py')
        checkpoint_member = 'checkpoint/protenix-v2.pt'
        if process in {'CanonicalProtenixEnsemble', 'PrepareProtenixExecution'}:
            checkpoint_member = (params.get('cm_runtime_registry') or {}).get(
                'checkpoint_relative_path', checkpoint_member)
            if (not isinstance(checkpoint_member, str) or Path(checkpoint_member).is_absolute()
                    or any(p in {'', '.', '..'} for p in checkpoint_member.split('/'))):
                raise ValueError('CM registry checkpoint member is invalid')
        members = [checkpoint_member, 'common/components.cif',
                   'common/components.cif.rdkit_mol.pkl',
                   'common/clusters-by-entity-40.txt', 'common/obsolete_release_date.csv']
        selected_params = params
        enabled = lambda key: selected_params.get(key) in (True, 'true')
        anchored = process in {'ProtenixFromComplex', 'BatchProtenixValidation'} and enabled('protenix_anchor_target')
        templates = enabled('protenix_use_template') or anchored
        if templates:
            members.extend(('common/obsolete_to_successor.json', 'common/release_date_cache.json'))
            # Exact-only anchoring uses the declared target, while an explicit
            # generic search still needs its corpus even when also anchored.
            if enabled('protenix_use_template'):
                members.extend(('mmcif', 'search_database/pdb_seqres_2022_09_28.fasta'))
        for member in members:
            dependencies.append(SelectedDependency('weights:protenix:' + member, 'weights',
                'protenix/' + member, owner, selector='protenix_weights', selector_subpath=member))
    elif process in {'OpenDDEPredict', 'OpenDDEFromComplex', 'BatchOpenDDEValidation',
                     'CanonicalOpenDDEEnsemble', 'PrepareOpenDDEExecution',
                     'OpenDDEDesignBackbone'}:
        # Pinned OpenDDE v2.0.0 + OpenDDE-Kernel 1.0.0 (v2-only; v1 is excluded).
        owner = ('OpenDDE:runner/batch_inference.py; opendde/config/model_registry.py; '
                 'scripts/run_opendde_inference.py')
        requested = str(params.get('opendde_checkpoint') or '').strip().lower()
        if requested and ('v1' in requested or requested in {'opendde', 'opendde_abag', 'opendde.pt', 'opendde_abag.pt'}):
            blockers.append(f'OpenDDE v1 checkpoint {requested!r} is disabled (v2-only policy)')
            return tuple(dependencies), tuple(blockers)
        if process in {'CanonicalOpenDDEEnsemble', 'PrepareOpenDDEExecution'}:
            checkpoint_member = (params.get('cm_runtime_registry') or {}).get(
                'checkpoint_relative_path', 'checkpoint/opendde_v2.pt')
            if (not isinstance(checkpoint_member, str) or Path(checkpoint_member).is_absolute()
                    or any(part in {'', '.', '..'} for part in checkpoint_member.split('/'))
                    or 'v1' in checkpoint_member.lower()):
                raise ValueError('CM OpenDDE registry checkpoint member is invalid')
            checkpoint_members = [checkpoint_member]
        elif requested == 'both':
            checkpoint_members = ['checkpoint/opendde_v2.pt', 'checkpoint/opendde_v2_co.pt']
        elif requested == 'opendde_v2_co' or (process == 'OpenDDEDesignBackbone' and not requested):
            checkpoint_members = ['checkpoint/opendde_v2_co.pt']
        elif requested in {'', 'opendde_v2'}:
            checkpoint_members = ['checkpoint/opendde_v2.pt']
        else:
            blockers.append(f'Unsupported OpenDDE v2 checkpoint: {requested!r}')
            return tuple(dependencies), tuple(blockers)
        members = [
            *checkpoint_members,
            'common/components.cif',
            'common/components.cif.rdkit_mol.pkl',
            'common/obsolete_to_successor.json',
            'common/release_date_cache.json',
        ]
        for member in members:
            dependencies.append(SelectedDependency('weights:opendde:' + member, 'weights',
                'opendde/' + member, owner, selector='opendde_weights', selector_subpath=member))
    elif process in {'CanonicalBioEmu2Ensemble', 'PrepareBioEmu2Execution'}:
        from services.conformational_mapping.bioemu2_contract import BIOEMU2_MODEL_ID
        owner = 'modules/conformational_mapping_bioemu2.nf:CanonicalBioEmu2Ensemble'
        cm_registry = params.get('cm_runtime_registry') or {}
        checkpoint_member = cm_registry.get('checkpoint_relative_path', f'{BIOEMU2_MODEL_ID}/checkpoint.ckpt')
        config_member = cm_registry.get('config_relative_path', f'{BIOEMU2_MODEL_ID}/config.yaml')
        for label, member in (('checkpoint', checkpoint_member), ('config', config_member)):
            if (not isinstance(member, str) or Path(member).is_absolute()
                    or any(part in {'', '.', '..'} for part in member.split('/'))):
                raise ValueError(f'CM BioEmu2 registry {label} member is invalid')
        for member in (checkpoint_member, config_member):
            dependencies.append(SelectedDependency('weights:bioemu2:' + member, 'weights',
                'bioemu2/' + member, owner, selector='bioemu2_weights', selector_subpath=member))
    elif process == 'RunBoltz':
        owner = 'boltz/main.py:download_boltz2'
        # RunBoltz accepts opaque native CLI overrides (including --model).
        # Keep that historical closure rather than guessing their asset needs.
        if process == 'RunBoltz' and params.get('boltz_extra_config'):
            dependencies.append(SelectedDependency('weights:boltz', 'weights',
                'boltz', owner, selector='boltz_models'))
        else:
            # Native initialization checks both checkpoints even without affinity
            # prediction. Existing mols/ bypasses the download-only mols.tar.
            for member in ('boltz2_conf.ckpt', 'boltz2_aff.ckpt', 'mols'):
                dependencies.append(SelectedDependency('weights:boltz:' + member,
                    'weights', 'boltz/' + member, owner,
                    selector='boltz_models', selector_subpath=member))
    elif process == 'RunDISCO':
        owner = 'modules/denovo_generation.nf:PrepProteinCadRequest'
        selector = ('pcad_disco_checkpoint_path' if params.get('pcad_disco_checkpoint_path')
                    else 'disco_checkpoint_path')
        selected = params.get(selector)
        dependencies.append(SelectedDependency('weights:disco:checkpoint', 'weights',
            'disco/DISCO.pt', owner, selector=selector if selected else 'weights_root',
            selector_subpath=None if selected else 'disco/DISCO.pt'))
        dependencies.append(SelectedDependency('weights:disco:huggingface', 'weights',
            'disco/huggingface', owner, selector='weights_root',
            selector_subpath='disco/huggingface'))
    elif process == 'EvaluateLaProteina':
        import json
        from paths import resolve_allowed_path
        request = params.get('laproteina_evaluation_request') or {}
        metric = {}
        try:
            closure = params.get('laproteina_evaluation_input_closure')
            if closure:
                root = Path(closure)
                retained = json.loads((root / 'request.json').read_text())
                config_path = root / retained['config_path']
            else:
                binding = (params.get('native_sources') or {}).get(request.get('config_slot'), {})
                config_path = resolve_allowed_path(binding['path'])
            metric = (yaml.safe_load(config_path.read_text()) or {}).get('generation', {}).get('metric', {})
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
            # Preview may precede materialization. Keep the prior launch path;
            # unknown retained settings conservatively select evaluator assets,
            # never a guessed scientific default or a new refusal condition.
            pass
        metric = {**metric, **request.get('metrics', {})}
        members = []
        if metric.get('compute_designability') is not False:
            members.append('laproteina-evaluators/ProteinMPNN/vanilla_model_weights/v_48_020.pt')
        if any(metric.get('compute_' + name) is not False and
               'esmfold' in metric.get(name + '_folding_models', ['esmfold'])
               for name in ('designability', 'codesignability')):
            members.append('huggingface/models--facebook--esmfold_v1')
        for member in members:
            dependencies.append(SelectedDependency('weights:' + member, 'weights', member,
                'scripts/run_laproteina_inference.py:evaluate_native; retained generation.metric'))
    elif process == 'RunLaProteina':
        from paths import get_weights_root

        owner = 'modules/denovo_generation.nf:PrepProteinCadRequest'
        from paths import default_weight_location

        default = default_weight_location('laproteina', params.get('weights_root'))
        seen = set()
        for name in ('checkpoint_dir', 'data_path'):
            selector = ('pcad_laproteina_' + name if params.get('pcad_laproteina_' + name)
                        else 'laproteina_' + name)
            selected = params.get(selector)
            path = Path(str(selected)).expanduser() if selected else default
            # DATA_PATH defaults to weights/laproteina independently of the
            # checkpoint override. The bundle owner still checks containment.
            if path.resolve() in seen:
                continue
            seen.add(path.resolve())
            dependencies.append(SelectedDependency('weights:laproteina:' + name, 'weights',
                None if selected else 'laproteina', owner,
                selector=selector if selected else None))
    elif process == 'RunBoltzGen':
        owner = 'boltzgen/cli/boltzgen.py:ARTIFACTS,BinderDesignPipeline; modules/boltzgen.nf:RunBoltzGen'
        mode = str(params.get('boltzgen_checkpoint_mode') or 'both')
        protocol = str(params.get('boltzgen_protocol') or 'auto')
        if mode not in {'both', 'diverse', 'adherence'}:
            require('weights:boltzgen:selected-checkpoint', owner, 'Unknown native checkpoint selection')
            return tuple(dependencies), tuple(blockers)
        from scripts.lib.boltzgen_native import ProtocolMetadata, selected_checkpoint_members, protocol_request_identity
        derived = params.get('_boltzgen_protocol_metadata')
        if (protocol == 'auto' and isinstance(derived, ProtocolMetadata)
                and derived.get('state') == 'ok' and derived.get('requested_protocol') == 'auto'
                and derived.get('request_identity') == protocol_request_identity(params)):
            protocol = derived['effective_protocol']
        try:
            members = selected_checkpoint_members(protocol, mode, bool(params.get('boltzgen_skip_inverse_folding')))
        except ValueError:
            # Keep the unresolved protocol gate below; do not guess affinity.
            members = selected_checkpoint_members('protein-anything', mode,
                                                   bool(params.get('boltzgen_skip_inverse_folding')))
        for member in members:
            dependencies.append(SelectedDependency('weights:boltzgen:' + member, 'weights',
                'boltzgen/' + member, owner,
                semantic_release='huggingface:boltzgen/boltzgen-1:' + member))
        dependencies.append(SelectedDependency('weights:boltzgen:mols.zip', 'weights',
            'boltzgen/mols.zip', owner,
            semantic_release='huggingface:boltzgen/inference-data:mols.zip'))
        if protocol == 'auto':
            blockers.append(UnresolvedField('weights:boltzgen:protocol', 'dependency_closure', owner,
                'Native auto protocol is resolved from generated YAML entity types. The preparation producer must '
                'publish its resolved protocol before selecting affinity assets; do not guess from a cache directory'))
        elif protocol not in {'protein-anything', 'protein-small_molecule', 'peptide-anything',
                              'nanobody-anything', 'antibody-anything'}:
            blockers.append(UnresolvedField('weights:boltzgen:protocol', 'dependency_closure', owner,
                'Selected protocol is not covered by the installed native protocol authority'))
        if params.get('boltzgen_extra_config'):
            require('weights:boltzgen:selected-config', owner,
                'Native passthrough can change checkpoints, moldir or per-step configs; resolved producer metadata required')
    return tuple(dependencies), tuple(blockers)


def evaluator_acquisition_layouts() -> list[tuple[dict, list[dict]]]:
    """Selected evaluator layout declarations from their existing byte authority.

    These are not model-wide acquisition requests. The selected runtime receiver
    matches an exact immutable generation, then emits only the requested members.
    Keep generator generations and ordinary model acquisition plans unchanged.
    """
    import json

    source = json.loads((Path(__file__).resolve().parents[2] /
        'scripts/bms_complexa/assets.json').read_text())['selected_oracle_sources']
    groups: dict[str, list[dict]] = {}

    def member(group, path, manifest):
        groups.setdefault(group, []).append({'member_path': path, 'manifest': manifest})

    for repository in source['native_hf']['hf']:
        group, directory = repository['cache_root'].split('/', 1)
        for entry in repository['files']:
            member(group, directory + '/snapshots/' + repository['revision'] + '/' + entry['name'],
                   entry['acquisition_manifest'])
    for entry in source['protein_mpnn']['members']:
        owner, path = entry['member_path'].split('/', 1)
        member(owner + '-evaluators', path, entry['acquisition_manifest'])
    for entry in source['ligand_mpnn']:
        owner, path = entry['member_path'].split('/', 1)
        member(owner + '-evaluators', path, entry['acquisition_manifest'])
    return [({'kind': 'weights', 'relative_path': name}, entries)
            for name, entries in sorted(groups.items())]


class RuntimeAcquisitionArtifact(BaseModel):
    """Release-owner reviewed byte manifest, not user-supplied launch settings.

    Entries are added only to the existing model YAML authority after release
    review. No production acquisition approval is implied by an empty list.
    """
    model_config = {"extra": "forbid", "frozen": True}
    artifact_id: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    dependency: RuntimeDependencyRef
    url: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(gt=0, strict=True)
    source_authority: str = Field(min_length=1)
    approval_ref: str = Field(min_length=1)
    license_id: Optional[str] = None
    redirect_policy: Optional[Dict[str, Any]] = None
    member_path: Optional[str] = None


# Selected-only evaluator assets an owner model ships beside its own closure. They
# are declared acquisition authority (so reviewed manifests are accepted) but are NOT
# part of model_runtime_dependencies, the workflow-pack default set, or any job that
# does not select them (e.g. RFD4 refolding oracles only when metrics_tags activate one).
OPTIONAL_SELECTED_RUNTIME_DEPENDENCIES: dict[str, tuple[RuntimeDependencyRef, ...]] = {
    'rfd4_proteina': (
        RuntimeDependencyRef(kind='image', relative_path='af3-open.sif'),
        RuntimeDependencyRef(kind='image', relative_path='af2-open.sif'),
        RuntimeDependencyRef(kind='weights', relative_path='rfd4-oracles/of3'),
    ),
}


def model_acquisition_plan(model_id: str, *, include_optional: bool = False) -> dict:
    """Resolve approved metadata against existing runtime dependency authority.

    Missing closure/metadata is an explicit blocker; URLs from legacy scripts,
    local SIF paths and qualification attestations are not acquisition approval.
    """
    try:
        refs = model_runtime_dependencies(model_id)
    except ValueError as exc:
        return {"model_id": model_id, "artifacts": [], "blockers": [
            {"code": "runtime_closure_unavailable", "detail": str(exc)}]}
    model = get_registry().get_model(model_id)
    assert model is not None  # Closure resolution above already checked availability.
    artifacts, blockers = [], []

    def binds(dependency, ref):
        # An entry binds to the dependency it names, or to the pinned weight layout
        # root that contains a requested member (e.g. complexa/ for complexa/x.ckpt).
        return dependency.kind == ref.kind and (
            dependency.relative_path == ref.relative_path or (
                ref.kind == "weights" and ref.relative_path.startswith(dependency.relative_path + "/")))

    def supplies(entry, ref):
        # Coverage stays exact: a layout root supplies only the members it pins.
        dependency = entry.dependency
        return dependency == ref or (
            ref.kind == "weights" and entry.member_path is not None
            and ref.relative_path == dependency.relative_path + "/" + entry.member_path)

    optional = OPTIONAL_SELECTED_RUNTIME_DEPENDENCIES.get(model_id, ())
    optional_entries = {entry.artifact_id for entry in model.acquisition
                        if any(entry.dependency == ref or supplies(entry, ref) for ref in optional)}
    ids = [entry.artifact_id for entry in model.acquisition]
    if len(ids) != len(set(ids)) or any(
        not any(binds(entry.dependency, ref) for ref in (*refs, *optional)) for entry in model.acquisition
    ):
        return {"model_id": model_id, "artifacts": [], "blockers": [
            {"code": "invalid_acquisition_dependency_binding"}]}
    # Optional selected assets are visible to selected-layout receivers only
    # (include_optional); the model's own plan/provision stays unchanged.
    if not include_optional:
        acquisition = [entry for entry in model.acquisition if entry.artifact_id not in optional_entries]
    else:
        acquisition = list(model.acquisition)
    emitted = set()
    for ref in refs:
        entries = [entry for entry in acquisition if supplies(entry, ref)]
        if not entries:
            blockers.append({"code": "approved_acquisition_metadata_missing",
                             **ref.model_dump()})
        for entry in entries:
            if entry.artifact_id in emitted:
                continue
            emitted.add(entry.artifact_id)
            artifacts.append({"dependency": entry.dependency.model_dump(), "member_path": entry.member_path,
                              "manifest": {
                **entry.model_dump(exclude={"dependency", "member_path"}), "kind": entry.dependency.kind}})
    # Entries that bind through a layout root but supply no requested member still
    # belong to that pinned layout generation; keep them so its digest is complete.
    for entry in acquisition:
        if entry.artifact_id not in emitted:
            emitted.add(entry.artifact_id)
            artifacts.append({"dependency": entry.dependency.model_dump(), "member_path": entry.member_path,
                              "manifest": {
                **entry.model_dump(exclude={"dependency", "member_path"}), "kind": entry.dependency.kind}})
    return {"model_id": model_id, "artifacts": artifacts, "blockers": blockers}


class ModelPublicReference(BaseModel):
    """Display-only maintainer references, never execution or acquisition input."""
    name: str
    description: str
    github: str = Field(pattern=r'^https://')
    paper: str = Field(pattern=r'^https://')
    docs: str = Field(pattern=r'^https://')
    version: Optional[str] = None


class ModelDefinition(BaseModel):
    """Complete definition of a model/tool."""
    id: str
    name: str
    version: str
    category: str  # backbone_generation, sequence_design, structure_prediction
    description: str
    container: str
    acquisition: List[RuntimeAcquisitionArtifact] = Field(default_factory=list)
    workflow: Optional[str] = None
    engine_containers: Dict[str, str] = Field(default_factory=dict)
    capabilities: Dict[str, Any] = Field(default_factory=dict)
    engine_references: Dict[str, ModelPublicReference] = Field(default_factory=dict)

    @field_validator("engine_references", mode="before")
    @classmethod
    def display_references_only(cls, value: Any) -> Dict[str, ModelPublicReference]:
        """Bad optional help must not make scientific model loading fail."""
        if not isinstance(value, dict):
            return {}
        references = {}
        for key, entry in value.items():
            if not isinstance(key, str):
                continue
            try:
                references[key] = ModelPublicReference.model_validate(entry)
            except (ValueError, TypeError):
                continue
        return references

    public_launch: bool = True
    integration: Optional[ModelIntegration] = None
    
    # Modes available for this model
    modes: List[ModelMode] = []
    
    # Parameters (shared across modes)
    params: List[ModelParameter] = []
    
    # Input/output types
    inputs: List[str] = []  # pdb, fasta, yaml, smiles
    outputs: List[str] = []  # pdb, json, fasta
    
    # NTP templates (for LigandMPNN)
    ntp_templates: List[NTPTemplate] = []
    
    # UI hints
    ui_icon: str = "cube"
    ui_color: str = "#6366F1"
    
    # Status
    enabled: bool = True
    experimental: bool = False

    @property
    def execution_authority(self) -> str:
        """Existing declaration plus native selection resolver, source-bound by plan."""
        return (f'platform/api/config/models/{self.id}.yaml; '
                'platform/api/model_registry.py:selected_execution_metadata')


class ModelRegistry:
    """
    Manages model definitions loaded from YAML config files.
    
    Models are loaded from config/models/*.yaml at startup.
    New models can be added by creating new YAML files.
    """
    
    def __init__(self, config_dir: Optional[Path] = None):
        if config_dir is None:
            config_dir = Path(__file__).parent / "config" / "models"
        self.config_dir = config_dir
        self._models: Dict[str, ModelDefinition] = {}
        self._load_models()
    
    def _load_models(self) -> None:
        """Load all model definitions from YAML files."""
        if not self.config_dir.exists():
            self._models = {}
            return

        loaded_models: Dict[str, ModelDefinition] = {}
        for yaml_file in self.config_dir.glob("*.yaml"):
            try:
                with open(yaml_file, 'r', encoding="utf-8") as f:
                    data = yaml.safe_load(f)
                    if data:
                        model = ModelDefinition(**data)
                        if model.id == "nanopore":
                            from services.ont_ngs_contract import samtools_consensus_setting
                            setting = samtools_consensus_setting()
                            for field in model.params:
                                if field.name == "samtools_consensus_config":
                                    field.enum = [value for value in setting["enum"] if value is not None]
                                    field.accepted_types = setting["type"]
                                    field.default = setting["default"]
                                    field.description = setting["description"]
                        self._validate_integration(model)
                        loaded_models[model.id] = model
            except Exception as e:
                raise ValueError(f"Failed to load model registry entry {yaml_file}: {e}") from e
        # The embedded Caliby sampler consumes the selected model's native
        # settings. Keep parent constraints/count/defaults at their existing owner.
        parent, caliby = loaded_models.get('antibody_denovo'), loaded_models.get('caliby_binder')
        if parent is not None and caliby is not None:
            existing = {field.name for field in parent.params}
            for field in caliby.params:
                if (field.name.startswith('caliby_') and field.name not in existing
                        and field.name not in {'caliby_design_positions', 'caliby_num_seqs_per_pdb'}):
                    parent.params.append(field.model_copy(deep=True))
        self._models = loaded_models

    @staticmethod
    def _validate_integration(model: ModelDefinition) -> None:
        integration = model.integration
        if integration is None:
            return

        if not integration.operator_label.strip():
            raise ValueError("integration operator label must be nonempty")
        if not integration.model_summary.strip():
            raise ValueError("integration model summary must be nonempty")

        allowed_parameters = INTEGRATION_STAGE_PARAMETER_ALLOWLIST.get(model.id, frozenset())
        if integration.stage_parameter not in allowed_parameters:
            raise ValueError(
                f"integration stage parameter '{integration.stage_parameter}' is not allowlisted for model '{model.id}'"
            )

        normalized_roles = [role.strip() for role in integration.semantic_roles]
        if any(not role for role in normalized_roles):
            raise ValueError("integration contains a blank semantic role")
        if len(normalized_roles) != len(set(normalized_roles)):
            raise ValueError("integration contains a duplicate semantic role")

        unknown_workflows = set(integration.workflows) - KNOWN_INTEGRATION_WORKFLOW_IDS
        if unknown_workflows:
            unknown = ", ".join(sorted(unknown_workflows))
            raise ValueError(f"integration references unknown workflow: {unknown}")
        for workflow_id, workflow in integration.workflows.items():
            if not workflow.enabled_summary.strip():
                raise ValueError(f"integration enabled summary must be nonempty for workflow '{workflow_id}'")
    
    def get_model(self, model_id: str) -> Optional[ModelDefinition]:
        """Get a publicly available model by ID."""
        if model_id == MD_MODEL_ID and not molecular_dynamics_feature_enabled():
            return None
        model = self._models.get(model_id)
        if model is not None and (not model.enabled or not model.public_launch):
            return None
        return model

    def get_internal_model_definition(self, model_id: str) -> Optional[ModelDefinition]:
        """Get a raw definition for trusted coordinators; never expose this via HTTP."""
        return self._models.get(model_id)
    
    def list_models(self, category: Optional[str] = None, enabled_only: bool = True) -> List[ModelDefinition]:
        """List all models, optionally filtered by category."""
        models = list(self._models.values())
        
        if enabled_only:
            models = [m for m in models if m.enabled]

        models = [m for m in models if m.public_launch]

        if not molecular_dynamics_feature_enabled():
            models = [m for m in models if m.id != MD_MODEL_ID]
        
        if category:
            models = [m for m in models if m.category == category]
        
        return sorted(models, key=lambda m: m.name)
    
    def get_categories(self) -> List[str]:
        """Get list of unique categories."""
        return sorted(set(m.category for m in self.list_models(enabled_only=False)))
    
    def validate_job_params(self, model_id: str, mode_id: str, params: Dict[str, Any],
                            *, native_entrypoint: str | None = None) -> List[str]:
        """
        Validate job parameters against model schema.
        Returns list of validation errors (empty if valid).
        """
        errors = []
        if model_id == 'boltzgen_child' and native_entrypoint is None:
            return ['BoltzGen child requires a selected native parent expansion']
        
        model = self.get_model(model_id)
        native_required = None
        if native_entrypoint is not None:
            # Only the selected-native compiler supplies this keyword, never a DTO.
            from services.nextflow import MODEL_MODE_WORKFLOW_ENTRYPOINTS
            if MODEL_MODE_WORKFLOW_ENTRYPOINTS.get((model_id, mode_id)) != native_entrypoint:
                return ["Native model/mode does not match canonical compiler routing"]
            raw = self.get_internal_model_definition(model_id)
            if raw is not None and not raw.enabled:
                return [f"Disabled model: {model_id}"]
            # These aliases share the parent's parameter definitions, but have
            # their own native input contract (not the full parent workflow).
            if (model_id, mode_id) == ('template_antibody_denovo', 'maturation_child'):
                model = self.get_model('antibody_denovo')
                native_required = ('pdb_paths',)
            elif model_id == 'template_antibody_denovo' and mode_id in {
                    'antibody_denovo_pipeline', 'antibody_refinement_pipeline'}:
                model = self.get_model('antibody_denovo')
                # Full refinement consumes the existing normalized selection,
                # not the de novo generator's target/epitope inputs.
                if mode_id == 'antibody_refinement_pipeline':
                    native_required = ('selected_input_dir',)
            elif (model_id, mode_id) == ('conformational_mapping', 'map'):
                # Dedicated CM materialization persists the complete scientific
                # request. The native compiler validates that immutable document;
                # it is not the generic launcher's unmaterialized parameter DTO.
                model = raw
                native_required = ('cm_request_path',)
            elif raw is not None:
                model = raw
        if not model:
            errors.append(f"Unknown model: {model_id}")
            return errors
        
        # Find the mode
        mode = next((m for m in model.modes if m.id == mode_id), None)
        if not mode and native_required is None:
            errors.append(f"Unknown mode '{mode_id}' for model '{model_id}'")
            return errors
        
        if model_id == 'protenix':
            from scripts.protenix_chemistry import validate_chemistry
            try:
                validate_chemistry(params)
            except (TypeError, ValueError) as exc:
                errors.append(str(exc))

        selected_generator = ((params.get('generator') or 'rfd4_proteina')
            if model_id == 'protein_modification_experimental' and mode_id == 'de_novo_design'
            else model_id)
        if selected_generator in {'rfd4_proteina', 'complexa'}:
            native_mode = mode_id if selected_generator == model_id else 'generate'
            try:
                if selected_generator == 'rfd4_proteina':
                    from services.rfd4_proteina import normalize_params
                    normalize_params(native_mode, params)
                else:
                    from services.complexa import normalize_job_request
                    normalize_job_request(native_mode, params['complexa_request'])
            except (KeyError, TypeError, ValueError) as exc:
                errors.append(str(exc))
            return errors
        if model_id == 'protonpottsmpnn':
            from services.protonpottsmpnn_design import normalize_design_params
            try:
                normalize_design_params(mode_id, params)
            except (TypeError, ValueError) as exc:
                errors.append(str(exc))
            return errors
        if model_id == 'pytorch_frustratometer':
            from services.frustratometer.jobs import normalize_frustratometer_params
            try:
                normalize_frustratometer_params(mode_id, params)
            except (TypeError, ValueError) as exc:
                errors.append(str(exc))
            return errors
        if model_id == 'ligandmpnn':
            from services.ligandmpnn_design import MODES, science_params
            if mode_id in MODES:
                # Native nullable fields and ranges belong to the ordinary
                # operation, not the diagnostic's shared scalar definitions.
                try:
                    science_params(mode_id, params)
                except (TypeError, ValueError) as exc:
                    errors.append(str(exc))
                return errors

        # A saved launcher selector is descriptive, not authority to switch the
        # native mode. Reject contradictory identities at the request boundary.
        if model_id == 'antibody_denovo' and mode_id in {'nanobody_binder', 'generator_backbone_refine'}:
            selected = 'boltzgen' if mode_id == 'nanobody_binder' else 'ppiflow'
            for selector in ('denovo_generator', 'generator'):
                if params.get(selector) not in (None, '', selected):
                    errors.append(f"{selector} conflicts with selected {mode_id} mode")

        # These are generator modes of the supported antibody workflow, not
        # standalone models or the RFantibody pipeline's target/epitope contract.
        if model_id == 'antibody_denovo' and mode_id == 'nanobody_binder':
            if not params.get('boltzgen_target_pdb_path') and not params.get('target_pdb'):
                errors.append('Missing required parameter: boltzgen_target_pdb_path')
            if params.get('diffusion_method', 'boltzgen') != 'boltzgen':
                errors.append('nanobody_binder requires the selected BoltzGen generator')
        elif model_id == 'antibody_denovo' and mode_id == 'generator_backbone_refine':
            if not any(params.get(key) for key in ('ppiflow_seed_complex_path', 'ppiflow_seed_input_dir')):
                errors.append('PPIFlow generation requires a seed complex or seed input directory')
            if params.get('ppiflow_mode', 'backbone_refine') != 'backbone_refine':
                errors.append('generator_backbone_refine requires backbone_refine')

        # Both public spellings share the same full-root native input contract.
        if model_id in {'antibody_denovo', 'template_antibody_denovo'}:
            if mode_id == 'antibody_refinement_pipeline':
                native_required = ('selected_input_dir',)
            elif mode_id == 'antibody_denovo_pipeline':
                native_required = ('target_pdb', 'epitope_residues')

        # Check required parameters
        if native_required is not None:
            for name in native_required:
                if not params.get(name):
                    errors.append(f"Missing required parameter: {name}")
        else:
            assert mode is not None
            for param in model.params:
                if param.required and param.name not in params:
                    if not mode.params or param.name in mode.params:
                        errors.append(f"Missing required parameter: {param.name}")
        
        # Validate parameter values
        for param_name, value in params.items():
            param_def = next((p for p in model.params if p.name == param_name), None)
            if param_def:
                # JSON booleans are not integer/number settings. Validate the
                # declared wire type before range/enum checks, without coercing
                # strings or silently letting invalid values reach native argv.
                if value is None and (
                        not param_def.required and param_def.default is None
                        or model_id == 'fampnn' and param_name == 'fampnn_psce_threshold'):
                    continue
                wire_type = param_def.type
                valid_type = {
                    "integer": type(value) is int,
                    "number": type(value) is int or isinstance(value, float) and math.isfinite(value),
                    "float": type(value) is int or isinstance(value, float) and math.isfinite(value),
                    "boolean": type(value) is bool,
                    "string": isinstance(value, str),
                    "text": isinstance(value, str),
                    "textarea": isinstance(value, str),
                    "file": isinstance(value, str),
                    "directory": isinstance(value, str),
                    "object": isinstance(value, dict),
                    "array": isinstance(value, list),
                    "string_list": isinstance(value, list) and all(isinstance(item, str) for item in value),
                }.get(wire_type, False)
                if not valid_type:
                    errors.append(f"{param_name} requires typed {wire_type}")
                    continue
                if param_def.enum:
                    if param_def.type == "string_list":
                        if not isinstance(value, list) or any(
                            not isinstance(member, str) or member not in param_def.enum
                            for member in value
                        ):
                            errors.append(
                                f"Invalid value for {param_name}: members must be one of {param_def.enum}"
                            )
                    elif value not in param_def.enum:
                        errors.append(f"Invalid value for {param_name}: must be one of {param_def.enum}")
                if param_def.pattern and (
                    not isinstance(value, str)
                    or re.fullmatch(param_def.pattern, value) is None
                ):
                    errors.append(f"{param_name} does not match required pattern")
                if param_def.minimum is not None and isinstance(value, (int, float)):
                    if value < param_def.minimum:
                        errors.append(f"{param_name} must be >= {param_def.minimum}")
                if param_def.maximum is not None and isinstance(value, (int, float)):
                    if value > param_def.maximum:
                        errors.append(f"{param_name} must be <= {param_def.maximum}")
        
        return errors
    
    def parameter_diagnostics(self, model_id: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Non-gating catalog coverage, not a claim that an extension is unused.

        Shared workflow and native extensions can legitimately be outside this
        catalog. Preserve their values; expose the coverage boundary rather than
        silently certifying their scientific consumption or rejecting them.
        """
        model = self.get_model(model_id)
        declared = {field.name for field in model.params} if model is not None else set()
        return {
            'schema_version': 1,
            'scope': 'model_parameter_catalog',
            'settings_outside_catalog': sorted(key for key in params if key not in declared),
            'native_consumption': 'not_established_by_catalog_validation',
        }

    def reload(self) -> None:
        """Atomically reload all model definitions from disk."""
        self._load_models()


def selected_execution_metadata(model_id: str, mode: str, effective_params: Dict[str, Any],
                                entrypoint: str):
    """Resolve native selected descriptors for both compilation and provisioning.

    This is metadata only: no input existence probes, image resolution, provider
    calls or execution. Unreviewed native contracts remain required blockers.
    The native compiler has already chosen entrypoint and effective settings.
    """
    from dataclasses import replace
    from component_runtime import (SelectedExecutionMetadata, SelectedDependency,
        NativeComponent, NativeArtifactRole, ExternalServiceIntent, UnresolvedField, canonical_bytes)
    from services.result_contracts import resolve_result_contract

    registry = get_registry()
    model = registry.get_internal_model_definition(model_id)
    availability = ('unknown' if model is None else 'disabled' if not model.enabled else
                    'internal' if not model.public_launch else
                    'public' if registry.get_model(model_id) is not None else 'unavailable')
    authority = (model.execution_authority if model else
                 'platform/api/model_registry.py:ModelRegistry.get_internal_model_definition')
    p = effective_params
    workflow = Path(entrypoint).stem
    if (workflow == 'protein_sequence_design' and model is not None
            and model_id in {'fampnn', 'proteinmpnn'}
            and mode in {item.id for item in model.modes}):
        # A declared public identity selects its native engine even in a pure
        # preview. Do not derive a scientific branch from a compiler-profile alias
        # or overwrite an explicitly conflicting selection.
        p = dict(effective_params)
        p.setdefault('sequence_design_engine', model_id)
        p.setdefault('sequence_design_mode', mode)
    native_internal_contexts = {
        ('fampnn_child', 'sequence_design'): 'fampnn_child',
        ('template_antibody_denovo', 'maturation_child'): 'maturation_child',
        ('template_antibody_denovo', 'antibody_denovo_pipeline'): 'antibody_denovo',
        ('template_antibody_denovo', 'antibody_refinement_pipeline'): 'antibody_denovo',
        ('template_antibody_denovo', 'default'): 'antibody_denovo',
    }
    if model is None and native_internal_contexts.get((model_id, mode)) == workflow:
        availability = 'internal'
        authority = 'platform/api/services/nextflow.py:MODEL_MODE_WORKFLOW_ENTRYPOINTS'
    # Only the two declared full roots inherit public parent availability.
    # Compiler-only default/maturation aliases and private children remain internal.
    if (model is None and model_id == 'template_antibody_denovo'
            and mode in {'antibody_denovo_pipeline', 'antibody_refinement_pipeline'}
            and entrypoint == 'workflows/antibody_denovo.nf'):
        parent = registry.get_model('antibody_denovo')
        if parent is not None and mode in {item.id for item in parent.modes}:
            model = parent
            availability = 'public'
            authority = parent.execution_authority
    components, dynamic, dependencies, roles, services, blockers = [], [], {}, [], [], []

    def native_bool(key, default=False):
        value = p.get(key)
        return default if value is None else value if type(value) is bool else str(value).lower() == 'true'

    def unresolved(owner, field, source, reason, blocks=None):
        if blocks is None:
            blocks = (('preview_acceptance', 'provision', 'launch') if field == 'dependency_closure'
                      else ('preview_acceptance', 'launch'))
        blockers.append(UnresolvedField(owner, field, source, reason, blocks))

    from native_components import (append_native_workflow_metadata,
        native_resource_policy, native_lifecycle_policy)

    def resource_policy(label='gpu'):
        return native_resource_policy(p, label)

    reviewed = False

    def native_stage(key, module, deps, inputs=(), outputs=(), *, after=(),
                     condition=None, label='CPU', optional_outputs=(), optional_inputs=()):
        source = module + ':' + key
        # Manual child stages consume the same source helpers as their public
        # process owner. Managed image bindings alone omit these files.
        from native_components import PROCESS_CONTRACTS
        for helper in PROCESS_CONTRACTS.get(source, ((), (), (), (), ()))[3]:
            helper_id = 'support_tool:' + helper
            dependencies[helper_id] = SelectedDependency(
                helper_id, 'support_tool', helper, source)
            deps = (*deps, helper_id)
        input_ids = tuple(key + ':input:' + name for name in inputs)
        output_ids = tuple(key + ':output:' + name for name in outputs)
        for direction, names, ids in (('input', inputs, input_ids), ('output', outputs, output_ids)):
            for name, role_id in zip(names, ids):
                roles.append(NativeArtifactRole(role_id, key, direction, name, source,
                    requiredness='optional' if (direction == 'output' and name in optional_outputs or
                                                direction == 'input' and name in optional_inputs) else 'required',
                    identity_authority=source, publication_authority=entrypoint if direction == 'output' else None,
                    condition=condition, cardinality_authority=source + ':' + direction))
        components.append(NativeComponent(key, source, canonical_bytes(dict(p)),
            depends_on=after, dependency_ids=tuple(deps) + ('support-python', 'nextflow', 'apptainer', 'bms-source'),
            input_role_ids=input_ids, output_role_ids=output_ids,
            resources_json=resource_policy(label), lifecycle_authority=source + '; nextflow.config:process',
            condition=condition))

    def managed(selected_model):
        try:
            refs = model_runtime_dependencies(selected_model, internal=True)
        except ValueError:
            unresolved(selected_model, 'dependency_closure',
                       'platform/api/model_registry.py:model_runtime_dependencies',
                       'Native managed bindings are not reviewed for this model')
            return ()
        definition = registry.get_internal_model_definition(selected_model)
        assert definition is not None  # Managed resolution checked this definition.
        from services.colabfold_cuda_policy import is_colabfold_cuda_enabled_for
        _cf_model_active = (
            (selected_model in {'protenix', 'boltz2', 'esmfold2'} and is_colabfold_cuda_enabled_for(selected_model, p))
            or (
                selected_model == 'opendde'
                and is_colabfold_cuda_enabled_for('opendde', p)
                and int(p.get('opendde_cp_size') or 1) <= 1
            )
        )
        ids = []
        for ref in refs:
            if selected_model in {'protenix', 'opendde'} and ref.kind == 'weights':
                continue  # The selected native process below owns member selection.
            if _cf_model_active and ref.kind == 'weights':
                continue  # Compact colabfold_cuda weights are declared by native_checkpoint_dependencies.
            rel_path = 'colabfold_cuda.sif' if (_cf_model_active and ref.kind == 'image' and ref.relative_path == definition.container) else ref.relative_path
            key = f'{ref.kind}:{rel_path}'
            ids.append(key)
            selector = {'protenix.sif': 'protenix_container_path',
                        'opendde.sif': 'opendde_container_path',
                        'colabfold_cuda.sif': 'colabfold_cuda_container_path',
                        'pytorch_frustratometer.sif': 'pytorch_frustratometer_container_path',
                        'esmfold2.sif': 'esmf_container_path',
                        'protenix': 'protenix_weights', 'opendde': 'opendde_weights',
                        'boltz': 'boltz_models'}.get(rel_path)
            dependencies[key] = SelectedDependency(key, ref.kind, rel_path,
                definition.execution_authority + '; nextflow.config:process labels',
                'colabfold-cuda' if (_cf_model_active and rel_path == 'colabfold_cuda.sif') else
                definition.version if ref.kind == 'image' and rel_path == definition.container else
                'protenix-v2' if selected_model == 'protenix' else
                'opendde_v2' if selected_model == 'opendde' else None,
                selector, 'docs/Shared_Scientific_Runtime_Images.md')
        return tuple(ids)

    # The managed support interpreter is required by native preparation and
    # publication, not merely the predictor SIF. Release/compatibility bindings
    # remain the existing bootstrap owner's responsibility, never guessed here.
    for key, kind, source in (
        ('support-python', 'support_python', 'nextflow.config:params.cm_api_runtime_dir'),
        ('nextflow', 'critical_runtime', 'platform/api/services/nextflow.py:resolve_nextflow_executable'),
        ('apptainer', 'critical_runtime', 'nextflow.config:apptainer'),
        ('bms-source', 'source_release', 'platform/api/component_runtime.py:SourceIdentity')):
        dependencies[key] = SelectedDependency(key, kind, None, source,
            compatibility_authority='platform/api/tools/bms_managed_runtime.py:CRITICAL_REQUIREMENTS'
                if kind != 'source_release' else source)
    # The complete approved source release contains native helpers and local
    # imports. Interpreter/Nextflow members are bound by the existing critical
    # runtime owner, not rehashed by logical compilation.

    prediction = workflow in {'structure_prediction', 'complex_prediction'}
    # Selection is read directly from the actual shared native workflow, not
    # from the top model's container or a rendered argv projection.
    method = p.get('pred_method') or 'boltz'
    selected = []
    if prediction:
        if workflow == 'complex_prediction':
            selected = (['protenix'] if method == 'protenix' else
                        ['opendde'] if method == 'opendde' else
                        ['boltz2', 'protenix'] if method == 'boltz_protenix' else ['boltz2'])
        else:
            selected = {'boltz': ['boltz2'], 'protenix': ['protenix'], 'opendde': ['opendde'],
                        'boltz_protenix': ['boltz2', 'protenix'], 'esmfold2': ['esmfold2']}.get(method, [])
        if not selected:
            unresolved(workflow, 'dependency_closure', 'modules/structure_prediction.nf:structure_prediction_wf',
                       'No reviewed native predictor branch for selected pred_method')
    elif workflow == 'fampnn_child':
        deps = managed('fampnn')
        native_stage('PrepFAMPNN', 'modules/fampnn.nf', deps, ('pdbs', 'jsons'),
            ('pdbs', 'provenance', 'csv'), optional_outputs=('provenance',))
        native_stage('RunFAMPNN', 'modules/fampnn.nf', deps, ('pdbs', 'csv', 'analysis_policy'),
            ('pdbs_jsons', 'seq_prob_metrics'), after=('PrepFAMPNN',), label='gpu_light',
            optional_outputs=('seq_prob_metrics',))
        if p.get('enable_fampnn_filter') is not False and any(
                p.get(key) is not None for key in ('fampnn_max_psce', 'fampnn_max_residue_psce')):
            native_stage('FilterFAMPNN', 'modules/fampnn.nf', deps, ('pdbs_jsons',),
                ('pdbs', 'jsons', 'logs'), after=('RunFAMPNN',), optional_outputs=('pdbs', 'jsons'),
                condition='enable_fampnn_filter != false && (fampnn_max_psce != null || fampnn_max_residue_psce != null)')
        if p.get('fampnn_checkpoint_path'):
            dependencies['fampnn:checkpoint'] = SelectedDependency('fampnn:checkpoint', 'weights', None,
                'modules/fampnn.nf:RunFAMPNN', selector='fampnn_checkpoint_path')
    else:
        reviewed = append_native_workflow_metadata(model_id, mode, p, entrypoint,
            components, dynamic, dependencies, roles, services, unresolved)
        if not reviewed:
            unresolved(f'{model_id}/{mode}', 'dependency_closure', entrypoint,
                       'Entrypoint is not a supported native compiler dispatch contract')

    for predictor in selected:
        complex_input = workflow == 'complex_prediction'
        if predictor == 'protenix':
            module = 'modules/protenix.nf'
            process = 'ProtenixFromComplex' if complex_input else 'ProtenixPredict'
        elif predictor == 'opendde':
            module = 'modules/opendde.nf'
            process = 'OpenDDEFromComplex' if complex_input else 'OpenDDEPredict'
        elif predictor == 'boltz2':
            module = 'modules/structure_prediction.nf'
            process = ('BoltzFromComplex' if complex_input else
                       'BoltzFromSequenceWithMSATask' if native_bool('boltz_use_msa') else
                       'BoltzFromSequenceTask')
        else:
            module = 'modules/esmfold2.nf'
            process = ('ESMFold2MSAPredict' if 'core_protein_scientific_contract' in p
                       or p.get('sequence_batch_json_path') else 'ESMFold2Predict')

        deps = managed(predictor)
        selected_weights, weight_blockers = native_checkpoint_dependencies(process, p)
        dependencies.update((item.logical_id, item) for item in selected_weights)
        deps += tuple(item.logical_id for item in selected_weights)
        blockers.extend(weight_blockers)
        input_role, output_role = predictor + ':input', predictor + ':canonical_structures'
        source = module + ':' + process
        from services.colabfold_cuda_policy import is_colabfold_cuda_enabled_for
        helpers = []
        if predictor == 'protenix':
            helpers.extend(('run_protenix_inference.py', 'prepare_protenix_msa.py', 'protenix_chemistry.py'))
            if is_colabfold_cuda_enabled_for('protenix', p):
                helpers.extend(('run_cf_protenix_adapter.py', 'lib/cf_af3_common.py'))
            if complex_input:
                helpers.extend(('prepare_protenix_constraints.py', 'protenix_constraint_utils.py', 'write_structure_producer_manifest.py',
                    'extract_target_templates.py', 'prepare_protenix_exact_templates.py', 'finalize_target_geometry.py'))
        elif predictor == 'opendde':
            helpers.extend(('run_opendde_inference.py', 'prepare_opendde_msa.py', 'opendde_chemistry.py', 'write_structure_producer_manifest.py'))
            if is_colabfold_cuda_enabled_for('opendde', p) and int(p.get('opendde_cp_size') or 1) <= 1:
                helpers.extend(('run_cf_opendde_adapter.py', 'lib/cf_af3_common.py'))
        elif predictor == 'boltz2':
            helpers.extend(('run_boltz_wrapper.py', 'lib/boltz_fidelity.py'))
            if is_colabfold_cuda_enabled_for('boltz2', p):
                helpers.extend(('run_cf_boltz2_adapter.py', 'lib/cf_af3_common.py'))
            helpers.append('write_structure_producer_manifest.py' if complex_input else
                           'write_sequence_producer_manifest.py')
            if complex_input:
                helpers.extend(('extract_target_templates.py', 'finalize_target_geometry.py', 'run_local_msa.py'))
        else:
            helpers.extend(('run_esmfold2_inference.py', 'bms_gpu_run_telemetry.py'))
            if is_colabfold_cuda_enabled_for('esmfold2', p):
                helpers.extend(('run_cf_esmfold2_adapter.py', 'lib/cf_af3_common.py'))
        for helper in helpers:
            key = 'source:scripts/' + helper
            dependencies[key] = SelectedDependency(key, 'support_tool', 'scripts/' + helper, source)
            deps += (key,)

        roles.extend((
            NativeArtifactRole(input_role, process, 'input',
                'complex_json' if complex_input else 'typed_sequence', source,
                identity_authority='modules/structure_prediction.nf:normalizeSequenceProducerInputs' if not complex_input else source),
            NativeArtifactRole(output_role, process, 'output',
                'canonical_candidates' if complex_input else 'canonical_structures', source,
                identity_authority='modules/structure_prediction.nf:complexCanonicalProducerOutputs' if complex_input else
                                   'modules/structure_prediction.nf:canonicalProducerOutputs',
                publication_authority=entrypoint)))
        preparation = ()
        prediction_input_role = input_role
        if (predictor == 'boltz2' and not complex_input and
                native_bool('boltz_use_msa') and not p.get('msa_path')):
            # This is the native stage name, NOT authorization for local search.
            # Existing MSA policy/controller owns the hosted operation. Native
            # first-sequence fanout still needs adapter-qualified input identity.
            helper = 'source:scripts/run_local_msa.py'
            dependencies[helper] = SelectedDependency(helper, 'support_tool', 'scripts/run_local_msa.py',
                'modules/structure_prediction.nf:GenerateLocalMSA')
            components.append(NativeComponent('GenerateLocalMSA',
                'modules/structure_prediction.nf:GenerateLocalMSA',
                canonical_bytes({'need_boltz_msa': True, 'msa_path': None}),
                dependency_ids=('support-python', 'bms-source', helper), input_role_ids=(input_role,),
                output_role_ids=('boltz2:msa_artifacts',), resources_json=resource_policy('CPU'),
                lifecycle_authority='modules/structure_prediction.nf:GenerateLocalMSA; nextflow.config:process',
                condition='need_boltz_msa && !hasProvidedMsa',
                grouping_authority='modules/structure_prediction.nf:typed_inputs.first().combine(msa_ch)'))
            preparation = ('GenerateLocalMSA',)
            unresolved('GenerateLocalMSA', 'external_service_roles', 'scripts/run_local_msa.py',
                       'Hosted handoff must bind native first-sequence fanout before launch; no local search authorized')
        if complex_input:
            prep = ('PrepProtenixComplex' if predictor == 'protenix' else
                    'PrepOpenDDEComplex' if predictor == 'opendde' else
                    'PrepareComplexWithMSA')
            prediction_input_role = predictor + ':prepared_input'
            roles.append(NativeArtifactRole(prediction_input_role, prep, 'output',
                'protenix_json_and_prepared_msa' if predictor == 'protenix' else
                'opendde_json_and_prepared_msa' if predictor == 'opendde' else 'boltz_yaml_and_msa',
                module + ':' + prep, identity_authority=module + ':' + prep,
                cardinality_authority=module + ':' + prep + ':output'))
            components.append(NativeComponent(prep, module + ':' + prep,
                canonical_bytes({'pred_method': method}), dependency_ids=('support-python', 'bms-source'),
                input_role_ids=(input_role,), output_role_ids=(prediction_input_role,),
                resources_json=resource_policy('CPU'), lifecycle_authority=module + ':' + prep + '; nextflow.config:process'))
            preparation = (prep,)
        components.append(NativeComponent(process, source,
            canonical_bytes({'pred_method': method, 'workflow': workflow}), depends_on=preparation,
            dependency_ids=deps + ('support-python', 'nextflow', 'apptainer', 'bms-source'),
            input_role_ids=(prediction_input_role,), output_role_ids=(output_role,),
            resources_json=resource_policy(), lifecycle_authority=source + '; nextflow.config:process',
            condition='pred_method=' + method,
            grouping_authority='modules/structure_prediction.nf:normalizeSequenceProducerInputs' if not complex_input else
                'modules/structure_prediction.nf:complexCanonicalProducerOutputs'))
        # Keep optional native outputs distinct from the canonical structure
        # join. Optional output channels do not make inference optional.
        native_outputs = ({'confidence': ('json', True), 'full_confidence': ('json', True),
                           'msa_report': ('json', True), 'logs': ('text', True)} if predictor in {'protenix', 'opendde'} else
                          {'jsons': ('json', True), 'native_identity_artifacts': ('npz', True)} if predictor == 'boltz2' else
                          {'metrics': ('json', False), 'telemetry': ('json', False),
                           'manifest': ('json', False), 'summary': ('tsv', False)})
        if predictor == 'boltz2' and complex_input:
            native_outputs['cifs'] = ('mmcif', True)
        elif predictor == 'boltz2' and not native_bool('boltz_use_msa'):
            native_outputs['msa'] = ('a3m', True)
        elif predictor not in {'boltz2', 'protenix', 'opendde'} and process == 'ESMFold2MSAPredict':
            native_outputs['effective_settings'] = ('json', False)
        extra_role_ids = []
        for name, (fmt, optional) in native_outputs.items():
            role_id = predictor + ':' + name
            extra_role_ids.append(role_id)
            roles.append(NativeArtifactRole(role_id, process, 'output', name, source,
                requiredness='optional' if optional else 'required', identity_authority=source,
                publication_authority=entrypoint, format=fmt, cardinality_authority=source + ':output'))
        components[-1] = replace(components[-1], output_role_ids=(output_role, *extra_role_ids))
        if predictor in {'boltz2', 'protenix', 'opendde'}:
            use_key = ('protenix_use_msa' if predictor == 'protenix' else
                       'opendde_use_msa' if predictor == 'opendde' else 'boltz_use_msa')
            enabled = native_bool(use_key, predictor in {'protenix', 'opendde'})
            supplied = bool(p.get('msa_path'))
            state = 'disabled' if not enabled else 'supplied_or_prepared' if supplied else 'planned'
            # Complex manifests can contain chain-specific supplied alignments.
            # Determining that roster belongs to the native adapter, not IO here.
            if complex_input and enabled:
                state = 'unresolved'
            msa_settings = {
                key: value for key, value in p.items()
                if key.startswith(('msa_', 'colabfold_', 'protenix_', 'opendde_', 'boltz_'))
                and not key.startswith('colabfold_cuda_')
                and key not in {'protenix_gpu_count', 'boltz_gpu_count', 'esmfold2_gpu_count'}
            }
            services.append(ExternalServiceIntent(predictor + ':msa', p.get('msa_provider'),
                'platform/api/services/msa_preparation.py; platform/api/services/model_msa_handoff.py',
                canonical_bytes(msa_settings), (input_role,), (predictor + ':msa_artifacts',), state))
            roles.append(NativeArtifactRole(predictor + ':msa_artifacts', process, 'input',
                'native_chain_alignments', 'platform/api/services/model_msa_handoff.py',
                requiredness='required' if enabled else 'optional'))
            if enabled:
                components[-1] = replace(components[-1],
                    input_role_ids=components[-1].input_role_ids + (predictor + ':msa_artifacts',))
                unresolved(predictor + ':msa', 'external_service_roles',
                    'platform/api/services/model_msa_handoff.py; biomodstack_msa_handoff.py',
                    'Native task/chain roster and supplied/cache/search admission must be bound by adapter')

    if p.get('run_frustratometer') is True and workflow in {'structure_prediction', 'complex_prediction', 'protein_design', 'boltz_cp_experimental'}:
        from native_components import append_native_frustratometer_coordinator
        append_native_frustratometer_coordinator(
            p, entrypoint, components, dynamic, dependencies, roles, services, unresolved)
        deps = managed('pytorch_frustratometer')
        upstream = tuple(role.role_id for role in roles if role.direction == 'output'
                         and role.category in {'canonical_candidates', 'canonical_structures'})
        dynamic.append(NativeComponent('pytorch_frustratometer', entrypoint + ':PyTorchFrustratometer',
            canonical_bytes({'run_frustratometer': True,
                'settings': p.get('frustratometer_settings'), 'cardinality': None}),
            depends_on=tuple(component.component_key for component in components),
            dependency_ids=deps + ('support-python', 'bms-source', 'apptainer'), input_role_ids=upstream,
            output_role_ids=('pytorch_frustratometer:analysis',),
            grouping_authority='scripts/run_frustratometer_parent_fanout.py',
            resources_json=resource_policy('gpu'),
            lifecycle_authority='modules/frustratometer_parent.nf; modules/frustratometer.nf',
            lifecycle_json=canonical_bytes({'error_strategy': 'terminate', 'max_retries': 0}),
            condition='run_frustratometer == true',
            expansion_authority='scripts/run_frustratometer_parent_fanout.py',
            expansion_json=canonical_bytes({'authority': 'scripts/run_frustratometer_parent_fanout.py',
                'child_model': 'pytorch_frustratometer', 'child_mode': 'analyze', 'child_stage': 'pytorch_frustratometer'})))
        roles.append(NativeArtifactRole('pytorch_frustratometer:analysis', 'pytorch_frustratometer', 'output',
            'frustration_analysis', 'platform/api/services/frustratometer/jobs.py:result_contract',
            identity_authority='scripts/run_frustratometer_parent_fanout.py', publication_authority=entrypoint))
        dependencies['support_tool:scripts/lib/component_adapter.py'] = SelectedDependency(
            'support_tool:scripts/lib/component_adapter.py', 'support_tool',
            'scripts/lib/component_adapter.py', 'platform/api/component_runtime.py')
    # Parent identity does not replace the selected native generator's result
    # contract. Resolve through the existing family contract, not RFantibody.
    generator_family = ({'nanobody_binder': 'boltzgen',
                         'generator_backbone_refine': 'ppiflow'}.get(mode)
                        if model_id == 'antibody_denovo' else None)
    if workflow == 'denovo_generation':
        # Both native CAD producers publish this generator_family. Do not grant
        # the parent model's other tasks a generation result contract.
        generator_family = 'protein_cad_experimental'
    result = resolve_result_contract(model_type=model_id, stage_mode=mode,
                                     stage_family=generator_family)
    result_payload = result.model_dump()
    admission_authority = 'platform/api/services/nextflow.py; nextflow.config:profiles'
    retrieval_authority = 'platform/api/services/result_contracts.py:resolve_result_contract'
    if model_id == 'nanopore':
        from services.ont_ngs_completion import ont_native_result_contract
        result_payload = ont_native_result_contract(model_id, mode, p)
        retrieval_authority = result_payload['native_contract_authority']
    elif reviewed and workflow == 'laproteina_evaluation':
        retrieval_authority = 'platform/api/services/rfd4_proteina_results.py:read_published_generation_page'
        result_payload = {'native_contract_authority': retrieval_authority,
            'publication_authority': 'platform/api/services/rfd4_proteina_results.py:publish_native_generation',
            'analysis_contract_id': 'laproteina_evaluation_v1', 'generator_model_id': 'laproteina'}
    elif reviewed and workflow in {'rfd4_proteina', 'complexa'}:
        if workflow == 'rfd4_proteina':
            from scripts.lib.rfd4_proteina_contract import RESULT_CONTRACT
        else:
            from scripts.lib.complexa_contract import RESULT_CONTRACT
        retrieval_authority = 'platform/api/services/rfd4_proteina_results.py:read_published_generation_page'
        result_payload = {'native_contract_authority': retrieval_authority,
            'publication_authority': 'platform/api/services/rfd4_proteina_results.py:publish_native_generation',
            'analysis_contract_id': RESULT_CONTRACT, 'generator_model_id': workflow}
    elif reviewed and model_id == 'protonpottsmpnn' and workflow == 'protonpottsmpnn_design':
        from services.protonpottsmpnn_design import result_contract
        result_payload = result_contract(mode)
        retrieval_authority = result_payload['native_contract_authority']
    elif reviewed and model_id == 'pytorch_frustratometer' and workflow == 'frustratometer_analysis':
        from services.frustratometer.jobs import result_contract
        result_payload = result_contract(mode)
        retrieval_authority = result_payload['native_contract_authority']
    elif reviewed and model_id == 'ligandmpnn' and workflow == 'ligandmpnn_design':
        from services.ligandmpnn_design import result_contract
        result_payload = result_contract(mode)
        retrieval_authority = result_payload['native_contract_authority']
    elif reviewed and model_id == 'caliby_experimental' and workflow == 'caliby_native':
        from services.caliby_native import result_contract
        result_payload = result_contract(mode)
        retrieval_authority = result_payload['native_contract_authority']
    elif reviewed and model_id == 'ppiflow' and workflow == 'ppiflow_generation':
        # Initial native producer records are not partial-flow maturation scores.
        from services.ppiflow_generation import generation_result_contract as ppiflow_result_contract
        result_payload = ppiflow_result_contract(mode)
        retrieval_authority = result_payload['native_contract_authority']
    elif model_id == 'molecular_dynamics' and mode == 'simulate' and reviewed:
        # MD owns native aggregate/mandatory-analysis completion, not Design
        # analysis rows. Bind that existing authority instead of demanding a
        # generic Design contract that this workflow deliberately never emits.
        retrieval_authority = 'platform/api/services/md/completion.py:validate_and_finalize_md_job'
        result_payload = {'native_contract_authority': retrieval_authority,
            'aggregate_schema': 'bms.md.aggregate.v1',
            'completion_authority': 'platform/api/services/md/results.py:completion_barrier'}
    elif reviewed and (model_id, mode) in {
            ('ligandmpnn', 'interface_context'), ('esmfold2', 'blind_pose')}:
        selected_ligand = model_id == 'ligandmpnn'
        retrieval_authority = ('platform/api/services/ligandmpnn_interface_publication.py:read_selected'
            if selected_ligand else 'platform/api/services/binder_blind_pose_selected.py:read_selected')
        result_payload = {
            'native_contract_authority': retrieval_authority,
            'publication_authority': retrieval_authority.replace(':read_selected', ':publish_selected'),
            'selected_schema': ('bms.ligandmpnn.interface-context.experimental.v1' if selected_ligand
                                else 'bms.blind-pose.selected.v1'),
            'qualification': 'unclassified',
            'design_count': 0,
        }
    elif reviewed and model_id == 'bindcraft2':
        retrieval_authority = 'platform/api/services/bindcraft2_publication.py:read_published_native_results'
        result_payload = {
            'native_contract_authority': retrieval_authority,
            'publication_authority': 'platform/api/services/bindcraft2_publication.py:publish_native_results',
            'publication_schema': 'bindcraft2.native-publication.v1',
        }
    elif reviewed and workflow == 'family_msa' and model_id in {'family_msa_protein', 'family_msa_nucleic'}:
        from services.family_msa.remote import family_msa_result_contract
        result_payload = family_msa_result_contract(model_id)
        retrieval_authority = 'platform/api/services/family_msa/remote.py:ingest_remote_family_msa_results'
    elif result.analysis_contract_id is None:
        unresolved(model_id, 'result_contract', retrieval_authority,
                   'Native result resolver does not establish a contract for selected identity')
    if availability != 'public':
        unresolved(model_id, 'availability', authority, f'Declaration availability is {availability}; not public admission',
            blocks=('preview_acceptance', 'launch') if availability == 'internal' else
                   ('preview_acceptance', 'provision', 'launch'))
    if model is not None and mode not in {item.id for item in model.modes}:
        unresolved(f'{model_id}/{mode}', 'mode_descriptor', entrypoint,
                   'Compiler/internal mode is not a declared public mode; native descriptor needs review')
    # Every selected process carries lifecycle and configured resource semantics;
    # immutable runtime bytes/physical placement remain materialization bindings.
    components = [replace(row, lifecycle_json=row.lifecycle_json or
        native_lifecycle_policy(p, 'gpu' if row.resources_json and
            json.loads(row.resources_json).get('gpu') else 'CPU')) for row in components]
    return SelectedExecutionMetadata(availability, authority, tuple(components), tuple(dynamic),
        tuple(dependencies[key] for key in sorted(dependencies)), tuple(roles), tuple(services),
        canonical_bytes(result_payload), admission_authority, retrieval_authority, tuple(blockers),
        closure_reviewed=reviewed or prediction or workflow == 'fampnn_child',
        descriptors_reviewed=reviewed or prediction or workflow == 'fampnn_child')


# Global registry instance
@lru_cache(maxsize=1)
def get_registry() -> ModelRegistry:
    """Get the global model registry instance."""
    return ModelRegistry()
