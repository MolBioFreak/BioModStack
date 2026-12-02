from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from paths import get_container_path, get_weights_root, resolve_allowed_path

ALLOWED_STRUCTURE_SUFFIXES = {'.pdb', '.ent', '.cif', '.mmcif'}
ALLOWED_ALTLOC_NAMED = {'first', 'local_largest', 'all'}
_ASSEMBLY_RE = re.compile(r'^[A-Za-z0-9_-]{1,32}$')
_CONTAINER_RUNNER = "import json, pathlib\nfrom opendde.data.utils import pdb_to_cif\nfrom opendde.data.inference.json_maker import cif_to_input_json\ncfg = json.loads(pathlib.Path('/work/cfg.json').read_text(encoding='utf-8'))\ncif = cfg['input_path']\nif cfg['suffix'] in ('.pdb', '.ent'):\n    pdb_to_cif(cif, cfg['cif_path'])\n    cif = cfg['cif_path']\ndoc = cif_to_input_json(\n    cif,\n    assembly_id=cfg['assembly_id'],\n    altloc=cfg['altloc'],\n    output_json=cfg['output_json'],\n    sample_name=cfg['sample_name'],\n    include_discont_poly_poly_bonds=cfg['include_discont_poly_poly_bonds'],\n)\nout_p = pathlib.Path(cfg['output_json'])\nif not out_p.is_file():\n    out_p.write_text(json.dumps(doc), encoding='utf-8')\n"


def validate_altloc(altloc: str | None) -> str:
    token = str(altloc if altloc is not None else 'first').strip()
    if not token:
        return 'first'
    lower = token.lower()
    if lower in ALLOWED_ALTLOC_NAMED:
        return lower
    if len(token) == 1 and token.isascii() and token.isalnum():
        return token
    raise ValueError(
        f'Unsupported altloc {token!r}; expected first, local_largest, all, or a single alphanumeric altloc ID.'
    )


def validate_assembly_id(assembly_id: str | None) -> str | None:
    if assembly_id is None:
        return None
    token = str(assembly_id).strip()
    if not token:
        return None
    if not _ASSEMBLY_RE.match(token):
        raise ValueError(
            f'Unsupported assembly_id {token!r}; expected 1-32 alphanumeric, underscore, or hyphen characters.'
        )
    return token


def _chain_id_for_index(index: int) -> str:
    letters = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
    out: list[str] = []
    n = index
    while True:
        out.append(letters[n % 26])
        n = (n // 26) - 1
        if n < 0:
            break
    return ''.join(reversed(out))


def opendde_native_json_to_bms_components(native_doc: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(native_doc, dict):
        raise ValueError('OpenDDE structure JSON must be a JSON object')
    sequences = native_doc.get('sequences')
    if not isinstance(sequences, list) or not sequences:
        raise ValueError('OpenDDE structure JSON contains no sequence entities')

    components: list[dict[str, Any]] = []
    chain_cursor = 0
    for idx, wrapper in enumerate(sequences, start=1):
        if not isinstance(wrapper, dict) or len(wrapper) != 1:
            raise ValueError(f'Invalid OpenDDE entity wrapper at index {idx}')
        kind, body = next(iter(wrapper.items()))
        if not isinstance(body, dict):
            raise ValueError(f'Invalid OpenDDE entity body for {kind!r} at index {idx}')
        raw_count = body.get('count', 1)
        count = int(raw_count) if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count >= 1 else 1
        comp_id = _chain_id_for_index(chain_cursor)
        chain_cursor += 1

        if kind == 'proteinChain':
            seq = str(body.get('sequence') or '').strip()
            if not seq:
                raise ValueError(f'proteinChain at index {idx} has an empty sequence')
            comp: dict[str, Any] = {'id': comp_id, 'type': 'protein', 'sequence': seq, 'count': count}
            mods = body.get('modifications')
            if isinstance(mods, list) and mods:
                comp['modifications'] = copy.deepcopy(mods)
            if body.get('unpairedMsaPath'):
                comp['unpairedMsaPath'] = str(body['unpairedMsaPath'])
            if body.get('pairedMsaPath'):
                comp['pairedMsaPath'] = str(body['pairedMsaPath'])
            if body.get('templatesPath'):
                comp['templatesPath'] = str(body['templatesPath'])
            components.append(comp)
        elif kind == 'dnaSequence':
            seq = str(body.get('sequence') or '').strip()
            if not seq:
                raise ValueError(f'dnaSequence at index {idx} has an empty sequence')
            comp = {'id': comp_id, 'type': 'dna', 'sequence': seq, 'count': count}
            mods = body.get('modifications')
            if isinstance(mods, list) and mods:
                comp['modifications'] = copy.deepcopy(mods)
            components.append(comp)
        elif kind == 'rnaSequence':
            seq = str(body.get('sequence') or '').strip()
            if not seq:
                raise ValueError(f'rnaSequence at index {idx} has an empty sequence')
            comp = {'id': comp_id, 'type': 'rna', 'sequence': seq, 'count': count}
            mods = body.get('modifications')
            if isinstance(mods, list) and mods:
                comp['modifications'] = copy.deepcopy(mods)
            if body.get('unpairedMsaPath'):
                comp['unpairedMsaPath'] = str(body['unpairedMsaPath'])
            components.append(comp)
        elif kind == 'ligand':
            lig_val = str(body.get('ligand') or '').strip()
            if not lig_val:
                raise ValueError(f'ligand at index {idx} is empty')
            comp = {'id': comp_id, 'type': 'ligand', 'count': count}
            if lig_val.startswith('CCD_'):
                comp['ccd'] = lig_val
            elif lig_val.startswith('FILE_'):
                comp['ligand_file'] = lig_val[5:]
            else:
                comp['smiles'] = lig_val
            components.append(comp)
        elif kind == 'ion':
            ion_val = str(body.get('ion') or '').strip()
            if not ion_val:
                raise ValueError(f'ion at index {idx} is empty')
            components.append({'id': comp_id, 'type': 'ion', 'ion': ion_val, 'count': count})
        else:
            raise ValueError(f'Unsupported OpenDDE entity type {kind!r} at index {idx}')

    raw_bonds = native_doc.get('covalent_bonds')
    bonds: list[dict[str, Any]] = []
    if isinstance(raw_bonds, list):
        for bond in raw_bonds:
            if isinstance(bond, dict):
                bonds.append(copy.deepcopy(bond))

    return {
        'name': str(native_doc.get('name') or 'imported_structure'),
        'complex_components': components,
        'covalent_bonds': bonds,
        'native_json': copy.deepcopy(native_doc),
        'entity_count': len(components),
        'covalent_bond_count': len(bonds),
    }


def resolve_opendde_container_and_weights() -> tuple[Path, Path]:
    sif_env = os.environ.get('BMS_OPENDDE_CONTAINER_PATH', '').strip()
    sif_path = Path(sif_env).expanduser() if sif_env else get_container_path('opendde.sif')
    weights_env = os.environ.get('BMS_OPENDDE_WEIGHTS', '').strip()
    weights_dir = Path(weights_env).expanduser() if weights_env else (get_weights_root() / 'opendde')
    return sif_path, weights_dir


def convert_structure_to_opendde_json(
    source_path: str,
    *,
    altloc: str = 'first',
    assembly_id: str | None = None,
    include_discont_poly_poly_bonds: bool = False,
    sample_name: str | None = None,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    norm_altloc = validate_altloc(altloc)
    norm_assembly = validate_assembly_id(assembly_id)
    resolved = resolve_allowed_path(source_path)
    if not resolved.is_file():
        raise FileNotFoundError(f'Structure file not found: {source_path}')
    suffix = resolved.suffix.lower()
    if suffix not in ALLOWED_STRUCTURE_SUFFIXES:
        raise ValueError(
            f'Unsupported structure extension {suffix!r}; expected .pdb, .ent, .cif, or .mmcif.'
        )

    sif_path, weights_dir = resolve_opendde_container_and_weights()
    if not sif_path.is_file():
        raise RuntimeError(f'OpenDDE container image not found at {sif_path}')
    runtime_bin = shutil.which('apptainer') or shutil.which('singularity')
    if not runtime_bin:
        raise RuntimeError('Neither apptainer nor singularity is available on PATH')

    effective_name = str(sample_name or resolved.stem).strip() or 'imported_structure'
    with tempfile.TemporaryDirectory(prefix='opendde_struct_json_') as tmp:
        tmp_dir = Path(tmp)
        staged_in = tmp_dir / f'input{suffix}'
        shutil.copy2(resolved, staged_in)
        cfg = {
            'input_path': f'/work/{staged_in.name}',
            'suffix': suffix,
            'cif_path': '/work/input_converted.cif',
            'output_json': '/work/output.json',
            'altloc': norm_altloc,
            'assembly_id': norm_assembly,
            'include_discont_poly_poly_bonds': bool(include_discont_poly_poly_bonds),
            'sample_name': effective_name,
        }
        (tmp_dir / 'cfg.json').write_text(json.dumps(cfg), encoding='utf-8')
        (tmp_dir / 'run_convert.py').write_text(_CONTAINER_RUNNER, encoding='utf-8')
        cmd = [
            runtime_bin,
            'exec',
            '--no-home',
            '--bind', f'{tmp_dir}:/work',
        ]
        if weights_dir.is_dir():
            cmd.extend(['--bind', f'{weights_dir}:/opendde_weights:ro'])
        cmd.extend([
            '--env', 'PYTHONNOUSERSITE=1',
            '--env', 'HOME=/work',
            '--env', 'OPENDDE_DATA_ROOT_DIR=/opendde_weights',
            '--env', 'PROTENIX_DATA_ROOT_DIR=/opendde_weights',
            str(sif_path),
            'python3', '/work/run_convert.py',
        ])
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or '').strip()[-1200:]
            raise RuntimeError(f'OpenDDE structure-to-JSON conversion failed (rc={proc.returncode}): {err_tail}')
        out_file = tmp_dir / 'output.json'
        if not out_file.is_file():
            raise RuntimeError('OpenDDE structure-to-JSON conversion did not write output.json')
        parsed = json.loads(out_file.read_text(encoding='utf-8'))
        if isinstance(parsed, list):
            if not parsed:
                raise ValueError('OpenDDE structure-to-JSON produced an empty task list')
            native_doc = parsed[0]
        elif isinstance(parsed, dict):
            native_doc = parsed
        else:
            raise ValueError('Unexpected OpenDDE structure-to-JSON output format')
        converted = opendde_native_json_to_bms_components(native_doc)
        converted['source_path'] = source_path
        converted['altloc'] = norm_altloc
        converted['assembly_id'] = norm_assembly
        converted['include_discont_poly_poly_bonds'] = bool(include_discont_poly_poly_bonds)
        return converted
