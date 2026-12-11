#!/usr/bin/env python3
'''Regenerate or verify RFC 8785 hashes for NGS/MolBio contract registries.'''
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

try:
    import rfc8785
except ImportError as exc:
    raise SystemExit(
        'rfc8785 is required (run with the platform/api virtualenv python)'
    ) from exc


def _raw_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_sha256(doc: dict[str, Any], *, drop_key: str = 'content_sha256') -> str:
    preimage = {k: v for k, v in doc.items() if k != drop_key}
    return _raw_sha256(rfc8785.dumps(preimage))


def _schema_canonical_bytes(schema: dict[str, Any]) -> bytes:
    if '$id' in schema:
        return rfc8785.dumps(schema)
    return json.dumps(
        schema,
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=True,
    ).encode('utf-8')


def _format_json(doc: dict[str, Any]) -> bytes:
    return (json.dumps(doc, indent=2, sort_keys=True) + chr(10)).encode('utf-8')


def _check_or_regen(
    repo_root: Path,
    *,
    check_only: bool,
    prune_missing: bool,
) -> list[str]:
    cfg_root = repo_root / 'platform' / 'api' / 'config' / 'ngs_molbio'
    reg_path = cfg_root / 'schema_registry_v2.json'
    cap_path = cfg_root / 'capability_inventory_v2.json'
    errors: list[str] = []

    # 1. schema_registry_v2.json
    reg_raw_before = reg_path.read_bytes()
    reg = json.loads(reg_raw_before.decode('utf-8'))
    entries = reg.get('entries', [])
    kept_entries: list[dict[str, Any]] = []
    entries_by_id: dict[str, dict[str, Any]] = {}

    for entry in entries:
        rel_path = entry['path']
        schema_id = entry['schema_id']
        schema_file = repo_root / rel_path
        if not schema_file.is_file():
            if prune_missing:
                continue
            errors.append(f'missing schema file: {rel_path} ({schema_id})')
            continue
        raw = schema_file.read_bytes()
        doc = json.loads(raw.decode('utf-8'))
        declared_id = doc.get('$id', doc.get('schema'))
        if declared_id != schema_id:
            errors.append(
                f'schema ID mismatch for {rel_path}: registry={schema_id} file={declared_id}'
            )
        want_raw = _raw_sha256(raw)
        want_canon = _raw_sha256(_schema_canonical_bytes(doc))
        if entry.get('schema_sha256') != want_raw:
            errors.append(
                f'schema_sha256 drift for {schema_id}: got {entry.get("schema_sha256")} want {want_raw}'
            )
            entry['schema_sha256'] = want_raw
        if entry.get('schema_canonical_sha256') != want_canon:
            errors.append(
                f'schema_canonical_sha256 drift for {schema_id}: got {entry.get("schema_canonical_sha256")} want {want_canon}'
            )
            entry['schema_canonical_sha256'] = want_canon
        kept_entries.append(entry)
        entries_by_id[schema_id] = entry

    if prune_missing and len(kept_entries) != len(entries):
        reg['entries'] = kept_entries

    want_reg_content = _canonical_sha256(reg, drop_key='content_sha256')
    if reg.get('content_sha256') != want_reg_content:
        errors.append(
            f'schema_registry_v2 content_sha256 drift: got {reg.get("content_sha256")} want {want_reg_content}'
        )
        reg['content_sha256'] = want_reg_content

    if not check_only:
        reg_raw_after = _format_json(reg)
        reg_path.write_bytes(reg_raw_after)
    else:
        reg_raw_after = reg_raw_before

    # 2. capability_inventory_v2.json
    cap = json.loads(cap_path.read_text(encoding='utf-8'))
    for record in cap.get('capabilities', []):
        cid = record['capability_id']
        psid = record['parameter_schema_id']
        schema_entry = entries_by_id.get(psid)
        if schema_entry is None:
            errors.append(f'capability {cid} references unregistered schema {psid}')
        else:
            want_psha = schema_entry['schema_sha256']
            if record.get('parameter_schema_sha256') != want_psha:
                errors.append(
                    f'parameter_schema_sha256 drift for {cid}: got {record.get("parameter_schema_sha256")} want {want_psha}'
                )
                record['parameter_schema_sha256'] = want_psha
        want_inv = _canonical_sha256(record, drop_key='inventory_sha256')
        if record.get('inventory_sha256') != want_inv:
            errors.append(
                f'inventory_sha256 drift for {cid}: got {record.get("inventory_sha256")} want {want_inv}'
            )
            record['inventory_sha256'] = want_inv

    want_reg_raw_sha = _raw_sha256(reg_raw_after)
    if cap.get('schema_registry_sha256') != want_reg_raw_sha:
        errors.append(
            f'capability_inventory_v2 schema_registry_sha256 drift: got {cap.get("schema_registry_sha256")} want {want_reg_raw_sha}'
        )
        cap['schema_registry_sha256'] = want_reg_raw_sha

    want_cap_content = _canonical_sha256(cap, drop_key='content_sha256')
    if cap.get('content_sha256') != want_cap_content:
        errors.append(
            f'capability_inventory_v2 content_sha256 drift: got {cap.get("content_sha256")} want {want_cap_content}'
        )
        cap['content_sha256'] = want_cap_content

    if not check_only:
        cap_path.write_bytes(_format_json(cap))

    # 3. Active supporting registries (adapter_registry_v1, dataset_kind_registry_v1)
    for name in ('adapter_registry_v1.json', 'dataset_kind_registry_v1.json'):
        p = cfg_root / name
        if not p.is_file():
            continue
        doc = json.loads(p.read_text(encoding='utf-8'))
        want_c = _canonical_sha256(doc, drop_key='content_sha256')
        if doc.get('content_sha256') != want_c:
            errors.append(f'{name} content_sha256 drift: got {doc.get("content_sha256")} want {want_c}')
            doc['content_sha256'] = want_c
            if not check_only:
                p.write_bytes(_format_json(doc))

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Regenerate or verify RFC 8785 hashes for NGS/MolBio registries.'
    )
    parser.add_argument(
        '--repo-root',
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help='Repository root path (defaults to parent of scripts/).',
    )
    parser.add_argument(
        '--check',
        action='store_true',
        help='Verify all digests without writing files; exit non-zero on drift.',
    )
    parser.add_argument(
        '--prune-missing',
        action='store_true',
        help='Drop schema_registry_v2 entries whose schema files no longer exist.',
    )
    args = parser.parse_args(argv)
    errors = _check_or_regen(
        args.repo_root.resolve(),
        check_only=args.check,
        prune_missing=args.prune_missing,
    )
    if args.check:
        if errors:
            for err in errors:
                print(f'FAIL: {err}', file=sys.stderr)
            return 1
        print('OK: all NGS/MolBio registry and capability digests match.')
        return 0
    if errors:
        print(f'Updated {len(errors)} digest(s).')
    else:
        print('OK: all digests already up to date.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
