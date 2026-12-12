"""Shared resolution of existing Job/Design/document provenance.

No model settings, numerical interpretation or continuation policy lives here.
"""
from pathlib import Path
import hashlib
import json
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from database import Design, Job, JobArtifact


class CandidateDocument(BaseModel):
    model_config = ConfigDict(extra='forbid')
    artifact_id: str | None = None
    target_state: str | None = None


def root_id(job):
    return getattr(job, 'lineage_root_job_id', None) or (job.params or {}).get('lineage_root_job_id') or (job.params or {}).get('iteration_source_root_job_id') or job.id


async def _ppiflow_feature_targets(job, prepared, session):
    """Consume the native pre-sampling JSON export; never deserialize features."""
    if session is None:
        return []
    hashes = {row['role']: row['sha256'] for row in prepared['source_bindings']}
    sources = {row['source_row_index']: row for row in prepared['source_rows']}
    targets = {}
    for design in await session.scalars(select(Design).where(Design.job_id == job.id).order_by(Design.id)):
        provenance = design.provenance or {}
        export = provenance.get('independent_target') or {}
        document = export.get('document') or {}
        index = (provenance.get('source') or {}).get('source_row_index')
        source = sources.get(index)
        if (source is None or document.get('schema_version') != 'ppiflow-independent-target/1'
                or document.get('source_feature_sha256') != hashes.get(f'csv_row:{index}')):
            continue
        raw = (json.dumps(document, sort_keys=True, separators=(',', ':')) + '\n').encode()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != export.get('sha256'):
            continue
        components = []
        for chain in document.get('chains', []):
            if not isinstance(chain.get('chain_id'), str) or not isinstance(chain.get('sequence'), str) or not chain['sequence']:
                components = []
                break
            # Native feature indices and unknown insertion codes are preserved
            # in the bound document, never recast as structural author evidence.
            components.append({'id': chain['chain_id'], 'type': 'protein', 'sequence': chain['sequence']})
        if not components or len({row['id'] for row in components}) != len(components):
            continue
        key = (index, digest)
        target = targets.setdefault(key, {
            'owner_job_id': job.id, 'name': source['native_target_name'],
            'source_row_index': index, 'sha256': digest, 'independent_target': export,
            'chains': [row['id'] for row in components], 'components': components,
            'source_design_ids': [],
        })
        target['source_design_ids'].append(design.id)
    return list(targets.values())


def independent_structure_components(path, chain_ids=None):
    """Read typed polymers from an independent source, never a generated pose."""
    import io
    from Bio.PDB import PDBParser
    from services.md.starting_structures import _parse_mmcif_structure
    from scripts.run_esmfold2_inference import _classify_pdb_chain, _map_residue_to_letter
    from services.binder_round_inputs import chains
    path = Path(path)
    raw = path.read_bytes()
    structure = (_parse_mmcif_structure(raw) if path.suffix.lower() in {'.cif', '.mmcif'} else
                 PDBParser(QUIET=True).get_structure('target', io.StringIO(raw.decode())))
    models = list(structure)
    if len(models) != 1:
        raise ValueError('Independent target needs an exact structural model')
    selected = chains(chain_ids)
    components = []
    for chain in models[0]:
        if selected and chain.id not in selected:
            continue
        names = [r.resname.strip().upper() for r in chain if r.id[0] != 'W']
        kind = _classify_pdb_chain(names)
        if kind is None:
            raise ValueError('Independent nonpolymer structure needs an explicit SMILES or CCD identity')
        # These are independent source identities, not ESMFold2's reduced
        # input alphabet. Let the selected predictor own its native alphabet;
        # in particular Protenix supports inosine rather than an unknown base.
        letters = [('I' if kind in {'dna', 'rna'} and name in {'DI', 'I'}
                    else _map_residue_to_letter(name, kind)) for name in names]
        if not names or not all(letters):
            raise ValueError('Independent target has an unrepresented residue identity')
        components.append({'id': chain.id, 'type': kind, 'sequence': ''.join(letters)})
    if selected and set(selected) != {c['id'] for c in components}:
        raise ValueError('Independent target chain selection differs from source')
    return components


def boltzgen_targets(job):
    """Decode fixed target entities from the retained native preparation."""
    import yaml
    from paths import resolve_runtime_data_path
    from scripts.lib.boltzgen_inputs import input_identity, identity_digest
    params = job.params or {}
    directory = resolve_runtime_data_path(params['boltzgen_yaml_config'])
    config = directory / 'boltzgen_input.yaml' if directory.is_dir() else directory
    identity = input_identity(config)
    expected = params.get('boltzgen_prepared_sha256')
    if expected and identity_digest(identity) != expected:
        raise ValueError('BoltzGen prepared independent inputs changed')
    document = yaml.safe_load(config.read_text())
    components = []
    for entity in document.get('entities', []):
        kind, spec = next(iter(entity.items()))
        if kind == 'file':
            # A designable file or scaffold-YAML choice is binder input, not target.
            if spec.get('design') or isinstance(spec.get('path'), list):
                continue
            path = config.parent / spec['path']
            if path.suffix.lower() in {'.yaml', '.yml'}:
                continue
            if spec.get('exclude') or any(set(r.get('chain', {})) - {'id'} for r in spec.get('include', [])):
                raise ValueError('Independent target file residue subsets are not represented')
            ids = [r['chain']['id'] for r in spec.get('include', [])]
            components.extend(independent_structure_components(path, ids))
        elif kind in {'protein', 'dna', 'rna', 'ligand'}:
            # Only the typed compiler's explicit binder sequence is a known
            # fixed-sequence binder. User YAML chain names alone imply no role.
            if (kind == 'protein' and job.mode in {'protein_binder', 'peptide_binder'}
                    and params.get('boltzgen_binder_sequence')
                    and spec.get('id') == 'B'
                    and spec.get('sequence') == params['boltzgen_binder_sequence']):
                continue
            if kind == 'ligand':
                component = {k: spec[k] for k in ('id', 'smiles', 'ccd') if k in spec}
                if not (component.get('smiles') or component.get('ccd')):
                    raise ValueError('Independent ligand needs native SMILES or CCD identity')
            else:
                sequence = spec.get('sequence')
                if not isinstance(sequence, str) or not sequence.isalpha():
                    continue  # Native generated length/range entity, not a fixed target.
                component = {'id': spec['id'], 'sequence': sequence}
            components.append({'type': kind, **component})
    return [dict(owner_job_id=job.id, name=None, components=components,
                 chains=[c['id'] for c in components], source_bindings=identity,
                 sha256=identity_digest(identity))] if components else []

_PDB_AA3_TO_1 = {
    'ALA': 'A', 'ARG': 'R', 'ASN': 'N', 'ASP': 'D', 'CYS': 'C',
    'GLN': 'Q', 'GLU': 'E', 'GLY': 'G', 'HIS': 'H', 'ILE': 'I',
    'LEU': 'L', 'LYS': 'K', 'MET': 'M', 'PHE': 'F', 'PRO': 'P',
    'SER': 'S', 'THR': 'T', 'TRP': 'W', 'TYR': 'Y', 'VAL': 'V',
}


def _pdb_protein_chain_sequences(pdb_path: Path) -> dict[str, str]:
    chains_seq: dict[str, list[str]] = {}
    seen: dict[str, set[tuple[int, str]]] = {}
    for line in pdb_path.read_text(encoding='utf-8', errors='replace').splitlines():
        if line.startswith('ENDMDL'):
            if chains_seq:
                break
            continue
        if not line.startswith('ATOM  ') or len(line) < 27:
            continue
        if line[12:16].strip() != 'CA':
            continue
        aa = _PDB_AA3_TO_1.get(line[17:20].strip().upper())
        if aa is None:
            continue
        cid = line[21].strip()
        if not cid:
            continue
        try:
            resnum = int(line[22:26].strip())
        except ValueError:
            continue
        key = (resnum, line[26].strip())
        if key in seen.setdefault(cid, set()):
            continue
        seen[cid].add(key)
        chains_seq.setdefault(cid, []).append(aa)
    return {cid: ''.join(seq) for cid, seq in chains_seq.items() if seq}


def boltzgen_chain_roles(job, design_or_path, payload: dict | None = None) -> dict | None:
    """Resolve authoritative emitted output chain roles for a BoltzGen candidate.

    Uses verified native correspondence, verified boltzgen_input.yaml target
    sequences (checked against boltzgen_prepared_sha256), and native CSV
    designed_chain_sequence/designed_sequence against actual emitted PDB chains.
    Returns None when roles cannot be established unambiguously.
    """
    from paths import resolve_runtime_data_path

    raw_path = design_or_path if isinstance(design_or_path, (str, Path)) else getattr(design_or_path, 'pdb_path', None)
    if not raw_path:
        return None
    try:
        pdb_path = resolve_runtime_data_path(Path(raw_path))
    except Exception:
        return None
    if not pdb_path.exists():
        return None
    pdb_seqs = _pdb_protein_chain_sequences(pdb_path)
    if not pdb_seqs:
        return None
    pdb_chains = list(pdb_seqs.keys())

    design_prov = getattr(design_or_path, 'provenance', None) if not isinstance(design_or_path, (str, Path)) else None
    if payload is None and not isinstance(design_or_path, (str, Path)):
        cm = getattr(design_or_path, 'confidence_metrics', None)
        if isinstance(cm, dict):
            payload = cm
        elif getattr(design_or_path, 'json_path', None):
            try:
                jp = resolve_runtime_data_path(Path(design_or_path.json_path))
                if jp.exists():
                    payload = json.loads(jp.read_text(encoding='utf-8'))
            except Exception:
                payload = None
    payload = payload if isinstance(payload, dict) else {}

    # 1. Explicit target chains from source correspondence mapping if present.
    target_chains: list[str] = []
    mapping = (design_prov or {}).get('target_residue_mapping') if isinstance(design_prov, dict) else None
    if mapping is None:
        mapping = payload.get('target_residue_mapping')
        if isinstance(mapping, str):
            try:
                mapping = json.loads(mapping)
            except (ValueError, TypeError):
                mapping = None
    if mapping:
        entries = mapping if isinstance(mapping, list) else [mapping]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for row in (entry.get('residues') or []):
                out_cid = ((row.get('output') or {}).get('chain_id') if isinstance(row, dict) else None)
                if out_cid in pdb_seqs and out_cid not in target_chains:
                    target_chains.append(out_cid)

    # 2. Match verified fixed target protein sequences from boltzgen_input.yaml.
    yaml_binder_ids: list[str] = []
    params = getattr(job, 'params', None) or {}
    if params.get('boltzgen_yaml_config'):
        try:
            target_groups = boltzgen_targets(job)
        except Exception:
            target_groups = []
        target_protein_seqs: list[tuple[str, str]] = []
        for group in target_groups:
            for comp in group.get('components') or []:
                if comp.get('type') == 'protein' and isinstance(comp.get('sequence'), str) and comp['sequence']:
                    target_protein_seqs.append((str(comp.get('id') or ''), comp['sequence'].upper()))
        if not target_chains and target_protein_seqs:
            used_targets: set[str] = set()
            matched_targets: list[str] = []
            for _tid, tseq in target_protein_seqs:
                candidates = [c for c in pdb_chains if c not in used_targets and pdb_seqs[c] == tseq]
                if len(candidates) == 1:
                    chosen = candidates[0]
                elif len(candidates) > 1 and _tid in candidates:
                    chosen = _tid
                else:
                    matched_targets = []
                    break
                used_targets.add(chosen)
                matched_targets.append(chosen)
            if len(matched_targets) == len(target_protein_seqs):
                target_chains = matched_targets
        try:
            import yaml
            directory = resolve_runtime_data_path(params['boltzgen_yaml_config'])
            cfg_path = directory / 'boltzgen_input.yaml' if directory.is_dir() else directory
            doc = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
            for entity in (doc or {}).get('entities') or []:
                if not isinstance(entity, dict) or not entity:
                    continue
                kind, spec = next(iter(entity.items()))
                if kind == 'protein' and isinstance(spec, dict):
                    seq_val = spec.get('sequence')
                    eid = str(spec.get('id') or '').strip()
                    is_designed = (not isinstance(seq_val, str)) or (not seq_val.isalpha()) or (
                        params.get('boltzgen_binder_sequence') and seq_val == params.get('boltzgen_binder_sequence')
                    )
                    if is_designed and eid and eid not in yaml_binder_ids:
                        yaml_binder_ids.append(eid)
                elif kind == 'file' and isinstance(spec, dict) and spec.get('design'):
                    for item in (spec.get('design') or []):
                        cid = ((item.get('chain') or {}).get('id') if isinstance(item, dict) else None)
                        if cid and str(cid) not in yaml_binder_ids:
                            yaml_binder_ids.append(str(cid))
        except Exception:
            pass

    # 3. Match emitted binder chain(s) against native designed sequence.
    designed_seq = str(payload.get('designed_chain_sequence') or payload.get('designed_sequence') or '').strip().upper()
    non_target = [c for c in pdb_chains if c not in set(target_chains)]
    binder_chains: list[str] = []
    if designed_seq:
        seq_matches = [c for c in non_target if pdb_seqs[c] == designed_seq]
        if len(seq_matches) == 1:
            binder_chains = seq_matches
        elif len(seq_matches) > 1 and len(non_target) == len(seq_matches):
            binder_chains = seq_matches
    if not binder_chains and yaml_binder_ids:
        if all(c in non_target for c in yaml_binder_ids) and set(yaml_binder_ids).isdisjoint(target_chains):
            binder_chains = list(yaml_binder_ids)
    if not binder_chains and target_chains and len(non_target) == 1:
        if not designed_seq or pdb_seqs[non_target[0]] == designed_seq:
            binder_chains = [non_target[0]]

    if not binder_chains or not set(binder_chains).isdisjoint(target_chains):
        return None
    if not (set(binder_chains) | set(target_chains)) <= set(pdb_chains):
        return None
    return {
        'binder_chains': binder_chains,
        'target_chains': target_chains,
        'chain_roles': {
            **{c: 'binder' for c in binder_chains},
            **{c: 'target' for c in target_chains},
        },
    }


def _is_opendde_co_job(job, params: dict) -> bool:
    model_id = str(getattr(job, 'model_id', '') or '').strip().lower()
    mode = str(getattr(job, 'mode', '') or '').strip().lower()
    if model_id == 'opendde_co':
        return True
    if model_id == 'opendde' and mode == 'design_backbone':
        return True
    if model_id == 'protein_modification_experimental' and mode == 'de_novo_design':
        gen = str(
            params.get('generator_model_id')
            or params.get('generator')
            or params.get('pcad_backend')
            or ''
        ).strip().lower()
        if gen == 'opendde_co' or params.get('pcad_opendde_co_settings_json') is not None:
            return True
    if model_id == 'protein_cad_experimental':
        backend = str(params.get('backend') or params.get('pcad_backend') or '').strip().lower()
        if backend == 'opendde_co':
            return True
    return False


def _merge_opendde_co_params(params: dict) -> dict:
    merged = dict(params or {})
    nested = merged.get('pcad_opendde_co_settings_json')
    if nested is None:
        nested = merged.get('opendde_co_settings')
    if isinstance(nested, str) and nested.strip():
        nested = json.loads(nested)
    if isinstance(nested, dict):
        for key, value in nested.items():
            if value is not None and merged.get(key) is None:
                merged[key] = value
    return merged


def _is_masked_opendde_component(comp: dict) -> bool:
    if comp.get('is_designed') is True or str(comp.get('role') or '').strip().lower() == 'binder':
        return True
    ctype = str(comp.get('type') or 'protein').strip().lower()
    seq = str(comp.get('sequence') or '').upper()
    if ctype in {'protein', 'peptide'}:
        return 'X' in seq
    if ctype in {'dna', 'rna'}:
        return 'N' in seq
    return False


def _alloc_target_label(preferred: str, used: set[str]) -> str:
    base = str(preferred or 'T').strip() or 'T'
    if base not in used:
        used.add(base)
        return base
    idx = 2
    while f'{base}{idx}' in used:
        idx += 1
    label = f'{base}{idx}'
    used.add(label)
    return label


def _opendde_co_targets(job, params: dict) -> list[dict]:
    """Extract independently declared target components for OpenDDE v2-CO roots."""
    spec = _merge_opendde_co_params(params)
    components: list[dict] = []
    used_labels: set[str] = set()

    def _get(*keys: str):
        for key in keys:
            val = spec.get(key)
            if val is not None and (not isinstance(val, str) or val.strip()):
                return val
        return None

    target_struct = _get('opendde_target_structure_path', 'target_structure_path', 'target_pdb')
    target_path_str: str | None = None
    target_sha256: str | None = None
    if target_struct:
        from paths import resolve_allowed_path, resolve_runtime_data_path
        target_path_str = str(target_struct).strip()
        raw_path = Path(target_path_str)
        resolved_path = (
            resolve_allowed_path(target_path_str)
            if raw_path.parts[:1] == ('inputs',)
            else resolve_runtime_data_path(raw_path)
        )
        target_chains = _get('opendde_target_chains', 'target_chains')
        struct_components = independent_structure_components(resolved_path, target_chains)
        target_sha256 = hashlib.sha256(resolved_path.read_bytes()).hexdigest()
        for comp in struct_components:
            cid = _alloc_target_label(str(comp.get('id') or 'T'), used_labels)
            components.append({**comp, 'id': cid})

    raw_complex = spec.get('complex_components')
    if raw_complex is None:
        raw_complex = spec.get('target_components')
    if isinstance(raw_complex, str) and raw_complex.strip():
        raw_complex = json.loads(raw_complex)
    if isinstance(raw_complex, list):
        for raw_comp in raw_complex:
            if not isinstance(raw_comp, dict) or _is_masked_opendde_component(raw_comp):
                continue
            ctype = str(raw_comp.get('type') or 'protein').strip().lower()
            if ctype not in {'protein', 'peptide', 'dna', 'rna', 'ligand', 'ion'}:
                continue
            cleaned = {
                k: v for k, v in raw_comp.items()
                if k not in {'role', 'is_designed', 'source', 'source_residues'}
            }
            cleaned['type'] = 'protein' if ctype == 'peptide' else ctype
            if cleaned['type'] in {'protein', 'dna', 'rna'}:
                seq = ''.join(ch for ch in str(cleaned.get('sequence') or '').upper() if not ch.isspace())
                if not seq:
                    continue
                cleaned['sequence'] = seq
            elif cleaned['type'] == 'ligand':
                if cleaned.get('ccd'):
                    ccd = str(cleaned['ccd']).strip()
                    cleaned['ccd'] = ccd if ccd.startswith('CCD_') else f'CCD_{ccd}'
                if not any(cleaned.get(k) for k in ('smiles', 'ccd', 'ligand_file')):
                    continue
            elif cleaned['type'] == 'ion':
                ion_code = str(cleaned.get('ion') or cleaned.get('element') or cleaned.get('ccd') or '').strip().upper()
                if not ion_code:
                    continue
                cleaned['ion'] = ion_code
            raw_id = cleaned.get('id')
            if isinstance(raw_id, list):
                if not cleaned.get('copy_ids'):
                    cleaned['copy_ids'] = [str(item).strip() for item in raw_id if str(item).strip()]
                preferred = str(raw_id[0]).strip() if raw_id else 'T'
            elif isinstance(raw_id, str) and raw_id.strip():
                preferred = raw_id.strip()
            else:
                preferred = {'protein': 'T', 'dna': 'D', 'rna': 'R', 'ligand': 'L', 'ion': 'I'}.get(cleaned['type'], 'T')
            cleaned['id'] = _alloc_target_label(preferred, used_labels)
            components.append(cleaned)

    target_seq = _get('opendde_target_sequence', 'target_sequence')
    if target_seq:
        seq = ''.join(ch for ch in str(target_seq).upper() if not ch.isspace())
        if seq and 'X' not in seq:
            components.append({'id': _alloc_target_label('T', used_labels), 'type': 'protein', 'sequence': seq})

    target_dna = _get('opendde_target_dna_sequence', 'target_dna_sequence')
    if target_dna:
        dna = ''.join(ch for ch in str(target_dna).upper() if not ch.isspace())
        if dna and 'N' not in dna:
            components.append({'id': _alloc_target_label('D', used_labels), 'type': 'dna', 'sequence': dna})

    target_rna = _get('opendde_target_rna_sequence', 'target_rna_sequence')
    if target_rna:
        rna = ''.join(ch for ch in str(target_rna).upper() if not ch.isspace())
        if rna and 'N' not in rna:
            components.append({'id': _alloc_target_label('R', used_labels), 'type': 'rna', 'sequence': rna})

    target_smiles = _get('opendde_target_ligand_smiles', 'target_ligand_smiles')
    if target_smiles:
        components.append({'id': _alloc_target_label('L', used_labels), 'type': 'ligand', 'smiles': str(target_smiles).strip()})

    target_ccd = _get('opendde_target_ligand_ccd', 'target_ligand_ccd')
    if target_ccd:
        ccd = str(target_ccd).strip().upper()
        if not ccd.startswith('CCD_'):
            ccd = f'CCD_{ccd}'
        components.append({'id': _alloc_target_label('L', used_labels), 'type': 'ligand', 'ccd': ccd})

    target_sdf = _get('opendde_target_ligand_sdf', 'target_ligand_sdf')
    if target_sdf:
        components.append({'id': _alloc_target_label('L', used_labels), 'type': 'ligand', 'ligand_file': str(target_sdf).strip()})

    target_ion = _get('opendde_target_ion', 'target_ion')
    if target_ion:
        components.append({'id': _alloc_target_label('I', used_labels), 'type': 'ion', 'ion': str(target_ion).strip().upper()})

    if not components:
        return []
    entry = dict(
        owner_job_id=job.id,
        name=None,
        components=components,
        chains=[c['id'] for c in components],
    )
    if target_path_str:
        entry['target_path'] = target_path_str
        entry['sha256'] = target_sha256
    return [entry]


async def declared_targets(source, session):
    """Nearest independently declared inputs, following persisted ancestry only."""
    pending, seen = [source], set()
    while pending:
        job = pending.pop(0)
        if job is None or job.id in seen:
            continue
        seen.add(job.id)
        params = job.params or {}
        if job.model_id == 'ppiflow' and params.get('ppiflow_generation_request'):
            from paths import resolve_runtime_data_path
            from services.ppiflow_generation import read_prepared_ppiflow_generation_request
            directory = resolve_runtime_data_path(params['ppiflow_generation_request'])
            prepared = read_prepared_ppiflow_generation_request(job.mode, params, directory)
            transport = prepared['transport_settings']
            if transport.get('target_pdb'):
                return [dict(owner_job_id=job.id, name=row['native_target_name'],
                             source_row_index=row['source_row_index'],
                             target_path=str(directory / transport['target_pdb']),
                             chains=transport.get('target_chain') or transport.get('antigen_chain'))
                        for row in prepared['source_rows']]
            return await _ppiflow_feature_targets(job, prepared, session)
        targets = (params.get('bindcraft2_settings') or {}).get('targets')
        if isinstance(targets, list) and targets:
            return [dict(owner_job_id=job.id, name=t.get('name'), target_path=t.get('target_path'),
                         chains=t.get('chains'))
                    for t in targets if isinstance(t, dict)]
        if job.model_id == 'boltzgen' and params.get('boltzgen_yaml_config'):
            return boltzgen_targets(job)
        if job.model_id == 'boltzgen':
            components = []
            for key, kind, label in [('boltzgen_dna_template_seq', 'dna', 'B'),
                                      ('boltzgen_dna_primer_seq', 'dna', 'C')]:
                if params.get(key):
                    components.append({'id': label, 'type': kind, 'sequence': params[key]})
            if params.get('boltzgen_ligand_smiles'):
                components.append({'id': 'L', 'type': 'ligand', 'smiles': params['boltzgen_ligand_smiles']})
            if components:
                target_path = params.get('boltzgen_target_pdb_path') or params.get('target_pdb')
                if target_path:
                    from paths import resolve_runtime_data_path
                    components = independent_structure_components(resolve_runtime_data_path(target_path),
                        params.get('boltzgen_target_chains', params.get('target_chains'))) + components
                return [dict(owner_job_id=job.id, name=None, components=components,
                             chains=[c['id'] for c in components])]
        if params.get('boltzgen_target_pdb_path'):
            return [dict(owner_job_id=job.id, name=None, target_path=params['boltzgen_target_pdb_path'],
                         chains=params.get('boltzgen_target_chains', params.get('target_chains')))]
        if _is_opendde_co_job(job, params):
            opendde_targets = _opendde_co_targets(job, params)
            if opendde_targets:
                return opendde_targets
        if params.get('target_pdb'):
            saved = (params.get('blind_pose_selected') or {}).get('target_context') or {}
            return [dict(owner_job_id=saved.get('owner_job_id', job.id),
                         name=saved.get('name'), target_path=params['target_pdb'],
                         chains=params.get('antigen_chains') or params.get('target_chains'))]
        ancestors = [params.get('selection_source_job_id'), getattr(job, 'parent_job_id', None),
                     params.get('iteration_source_job_id'), params.get('parent_job_id'), root_id(job)]
        parents = [await session.get(Job, identity)
                   for identity in dict.fromkeys(i for i in ancestors if i and i not in seen)]
        pending[0:0] = parents
    return []


def documents(source, design):
    key = {'ppiflow': 'ppiflow_generation_publication',
           'boltzgen': 'boltzgen_generation_publication'}.get(
               getattr(source, 'model_id', None), 'bindcraft2_native_publication')
    from services.storage_blobs import hydrate_if_blob_ref
    _raw_pub = (getattr(source, 'provenance', None) or {}).get(key)
    publication = hydrate_if_blob_ref(_raw_pub) if _raw_pub is not None else {}
    if not isinstance(publication, dict):
        publication = {}
    rows = next((row.get('structures', []) for row in publication.get('candidates', [])
                 if row.get('design_id') == design.id), [])
    # Use the existing governed file transport, not viewer-local artifact IDs.
    from paths import to_allowed_relative
    from urllib.parse import quote
    result = []
    for doc in rows:
        item = dict(doc)
        relative = doc.get('path')
        if relative is None and str(doc.get('logical_path', '')).startswith('bindcraft2/native/'):
            relative = doc['logical_path'].removeprefix('bindcraft2/native/')
        if publication.get('root') and relative:
            from paths import resolve_runtime_data_path
            path = resolve_runtime_data_path(publication['root']) / publication.get('campaign_root', '.') / relative
            try:
                item['download_url'] = '/api/files/download/' + quote(to_allowed_relative(path), safe='/')
            except ValueError:
                pass  # Inspection availability is not a selection prerequisite.
        result.append(item)
    return result


async def selected_document(source, design, selector, session):
    provenance = getattr(design, 'provenance', None) or {}
    identity = {'design_id': design.id, 'owner_job_id': source.id,
                'lineage_root_job_id': root_id(source),
                'origin_job_id': getattr(design, 'origin_job_id', None),
                'parent_design_id': getattr(design, 'parent_design_id', None),
                'design_provenance': provenance}
    path = design.pdb_path
    if (getattr(source, "model_id", None) == "protein_modification_experimental"
            and getattr(source, "mode", None) == "de_novo_design"
            and isinstance(provenance.get("artifacts"), list)):
        if selector and (selector.artifact_id is not None or selector.target_state is not None):
            raise ValueError("Generation documents use their persisted Design identity")
        rows = [row for row in provenance["artifacts"] if row.get("role") == "candidate_structure"]
        if len(rows) != 1:
            raise ValueError("Select one producer-bound generation structure")
        doc = rows[0]
        relative = Path(doc["relative_path"])
        if relative.is_absolute() or ".." in relative.parts or "\\" in str(relative):
            raise ValueError("Generation structure path is unsafe")
        from paths import resolve_runtime_data_path
        root = resolve_runtime_data_path(source.output_dir)
        path = root / relative
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("Generation structure path contains a symlink")
        identity.update(candidate_id=design.name, artifact_sha256=doc["sha256"],
                        producer_document=doc)
    identity.update({key: provenance[key] for key in ('primary_artifact_id', 'primary_target_state') if key in provenance})
    if selector and (selector.artifact_id is not None or selector.target_state is not None):
        matches = [doc for doc in documents(source, design)
                   if (selector.artifact_id is None or doc.get('artifact_id') == selector.artifact_id)
                   and (selector.target_state is None or doc.get('target_state') == selector.target_state)]
        if len(matches) != 1:
            raise ValueError('Select one producer-bound document for the requested Design')
        doc = matches[0]
        artifact = await session.get(JobArtifact, doc['artifact_id'])
        if artifact is None or artifact.owner_job_id != source.id or artifact.sha256 != doc['sha256']:
            raise ValueError('Selected document differs from its owned artifact')
        path = artifact.storage_path
        identity.update(artifact_id=artifact.id, target_state=doc.get('target_state'),
                        logical_path=artifact.logical_path, artifact_sha256=artifact.sha256,
                        producer_document={key: value for key, value in doc.items() if key != 'download_url'})
    else:
        identity.update(artifact_id=provenance.get('primary_artifact_id'),
                        target_state=provenance.get('primary_target_state'))
    from paths import resolve_runtime_data_path
    return resolve_runtime_data_path(path), identity
