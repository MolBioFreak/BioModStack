#!/usr/bin/env python3
"""Container-side runner for PyTorch Frustratometer.

Executes pytorch_frustratometer in 1 or 2 isolated passes (so global --DMFS never
bleeds across modes and Pass 2 never clobbers Pass 1 B-factor PDB or repair_map.tsv),
merges FrustrationData, emits source_residue_map.tsv for mmCIF inputs, and writes
run_receipt.json.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

for _candidate in (Path('/probe/lib'), Path(__file__).resolve().parent / 'lib'):
    if _candidate.is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

from frustratometer_contract import (
    DEFAULT_EXECUTABLE,
    DIRECTORY,
    MODEL_ID,
    RESULT_CONTRACT,
    build_cli_commands,
    normalize_request,
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _package_version() -> str | None:
    try:
        return importlib.metadata.version('pytorch-frustratometer')
    except Exception:
        return None


def _write_mmcif_source_residue_map(
    cif_path: Path,
    out_tsv: Path,
    chains: list[str] | None,
) -> Path:
    """Emit source_residue_map.tsv matching pytorch_frustratometer orig_idx order.

    pytorch_frustratometer's from_cif_biotite reads mmCIF with use_author_fields=False
    and leaves auth_seq blank in repair_map.tsv. Replicating the exact atom/residue
    filtering of _from_biotite_array on paired (use_author_fields=False, True) arrays
    preserves exact author chain, sequence number, and insertion code per orig_idx.
    """
    import numpy as np
    import biotite.structure as struc
    import biotite.structure.io.pdbx as pdbx_io
    from pytorch_frustratometer.structure import residue_constants

    try:
        pdbx_file = pdbx_io.CIFFile.read(str(cif_path))
    except AttributeError:
        pdbx_file = pdbx_io.PDBxFile.read(str(cif_path))

    arr_label = pdbx_io.get_structure(
        pdbx_file,
        model=1,
        extra_fields=['b_factor', 'occupancy'],
        altloc='first',
        use_author_fields=False,
    )
    arr_auth = pdbx_io.get_structure(
        pdbx_file,
        model=1,
        extra_fields=['b_factor', 'occupancy'],
        altloc='first',
        use_author_fields=True,
    )
    if len(arr_label) != len(arr_auth):
        raise RuntimeError(
            f'mmCIF label/auth atom count mismatch ({len(arr_label)} vs {len(arr_auth)})'
        )

    label_to_auth: dict[str, str] = {}
    try:
        block = next(iter(pdbx_file.values()))
        atom_site = block['atom_site']
        label_ids = atom_site['label_asym_id'].as_array(str)
        auth_ids = atom_site['auth_asym_id'].as_array(str)
        for lbl, auth in zip(label_ids, auth_ids):
            if lbl not in label_to_auth:
                label_to_auth[lbl] = auth
    except Exception:
        pass

    if chains:
        if label_to_auth:
            selected_labels = [
                lbl for lbl, auth in label_to_auth.items() if auth in set(chains)
            ]
            if not selected_labels:
                raise ValueError(
                    f'Selected chains {chains} not found in mmCIF {cif_path.name}'
                )
            mask = np.isin(arr_label.chain_id, selected_labels)
        else:
            mask = np.isin(arr_label.chain_id, chains)
        arr_label = arr_label[mask]
        arr_auth = arr_auth[mask]

    mse_mask = arr_label.res_name == 'MSE'
    arr_label.res_name[mse_mask] = 'MET'
    arr_label.atom_name[mse_mask & (arr_label.atom_name == 'SE')] = 'SD'
    arr_label.hetero[mse_mask] = False

    stem = cif_path.stem
    fn_chain = None
    if len(stem) >= 6 and stem[:4].isalnum() and stem[4].isalpha() and stem[5:7].isdigit():
        fn_chain = stem[4].upper()

    res_starts = struc.get_residue_starts(arr_label)
    n_res = len(res_starts)
    n_atoms = len(arr_label)

    res_names_r = arr_label.res_name[res_starts]
    res_ids_r = arr_label.res_id[res_starts]
    chain_ids_r = arr_label.chain_id[res_starts]
    hetero_r = arr_label.hetero[res_starts]
    ins_r = getattr(arr_label, 'ins_code', np.full(n_atoms, ''))[res_starts]

    chain_labels_r = np.where(
        np.char.strip(chain_ids_r) != '',
        np.char.strip(chain_ids_r),
        fn_chain or 'A',
    )

    std_names = np.array([residue_constants.standardize_aa_mapping.get(n, n) for n in res_names_r])
    one_letter = np.array([residue_constants.restype_3to1.get(n, 'X') for n in std_names])
    is_hetatm_bad = hetero_r & np.array([
        n not in residue_constants.standardize_aa_mapping or n == 'UNK'
        for n in res_names_r
    ])
    keep_res = ~is_hetatm_bad & (one_letter != 'X')

    keys = np.stack([chain_labels_r, res_ids_r.astype(str), ins_r], axis=1)
    _, first_occ = np.unique(keys, axis=0, return_index=True)
    is_first = np.zeros(n_res, dtype=bool)
    is_first[first_occ] = True
    keep_res &= is_first

    kept_starts = res_starts[keep_res]
    auth_chains = arr_auth.chain_id[kept_starts]
    auth_res_ids = arr_auth.res_id[kept_starts]
    auth_ins = getattr(arr_auth, 'ins_code', np.full(len(arr_auth), ''))[kept_starts]
    label_chains = arr_label.chain_id[kept_starts]
    label_res_ids = arr_label.res_id[kept_starts]
    kept_res_names = arr_label.res_name[kept_starts]

    rows = ['orig_idx	auth_asym_id	auth_seq_id	ins_code	label_asym_id	label_seq_id	res_name']
    for orig_idx in range(len(kept_starts)):
        l_chain = str(label_chains[orig_idx]).strip()
        a_chain = str(auth_chains[orig_idx]).strip() or label_to_auth.get(l_chain, l_chain) or (fn_chain or 'A')
        a_seq = int(auth_res_ids[orig_idx])
        a_ins = str(auth_ins[orig_idx]).strip()
        if a_ins in {'.', '?'}:
            a_ins = ''
        l_seq = int(label_res_ids[orig_idx])
        rname = str(kept_res_names[orig_idx]).strip()
        rows.append(f'{orig_idx}	{a_chain}	{a_seq}	{a_ins}	{l_chain}	{l_seq}	{rname}')

    out_tsv.write_text('\n'.join(rows) + '\n', encoding='utf-8')
    return out_tsv


def _merge_pass_outputs(
    pass_dirs: list[Path],
    stem: str,
    dest_done_dir: Path,
) -> None:
    """Merge FrustrationData from Pass 1 (primary) and Pass 2 (secondary) without clobber."""
    dest_fd = dest_done_dir / 'FrustrationData'
    dest_fd.mkdir(parents=True, exist_ok=True)

    for idx, pdir in enumerate(pass_dirs, 1):
        src_done = pdir / f'{stem}.done'
        src_fd = src_done / 'FrustrationData'
        if not src_fd.is_dir():
            raise RuntimeError(f'Pass {idx} did not produce expected FrustrationData directory: {src_fd}')
        for item in sorted(src_fd.iterdir()):
            if not item.is_file():
                continue
            target = dest_fd / item.name
            if idx == 1:
                shutil.copy2(item, target)
            elif not target.exists():
                shutil.copy2(item, target)


def run_frustratometer(
    request_path: Path,
    input_path: Path,
    out_root: Path,
    *,
    executable: str = DEFAULT_EXECUTABLE,
    accelerator: str = 'gpu',
    devices: str = '1',
    num_workers: int = 0,
) -> dict[str, Any]:
    request_doc = normalize_request(json.loads(request_path.read_text(encoding='utf-8')))
    settings = request_doc['settings']

    input_path = input_path.resolve(strict=True)
    suffix = input_path.suffix.lower()
    if suffix not in {'.pdb', '.cif', '.mmcif', '.ent'}:
        raise ValueError(f'Unsupported structure extension: {suffix}')

    input_sha256 = _sha256_file(input_path)
    req_source = request_doc.get('source') or {}
    expected_sha = req_source.get('sha256')
    if expected_sha and expected_sha != input_sha256:
        raise ValueError(
            f'Input structure sha256 ({input_sha256}) differs from request ({expected_sha})'
        )

    pub_dir = (out_root / DIRECTORY).resolve()
    if pub_dir.exists():
        shutil.rmtree(pub_dir)
    pub_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix='bms-frustra-') as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        mpl_dir = tmp_root / 'mplconfig'
        mpl_dir.mkdir(parents=True, exist_ok=True)

        run_input_dir = tmp_root / 'input'
        run_input_dir.mkdir(parents=True, exist_ok=True)
        norm_suffix = '.cif' if suffix in {'.cif', '.mmcif'} else '.pdb'
        staged_input = run_input_dir / f'{input_path.stem}{norm_suffix}'
        shutil.copy2(input_path, staged_input)
        stem = staged_input.stem

        probe_commands = build_cli_commands(
            str(staged_input),
            str(tmp_root / 'placeholder'),
            settings,
            executable=executable,
            accelerator=accelerator,
            devices=devices,
            num_workers=num_workers,
        )
        pass_out_dirs = [tmp_root / f'pass_{i}' for i in range(1, len(probe_commands) + 1)]
        for pdir in pass_out_dirs:
            pdir.mkdir(parents=True, exist_ok=True)

        commands = build_cli_commands(
            str(staged_input),
            [str(p) for p in pass_out_dirs],
            settings,
            executable=executable,
            accelerator=accelerator,
            devices=devices,
            num_workers=num_workers,
        )

        env = dict(os.environ)
        env['MPLCONFIGDIR'] = str(mpl_dir)
        env.setdefault('PYTHONUNBUFFERED', '1')

        pass_records: list[dict[str, Any]] = []
        for cmd_spec in commands:
            t0 = time.monotonic()
            proc = subprocess.run(
                cmd_spec['argv'],
                env=env,
                capture_output=True,
                text=True,
            )
            elapsed = round(time.monotonic() - t0, 3)
            if proc.returncode != 0:
                sys.stderr.write(proc.stdout or '')
                sys.stderr.write(proc.stderr or '')
                raise RuntimeError(
                    f"pytorch_frustratometer pass {cmd_spec['pass_index']} failed "
                    f"(exit {proc.returncode})"
                )
            pass_records.append({
                'pass_index': cmd_spec['pass_index'],
                'modes': list(cmd_spec['modes']),
                'dmfs': bool(cmd_spec['dmfs']),
                'no_pdb_write': bool(cmd_spec['no_pdb_write']),
                'argv': list(cmd_spec['argv']),
                'duration_seconds': elapsed,
            })

        done_dir = pub_dir / f'{stem}.done'
        _merge_pass_outputs(pass_out_dirs, stem, done_dir)

        source_map_rel: str | None = None
        if norm_suffix == '.cif':
            source_map_path = pub_dir / 'source_residue_map.tsv'
            _write_mmcif_source_residue_map(staged_input, source_map_path, settings.get('chains'))
            source_map_rel = 'source_residue_map.tsv'

    artifacts = sorted(
        str(p.relative_to(pub_dir).as_posix())
        for p in pub_dir.rglob('*')
        if p.is_file() and p.name != 'run_receipt.json'
    )
    image_digest = (
        os.environ.get('BMS_SELECTED_IMAGE_SHA256')
        or os.environ.get('BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SHA256')
        or None
    )
    receipt: dict[str, Any] = {
        'contract': RESULT_CONTRACT,
        'model_id': MODEL_ID,
        'package_version': _package_version(),
        'image_digest': image_digest,
        'request': request_doc,
        'settings': settings,
        'source': {
            'filename': input_path.name,
            'staged_filename': f'{stem}{norm_suffix}',
            'stem': stem,
            'suffix': norm_suffix,
            'sha256': input_sha256,
            'requested_path': req_source.get('requested_path'),
        },
        'done_dir': f'{stem}.done',
        'frustration_data_dir': f'{stem}.done/FrustrationData',
        'source_residue_map': source_map_rel,
        'passes': pass_records,
        'artifacts': artifacts,
    }
    (pub_dir / 'run_receipt.json').write_text(
        json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False) + '\n',
        encoding='utf-8',
    )
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run PyTorch Frustratometer for BMS.')
    parser.add_argument('--request', required=True, help='Path to prepared request.json')
    parser.add_argument('--input', required=True, help='Path to input PDB/mmCIF structure')
    parser.add_argument('--out', required=True, help='Output root directory (writes <out>/pytorch_frustratometer)')
    parser.add_argument('--executable', default=DEFAULT_EXECUTABLE)
    parser.add_argument('--accelerator', default='gpu')
    parser.add_argument('--devices', default='1')
    parser.add_argument('--num-workers', type=int, default=0)
    args = parser.parse_args(argv)

    run_frustratometer(
        Path(args.request),
        Path(args.input),
        Path(args.out),
        executable=args.executable,
        accelerator=args.accelerator,
        devices=args.devices,
        num_workers=args.num_workers,
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
