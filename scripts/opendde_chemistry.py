'''OpenDDE v2 ordinary-component chemistry and constraint wire contract.

Strictly v2-only: rejects opendde_v1 everywhere. Supports full all-atom
co-folding chemistry (proteinChain+PTMs, dnaSequence+mods, rnaSequence+mods,
ligand SMILES/CCD/FILE, ion, covalent_bonds), native trunk distance_constraint
(site/pair up to 32 A), and Training-Free Guidance (TFG) constraint
(movable_chains, contact, epitope) with --tfg_rigid overrides.
'''
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Annotated, Any, Literal
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

MAX_DISTANCE_CONSTRAINT_ANGSTROM = 32.0
ALLOWED_CHECKPOINTS: tuple[str, ...] = ('opendde_v2', 'opendde_v2_co')
MODEL_VERSION = 'opendde_v2'
WEIGHTS_LICENSE = 'OpenDDE-v2 Community License'
CODE_LICENSE = 'Apache-2.0'

Positive = Annotated[StrictInt, Field(gt=0)]
Text = Annotated[StrictStr, Field(min_length=1)]
CCD = Annotated[StrictStr, Field(pattern=r'^CCD_.+')]


def validate_checkpoint_name(raw: Any) -> str:
    '''Validate OpenDDE v2 checkpoint identifier; reject v1 everywhere.'''
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return 'opendde_v2'
    if not isinstance(raw, str):
        raise ValueError(f'opendde_checkpoint must be a string; got {type(raw).__name__}')
    name = raw.strip().lower()
    if name in {'opendde_v1', 'opendde', 'opendde_abag', 'opendde.pt', 'opendde_abag.pt'} or 'v1' in name:
        raise ValueError(
            f'OpenDDE v1 ({raw!r}) is forbidden in BioModStack (v2-only); '
            'use opendde_v2 or opendde_v2_co.'
        )
    if name not in ALLOWED_CHECKPOINTS:
        raise ValueError(
            f'Unsupported OpenDDE v2 checkpoint {raw!r}; expected one of {list(ALLOWED_CHECKPOINTS)}.'
        )
    return name


class Record(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class ProteinModification(Record):
    ptmPosition: Positive
    ptmType: CCD


class BaseModification(Record):
    basePosition: Positive
    modificationType: CCD


class LegacyMSA(Record):
    precomputed_msa_dir: Text


class Component(Record):
    type: Literal['protein', 'peptide', 'dna', 'rna', 'ligand', 'ion'] = 'protein'
    id: Text | list[Text] | None = None
    name: StrictStr | None = None
    count: Positive = 1
    copy_ids: list[Text] | None = None
    sequence: Text | None = None
    modifications: list[ProteinModification] | list[BaseModification] | None = None
    ccd: Text | None = None
    smiles: Text | None = None
    ligand_file: Text | None = Field(
        None,
        description='Managed BMS file selection; staged by compiler, not an arbitrary runtime path.',
    )
    ion: Text | None = None
    element: Text | None = None
    unpairedMsa: StrictStr | None = None
    pairedMsa: StrictStr | None = None
    unpairedMsaPath: Text | None = None
    pairedMsaPath: Text | None = None
    templatesPath: Text | None = None
    msa: LegacyMSA | None = None

    @model_validator(mode='after')
    def scientific_shape(self):
        ids = self.copy_ids if self.copy_ids is not None else self.id if isinstance(self.id, list) else None
        if ids is not None and (len(ids) != self.count or len(set(ids)) != len(ids)):
            raise ValueError('copy_ids/native id must contain count unique IDs')
        if self.copy_ids is not None and isinstance(self.id, list) and self.copy_ids != self.id:
            raise ValueError('copy_ids conflicts with native list id')
        polymer = self.type in ('protein', 'peptide', 'dna', 'rna')
        if polymer and not self.sequence:
            raise ValueError('polymer sequence is required')
        if self.modifications is not None:
            cls = ProteinModification if self.type in ('protein', 'peptide') else BaseModification
            if not polymer or any(not isinstance(m, cls) for m in self.modifications):
                raise ValueError('modifications must use polymer-specific native position/type fields')
            for m in self.modifications:
                pos = m.ptmPosition if isinstance(m, ProteinModification) else m.basePosition
                if pos > len(self.sequence or ''):
                    raise ValueError('modifications position exceeds sequence length')
        if not polymer and self.sequence is not None:
            raise ValueError('sequence applies only to polymers')
        if self.type not in ('ligand', 'ion') and self.ccd is not None:
            raise ValueError('ccd applies to ligands/ions; polymers use modifications')
        if self.type != 'ligand' and (self.smiles is not None or self.ligand_file is not None):
            raise ValueError('smiles and ligand_file apply only to ligands')
        if self.type != 'ion' and (self.ion is not None or self.element is not None):
            raise ValueError('ion and element apply only to ions')
        if self.type == 'ligand' and sum(v is not None for v in (self.ccd, self.smiles, self.ligand_file)) != 1:
            raise ValueError('ligand requires exactly one of ccd, smiles, ligand_file')
        if self.smiles and self.smiles.startswith('FILE_'):
            raise ValueError('FILE ligands use managed ligand_file, not smiles')
        if self.type == 'ion' and not (self.ion or self.element or self.ccd):
            raise ValueError('ion requires ion, element or ccd')
        protein_only_msa_fields = ('pairedMsa', 'pairedMsaPath', 'msa', 'templatesPath')
        if self.type not in ('protein', 'peptide') and any(
            getattr(self, key) is not None for key in protein_only_msa_fields
        ):
            raise ValueError(
                'OpenDDE v2 paired MSA and templatesPath fields apply only to protein/peptide entities'
            )
        if self.type not in ('protein', 'peptide', 'rna') and any(
            getattr(self, key) is not None for key in ('unpairedMsa', 'unpairedMsaPath')
        ):
            raise ValueError(
                'OpenDDE v2 unpairedMsa/unpairedMsaPath fields apply only to protein/peptide or RNA entities'
            )
        return self


class CovalentBond(Record):
    left_entity: Positive = Field(validation_alias=AliasChoices('left_entity', 'entity1'))
    right_entity: Positive = Field(validation_alias=AliasChoices('right_entity', 'entity2'))
    left_position: Positive = Field(validation_alias=AliasChoices('left_position', 'position1'))
    right_position: Positive = Field(validation_alias=AliasChoices('right_position', 'position2'))
    left_atom: Text | StrictInt = Field(validation_alias=AliasChoices('left_atom', 'atom1'))
    right_atom: Text | StrictInt = Field(validation_alias=AliasChoices('right_atom', 'atom2'))
    left_copy: Positive | None = Field(None, validation_alias=AliasChoices('left_copy', 'copy1'))
    right_copy: Positive | None = Field(None, validation_alias=AliasChoices('right_copy', 'copy2'))


class DistanceSelector(Record):
    entity: Positive
    copy_index: Positive | None = Field(default=None, alias='copy')
    positions: list[Positive] | None = None

    @model_validator(mode='after')
    def check_positions(self):
        if self.positions is not None and not self.positions:
            raise ValueError('distance_constraint selector positions must be non-empty when supplied')
        return self


class DistancePairConstraint(Record):
    left: list[DistanceSelector] = Field(min_length=1)
    right: list[DistanceSelector] = Field(min_length=1)
    min_distance: Annotated[FiniteFloat, Field(ge=0.0, le=MAX_DISTANCE_CONSTRAINT_ANGSTROM)] = 0.0
    max_distance: Annotated[FiniteFloat, Field(gt=0.0, le=MAX_DISTANCE_CONSTRAINT_ANGSTROM)]

    @model_validator(mode='after')
    def check_bounds(self):
        if self.min_distance > self.max_distance:
            raise ValueError('distance_constraint.pair min_distance must be <= max_distance')
        return self


class DistanceSiteConstraint(Record):
    source: list[DistanceSelector] = Field(min_length=1)
    site: list[DistanceSelector] = Field(min_length=1)
    max_distance: Annotated[FiniteFloat, Field(gt=0.0, le=MAX_DISTANCE_CONSTRAINT_ANGSTROM)]


class DistanceConstraint(Record):
    '''Native OpenDDE v2 trunk distance_constraint (pair and/or site, <= 32 A).'''
    pair: list[DistancePairConstraint] | None = None
    site: list[DistanceSiteConstraint] | None = None

    @model_validator(mode='after')
    def check_nonempty(self):
        if not (self.pair or self.site):
            raise ValueError('distance_constraint must provide at least one pair or site entry')
        return self


class TfgContact(Record):
    left_entity: Positive = Field(validation_alias=AliasChoices('left_entity', 'entity1'))
    right_entity: Positive = Field(validation_alias=AliasChoices('right_entity', 'entity2'))
    left_position: Positive = Field(validation_alias=AliasChoices('left_position', 'position1'))
    right_position: Positive = Field(validation_alias=AliasChoices('right_position', 'position2'))
    left_copy: Positive | None = Field(None, validation_alias=AliasChoices('left_copy', 'copy1'))
    right_copy: Positive | None = Field(None, validation_alias=AliasChoices('right_copy', 'copy2'))
    left_atom: Text | StrictInt | None = Field(None, validation_alias=AliasChoices('left_atom', 'atom1'))
    right_atom: Text | StrictInt | None = Field(None, validation_alias=AliasChoices('right_atom', 'atom2'))
    min_distance: Annotated[FiniteFloat, Field(ge=0.0)] = 3.5
    max_distance: Annotated[FiniteFloat, Field(gt=0.0)] = 8.0

    @model_validator(mode='after')
    def check_bounds(self):
        if self.max_distance < self.min_distance:
            raise ValueError('constraint.contact max_distance must be >= min_distance')
        return self


class TfgEpitopeResidue(Record):
    entity: Positive
    copy_index: Positive = Field(alias='copy')
    position: Positive
    residue: Text | None = None


class TfgParatopeWindows(Record):
    windows: dict[Text, list[list[Positive]]] = Field(min_length=1)

    @model_validator(mode='after')
    def check_windows(self):
        for chain, ranges in self.windows.items():
            if not ranges:
                raise ValueError(f'constraint.epitope.paratope.windows[{chain!r}] must be non-empty')
            for window in ranges:
                if len(window) != 2 or window[0] > window[1]:
                    raise ValueError(
                        f'constraint.epitope.paratope.windows[{chain!r}] requires [low, high] pairs with low <= high'
                    )
        return self


class TfgEpitope(Record):
    residues: list[TfgEpitopeResidue] = Field(min_length=1)
    min_fraction: Annotated[FiniteFloat, Field(gt=0.0, le=1.0)] = 0.5
    paratope: Literal['all', 'cdr'] | TfgParatopeWindows = 'all'


class TfgConstraint(Record):
    '''Optional OpenDDE v2 Training-Free Guidance (TFG) constraint.'''
    movable_chains: list[Text] | None = None
    contact: list[TfgContact] | None = None
    epitope: TfgEpitope | None = None

    @model_validator(mode='after')
    def check_tfg_shape(self):
        if self.movable_chains is not None:
            if not self.movable_chains:
                raise ValueError('constraint.movable_chains must be a non-empty list of chain ids')
            if len(set(self.movable_chains)) != len(self.movable_chains):
                raise ValueError('constraint.movable_chains contains duplicate chain ids')
        if self.epitope is not None and self.contact is not None:
            raise ValueError('constraint.epitope and constraint.contact cannot be combined in one request')
        if self.epitope is not None and not self.movable_chains:
            raise ValueError('constraint.epitope requires constraint.movable_chains')
        if self.epitope is not None and isinstance(self.epitope.paratope, TfgParatopeWindows):
            movable_set = set(self.movable_chains or ())
            bad = [c for c in self.epitope.paratope.windows if c not in movable_set]
            if bad:
                raise ValueError(
                    f'constraint.epitope.paratope.windows names chain(s) not in movable_chains: {bad}'
                )
        return self


def _resolve_chain_ids(components: list[Component]) -> tuple[list[list[str]], set[str]]:
    '''Assign deterministic per-copy chain IDs matching OpenDDE entity copy ordering.'''
    explicit_used: set[str] = set()
    per_component_raw: list[list[str] | None] = []
    for comp in components:
        # OpenDDE assigns sequential chain letters (A, B, C, ...) across entity copies
        # unless explicit per-copy chain IDs (copy_ids) are provided; BMS component.id
        # is an organizational label (e.g. antibody_h, target_a), not a PDB chain ID.
        ids = comp.copy_ids if comp.copy_ids is not None else None
        per_component_raw.append(list(ids) if ids is not None else None)
        if ids:
            explicit_used.update(ids)

    alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
    next_idx = 0

    def next_label() -> str:
        nonlocal next_idx
        while True:
            n = next_idx
            next_idx += 1
            chars = []
            while True:
                chars.append(alphabet[n % 26])
                n = n // 26 - 1
                if n < 0:
                    break
            label = ''.join(reversed(chars))
            if label not in explicit_used:
                explicit_used.add(label)
                return label

    resolved: list[list[str]] = []
    all_ids: set[str] = set()
    for comp, raw in zip(components, per_component_raw):
        if raw is not None:
            resolved.append(raw)
            all_ids.update(raw)
        else:
            gen = [next_label() for _ in range(comp.count)]
            resolved.append(gen)
            all_ids.update(gen)
    return resolved, all_ids


class OpenDDEChemistry(Record):
    complex_components: list[Component] | None = None
    covalent_bonds: list[CovalentBond] | None = None
    distance_constraint: DistanceConstraint | None = None
    constraint: TfgConstraint | None = None
    opendde_checkpoint: StrictStr | None = None
    opendde_use_tfg_guidance: StrictBool | None = None
    opendde_tfg_rigid: list[Text] | None = None
    opendde_use_template: StrictBool | None = None
    opendde_use_rna_msa: StrictBool | None = None
    opendde_layernorm_type: Literal['torch', 'fast_layernorm'] | None = None

    @model_validator(mode='after')
    def task_shape(self):
        if self.opendde_checkpoint is not None:
            validate_checkpoint_name(self.opendde_checkpoint)
        for token in self.opendde_tfg_rigid or []:
            if '=' not in token:
                raise ValueError(f'Invalid opendde_tfg_rigid entry {token!r}; expected KEY=VALUE')
            key, val = token.split('=', 1)
            if not key.strip() or not val.strip():
                raise ValueError(f'Invalid opendde_tfg_rigid entry {token!r}; expected non-empty KEY=VALUE')

        if (self.covalent_bonds or self.distance_constraint or self.constraint) and not self.complex_components:
            raise ValueError(
                'covalent_bonds, distance_constraint, and constraint require ordered complex_components'
            )
        components = self.complex_components or []

        def entity_length(component: Component) -> int:
            if component.sequence is not None:
                return len(component.sequence)
            if component.type == 'ligand' and component.ccd:
                return len(component.ccd.removeprefix('CCD_').split('_'))
            return 1

        def endpoint(entity: int, copy_index: int | None = None, position: int | None = None) -> Component:
            if entity > len(components):
                raise ValueError('endpoint entity exceeds ordered component roster')
            component = components[entity - 1]
            if copy_index is not None and copy_index > component.count:
                raise ValueError('endpoint copy exceeds entity count')
            length = entity_length(component)
            if position is not None and position > length:
                raise ValueError('endpoint position exceeds native entity residue count')
            return component

        def expand_selector(sel: DistanceSelector) -> set[tuple[int, int, int]]:
            comp = endpoint(sel.entity, sel.copy_index)
            length = entity_length(comp)
            copies = [sel.copy_index] if sel.copy_index is not None else list(range(1, comp.count + 1))
            if sel.positions is not None:
                for pos in sel.positions:
                    if pos > length:
                        raise ValueError('distance_constraint selector position exceeds entity residue count')
                positions = list(sel.positions)
            else:
                positions = list(range(1, length + 1))
            return {(sel.entity, c, p) for c in copies for p in positions}

        for bond in self.covalent_bonds or []:
            left = endpoint(bond.left_entity, bond.left_copy, bond.left_position)
            right = endpoint(bond.right_entity, bond.right_copy, bond.right_position)
            if (1 if bond.left_copy is not None else left.count) != (1 if bond.right_copy is not None else right.count):
                raise ValueError('bond endpoints must select equal copy counts')

        if self.distance_constraint is not None:
            for pair_item in self.distance_constraint.pair or []:
                left_tokens: set[tuple[int, int, int]] = set()
                right_tokens: set[tuple[int, int, int]] = set()
                for sel in pair_item.left:
                    left_tokens.update(expand_selector(sel))
                for sel in pair_item.right:
                    right_tokens.update(expand_selector(sel))
                if left_tokens.intersection(right_tokens):
                    raise ValueError('distance_constraint.pair left and right selections must not target the same token')
            claimed_site_tokens: set[tuple[int, int, int]] = set()
            for site_item in self.distance_constraint.site or []:
                source_tokens: set[tuple[int, int, int]] = set()
                site_tokens: set[tuple[int, int, int]] = set()
                for sel in site_item.source:
                    source_tokens.update(expand_selector(sel))
                for sel in site_item.site:
                    site_tokens.update(expand_selector(sel))
                if source_tokens.intersection(site_tokens):
                    raise ValueError('distance_constraint.site source and site selections must be disjoint')
                if claimed_site_tokens.intersection(site_tokens):
                    raise ValueError('one site token cannot belong to multiple independent site constraints')
                claimed_site_tokens.update(site_tokens)

        if self.constraint is not None:
            per_comp_chains, all_chain_ids = _resolve_chain_ids(components)
            movable = set(self.constraint.movable_chains or ())
            if movable:
                missing = sorted(movable - all_chain_ids)
                if missing:
                    raise ValueError(f'constraint.movable_chains names absent chain(s): {missing}')
                if movable == all_chain_ids:
                    raise ValueError('constraint.movable_chains names every chain; at least one chain must remain fixed')
            for contact in self.constraint.contact or []:
                left = endpoint(contact.left_entity, contact.left_copy, contact.left_position)
                right = endpoint(contact.right_entity, contact.right_copy, contact.right_position)
                if (1 if contact.left_copy is not None else left.count) != (1 if contact.right_copy is not None else right.count):
                    raise ValueError('constraint.contact endpoints must select equal copy counts')
            if self.constraint.epitope is not None:
                if self.opendde_use_tfg_guidance is False:
                    raise ValueError('constraint.epitope requires opendde_use_tfg_guidance=true')
                for res in self.constraint.epitope.residues:
                    endpoint(res.entity, res.copy_index, res.position)
                    chain_label = per_comp_chains[res.entity - 1][res.copy_index - 1]
                    if chain_label in movable:
                        raise ValueError(
                            f'constraint.epitope residue on chain {chain_label!r} lies in movable_chains; epitope must stay fixed'
                        )
        return self


def validate_chemistry(params: dict[str, Any]) -> OpenDDEChemistry:
    '''Validate only owned OpenDDE v2 science and v2-only checkpoint policy.'''
    if 'opendde_checkpoint' in params and params['opendde_checkpoint'] is not None:
        validate_checkpoint_name(params['opendde_checkpoint'])
    owned = {k: params[k] for k in OpenDDEChemistry.model_fields if k in params and params[k] is not None}
    if 'opendde_use_tfg_guidance' in params and params['opendde_use_tfg_guidance'] is False:
        owned['opendde_use_tfg_guidance'] = False
    return OpenDDEChemistry.model_validate(owned)


def resolve_ligand_file(value: str) -> Path:
    from paths import resolve_allowed_path
    if Path(value).is_absolute():
        raise ValueError('ligand_file requires a managed file selection, not a runtime path')
    source = resolve_allowed_path(value)
    if not source.is_file() or source.suffix.lower() not in ('.mol', '.mol2', '.sdf', '.pdb'):
        raise ValueError('ligand_file must select an existing managed mol/mol2/sdf/pdb file')
    return source


def resolve_managed_aux_file(value: str, *, allowed_suffixes: tuple[str, ...], field_name: str) -> Path:
    if str(value).strip().startswith('blobs/sha256/'):
        from services.storage_paths import resolve_storage_path
        source = resolve_storage_path(value)
    else:
        from paths import resolve_allowed_path
        source = resolve_allowed_path(value)
    suffix = ''.join(source.suffixes[-2:]).lower() if source.name.lower().endswith('.a3m.gz') else source.suffix.lower()
    if not source.is_file() or suffix not in allowed_suffixes:
        exts = '/'.join(s.lstrip('.') for s in allowed_suffixes)
        raise ValueError(f'{field_name} must select an existing managed {exts} file')
    return source


def validate_component_files(params: dict[str, Any]) -> None:
    for component in params.get('complex_components') or []:
        if not isinstance(component, dict):
            continue
        if component.get('ligand_file'):
            resolve_ligand_file(component['ligand_file'])
        for field_name, allowed in (
            ('templatesPath', ('.a3m', '.hhr')),
            ('unpairedMsaPath', ('.a3m', '.a3m.gz', '.sto', '.fasta', '.fa')),
            ('pairedMsaPath', ('.a3m', '.a3m.gz', '.sto', '.fasta', '.fa')),
        ):
            val = component.get(field_name)
            if isinstance(val, str) and val.strip() and not Path(val).is_absolute():
                resolve_managed_aux_file(val.strip(), allowed_suffixes=allowed, field_name=field_name)


def stage_component_files(params: dict[str, Any], *, output_dir: str | Path, write_input) -> dict[str, Any]:
    copied = deepcopy(params)
    for index, component in enumerate(copied.get('complex_components') or []):
        if not isinstance(component, dict):
            continue
        if component.get('ligand_file'):
            source = resolve_ligand_file(component['ligand_file'])
            destination = Path(output_dir) / 'opendde_ligands' / f'{index + 1}{source.suffix.lower()}'
            write_input(destination, source.read_bytes())
            component['ligand_file'] = str(destination)
        for field_name, allowed, subdir in (
            ('templatesPath', ('.a3m', '.hhr'), 'opendde_templates'),
            ('unpairedMsaPath', ('.a3m', '.a3m.gz', '.sto', '.fasta', '.fa'), 'opendde_user_msa'),
            ('pairedMsaPath', ('.a3m', '.a3m.gz', '.sto', '.fasta', '.fa'), 'opendde_user_msa'),
        ):
            val = component.get(field_name)
            if isinstance(val, str) and val.strip() and not Path(val).is_absolute():
                source = resolve_managed_aux_file(val.strip(), allowed_suffixes=allowed, field_name=field_name)
                suffix = ''.join(source.suffixes[-2:]).lower() if source.name.lower().endswith('.a3m.gz') else source.suffix.lower()
                destination = Path(output_dir) / subdir / f'{index + 1}_{field_name}{suffix}'
                write_input(destination, source.read_bytes())
                component[field_name] = str(destination)
    return copied


def parameter_schema() -> dict[str, Any]:
    schema = OpenDDEChemistry.model_json_schema()
    schema['$schema'] = 'https://json-schema.org/draft/2020-12/schema'
    schema['schema_name'] = 'opendde_chemistry'
    schema['schema_version'] = 1
    return schema
