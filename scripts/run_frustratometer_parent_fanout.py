#!/usr/bin/env python3
"""Parent-workflow fanout helper for PyTorch Frustratometer."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
LIB_DIR = SCRIPT_DIR / 'lib'
API_DIR = SCRIPT_DIR.parent / 'platform' / 'api'
for _p in (SCRIPT_DIR, LIB_DIR, API_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from frustratometer_contract import (
    BATCH_CONTRACT,
    CONTRACT,
    DIRECTORY,
    MODEL_ID,
    normalize_batch_manifest,
    normalize_settings,
)

_SAFE_RE = re.compile(r'[^A-Za-z0-9._-]+')
DEFAULT_API_URL = 'http://localhost:8000'
POLL_SECONDS = 3.0
CHILD_STAGE = 'pytorch_frustratometer'


def _safe_token(value: str, fallback: str = 'candidate') -> str:
    cleaned = _SAFE_RE.sub('_', str(value or '')).strip('._')
    return cleaned or fallback


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _decode_json_arg(raw_json: str | None, b64_json: str | None, default: Any = None) -> Any:
    if b64_json:
        return json.loads(base64.b64decode(b64_json).decode('utf-8'))
    if raw_json:
        return json.loads(raw_json)
    return default


def _prepare_remote(args: argparse.Namespace) -> int:
    meta = _decode_json_arg(args.meta_json, args.meta_base64, {}) or {}
    raw_settings = _decode_json_arg(args.settings_json, args.settings_base64, {}) or {}
    settings = normalize_settings(raw_settings)
    src = Path(args.input).resolve(strict=True)
    data_sha = _sha256_file(src)
    doc = {
        'contract': CONTRACT,
        'settings': settings,
        'source': {
            'requested_path': str(src),
            'filename': src.name,
            'sha256': data_sha,
            'size_bytes': src.stat().st_size,
            'source_kind': 'workflow_candidate',
            'source_job_id': str(meta.get('parent_job_id') or args.parent_job_id or ''),
            'metadata': meta,
        },
    }
    Path(args.request_out).write_text(
        json.dumps(doc, sort_keys=True, indent=2, allow_nan=False) + chr(10),
        encoding='utf-8',
    )
    return 0


def _collect_staged_candidates(candidate_dirs: list[str] | None) -> list[tuple[dict[str, Any], Path]]:
    staged_entries: list[tuple[dict[str, Any], Path]] = []
    for raw_dir in sorted(candidate_dirs or []):
        cdir = Path(raw_dir)
        meta_file = cdir / 'candidate_meta.json'
        if not meta_file.is_file():
            continue
        meta = json.loads(meta_file.read_text(encoding='utf-8'))
        struct_candidates = [
            p for p in sorted(cdir.iterdir())
            if p.is_file() and p.suffix.lower() in {'.pdb', '.cif', '.mmcif', '.ent'}
        ]
        if not struct_candidates:
            raise RuntimeError(f'No structure file found in staged candidate dir: {cdir}')
        staged_entries.append((meta, struct_candidates[0]))
    staged_entries.sort(key=lambda item: (str(item[0].get('candidate_id') or ''), item[1].name))
    return staged_entries


def _prepare_remote_batch(args: argparse.Namespace) -> int:
    raw_settings = _decode_json_arg(args.settings_json, args.settings_base64, {}) or {}
    settings = normalize_settings(raw_settings)
    staged_entries = _collect_staged_candidates(args.candidate_dirs)
    if not staged_entries:
        raise RuntimeError('No candidate structures provided for PyTorch Frustratometer remote batch')

    work_out = Path(args.work_out or 'batch_work')
    if work_out.exists():
        shutil.rmtree(work_out)
    items_root = work_out / 'items'
    items_root.mkdir(parents=True, exist_ok=True)

    seen_ids: set[str] = set()
    manifest_items: list[dict[str, Any]] = []
    for idx, (meta, src_struct) in enumerate(staged_entries):
        candidate_id = _safe_token(
            str(meta.get('candidate_id') or f'candidate_{idx:03d}'),
            f'candidate_{idx:03d}',
        )
        if candidate_id in seen_ids:
            raise ValueError(f'Duplicate candidate_id in remote frustratometer batch: {candidate_id!r}')
        seen_ids.add(candidate_id)

        item_rel_dir = Path('items') / f'{idx:03d}_{candidate_id}'
        item_abs_dir = work_out / item_rel_dir
        item_abs_dir.mkdir(parents=True, exist_ok=True)
        dest_struct = item_abs_dir / src_struct.name
        shutil.copy2(src_struct, dest_struct)
        data_sha = _sha256_file(dest_struct)

        req_doc = {
            'contract': CONTRACT,
            'settings': settings,
            'source': {
                'requested_path': str(src_struct.resolve()),
                'filename': dest_struct.name,
                'sha256': data_sha,
                'size_bytes': dest_struct.stat().st_size,
                'source_kind': 'workflow_candidate',
                'source_job_id': str(meta.get('parent_job_id') or args.parent_job_id or ''),
                'metadata': meta,
            },
        }
        req_file = item_abs_dir / 'prepared_request.json'
        req_file.write_text(
            json.dumps(req_doc, sort_keys=True, indent=2, allow_nan=False) + chr(10),
            encoding='utf-8',
        )

        manifest_items.append({
            'candidate_id': candidate_id,
            'request_path': (item_rel_dir / 'prepared_request.json').as_posix(),
            'input_path': (item_rel_dir / dest_struct.name).as_posix(),
            'output_root': f'frustratometer_candidates/{candidate_id}',
            'receipt_out': f'candidate_receipts/receipt_{idx:03d}_{candidate_id}.json',
            'candidate_meta': meta,
        })

    manifest = normalize_batch_manifest({
        'contract': BATCH_CONTRACT,
        'settings': settings,
        'items': manifest_items,
        'metadata': {
            'parent_job_id': str(args.parent_job_id or ''),
            'parent_workflow_id': str(args.parent_workflow_id or ''),
            'execution_mode': 'remote',
        },
    })
    (work_out / 'batch_manifest.json').write_text(
        json.dumps(manifest, sort_keys=True, indent=2, allow_nan=False) + chr(10),
        encoding='utf-8',
    )
    return 0


def _candidate_receipt(args: argparse.Namespace) -> int:
    meta = _decode_json_arg(args.meta_json, args.meta_base64, {}) or {}
    out_dir = Path(args.output_dir)
    run_receipt_path = out_dir / 'run_receipt.json'
    run_receipt = json.loads(run_receipt_path.read_text(encoding='utf-8'))
    candidate_id = _safe_token(str(meta.get('candidate_id') or 'candidate'))
    receipt = {
        'candidate_id': candidate_id,
        'status': 'completed',
        'execution_mode': 'remote',
        'relative_output_dir': f'frustratometer_candidates/{candidate_id}/{DIRECTORY}',
        'source_filename': (run_receipt.get('source') or {}).get('filename'),
        'source_sha256': (run_receipt.get('source') or {}).get('sha256'),
        'settings': run_receipt.get('settings'),
        'meta': meta,
    }
    Path(args.receipt_out).write_text(
        json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False) + chr(10),
        encoding='utf-8',
    )
    return 0


def _finalize_remote(args: argparse.Namespace) -> int:
    raw_settings = _decode_json_arg(args.settings_json, args.settings_base64, {}) or {}
    settings = normalize_settings(raw_settings)
    candidates: list[dict[str, Any]] = []
    for raw_path in sorted(args.candidate_receipts or []):
        p = Path(raw_path)
        if p.is_file():
            candidates.append(json.loads(p.read_text(encoding='utf-8')))
    candidates.sort(key=lambda item: str(item.get('candidate_id') or ''))
    payload = {
        'schema_name': 'bms_frustratometer_parent_receipt',
        'schema_version': 1,
        'model_id': MODEL_ID,
        'parent_job_id': str(args.parent_job_id),
        'parent_workflow_id': str(args.parent_workflow_id),
        'execution_mode': 'remote',
        'status': 'completed',
        'settings': settings,
        'candidate_count': len(candidates),
        'candidates': candidates,
    }
    Path(args.receipt_out).write_text(
        json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + chr(10),
        encoding='utf-8',
    )
    return 0


def _submit_local_child(
    payload: dict[str, Any],
    *,
    parent_job_id: str,
    child_key: str,
    api_url: str,
    use_runtime: bool,
) -> str:
    from child_job_utils import submit_child_job
    if use_runtime:
        return str(submit_child_job(
            payload,
            parent_job_id=parent_job_id,
            stage=CHILD_STAGE,
            child_key=child_key,
            required=True,
        ))
    import requests
    resp = requests.post(f'{api_url}/api/jobs', json=payload, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    child_id = str(data.get('id') or data.get('job_id') or '').strip()
    if not child_id:
        raise RuntimeError(f'Child submission returned no job id: {data}')
    return child_id


def _run_local(args: argparse.Namespace) -> int:
    from child_job_utils import (
        component_runtime_enabled,
        fetch_children_status,
        seal_validated_child_files,
    )

    raw_settings = _decode_json_arg(args.settings_json, args.settings_base64, {}) or {}
    settings = normalize_settings(raw_settings)
    api_url = (args.api_url or os.environ.get('API_BASE_URL') or DEFAULT_API_URL).rstrip('/')
    parent_job_id = str(args.parent_job_id)
    parent_workflow_id = str(args.parent_workflow_id)
    use_runtime = component_runtime_enabled()
    if use_runtime:
        from lib.component_adapter import runtime_from_environment
        runtime = runtime_from_environment()
        assert runtime is not None
        inputs_root = (
            runtime.artifact_root / 'frustratometer' / 'child_inputs'
            / hashlib.sha256(parent_job_id.encode('utf-8')).hexdigest()
        )
    else:
        runtime = None
        parent_out_dir = Path(args.parent_out_dir).resolve()
        inputs_root = parent_out_dir / 'frustratometer_inputs'
    inputs_root.mkdir(parents=True, exist_ok=True)

    staged_entries: list[tuple[dict[str, Any], Path]] = []
    for raw_dir in sorted(args.candidate_dirs or []):
        cdir = Path(raw_dir)
        meta_file = cdir / 'candidate_meta.json'
        if not meta_file.is_file():
            continue
        meta = json.loads(meta_file.read_text(encoding='utf-8'))
        struct_candidates = [
            p for p in sorted(cdir.iterdir())
            if p.is_file() and p.suffix.lower() in {'.pdb', '.cif', '.mmcif', '.ent'}
        ]
        if not struct_candidates:
            raise RuntimeError(f'No structure file found in staged candidate dir: {cdir}')
        staged_entries.append((meta, struct_candidates[0]))

    staged_entries.sort(key=lambda item: str(item[0].get('candidate_id') or ''))
    if not staged_entries:
        raise RuntimeError('No candidate structures provided for PyTorch Frustratometer fanout')

    submitted: list[dict[str, Any]] = []
    for idx, (meta, src_struct) in enumerate(staged_entries, 1):
        candidate_id = _safe_token(str(meta.get('candidate_id') or f'candidate_{idx:03d}'), f'candidate_{idx:03d}')
        dest_dir = inputs_root / candidate_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_struct = dest_dir / src_struct.name
        shutil.copy2(src_struct, dest_struct)
        src_sha = _sha256_file(dest_struct)
        job_name = f'PyTorch Frustratometer ({candidate_id})'
        child_params: dict[str, Any] = {
            'target_pdb': str(dest_struct),
            **settings,
            'source_kind': 'workflow_candidate',
            'source_job_id': parent_job_id,
            'source_metadata': {
                **meta,
                'candidate_id': candidate_id,
                'parent_workflow_id': parent_workflow_id,
                'source_sha256': src_sha,
            },
        }
        payload = {
            'name': job_name,
            'model_id': MODEL_ID,
            'mode': 'analyze',
            'params': child_params,
            'parent_job_id': parent_job_id,
            'child_stage': CHILD_STAGE,
        }
        child_job_id = _submit_local_child(
            payload,
            parent_job_id=parent_job_id,
            child_key=candidate_id,
            api_url=api_url,
            use_runtime=use_runtime,
        )
        submitted.append({
            'candidate_id': candidate_id,
            'child_job_id': child_job_id,
            'job_name': job_name,
            'source_path': str(dest_struct),
            'source_filename': dest_struct.name,
            'source_sha256': src_sha,
            'meta': meta,
        })

    if use_runtime and runtime is not None:
        runtime.register_group(f'{parent_job_id}:{CHILD_STAGE}', [item['child_job_id'] for item in submitted])

    expected_ids = {item['child_job_id'] for item in submitted}
    terminal_states = {'completed', 'execution_finished', 'failed', 'cancelled'} if use_runtime else {'completed', 'failed', 'cancelled'}
    child_by_id: dict[str, dict[str, Any]] = {}
    while True:
        status_doc = fetch_children_status(parent_job_id, CHILD_STAGE, api_url=api_url)
        rows = status_doc.get('children') or []
        for row in rows:
            cid = str(row.get('id') or row.get('job_id') or '')
            if cid in expected_ids:
                child_by_id[cid] = row
        if len(child_by_id) == len(expected_ids) and all(
            str(child_by_id[cid].get('status') or '').lower() in terminal_states
            for cid in expected_ids
        ):
            break
        time.sleep(POLL_SECONDS)

    failed: list[str] = []
    candidate_records: list[dict[str, Any]] = []
    for item in submitted:
        row = child_by_id.get(item['child_job_id'], {})
        status = str(row.get('status') or 'unknown').lower()
        output_dir_raw = row.get('output_dir')
        if use_runtime and status == 'execution_finished' and output_dir_raw:
            receipt_path = Path(output_dir_raw) / DIRECTORY / 'run_receipt.json'
            if receipt_path.is_file():
                seal_validated_child_files(
                    item['child_job_id'],
                    output_dir=Path(output_dir_raw),
                    result={'status': 'completed', 'candidate_id': item['candidate_id']},
                    files=[receipt_path],
                    role='frustration_analysis',
                )
                status = 'completed'
            else:
                status = 'failed'
        if status != 'completed':
            failed.append(f"{item['candidate_id']} ({item['child_job_id']}): {status} {row.get('error_message') or ''}".strip())
        candidate_records.append({
            **item,
            'status': status,
            'execution_mode': 'local',
            'output_dir': output_dir_raw,
            'error_message': row.get('error_message'),
        })

    receipt = {
        'schema_name': 'bms_frustratometer_parent_receipt',
        'schema_version': 1,
        'model_id': MODEL_ID,
        'parent_job_id': parent_job_id,
        'parent_workflow_id': parent_workflow_id,
        'execution_mode': 'local',
        'status': 'completed' if not failed else 'failed',
        'settings': settings,
        'candidate_count': len(candidate_records),
        'candidates': candidate_records,
    }
    Path(args.receipt_out).write_text(
        json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False) + chr(10),
        encoding='utf-8',
    )
    if failed:
        raise RuntimeError('PyTorch Frustratometer child jobs failed: ' + '; '.join(failed))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='PyTorch Frustratometer parent workflow fanout')
    parser.add_argument('--mode', required=True, choices=['local', 'prepare-remote', 'prepare-remote-batch', 'candidate-receipt', 'finalize-remote'])
    parser.add_argument('--parent-job-id', default='')
    parser.add_argument('--parent-workflow-id', default='')
    parser.add_argument('--parent-out-dir', default='')
    parser.add_argument('--api-url', default='')
    parser.add_argument('--settings-json', default=None)
    parser.add_argument('--settings-base64', default=None)
    parser.add_argument('--meta-json', default=None)
    parser.add_argument('--meta-base64', default=None)
    parser.add_argument('--input', default=None)
    parser.add_argument('--output-dir', default=None)
    parser.add_argument('--request-out', default=None)
    parser.add_argument('--work-out', default='batch_work')
    parser.add_argument('--receipt-out', default='frustratometer_parent_receipt.json')
    parser.add_argument('--candidate-dirs', nargs='*', default=[])
    parser.add_argument('--candidate-receipts', nargs='*', default=[])
    args = parser.parse_args(argv)
    if args.mode == 'prepare-remote':
        return _prepare_remote(args)
    if args.mode == 'prepare-remote-batch':
        return _prepare_remote_batch(args)
    if args.mode == 'candidate-receipt':
        return _candidate_receipt(args)
    if args.mode == 'finalize-remote':
        return _finalize_remote(args)
    return _run_local(args)


if __name__ == '__main__':
    raise SystemExit(main())
