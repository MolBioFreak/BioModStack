#!/usr/bin/env python3
"""Container-side runner for PyTorch Frustratometer.

Executes pytorch_frustratometer in 1 or 2 isolated passes (so global --DMFS never
bleeds across modes and Pass 2 never clobbers Pass 1 B-factor PDB or repair_map.tsv),
merges FrustrationData, emits source_residue_map.tsv for mmCIF inputs, and writes
run_receipt.json.

Supports both single-structure mode (--request/--input/--out) and single-container
multi-structure batch mode (--batch-manifest).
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
    BATCH_RESULT_CONTRACT,
    DEFAULT_EXECUTABLE,
    DIRECTORY,
    MODEL_ID,
    RESULT_CONTRACT,
    build_cli_commands,
    normalize_batch_manifest,
    normalize_request,
)

_ALLOWED_SUFFIXES = frozenset({'.pdb', '.cif', '.mmcif', '.ent'})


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


def _image_digest() -> str | None:
    return (
        os.environ.get('BMS_SELECTED_IMAGE_SHA256')
        or os.environ.get('BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SHA256')
        or None
    )


def _resolve_manifest_path(raw: str, base_dir: Path) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else (base_dir / path)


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

    rows = ['orig_idx\tauth_asym_id\tauth_seq_id\tins_code\tlabel_asym_id\tlabel_seq_id\tres_name']
    for orig_idx in range(len(kept_starts)):
        l_chain = str(label_chains[orig_idx]).strip()
        a_chain = str(auth_chains[orig_idx]).strip() or label_to_auth.get(l_chain, l_chain) or (fn_chain or 'A')
        a_seq = int(auth_res_ids[orig_idx])
        a_ins = str(auth_ins[orig_idx]).strip()
        if a_ins in {'.', '?'}:
            a_ins = ''
        l_seq = int(label_res_ids[orig_idx])
        rname = str(kept_res_names[orig_idx]).strip()
        rows.append(f'{orig_idx}\t{a_chain}\t{a_seq}\t{a_ins}\t{l_chain}\t{l_seq}\t{rname}')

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


def _publish_item_outputs(
    *,
    out_root: Path,
    pass_out_dirs: list[Path],
    staged_input: Path,
    input_path: Path,
    input_sha256: str,
    norm_suffix: str,
    stem: str,
    request_doc: dict[str, Any],
    settings: dict[str, Any],
    pass_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Merge pass outputs into <out_root>/pytorch_frustratometer and write run_receipt.json."""
    pub_dir = (out_root / DIRECTORY).resolve()
    if pub_dir.exists():
        shutil.rmtree(pub_dir)
    pub_dir.mkdir(parents=True, exist_ok=True)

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
    req_source = request_doc.get('source') or {}
    receipt: dict[str, Any] = {
        'contract': RESULT_CONTRACT,
        'model_id': MODEL_ID,
        'package_version': _package_version(),
        'image_digest': _image_digest(),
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


def _write_candidate_receipt(
    receipt_out: Path,
    *,
    candidate_id: str,
    candidate_meta: dict[str, Any],
    run_receipt: dict[str, Any],
) -> dict[str, Any]:
    """Emit candidate_receipt.json matching run_frustratometer_parent_fanout._candidate_receipt."""
    receipt = {
        'candidate_id': candidate_id,
        'status': 'completed',
        'execution_mode': 'remote',
        'relative_output_dir': f'frustratometer_candidates/{candidate_id}/{DIRECTORY}',
        'source_filename': (run_receipt.get('source') or {}).get('filename'),
        'source_sha256': (run_receipt.get('source') or {}).get('sha256'),
        'settings': run_receipt.get('settings'),
        'meta': dict(candidate_meta or {}),
    }
    receipt_out.parent.mkdir(parents=True, exist_ok=True)
    receipt_out.write_text(
        json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False) + '\n',
        encoding='utf-8',
    )
    return receipt


def partition_batch_items(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Partition prepared batch items into minimum collision-free sub-batches by stem."""
    subbatches: list[list[dict[str, Any]]] = []
    stem_counts: dict[str, int] = {}
    for item in items:
        stem = str(item['stem'])
        bucket = stem_counts.get(stem, 0)
        stem_counts[stem] = bucket + 1
        if bucket == len(subbatches):
            subbatches.append([])
        subbatches[bucket].append(item)
    return subbatches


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
    if suffix not in _ALLOWED_SUFFIXES:
        raise ValueError(f'Unsupported structure extension: {suffix}')

    input_sha256 = _sha256_file(input_path)
    req_source = request_doc.get('source') or {}
    expected_sha = req_source.get('sha256')
    if expected_sha and expected_sha != input_sha256:
        raise ValueError(
            f'Input structure sha256 ({input_sha256}) differs from request ({expected_sha})'
        )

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

        receipt = _publish_item_outputs(
            out_root=out_root,
            pass_out_dirs=pass_out_dirs,
            staged_input=staged_input,
            input_path=input_path,
            input_sha256=input_sha256,
            norm_suffix=norm_suffix,
            stem=stem,
            request_doc=request_doc,
            settings=settings,
            pass_records=pass_records,
        )

    return receipt


def _cleanup_partial_item_output(output_root: Path, receipt_out: Path | None) -> None:
    pub_dir = (output_root / DIRECTORY).resolve()
    if pub_dir.exists():
        shutil.rmtree(pub_dir, ignore_errors=True)
    if receipt_out is not None and receipt_out.exists():
        try:
            receipt_out.unlink()
        except OSError:
            pass


def run_frustratometer_batch(
    manifest_path: Path,
    *,
    executable: str = DEFAULT_EXECUTABLE,
    accelerator: str = 'gpu',
    devices: str = '1',
    num_workers: int = 0,
    batch_size: int = 1,
    batch_receipt_out: Path | None = None,
) -> dict[str, Any]:
    """Run multiple structures inside a single container invocation via directory-input passes."""
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError('batch_size must be an integer >= 1')

    manifest_path = manifest_path.resolve(strict=True)
    manifest_dir = manifest_path.parent
    manifest = normalize_batch_manifest(json.loads(manifest_path.read_text(encoding='utf-8')))
    settings = manifest['settings']

    prepared_items: list[dict[str, Any]] = []
    for item_idx, item in enumerate(manifest['items']):
        candidate_id = item['candidate_id']
        req_path = _resolve_manifest_path(item['request_path'], manifest_dir).resolve(strict=True)
        request_doc = normalize_request(json.loads(req_path.read_text(encoding='utf-8')))
        if request_doc['settings'] != settings:
            raise ValueError(
                f"Batch item {candidate_id!r} request settings differ from batch manifest settings"
            )

        input_path = _resolve_manifest_path(item['input_path'], manifest_dir).resolve(strict=True)
        suffix = input_path.suffix.lower()
        if suffix not in _ALLOWED_SUFFIXES:
            raise ValueError(f'Unsupported structure extension for {candidate_id!r}: {suffix}')

        input_sha256 = _sha256_file(input_path)
        req_source = request_doc.get('source') or {}
        expected_sha = req_source.get('sha256')
        if expected_sha and expected_sha != input_sha256:
            raise ValueError(
                f'Input structure sha256 ({input_sha256}) differs from request ({expected_sha}) '
                f'for {candidate_id!r}'
            )

        norm_suffix = '.cif' if suffix in {'.cif', '.mmcif'} else '.pdb'
        output_root = _resolve_manifest_path(item['output_root'], manifest_dir)
        receipt_out = (
            _resolve_manifest_path(item['receipt_out'], manifest_dir)
            if item.get('receipt_out')
            else None
        )
        prepared_items.append({
            'item_index': item_idx,
            'candidate_id': candidate_id,
            'request_path': req_path,
            'request_doc': request_doc,
            'input_path': input_path,
            'input_sha256': input_sha256,
            'norm_suffix': norm_suffix,
            'stem': input_path.stem,
            'output_root': output_root,
            'receipt_out': receipt_out,
            'candidate_meta': dict(item.get('candidate_meta') or {}),
        })

    subbatches = partition_batch_items(prepared_items)
    item_results_by_index: dict[int, dict[str, Any]] = {}
    subbatch_records: list[dict[str, Any]] = []
    item_failures: list[tuple[str, str]] = []
    total_cli_passes = 0

    def _run_isolated_item(entry: dict[str, Any], sub_idx: int) -> None:
        cid = entry['candidate_id']
        try:
            item_receipt = run_frustratometer(
                entry['request_path'],
                entry['input_path'],
                entry['output_root'],
                executable=executable,
                accelerator=accelerator,
                devices=devices,
                num_workers=num_workers,
            )
            if entry['receipt_out'] is not None:
                _write_candidate_receipt(
                    entry['receipt_out'],
                    candidate_id=cid,
                    candidate_meta=entry['candidate_meta'],
                    run_receipt=item_receipt,
                )
            item_results_by_index[entry['item_index']] = {
                'candidate_id': cid,
                'status': 'completed',
                'subbatch_index': sub_idx,
                'isolated_fallback': True,
                'output_dir': str((entry['output_root'] / DIRECTORY).resolve()),
                'source_filename': entry['input_path'].name,
                'source_sha256': entry['input_sha256'],
                'receipt_out': str(entry['receipt_out']) if entry['receipt_out'] is not None else None,
                'error': None,
            }
        except Exception as exc:
            _cleanup_partial_item_output(entry['output_root'], entry['receipt_out'])
            err_text = str(exc)
            item_failures.append((cid, err_text))
            item_results_by_index[entry['item_index']] = {
                'candidate_id': cid,
                'status': 'failed',
                'subbatch_index': sub_idx,
                'isolated_fallback': True,
                'output_dir': str((entry['output_root'] / DIRECTORY).resolve()),
                'source_filename': entry['input_path'].name,
                'source_sha256': entry['input_sha256'],
                'receipt_out': str(entry['receipt_out']) if entry['receipt_out'] is not None else None,
                'error': err_text,
            }

    with tempfile.TemporaryDirectory(prefix='bms-frustra-batch-') as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        mpl_dir = tmp_root / 'mplconfig'
        mpl_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env['MPLCONFIGDIR'] = str(mpl_dir)
        env.setdefault('PYTHONUNBUFFERED', '1')

        for sub_idx, sub_items in enumerate(subbatches):
            sub_tmp = tmp_root / f'subbatch_{sub_idx}'
            sub_input_dir = sub_tmp / 'input'
            sub_input_dir.mkdir(parents=True, exist_ok=True)

            staged_by_item_index: dict[int, Path] = {}
            for entry in sub_items:
                staged_input = sub_input_dir / f"{entry['stem']}{entry['norm_suffix']}"
                shutil.copy2(entry['input_path'], staged_input)
                staged_by_item_index[entry['item_index']] = staged_input

            probe_commands = build_cli_commands(
                str(sub_input_dir),
                str(sub_tmp / 'placeholder'),
                settings,
                executable=executable,
                accelerator=accelerator,
                devices=devices,
                num_workers=num_workers,
                batch_size=batch_size,
            )
            pass_out_dirs = [sub_tmp / f'pass_{i}' for i in range(1, len(probe_commands) + 1)]
            for pdir in pass_out_dirs:
                pdir.mkdir(parents=True, exist_ok=True)

            commands = build_cli_commands(
                str(sub_input_dir),
                [str(p) for p in pass_out_dirs],
                settings,
                executable=executable,
                accelerator=accelerator,
                devices=devices,
                num_workers=num_workers,
                batch_size=batch_size,
            )

            sub_pass_records: list[dict[str, Any]] = []
            sub_failed_msg: str | None = None
            for cmd_spec in commands:
                total_cli_passes += 1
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
                    sub_failed_msg = (
                        f"pytorch_frustratometer batch sub-batch {sub_idx} "
                        f"pass {cmd_spec['pass_index']} failed (exit {proc.returncode})"
                    )
                    break
                sub_pass_records.append({
                    'pass_index': cmd_spec['pass_index'],
                    'modes': list(cmd_spec['modes']),
                    'dmfs': bool(cmd_spec['dmfs']),
                    'no_pdb_write': bool(cmd_spec['no_pdb_write']),
                    'argv': list(cmd_spec['argv']),
                    'duration_seconds': elapsed,
                })

            used_isolated_fallback = False
            if sub_failed_msg is not None:
                if len(sub_items) > 1:
                    used_isolated_fallback = True
                    for entry in sub_items:
                        _run_isolated_item(entry, sub_idx)
                else:
                    entry = sub_items[0]
                    cid = entry['candidate_id']
                    _cleanup_partial_item_output(entry['output_root'], entry['receipt_out'])
                    item_failures.append((cid, sub_failed_msg))
                    item_results_by_index[entry['item_index']] = {
                        'candidate_id': cid,
                        'status': 'failed',
                        'subbatch_index': sub_idx,
                        'isolated_fallback': False,
                        'output_dir': str((entry['output_root'] / DIRECTORY).resolve()),
                        'source_filename': entry['input_path'].name,
                        'source_sha256': entry['input_sha256'],
                        'receipt_out': str(entry['receipt_out']) if entry['receipt_out'] is not None else None,
                        'error': sub_failed_msg,
                    }
            else:
                for entry in sub_items:
                    cid = entry['candidate_id']
                    try:
                        item_receipt = _publish_item_outputs(
                            out_root=entry['output_root'],
                            pass_out_dirs=pass_out_dirs,
                            staged_input=staged_by_item_index[entry['item_index']],
                            input_path=entry['input_path'],
                            input_sha256=entry['input_sha256'],
                            norm_suffix=entry['norm_suffix'],
                            stem=entry['stem'],
                            request_doc=entry['request_doc'],
                            settings=settings,
                            pass_records=sub_pass_records,
                        )
                        if entry['receipt_out'] is not None:
                            _write_candidate_receipt(
                                entry['receipt_out'],
                                candidate_id=cid,
                                candidate_meta=entry['candidate_meta'],
                                run_receipt=item_receipt,
                            )
                        item_results_by_index[entry['item_index']] = {
                            'candidate_id': cid,
                            'status': 'completed',
                            'subbatch_index': sub_idx,
                            'isolated_fallback': False,
                            'output_dir': str((entry['output_root'] / DIRECTORY).resolve()),
                            'source_filename': entry['input_path'].name,
                            'source_sha256': entry['input_sha256'],
                            'receipt_out': str(entry['receipt_out']) if entry['receipt_out'] is not None else None,
                            'error': None,
                        }
                    except Exception as exc:
                        _cleanup_partial_item_output(entry['output_root'], entry['receipt_out'])
                        if len(sub_items) > 1:
                            used_isolated_fallback = True
                            _run_isolated_item(entry, sub_idx)
                        else:
                            err_text = str(exc)
                            item_failures.append((cid, err_text))
                            item_results_by_index[entry['item_index']] = {
                                'candidate_id': cid,
                                'status': 'failed',
                                'subbatch_index': sub_idx,
                                'isolated_fallback': False,
                                'output_dir': str((entry['output_root'] / DIRECTORY).resolve()),
                                'source_filename': entry['input_path'].name,
                                'source_sha256': entry['input_sha256'],
                                'receipt_out': str(entry['receipt_out']) if entry['receipt_out'] is not None else None,
                                'error': err_text,
                            }

            subbatch_records.append({
                'subbatch_index': sub_idx,
                'candidate_ids': [entry['candidate_id'] for entry in sub_items],
                'stems': [entry['stem'] for entry in sub_items],
                'isolated_fallback': used_isolated_fallback,
                'passes': sub_pass_records,
            })

    ordered_items = [item_results_by_index[i] for i in range(len(prepared_items))]
    completed_count = sum(1 for row in ordered_items if row['status'] == 'completed')
    batch_receipt: dict[str, Any] = {
        'contract': BATCH_RESULT_CONTRACT,
        'model_id': MODEL_ID,
        'package_version': _package_version(),
        'image_digest': _image_digest(),
        'status': 'completed' if not item_failures else 'failed',
        'settings': settings,
        'batch_size': int(batch_size),
        'item_count': len(prepared_items),
        'completed_count': completed_count,
        'failed_count': len(item_failures),
        'subbatch_count': len(subbatches),
        'cli_pass_count': total_cli_passes,
        'subbatches': subbatch_records,
        'items': ordered_items,
    }
    receipt_target = batch_receipt_out if batch_receipt_out is not None else (manifest_dir / 'batch_receipt.json')
    receipt_target.parent.mkdir(parents=True, exist_ok=True)
    receipt_target.write_text(
        json.dumps(batch_receipt, indent=2, sort_keys=True, allow_nan=False) + '\n',
        encoding='utf-8',
    )

    if item_failures:
        detail = '; '.join(f'{cid}: {err}' for cid, err in item_failures)
        raise RuntimeError(f'PyTorch Frustratometer batch failed for candidate(s): {detail}')

    return batch_receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run PyTorch Frustratometer for BMS.')
    parser.add_argument('--request', default=None, help='Path to prepared request.json (single-structure mode)')
    parser.add_argument('--input', default=None, help='Path to input PDB/mmCIF structure (single-structure mode)')
    parser.add_argument('--out', default=None, help='Output root directory (writes <out>/pytorch_frustratometer)')
    parser.add_argument('--batch-manifest', default=None, help='Path to bms.pytorch_frustratometer.batch.v1 manifest JSON')
    parser.add_argument('--batch-receipt-out', default=None, help='Output path for batch_receipt.json (batch mode)')
    parser.add_argument('--batch-size', type=int, default=1, help='Batch size passed to pytorch_frustratometer in batch mode')
    parser.add_argument('--executable', default=DEFAULT_EXECUTABLE)
    parser.add_argument('--accelerator', default='gpu')
    parser.add_argument('--devices', default='1')
    parser.add_argument('--num-workers', type=int, default=0)
    args = parser.parse_args(argv)

    if args.batch_manifest:
        if args.request or args.input or args.out:
            parser.error('--batch-manifest cannot be combined with --request, --input, or --out')
        run_frustratometer_batch(
            Path(args.batch_manifest),
            executable=args.executable,
            accelerator=args.accelerator,
            devices=args.devices,
            num_workers=args.num_workers,
            batch_size=args.batch_size,
            batch_receipt_out=Path(args.batch_receipt_out) if args.batch_receipt_out else None,
        )
        return 0

    if not (args.request and args.input and args.out):
        parser.error('Either --batch-manifest or all of --request, --input, and --out are required')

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
