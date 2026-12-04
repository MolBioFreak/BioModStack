"""Initial-round adapters. Native models own settings, sampling and output identity."""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import sys

from schemas import BinderRoundRequest, JobCreate

MODES = {'proteinmpnn': 'design', 'fampnn': 'binder_design', 'caliby_binder': 'design',
         'protenix': 'complex', 'boltz2': 'complex', 'esmfold2': 'predict', 'opendde': 'complex'}


BLIND_FIXED_PARAMETERS = {'protenix_use_template', 'colabfold_use_templates',
    'protenix_anchor_target', 'protenix_anchor_strict', 'boltz_anchor_target', 'boltz_anchor_strict',
    'opendde_use_template'}
OPENDDE_GUIDED_PARAMETERS = ('distance_constraint', 'constraint', 'opendde_use_tfg_guidance', 'opendde_tfg_rigid')
POSE_LEAKAGE_KEYS = ('templates', 'template_path', 'initial_guess', 'pocket', 'contact',
    'distogram_conditioning', 'esmf_distogram_conditioning')
COMPONENT_POSE_LEAKAGE_KEYS = ('templatesPath', 'template', 'initial_guess', 'structure', 'coordinates')
BOUND_INPUTS = {'input_pdb', 'pdb_paths', 'selected_input_dir', 'selected_input_manifest',
    'source_identity_json', 'binder_chains', 'target_chains', 'design_chain', 'target_chain', 'sequence', 'sequence_name',
    'chain_id', 'pdb_sequence_path', 'pdb_chain_ids', 'dna_sequence', 'dna_chain_id',
    'rna_sequence', 'rna_chain_id', 'ligand_smiles', 'ligand_ccd', 'ligand_chain_id',
    'complex_components', 'complex_components_json'}


def normalize_request(request, registry=None):
    from model_registry import get_registry
    registry = registry or get_registry()
    result = BinderRoundRequest.model_validate(request).model_copy(deep=True)
    for stage in result.design_stages + result.prediction_stages:
        from services.sequence_designer_settings import normalize_historical_sequence_settings
        stage.params = normalize_historical_sequence_settings(stage.model_id, stage.params)
        definition = registry.get_internal_model_definition(stage.model_id)
        if definition is None or not any(m.id == MODES[stage.model_id] for m in definition.modes):
            raise ValueError(f'{stage.model_id} does not support ordinary {MODES[stage.model_id]} execution')
        known = {field.name for field in definition.params}
        unknown = set(stage.params) - known
        if unknown:
            raise ValueError(f'Unknown {stage.model_id} settings: {sorted(unknown)}')
        if any(stage.params.get(key) for key in BOUND_INPUTS):
            raise ValueError('Round source inputs are bound from the selected candidate and independent target')
        if stage in result.prediction_stages and any(stage.params.get(key) for key in BLIND_FIXED_PARAMETERS):
            raise ValueError('Blind prediction does not accept pose conditioning')
        defaults = {field.name: deepcopy(field.default) for field in definition.params
                    if field.default is not None and field.name not in BOUND_INPUTS}
        if stage in result.prediction_stages:
            defaults.update({key: False for key in BLIND_FIXED_PARAMETERS if key in known})
        stage.params = {**defaults, **stage.params}
        if stage in result.prediction_stages and stage.model_id == 'opendde':
            validate_opendde_round_conditioning_shape(stage.params)
        errors = registry.validate_job_params(stage.model_id, MODES[stage.model_id], stage.params)
        # Input requirements are fulfilled from producer-owned sources at the
        # ordinary create boundary, not from fabricated placeholders here.
        errors = [error for error in errors
                  if error not in {f'Missing required parameter: {key}' for key in BOUND_INPUTS}]
        if errors:
            raise ValueError(str(errors))
    return result




def is_opendde_guided(params: dict | None) -> bool:
    if not isinstance(params, dict):
        return False
    if bool(params.get('opendde_use_tfg_guidance')):
        return True
    if params.get('distance_constraint'):
        return True
    if params.get('constraint'):
        return True
    rigid = params.get('opendde_tfg_rigid')
    if isinstance(rigid, (list, tuple)) and any(str(tok).strip() for tok in rigid):
        return True
    return False


def _canonicalize_copy_field(item: dict, *, default_copy: int | None = None, label: str = 'selector') -> dict:
    out = deepcopy(item)
    if 'copy_index' in out:
        copy_idx = out.pop('copy_index')
        if copy_idx is not None:
            if 'copy' in out and out['copy'] is not None and out['copy'] != copy_idx:
                raise ValueError(f'Conflicting copy and copy_index in {label}')
            out['copy'] = copy_idx
    if default_copy is not None and out.get('copy') is None:
        out['copy'] = default_copy
    return out


def _validate_role_chain_tags(item: dict, *, role_key: str = 'role', chain_key: str = 'chain', label: str = 'selector') -> None:
    if role_key in item and item[role_key] is not None:
        role = item[role_key]
        if not isinstance(role, str) or role not in {'binder', 'target'}:
            raise ValueError(f'Invalid {label} {role_key}={role!r}; expected binder or target')
    if chain_key in item and item[chain_key] is not None:
        chain = item[chain_key]
        if not isinstance(chain, str) or not chain.strip():
            raise ValueError(f'Invalid {label} {chain_key}={chain!r}; expected non-empty string')


def _shape_check_distance_selector(sel: object, label: str) -> dict:
    if not isinstance(sel, dict):
        raise ValueError(f'{label} must be an object')
    allowed = {'entity', 'copy', 'copy_index', 'positions', 'chain', 'role'}
    unknown = set(sel) - allowed
    if unknown:
        raise ValueError(f'Unknown {label} keys: {sorted(unknown)}')
    _validate_role_chain_tags(sel, label=label)
    if sel.get('entity') is None and not sel.get('chain') and not sel.get('role'):
        raise ValueError(f'{label} must specify entity, chain, or role')
    temp = _canonicalize_copy_field(sel, label=label)
    temp.pop('chain', None)
    temp.pop('role', None)
    if temp.get('entity') is None:
        temp['entity'] = 1
    return temp


def validate_opendde_round_conditioning_shape(params: dict) -> None:
    """Validate opt-in OpenDDE v2 constraint shapes loudly before complex assembly."""
    from pydantic import TypeAdapter
    from scripts.opendde_chemistry import (
        DistanceConstraint,
        OpenDDEChemistry,
        TfgConstraint,
        validate_checkpoint_name,
    )
    if params.get('opendde_checkpoint') is not None:
        validate_checkpoint_name(params['opendde_checkpoint'])
    if params.get('opendde_tfg_rigid') is not None:
        rigid = params['opendde_tfg_rigid']
        if not isinstance(rigid, list) or any(not isinstance(tok, str) for tok in rigid):
            raise ValueError('opendde_tfg_rigid must be a list of KEY=VALUE strings')
        for token in rigid:
            if '=' not in token or not token.split('=', 1)[0].strip() or not token.split('=', 1)[1].strip():
                raise ValueError(f'Invalid opendde_tfg_rigid entry {token!r}; expected non-empty KEY=VALUE')
    if params.get('covalent_bonds') is not None:
        TypeAdapter(OpenDDEChemistry.model_fields['covalent_bonds'].annotation).validate_python(params['covalent_bonds'])

    raw_dist = params.get('distance_constraint')
    if raw_dist is not None:
        if not isinstance(raw_dist, dict):
            raise ValueError('distance_constraint must be an object')
        unknown_top = set(raw_dist) - {'site', 'pair'}
        if unknown_top:
            raise ValueError(f'Unknown distance_constraint keys: {sorted(unknown_top)}')
        temp_dist: dict = {}
        if 'site' in raw_dist and raw_dist['site'] is not None:
            if not isinstance(raw_dist['site'], list):
                raise ValueError('distance_constraint.site must be a list')
            temp_sites = []
            for idx, entry in enumerate(raw_dist['site']):
                if not isinstance(entry, dict):
                    raise ValueError(f'distance_constraint.site[{idx}] must be an object')
                item = deepcopy(entry)
                if not isinstance(item.get('source'), list) or not isinstance(item.get('site'), list):
                    raise ValueError(f'distance_constraint.site[{idx}] requires source and site selector lists')
                item['source'] = [_shape_check_distance_selector(s, f'distance_constraint.site[{idx}].source') for s in item['source']]
                item['site'] = [_shape_check_distance_selector(s, f'distance_constraint.site[{idx}].site') for s in item['site']]
                temp_sites.append(item)
            temp_dist['site'] = temp_sites
        if 'pair' in raw_dist and raw_dist['pair'] is not None:
            if not isinstance(raw_dist['pair'], list):
                raise ValueError('distance_constraint.pair must be a list')
            temp_pairs = []
            for idx, entry in enumerate(raw_dist['pair']):
                if not isinstance(entry, dict):
                    raise ValueError(f'distance_constraint.pair[{idx}] must be an object')
                item = deepcopy(entry)
                if not isinstance(item.get('left'), list) or not isinstance(item.get('right'), list):
                    raise ValueError(f'distance_constraint.pair[{idx}] requires left and right selector lists')
                item['left'] = [_shape_check_distance_selector(s, f'distance_constraint.pair[{idx}].left') for s in item['left']]
                item['right'] = [_shape_check_distance_selector(s, f'distance_constraint.pair[{idx}].right') for s in item['right']]
                temp_pairs.append(item)
            temp_dist['pair'] = temp_pairs
        DistanceConstraint.model_validate(temp_dist)

    raw_tfg = params.get('constraint')
    if raw_tfg is not None:
        if not isinstance(raw_tfg, dict) or not raw_tfg:
            raise ValueError('OpenDDE constraint must be a non-empty object')
        unknown_tfg = set(raw_tfg) - {'movable_chains', 'contact', 'epitope'}
        if unknown_tfg:
            raise ValueError(f'Unknown OpenDDE constraint keys: {sorted(unknown_tfg)}')
        temp_tfg = deepcopy(raw_tfg)
        if 'contact' in temp_tfg and temp_tfg['contact'] is not None:
            if not isinstance(temp_tfg['contact'], list):
                raise ValueError('constraint.contact must be a list')
            checked_contacts = []
            for idx, contact in enumerate(temp_tfg['contact']):
                if not isinstance(contact, dict):
                    raise ValueError(f'constraint.contact[{idx}] must be an object')
                c = deepcopy(contact)
                for side, num in (('left', '1'), ('right', '2')):
                    rk = f'{side}_role' if f'{side}_role' in c else f'role{num}'
                    ck = f'{side}_chain' if f'{side}_chain' in c else f'chain{num}'
                    _validate_role_chain_tags(c, role_key=rk, chain_key=ck, label=f'constraint.contact[{idx}]')
                    has_entity = c.get(f'{side}_entity') is not None or c.get(f'entity{num}') is not None
                    has_ref = c.get(rk) is not None or c.get(ck) is not None
                    if not has_entity and not has_ref:
                        raise ValueError(f'constraint.contact[{idx}] requires {side} entity, chain, or role')
                    for drop in (f'{side}_role', f'role{num}', f'{side}_chain', f'chain{num}'):
                        c.pop(drop, None)
                    if not has_entity:
                        c[f'entity{num}'] = 1
                checked_contacts.append(c)
            temp_tfg['contact'] = checked_contacts
        if 'epitope' in temp_tfg and temp_tfg['epitope'] is not None:
            if not isinstance(temp_tfg['epitope'], dict):
                raise ValueError('constraint.epitope must be an object')
            if not params.get('opendde_use_tfg_guidance'):
                raise ValueError('constraint.epitope requires opendde_use_tfg_guidance=true')
            epi = deepcopy(temp_tfg['epitope'])
            raw_res = epi.get('residues')
            if not isinstance(raw_res, list) or not raw_res:
                raise ValueError('constraint.epitope.residues must be a non-empty list')
            checked_res = []
            for idx, res in enumerate(raw_res):
                if not isinstance(res, dict):
                    raise ValueError(f'constraint.epitope.residues[{idx}] must be an object')
                unknown_res = set(res) - {'entity', 'copy', 'copy_index', 'position', 'residue', 'chain', 'role'}
                if unknown_res:
                    raise ValueError(f'Unknown constraint.epitope.residues[{idx}] keys: {sorted(unknown_res)}')
                _validate_role_chain_tags(res, label=f'constraint.epitope.residues[{idx}]')
                if res.get('entity') is None and not res.get('chain') and not res.get('role'):
                    raise ValueError(f'constraint.epitope.residues[{idx}] must specify entity, chain, or role')
                item = _canonicalize_copy_field(res, default_copy=1, label=f'constraint.epitope.residues[{idx}]')
                item.pop('chain', None)
                item.pop('role', None)
                if item.get('entity') is None:
                    item['entity'] = 1
                checked_res.append(item)
            epi['residues'] = checked_res
            temp_tfg['epitope'] = epi
            # When movable_chains is omitted on binder epitope (e.g. hotspot helper),
            # prediction_request binds assembled binder chains; explicit [] stays invalid.
            if 'movable_chains' not in raw_tfg or raw_tfg['movable_chains'] is None:
                paratope = epi.get('paratope')
                if isinstance(paratope, dict) and isinstance(paratope.get('windows'), dict) and paratope['windows']:
                    temp_tfg['movable_chains'] = list(paratope['windows'].keys())
                else:
                    temp_tfg['movable_chains'] = ['__binder__']
        TfgConstraint.model_validate(temp_tfg)

    if params.get('opendde_use_tfg_guidance') is True and not raw_tfg:
        raise ValueError('opendde_use_tfg_guidance=true requires a non-empty OpenDDE constraint payload')


def prepare_opendde_round_conditioning(
    params: dict,
    components: list[dict],
    mapping: list[dict],
) -> tuple[dict, str]:
    """Separate opt-in OpenDDE v2 constraints from pose/template leakage and remap entities."""
    from scripts.opendde_chemistry import Component, _resolve_chain_ids, validate_chemistry

    params = deepcopy(params)
    for key in BLIND_FIXED_PARAMETERS:
        if key in params:
            params[key] = False
    for key in POSE_LEAKAGE_KEYS:
        params.pop(key, None)
    for component in components:
        for key in COMPONENT_POSE_LEAKAGE_KEYS:
            component.pop(key, None)

    if not is_opendde_guided(params):
        params.pop('distance_constraint', None)
        params.pop('constraint', None)
        if 'opendde_use_tfg_guidance' in params:
            params['opendde_use_tfg_guidance'] = False
        if params.get('covalent_bonds') is not None:
            validate_chemistry({**params, 'complex_components': components})
        return params, 'blind'

    validate_opendde_round_conditioning_shape(params)

    comp_models = [Component.model_validate(c) for c in components]
    per_comp_chains, all_chain_ids = _resolve_chain_ids(comp_models)

    binder_indices = [idx for idx, row in enumerate(mapping) if row.get('role') == 'binder']
    target_indices = [idx for idx, row in enumerate(mapping) if row.get('role') == 'target']
    binder_chain_labels = [ch for idx in binder_indices for ch in per_comp_chains[idx]]
    target_chain_labels = [ch for idx in target_indices for ch in per_comp_chains[idx]]

    def _source_chains_for(idx: int) -> list[str]:
        raw_sc = mapping[idx].get('source_chain')
        if isinstance(raw_sc, list):
            return [str(c) for c in raw_sc if str(c)]
        if isinstance(raw_sc, str) and raw_sc:
            return [raw_sc]
        return []

    def _resolve_chain_to_entity(chain_tok: str, candidate_indices: list[int]) -> tuple[int, int | None]:
        source_hits: list[tuple[int, int | None]] = []
        for idx in candidate_indices:
            sc_list = _source_chains_for(idx)
            if chain_tok in sc_list:
                copy_idx = sc_list.index(chain_tok) + 1 if len(sc_list) > 1 else None
                source_hits.append((idx + 1, copy_idx))
        if len(source_hits) == 1:
            return source_hits[0]
        if len(source_hits) > 1:
            raise ValueError(f'Ambiguous chain reference {chain_tok!r}; specify role or 1-based entity')

        assembled_hits: list[tuple[int, int | None]] = []
        for idx in candidate_indices:
            chains_for_comp = per_comp_chains[idx]
            if chain_tok in chains_for_comp:
                copy_idx = chains_for_comp.index(chain_tok) + 1 if len(chains_for_comp) > 1 else None
                assembled_hits.append((idx + 1, copy_idx))
            elif mapping[idx].get('id') == chain_tok:
                assembled_hits.append((idx + 1, None))
        if len(assembled_hits) == 1:
            return assembled_hits[0]
        if len(assembled_hits) > 1:
            raise ValueError(f'Ambiguous chain reference {chain_tok!r}; specify role or 1-based entity')
        raise ValueError(f'Constraint references unknown chain {chain_tok!r}')

    def _resolve_selector(sel: dict, *, allow_multi: bool, label: str) -> list[dict]:
        item = _canonicalize_copy_field(sel, label=label)
        role = item.pop('role', None)
        chain_tok = item.pop('chain', None)
        explicit_entity = item.get('entity')
        if role is not None:
            candidates = binder_indices if role == 'binder' else target_indices
            if not candidates:
                raise ValueError(f'No {role} entities in assembled complex for {label}')
        else:
            candidates = list(range(len(components)))

        if chain_tok is not None:
            matched_entity, inferred_copy = _resolve_chain_to_entity(chain_tok, candidates)
            if explicit_entity is not None and explicit_entity != matched_entity:
                raise ValueError(f'{label} entity={explicit_entity} conflicts with chain={chain_tok!r} (entity {matched_entity})')
            out = dict(item, entity=matched_entity)
            if inferred_copy is not None and out.get('copy') is None:
                out['copy'] = inferred_copy
            return [out]

        if explicit_entity is not None:
            if role is not None and (explicit_entity - 1) not in candidates:
                raise ValueError(f'{label} entity={explicit_entity} does not match role={role!r}')
            return [item]

        if role is not None:
            if (not allow_multi or item.get('positions') is not None) and len(candidates) != 1:
                raise ValueError(f'Ambiguous role={role!r} in {label} matches entities {[i + 1 for i in candidates]}; specify chain or 1-based entity')
            return [dict(item, entity=idx + 1) for idx in candidates]

        raise ValueError(f'{label} must specify entity, chain, or role')

    def _resolve_chain_label(token: str) -> list[str]:
        if token == 'binder':
            if not binder_chain_labels:
                raise ValueError('No binder chains in assembled complex for movable_chains')
            return list(binder_chain_labels)
        if token == 'target':
            if not target_chain_labels:
                raise ValueError('No target chains in assembled complex for movable_chains')
            return list(target_chain_labels)
        if token in all_chain_ids:
            return [token]
        hits = [idx for idx in range(len(components)) if token in _source_chains_for(idx)]
        if len(hits) == 1:
            sc_list = _source_chains_for(hits[0])
            if len(sc_list) == len(per_comp_chains[hits[0]]):
                return [per_comp_chains[hits[0]][sc_list.index(token)]]
            return list(per_comp_chains[hits[0]])
        if len(hits) > 1:
            raise ValueError(f'Ambiguous TFG chain token {token!r}; use assembled chain ID or role')
        raise ValueError(f'TFG constraint references unknown chain {token!r}')

    if params.get('distance_constraint') is not None:
        raw_dist = deepcopy(params['distance_constraint'])
        remapped_dist: dict = {}
        if raw_dist.get('site'):
            remapped_sites = []
            for idx, entry in enumerate(raw_dist['site']):
                item = deepcopy(entry)
                sources: list[dict] = []
                for s in item['source']:
                    sources.extend(_resolve_selector(s, allow_multi=True, label=f'distance_constraint.site[{idx}].source'))
                sites: list[dict] = []
                for s in item['site']:
                    sites.extend(_resolve_selector(s, allow_multi=True, label=f'distance_constraint.site[{idx}].site'))
                item['source'] = sources
                item['site'] = sites
                remapped_sites.append(item)
            remapped_dist['site'] = remapped_sites
        if raw_dist.get('pair'):
            remapped_pairs = []
            for idx, entry in enumerate(raw_dist['pair']):
                item = deepcopy(entry)
                lefts: list[dict] = []
                for s in item['left']:
                    lefts.extend(_resolve_selector(s, allow_multi=True, label=f'distance_constraint.pair[{idx}].left'))
                rights: list[dict] = []
                for s in item['right']:
                    rights.extend(_resolve_selector(s, allow_multi=True, label=f'distance_constraint.pair[{idx}].right'))
                item['left'] = lefts
                item['right'] = rights
                remapped_pairs.append(item)
            remapped_dist['pair'] = remapped_pairs
        params['distance_constraint'] = remapped_dist

    if params.get('constraint') is not None:
        raw_tfg = deepcopy(params['constraint'])
        if 'movable_chains' in raw_tfg and raw_tfg['movable_chains'] is not None:
            expanded: list[str] = []
            for tok in raw_tfg['movable_chains']:
                for label in _resolve_chain_label(tok):
                    if label not in expanded:
                        expanded.append(label)
            raw_tfg['movable_chains'] = expanded
        if raw_tfg.get('contact'):
            remapped_contacts = []
            for idx, contact in enumerate(raw_tfg['contact']):
                c = deepcopy(contact)
                for side, num in (('left', '1'), ('right', '2')):
                    rk = f'{side}_role' if f'{side}_role' in c else f'role{num}'
                    ck = f'{side}_chain' if f'{side}_chain' in c else f'chain{num}'
                    ek = f'{side}_entity' if f'{side}_entity' in c else f'entity{num}'
                    cpk = f'{side}_copy' if f'{side}_copy' in c else f'copy{num}'
                    role = c.pop(f'{side}_role', c.pop(f'role{num}', None))
                    chain_tok = c.pop(f'{side}_chain', c.pop(f'chain{num}', None))
                    if role is not None or chain_tok is not None:
                        sel = {'role': role, 'chain': chain_tok}
                        if c.get(ek) is not None:
                            sel['entity'] = c[ek]
                        if c.get(cpk) is not None:
                            sel['copy'] = c[cpk]
                        resolved = _resolve_selector(sel, allow_multi=False, label=f'constraint.contact[{idx}].{side}')[0]
                        c[ek] = resolved['entity']
                        if resolved.get('copy') is not None:
                            c[cpk] = resolved['copy']
                remapped_contacts.append(c)
            raw_tfg['contact'] = remapped_contacts
        if raw_tfg.get('epitope'):
            epi = deepcopy(raw_tfg['epitope'])
            remapped_res = []
            for idx, res in enumerate(epi['residues']):
                item = _canonicalize_copy_field(res, default_copy=1, label=f'constraint.epitope.residues[{idx}]')
                resolved = _resolve_selector(item, allow_multi=False, label=f'constraint.epitope.residues[{idx}]')[0]
                if resolved.get('copy') is None:
                    resolved['copy'] = 1
                remapped_res.append(resolved)
            epi['residues'] = remapped_res
            if 'movable_chains' not in raw_tfg or raw_tfg['movable_chains'] is None:
                if not binder_chain_labels:
                    raise ValueError('constraint.epitope requires constraint.movable_chains')
                raw_tfg['movable_chains'] = list(binder_chain_labels)
            paratope = epi.get('paratope')
            if isinstance(paratope, dict) and isinstance(paratope.get('windows'), dict):
                remapped_windows: dict = {}
                for chain_key, ranges in paratope['windows'].items():
                    mapped_labels = _resolve_chain_label(chain_key)
                    for lbl in mapped_labels:
                        remapped_windows[lbl] = deepcopy(ranges)
                epi['paratope'] = {'windows': remapped_windows}
            raw_tfg['epitope'] = epi
        params['constraint'] = raw_tfg

    validate_chemistry({**params, 'complex_components': components})
    return params, 'epitope_guided'


def chains(value):
    if isinstance(value, str):
        return [x.strip() for x in value.split(',') if x.strip()]
    return list(value or [])


def candidate_roles(owner, design, request):
    from services.binder_diagnostic_selection import documents
    provenance = design.provenance or {}
    rows = documents(owner, design)
    primary = next((row for row in rows if row.get('primary')), {})
    roles = provenance.get('chain_roles') or design.review_role_map or {}
    named_roles = roles.get('chain_roles') or {}
    declared_binder = [chain for chain, role in named_roles.items()
                       if role in {'binder', 'antibody_heavy', 'antibody_light'}]
    declared_target = [chain for chain, role in named_roles.items() if role == 'target']
    params = owner.params or {}
    binder = chains(request.binder_chains or primary.get('binder_chains') or provenance.get('binder_chains')
                    or roles.get('binder') or roles.get('binder_chains') or declared_binder
                    or params.get('binder_chains') or params.get('binder_chain'))
    if not binder:
        binder = [params[key] for key in ('heavy_chain', 'light_chain') if params.get(key)]
    target = chains(request.target_chains or primary.get('target_chains') or provenance.get('target_chains')
                    or roles.get('target') or roles.get('target_chains') or declared_target
                    or params.get('target_chains') or params.get('target_chain')
                    or params.get('antigen_chains') or params.get('antigen_chain'))
    if (not binder or not target) and getattr(owner, 'model_id', None) in {'boltzgen', 'boltzgen_child'}:
        from services.binder_diagnostic_selection import boltzgen_chain_roles
        bg_roles = boltzgen_chain_roles(owner, design)
        if isinstance(bg_roles, dict):
            if not binder:
                binder = chains(request.binder_chains or bg_roles.get('binder_chains'))
            if not target:
                target = chains(request.target_chains or bg_roles.get('target_chains'))
    if not binder:
        raise ValueError('Candidate has no declared binder chain roles; set binder_round.binder_chains')
    return binder, target


def _is_opendde_co_owner(owner) -> bool:
    from services.rfd4_proteina_results import publication_model
    if publication_model(owner) == 'opendde_co':
        return True
    params = getattr(owner, 'params', None) or {}
    if (
        getattr(owner, 'model_id', None) == 'protein_modification_experimental'
        and getattr(owner, 'mode', None) == 'de_novo_design'
        and str(
            params.get('generator_model_id')
            or params.get('generator')
            or params.get('pcad_backend')
            or ''
        ).strip().lower() == 'opendde_co'
    ):
        return True
    return False


def requires_design(owner, design):
    if (owner.provenance or {}).get('binder_round_step', {}).get('stage') == 'sequence_design':
        return False
    # Explicit producer artifact semantics, never composition/name inference.
    artifact = getattr(design, 'artifact_class', None) or (getattr(design, 'provenance', None) or {}).get('artifact_class')
    if artifact in {'binder_backbone', 'backbone_complex', 'antibody_backbone', 'backbone', 'generated_backbone'}:
        return True
    if artifact in {'binder_complex', 'binder_sequence', 'designed_sequence', 'designed_structure',
                    'antibody_complex', 'sequence_design', 'sequence_designed_complex',
                    'validated_complex', 'post_validation_refined_complex'}:
        return False
    # OpenDDE v2-CO emits backbone-only UNK-to-GLY outputs needing inverse folding
    # before structure prediction.
    if _is_opendde_co_owner(owner):
        return True
    # These publication owners explicitly emit designed sequence-bearing candidates.
    if owner.model_id in {'bindcraft2', 'boltzgen'}:
        return False
    raise ValueError(f'Candidate sequence semantics unavailable for artifact class {artifact!r}')


def source_components(path, chain_ids, role):
    from paths import get_code_root
    scripts = str(get_code_root() / 'scripts')
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from run_binder_blind_pose import _source
    return _source(Path(path), chain_ids, role=role, include_source_residues=True)


def design_request(root, owner, design, request, binder, target, *, settings=None):
    from services.binder_continuation import snapshot_selection, model_request, individual_model_requests
    directory = snapshot_selection(owner, root, [design])
    settings = settings or request.design_stages[0]
    model = settings.model_id
    operation = 'caliby' if model == 'caliby_binder' else model
    params = deepcopy(settings.params)
    params.update(binder_chains=','.join(binder), target_chains=','.join(target))
    if model in {'proteinmpnn', 'fampnn'}:
        params['design_chain'] = ','.join(binder)
    if model == 'fampnn':
        params['target_chain'] = ','.join(target)
    base = model_request(operation=operation, params=params, source=owner, root=root,
                         selection_dir=directory, execution_target_id=root.execution_target_id)
    return individual_model_requests(base, operation, directory)[0]


def _residue_correspondence(entries, *, reverse=False):
    """Decode a producer's explicit bijection, not an alignment or identity guess."""
    from services.binder_pose_comparison import _selector_key
    if not isinstance(entries, list):
        return {}
    mapping, used = {}, set()
    try:
        for row in entries:
            source, output = row['source'], row['output']
            first, second = (output, source) if reverse else (source, output)
            key, value_key = _selector_key(first), _selector_key(second)
            if key in mapping or value_key in used:
                return {}
            mapping[key] = dict(second)
            used.add(value_key)
    except (KeyError, TypeError, ValueError):
        return {}
    return mapping


def comparison_reference(owner, design, path):
    """Read immutable source bindings; missing comparison data never gates prediction."""
    import json
    from paths import resolve_runtime_data_path
    prior = (owner.provenance or {}).get('binder_round_step') or {}
    if prior.get('stage') != 'sequence_design':
        return path, None, (design.provenance or {}).get('target_residue_mapping')
    try:
        manifest = json.loads(resolve_runtime_data_path(owner.params['selected_input_manifest']).read_text())
        rows = [row for row in manifest['designs'] if row['design_id'] == prior['backbone_design_id']]
        if len(rows) != 1:
            return None, {}, None
        row = rows[0]
        staged = resolve_runtime_data_path(row['selection_pdb_path'])
        source_hash = hashlib.sha256(staged.read_bytes()).hexdigest()
        if source_hash != row['selection_structure_sha256']:
            return None, {}, None
        reference = resolve_runtime_data_path(row.get('native_source_structure_path') or str(staged))
        expected = row.get('native_source_structure_sha256') or source_hash
        if hashlib.sha256(reference.read_bytes()).hexdigest() != expected:
            return None, {}, None
        target_mapping = (row.get('source_design_provenance') or {}).get('target_residue_mapping')
        # The retained native-to-PDB converter preserves author identities. The
        # designer binds its actual original PDB input by bytes, not worker paths.
        mapping = {}
        try:
            record = json.loads(resolve_runtime_data_path(design.json_path).read_text()) if design.json_path else {}
            if record.get('source_structure_sha256') == source_hash:
                mapping = _residue_correspondence(record.get('source_residue_mapping'), reverse=True)
        except (OSError, ValueError, TypeError):
            pass
        return reference, mapping, target_mapping
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, {}, None


def _reference_residues(component, *, bound, mapping=None):
    residues = component.get('source_residues')
    if not bound or not isinstance(residues, list) or len(residues) != len(component['sequence']):
        return [None] * len(component.get('sequence', ''))
    return [dict(chain_id=row['chain_id'], auth_seq_id=row['residue_number'],
                 insertion_code=row['insertion_code']) if mapping is None else
            mapping.get((row['chain_id'], row['residue_number'], row['insertion_code']))
            for row in residues]


def _target_correspondence(value, source_hash):
    candidates = value if isinstance(value, list) else [value]
    matches = [row for row in candidates if isinstance(row, dict) and source_hash
               and row.get('source_sha256') == source_hash]
    return _residue_correspondence(matches[0].get('residues')) if len(matches) == 1 else {}


def prediction_request(root, owner, design, request, binder, target, target_source, *, settings=None):
    from paths import resolve_runtime_data_path
    path = resolve_runtime_data_path(design.pdb_path)
    reference, binder_mapping, target_mapping = comparison_reference(owner, design, path)
    if binder_mapping:
        # Native designers may rename chains. Project the retained input roles
        # through their actual output map before extracting designed sequences.
        output_binder = list(dict.fromkeys(key[0] for key, source in binder_mapping.items()
                                           if source['chain_id'] in binder))
        output_target = list(dict.fromkeys(key[0] for key, source in binder_mapping.items()
                                           if source['chain_id'] in target))
        if output_binder and not set(output_binder).intersection(output_target):
            binder, target = output_binder, output_target
    binder_components = source_components(path, binder, 'binder')
    target_path = target_source.get('target_path')
    # A generated-complex role override is not an independent source-document
    # chain label. Use that source owner's explicit chain selection first.
    target_ids = chains(target_source.get('chains') or request.target_chains or target)
    if target_source.get('components'):
        targets = deepcopy(target_source['components'])
        if target_ids:
            targets = [c for c in targets if c['id'] in target_ids]
        target_ids = [c['id'] for c in targets]
        target_binding = deepcopy(target_source)
    else:
        target_path = resolve_runtime_data_path(target_path)
        targets = source_components(target_path, target_ids, 'target')
        target_binding = {**target_source, 'sha256': hashlib.sha256(target_path.read_bytes()).hexdigest()}
    if not targets:
        raise ValueError('No independently declared target components')
    # Input labels may collide across independent documents. Emit unique native
    # labels and record exact source roles/order; output labels are model-owned.
    reference_hash = hashlib.sha256(reference.read_bytes()).hexdigest() if reference else None
    # Ordinary separate-target inputs use producer-emitted residue joins. Exact
    # document identity remains valid without requiring a redundant mapping.
    target_same_document = bool(not target_source.get('components') and reference_hash
                                and target_binding.get('sha256') == reference_hash)
    target_correspondence = None if target_same_document else _target_correspondence(
        target_mapping, target_binding.get('sha256'))
    components, mapping = [], []
    for role, group in [('binder', binder_components), ('target', targets)]:
        for component in group:
            index = len(components)
            label = chr(65 + index) if index < 26 else f'C{index}'
            components.append({**{k:v for k,v in component.items() if k not in {'source_residues', 'source'}}, 'id': label})
            mapping.append({'index': index, 'id': label, 'source_chain': component['id'],
                            'role': role, 'sequence': component.get('sequence'),
                            'source_residues': component.get('source_residues'),
                            'reference_residues': _reference_residues(component,
                                bound=reference is not None and component.get('type') == 'protein',
                                mapping=binder_mapping if role == 'binder' else target_correspondence)})
    settings = settings or request.prediction_stages[0]
    params = deepcopy(settings.params)
    if settings.model_id == 'opendde':
        params, validation_conditioning = prepare_opendde_round_conditioning(params, components, mapping)
    else:
        for key in BLIND_FIXED_PARAMETERS:
            if key in params:
                params[key] = False
        for key in POSE_LEAKAGE_KEYS:
            params.pop(key, None)
        for component in components:
            for key in COMPONENT_POSE_LEAKAGE_KEYS:
                component.pop(key, None)
        validation_conditioning = 'blind'
    # ESM's public admission/summary is a protein sequence, not a colon-delimited
    # complex. The producer-bound components remain the sole native complex input.
    summary = (''.join(c['sequence'] for c in binder_components)
               if settings.model_id == 'esmfold2'
               else ':'.join(c['sequence'] for c in components if c.get('type') == 'protein'))
    params.update(complex_components=components, sequence=summary,
                  sequence_name=design.id, lineage_root_job_id=root.id,
                  iteration_source_root_job_id=root.id, iteration_source_job_id=owner.id,
                  iteration_source_design_ids=[design.id], source_design_id=design.id,
                  source_stage_job_id=owner.id, selection_source_job_id=owner.id,
                  selection_source_type='selected_designs', source_selection_count=1)
    child = JobCreate(name=f'predict-{design.id}', model_id=settings.model_id,
                      mode=MODES[settings.model_id], params=params,
                      execution_target_id=root.execution_target_id)
    binding = {'source_binding': {'job_id': owner.id, 'design_id': design.id,
                                 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()},
               'target_binding': target_binding, 'input_components': mapping,
               'binder_chains': binder, 'target_chains': target_ids,
               'pose_comparison': {'reference_sha256': reference_hash},
               'validation_conditioning': validation_conditioning}
    return child, binding
