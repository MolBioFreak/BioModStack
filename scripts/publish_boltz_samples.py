#!/usr/bin/env python3
"""Publish every native Boltz sample with exact input-record correspondence.

model_N is the native confidence-ranked output index, not the RNG draw index.
Confidence numbers are not changed. Original native files remain intact.
Supports both PyTorch Boltz-2 outputs and untouched colabfold-cuda
(`colabfold_cuda_boltz2_v1`) cf-af3 outputs without fabricating PDE/affinity.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import sys

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from lib.boltz_native_identity import (
    COLABFOLD_CUDA_BOLTZ2_DIALECT,
    COLABFOLD_CUDA_BOLTZ2_REVISION,
    COLABFOLD_CUDA_BOLTZ2_UNAVAILABLE_SCALARS,
    map_cf_boltz2_summary_scalars,
)


def _cf_chain_map_from_confidences(confidences_path: Path, summary: dict) -> list[dict]:
    unique_chains: list[str] = []
    if confidences_path.is_file():
        conf = json.loads(confidences_path.read_text(encoding='utf-8'))
        for cid in conf.get('token_chain_ids') or []:
            if cid not in unique_chains:
                unique_chains.append(cid)
    if not unique_chains:
        for cid in summary.get('chain_ids') or []:
            if cid not in unique_chains:
                unique_chains.append(cid)
    if not unique_chains:
        count = len(summary.get('chain_ptm') or [])
        unique_chains = [str(i) for i in range(count)]
    return [
        {
            'native_asym_id': i,
            'source_chain_index': i,
            'output_asym_id': i,
            'chain_id': cid,
            'native_entity_id': i,
            'native_sym_id': 0,
        }
        for i, cid in enumerate(unique_chains)
    ]


def publish_samples(native_root, output, inputs):
    native_root, output, inputs = map(Path, (native_root, output, inputs))
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    # The input YAML roster owns source identity, never substring matching.
    for config in sorted(inputs.glob('*.yaml')):
        source = config.stem
        directory = native_root / source
        if not directory.is_dir():
            continue
        pattern = re.compile(re.escape(source) + r'_model_(\d+)\.(pdb|cif)')
        candidates = sorted(
            p for p in directory.iterdir()
            if p.is_file() and pattern.fullmatch(p.name)
        )
        for structure in candidates:
            match = pattern.fullmatch(structure.name)
            if not match:
                continue
            index = int(match[1])
            ext = match[2]
            stem = f'{source}_model_{index}_boltzpred'
            identity = {'source_id': source, 'native_model_index': index,
                        'native_structure': structure.name, 'input_yaml': config.name}
            shutil.copyfile(structure, output / f'{stem}.{ext}')

            # PyTorch native Boltz-2 path (preserved verbatim when present)
            confidence = directory / f'confidence_{source}_model_{index}.json'
            pae = directory / f'pae_{source}_model_{index}.npz'
            cf_summary = directory / f'{source}_model_{index}_summary_confidences.json'
            cf_confidences = directory / f'{source}_model_{index}_confidences.json'

            if confidence.is_file() or not cf_summary.is_file():
                if confidence.is_file():
                    values = json.loads(confidence.read_text())
                    values['bms_native_source'] = identity
                    (output / f'{stem}.json').write_text(json.dumps(values, indent=2) + '\n')
                if pae.is_file():
                    shutil.copyfile(pae, output / f'{stem}.pae.npz')
                rows.append({**identity, 'published_stem': stem,
                             'confidence_present': confidence.is_file(), 'pae_present': pae.is_file()})
            else:
                # colabfold_cuda_boltz2_v1 path: bind directly to untouched cf-af3 files
                summary_raw = json.loads(cf_summary.read_text(encoding='utf-8'))
                chain_map = _cf_chain_map_from_confidences(cf_confidences, summary_raw)
                mapped = map_cf_boltz2_summary_scalars(summary_raw, chain_map)
                published_summary = {
                    **summary_raw,
                    **mapped,
                    'dialect': COLABFOLD_CUDA_BOLTZ2_DIALECT,
                    'provider_revision': COLABFOLD_CUDA_BOLTZ2_REVISION,
                    'unavailable_metrics': list(COLABFOLD_CUDA_BOLTZ2_UNAVAILABLE_SCALARS),
                    'bms_native_source': identity,
                }
                if cf_confidences.is_file():
                    conf_dst_name = f'{stem}_confidences.json'
                    shutil.copyfile(cf_confidences, output / conf_dst_name)
                    published_summary['aligned_error_artifact'] = conf_dst_name
                    published_summary['aligned_error_format'] = 'confidence_json'
                    published_summary['aligned_error_key'] = 'pae'
                (output / f'{stem}.json').write_text(json.dumps(published_summary, indent=2) + '\n', encoding='utf-8')
                rows.append({
                    **identity,
                    'published_stem': stem,
                    'dialect': COLABFOLD_CUDA_BOLTZ2_DIALECT,
                    'confidence_present': True,
                    'pae_present': cf_confidences.is_file(),
                })
        for affinity in directory.glob('affinity_*.json'):
            shutil.copyfile(affinity, output / affinity.name)
    (output / 'boltz_samples.manifest').write_text(json.dumps({'schema': 'bms.boltz-samples.v1', 'samples': rows}, indent=2) + '\n')
    return rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--native-root', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--inputs', required=True)
    args = parser.parse_args()
    print(json.dumps(publish_samples(args.native_root, args.output, args.inputs), indent=2))
