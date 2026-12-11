#!/usr/bin/env python3
"""Report observed read-group models alongside the declared native override.

Header-only, non-gating provenance inspection: never hashes multi-GB BAMs or
streams alignment records through a container.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

MODEL = re.compile(r'(?:^|[\s;])basecall_model=([^\s;]+)')


def inspect_records(lines: Iterable[str], expected_model: str) -> dict[str, Any]:
    groups: dict[str, str | None] = {}
    used: set[str] = set()
    observed: set[str] = set()
    count = 0
    unknown = 0
    for line in lines:
        fields = line.rstrip('\r\n').split('\t')
        if line.startswith('@RG\t'):
            tags = {field[:2]: field[3:] for field in fields[1:] if len(field) > 3 and field[2] == ':'}
            identity = tags.get('ID', '')
            if not identity or identity in groups:
                raise ValueError('CLONE_INPUT_READ_GROUP_INVALID')
            models = MODEL.findall(tags.get('DS', ''))
            groups[identity] = models[0] if len(models) == 1 else None
        elif line.startswith('@'):
            continue
        elif line.strip():
            if len(fields) < 11:
                raise ValueError('CLONE_INPUT_SAM_INVALID')
            flag = int(fields[1])
            if flag & (0x100 | 0x800):
                continue
            count += 1
            ids = [field[5:] for field in fields[11:] if field.startswith('RG:Z:')]
            if len(ids) != 1 or ids[0] not in groups or groups[ids[0]] is None:
                unknown += 1
                continue
            observed.add(groups[ids[0]])
            used.add(ids[0])
    return {
        'status': 'valid',
        'expected_model': expected_model,
        'declared_model': expected_model,
        'observed_models': sorted(observed),
        'unknown_primary_reads': unknown,
        'model_conflict': bool(observed - {expected_model}),
        'primary_reads_checked': count,
        'read_groups': sorted(used),
        'evidence_basis': 'observed_read_groups' if observed else 'unknown',
        'instrument_authenticity_verified': False,
    }


def inspect_header_lines(lines: Iterable[str], expected_model: str) -> dict[str, Any]:
    """Non-gating header-only @RG inspection (never refuses on @RG ID quirks)."""
    groups: dict[str, str | None] = {}
    observed: set[str] = set()
    warnings: list[str] = []
    for line in lines:
        if not line.startswith('@RG\t'):
            continue
        fields = line.rstrip('\r\n').split('\t')
        tags = {field[:2]: field[3:] for field in fields[1:] if len(field) > 3 and field[2] == ':'}
        identity = tags.get('ID', '').strip()
        if not identity:
            warnings.append('blank_rg_id_ignored')
        elif identity in groups:
            warnings.append(f'duplicate_rg_id:{identity}')
        models = MODEL.findall(tags.get('DS', ''))
        model_val = models[0] if len(models) == 1 else None
        if identity:
            groups[identity] = model_val
        if model_val:
            observed.add(model_val)
    return {
        'status': 'valid',
        'expected_model': expected_model,
        'declared_model': expected_model,
        'observed_models': sorted(observed),
        'unknown_primary_reads': 0,
        'model_conflict': bool(observed - {expected_model}),
        'primary_reads_checked': 0,
        'read_groups': sorted(groups),
        'evidence_basis': 'header_read_groups' if observed else 'unknown',
        'header_only': True,
        'warnings': sorted(set(warnings)),
        'instrument_authenticity_verified': False,
    }


def _read_bam_header_lines(path: Path) -> list[str] | None:
    """Read SAM header text directly from BGZF BAM binary header in O(header_bytes)."""
    try:
        with gzip.open(path, 'rb') as gz:
            magic = gz.read(4)
            if magic != b'BAM' + bytes([1]):
                return None
            l_text_raw = gz.read(4)
            if len(l_text_raw) != 4:
                return None
            l_text = struct.unpack('<I', l_text_raw)[0]
            header_bytes = gz.read(l_text)
            return header_bytes.decode('utf-8', errors='replace').splitlines()
    except (OSError, EOFError, gzip.BadGzipFile):
        return None


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bam', type=Path, required=True)
    parser.add_argument('--expected-model', required=True)
    parser.add_argument('--samtools', default='samtools')
    parser.add_argument('--runtime-lock', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    result: dict[str, Any] = {
        'schema': 'biomodstack.clone_input_model.v1',
        'status': 'valid',
        'expected_model': args.expected_model,
        'declared_model': args.expected_model,
        'observed_models': [],
        'unknown_primary_reads': 0,
        'model_conflict': False,
        'primary_reads_checked': 0,
        'read_groups': [],
        'evidence_basis': 'unknown',
        'header_only': True,
        'warnings': [],
        'instrument_authenticity_verified': False,
    }
    try:
        resolved_bam = args.bam.resolve(strict=True)
        st = resolved_bam.stat()
        result['source_bam_bytes'] = st.st_size
        result['source_bam_mtime_ns'] = st.st_mtime_ns
        header_lines = _read_bam_header_lines(resolved_bam)
        if header_lines is None:
            samtools_bin = shutil.which(args.samtools)
            if samtools_bin:
                proc = subprocess.run(
                    [samtools_bin, 'view', '-H', str(resolved_bam)],
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=30,
                )
                if proc.returncode == 0:
                    header_lines = proc.stdout.splitlines()
                else:
                    result['warnings'] = [f'samtools_header_probe_rc:{proc.returncode}']
            else:
                result['warnings'] = ['header_not_bgzf_bam_and_samtools_unavailable']
        if header_lines is not None:
            result.update(inspect_header_lines(header_lines, args.expected_model))
    except OSError as exc:
        result.update(status='invalid', reason=str(exc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    if result['status'] != 'valid':
        print(result.get('reason', 'clone input model inspection failed'), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
