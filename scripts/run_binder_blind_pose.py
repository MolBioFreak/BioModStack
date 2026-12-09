#!/usr/bin/env python3
"""Selected-candidate, sequence-only complex cofold with ESMFold2.

The candidate structure is a sequence source only. Neither candidate coordinates,
interface-derived pockets nor templates enter the predictor. Target sequence comes
from the declared independent target structure, not the candidate complex.
"""
from __future__ import annotations

import argparse
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys

_SCRIPT_DIR = Path(__file__).resolve().parent
_LIB_DIR = _SCRIPT_DIR / "lib"
for _p in (str(_SCRIPT_DIR), str(_LIB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from run_esmfold2_inference import (  # noqa: E402
    DNA_3TO1,
    PROTEIN_3TO1,
    RNA_3TO1,
    normalize_component_sequence,
    parse_pdb_polymer_components,
)


_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_CIF_TAG_RE = re.compile(r"^_[A-Za-z0-9]")

# Common modified amino acids for stdlib-only parsing inside colabfold_cuda.sif
# when Biopython is not installed.
_EXTENDED_PROTEIN_3TO1 = {
    **PROTEIN_3TO1,
    "SEP": "S", "TPO": "T", "PTR": "Y", "CSO": "C", "CSD": "C", "CME": "C",
    "CSS": "C", "OCS": "C", "MLY": "K", "M3L": "K", "ALY": "K", "KCX": "K",
    "HYP": "P", "PCA": "E", "CGU": "E", "LLP": "K", "HIC": "H", "NEP": "H",
    "FME": "M", "MHO": "M", "SCY": "C", "YCM": "C", "SNC": "C", "TYS": "Y",
}


def _protein_letter(name: str) -> str | None:
    key = name.upper().strip()
    if key in PROTEIN_3TO1:
        return PROTEIN_3TO1[key]
    try:
        from Bio.Data.PDBData import protein_letters_3to1_extended
        found = protein_letters_3to1_extended.get(key)
        if found:
            return found
    except ImportError:
        pass
    return _EXTENDED_PROTEIN_3TO1.get(key)


def _tokenize_cif_line(line: str) -> list[str]:
    tokens: list[str] = []
    n = len(line)
    i = 0
    while i < n:
        while i < n and line[i] in " \t\r\n":
            i += 1
        if i >= n or line[i] == "#":
            break
        ch = line[i]
        if ch in ("'", '"'):
            quote = ch
            i += 1
            start = i
            while i < n:
                if line[i] == quote and (i + 1 == n or line[i + 1] in " \t\r\n"):
                    break
                i += 1
            tokens.append(line[start:i])
            if i < n and line[i] == quote:
                i += 1
        else:
            start = i
            while i < n and line[i] not in " \t\r\n":
                i += 1
            tokens.append(line[start:i])
    return tokens


def _parse_cif_atom_site_stdlib(text: str) -> dict[str, list[str]]:
    """Stdlib-only mmCIF `_atom_site.*` loop extractor matching MMCIF2Dict columns."""
    columns: list[str] = []
    rows_flat: list[str] = []
    in_loop = False
    collecting_atom_site_headers = False
    collecting_atom_site_rows = False
    in_semicolon_block = False

    for raw_line in text.splitlines():
        if in_semicolon_block:
            if raw_line.startswith(";"):
                in_semicolon_block = False
            continue
        if raw_line.startswith(";"):
            in_semicolon_block = True
            continue
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lower = stripped.lower()
        if lower == "loop_":
            if collecting_atom_site_rows:
                break
            in_loop = True
            collecting_atom_site_headers = False
            continue
        if lower.startswith(("data_", "save_", "stop_", "global_")):
            if collecting_atom_site_rows:
                break
            in_loop = False
            collecting_atom_site_headers = False
            continue
        if _CIF_TAG_RE.match(stripped):
            if collecting_atom_site_rows:
                break
            if in_loop:
                tag = stripped.split()[0]
                if tag.startswith("_atom_site."):
                    columns.append(tag)
                    collecting_atom_site_headers = True
                else:
                    collecting_atom_site_headers = False
            continue

        if collecting_atom_site_headers:
            collecting_atom_site_headers = False
            collecting_atom_site_rows = True
        if collecting_atom_site_rows:
            rows_flat.extend(_tokenize_cif_line(raw_line))

    if not columns or not rows_flat:
        return {}
    width = len(columns)
    if len(rows_flat) % width != 0:
        raise ValueError("CIF lacks an unambiguous atom_site sequence identity")
    result: dict[str, list[str]] = {col: [] for col in columns}
    for idx in range(0, len(rows_flat), width):
        for col_idx, col in enumerate(columns):
            result[col].append(rows_flat[idx + col_idx])
    return result


def _load_cif_dict(text: str) -> dict[str, list[str]]:
    try:
        from Bio.PDB.MMCIF2Dict import MMCIF2Dict
    except ImportError:
        return _parse_cif_atom_site_stdlib(text)
    return MMCIF2Dict(StringIO(text))


def _parse_pdb_protein_components_stdlib(
    path: Path,
    *,
    chain_ids: list[str],
    _author_residue_rows: dict | None = None,
) -> list[dict]:
    """Stdlib-only PDB protein extractor matching run_esmfold2_inference.parse_pdb_polymer_components."""
    selected = {str(token).strip() for token in chain_ids if str(token).strip()}
    chains: dict[str, list[tuple[str, str]]] = {}
    seen_residues: set[tuple[str, str, str]] = set()
    polymer_records: set[tuple[str, str, str]] = set()
    errors = "strict" if _author_residue_rows is not None else "replace"
    for line in path.read_text(encoding="utf-8", errors=errors).splitlines():
        if not (line.startswith("ATOM  ") or line.startswith("HETATM")):
            continue
        chain_id = (line[21:22].strip() or "_") if len(line) >= 22 else "_"
        if chain_id not in selected:
            continue
        residue_name = line[17:20].strip().upper() if len(line) >= 20 else ""
        if (
            _author_residue_rows is not None
            and chain_id in _author_residue_rows
            and _protein_letter(residue_name)
        ):
            _author_residue_rows[chain_id].setdefault(
                (line[22:27].strip(), residue_name),
                {
                    "chain_id": chain_id,
                    "residue_number": line[22:26],
                    "insertion_code": line[26:27].strip(),
                },
            )
        residue_id = (
            (line[22:27].strip() or str(len(chains.get(chain_id, [])) + 1))
            if len(line) >= 27
            else str(len(chains.get(chain_id, [])) + 1)
        )
        key = (chain_id, residue_id, residue_name)
        if (
            line.startswith("ATOM  ")
            or _protein_letter(residue_name)
            or residue_name in DNA_3TO1
            or residue_name in RNA_3TO1
        ):
            polymer_records.add(key)
        if key in seen_residues:
            continue
        seen_residues.add(key)
        chains.setdefault(chain_id, []).append((residue_id, residue_name))

    components: list[dict] = []
    standard = set(PROTEIN_3TO1) - {"MSE", "SEC", "PYL"}
    for chain_id in chains:
        residue_names = [
            name for resid, name in chains[chain_id] if (chain_id, resid, name) in polymer_records
        ]
        names = [name.upper().strip() for name in residue_names if name.strip()]
        protein_hits = sum(1 for name in names if _protein_letter(name))
        nucleotide_hits = sum(1 for name in names if name in DNA_3TO1 or name in RNA_3TO1)
        if not (protein_hits and protein_hits >= nucleotide_hits):
            continue
        sequence = "".join(_protein_letter(name) or "X" for name in residue_names)
        if not sequence:
            continue
        modifications = [
            {"position": i, "ccd": name}
            for i, name in enumerate(residue_names)
            if name not in standard
        ]
        components.append(
            {
                "type": "protein",
                "id": chain_id,
                "sequence": normalize_component_sequence(sequence, "protein"),
                "source": str(path),
                "modifications": modifications,
            }
        )
    if not components:
        raise ValueError(f"no selected polymer chains found in {path}: {sorted(selected)}")
    return components


def _source(path: Path, chain_ids: list[str], *, role: str,
            include_source_residues: bool = False) -> list[dict]:
    if not chain_ids or len(set(chain_ids)) != len(chain_ids) or any(not isinstance(x, str) or not x for x in chain_ids):
        raise ValueError(f"{role} chains must be distinct explicit chain IDs")
    if path.suffix.lower() in {'.cif', '.mmcif'}:
        cif = _load_cif_dict(path.read_text())
        def column(name):
            return cif.get('_atom_site.' + name, [])
        count = len(column('id'))
        fields = ('group_PDB', 'auth_asym_id', 'label_asym_id', 'auth_seq_id',
                  'label_seq_id', 'label_comp_id', 'pdbx_PDB_model_num')
        if not count or any(len(column(field)) != count for field in fields):
            raise ValueError('CIF lacks an unambiguous atom_site sequence identity')
        if len(set(column('pdbx_PDB_model_num'))) != 1:
            raise ValueError('Selected CIF has multiple structural models')
        residues = {chain: {} for chain in chain_ids}
        instances = {chain: set() for chain in chain_ids}
        for i in range(count):
            if column('group_PDB')[i] != 'ATOM' and column('label_seq_id')[i] in {'.', '?'}:
                continue
            chain = column('auth_asym_id')[i]
            if chain not in residues:
                continue
            position = (column('label_asym_id')[i], column('label_seq_id')[i])
            instances[chain].add(position[0])
            if position[1] in {'.', '?'}:
                raise ValueError('Selected CIF has no polymer residue identity')
            name = column('label_comp_id')[i].upper()
            previous = residues[chain].setdefault(position, name)
            if previous != name:
                raise ValueError('Selected CIF residue identity conflicts')
        components = []
        for chain in chain_ids:
            names = list(residues[chain].values())
            if len(instances[chain]) != 1 or instances[chain] & {'.', '?'}:
                raise ValueError(f'{role} auth chain {chain} is not one CIF chain instance')
            if not names or any(not _protein_letter(name) for name in names):
                raise ValueError(f'{role} chain {chain} is not an identified protein')
            components.append({'id': chain, 'type': 'protein',
                               'sequence': ''.join(_protein_letter(name) for name in names),
                               'modifications': [{'position': i, 'ccd': name} for i, name in enumerate(names)
                                   if name not in set(PROTEIN_3TO1) - {'MSE', 'SEC', 'PYL'}]})
    elif path.suffix.lower() == '.pdb':
        rows = {chain: {} for chain in chain_ids} if include_source_residues else None
        try:
            components = parse_pdb_polymer_components(path, chain_ids=chain_ids, include_dna_rna=False,
                                                      _author_residue_rows=rows)
        except ImportError:
            rows = {chain: {} for chain in chain_ids} if include_source_residues else None
            components = _parse_pdb_protein_components_stdlib(path, chain_ids=chain_ids,
                                                              _author_residue_rows=rows)
    else:
        raise ValueError(f'{role} source must be PDB or native CIF')
    by_id = {component['id']: component for component in components if component['type'] == 'protein'}
    if set(by_id) != set(chain_ids):
        raise ValueError(f"{role} protein chains disagree: requested {chain_ids}, observed {sorted(by_id)}")
    if include_source_residues:
        # Project author identity from the already parsed document, retaining the
        # comparison caller's order, deduplication and unmatched-length behavior.
        if path.suffix.lower() in {'.cif', '.mmcif'}:
            rows = {chain: {} for chain in chain_ids}
            columns = {name: cif.get('_atom_site.' + name, [''] * count) for name in (
                'auth_asym_id', 'group_PDB', 'label_asym_id', 'label_seq_id',
                'pdbx_PDB_ins_code', 'auth_seq_id')}
            for i in range(count):
                chain = columns['auth_asym_id'][i]
                if chain not in rows or columns['group_PDB'][i] != 'ATOM':
                    continue
                key = (columns['label_asym_id'][i], columns['label_seq_id'][i])
                insertion = columns['pdbx_PDB_ins_code'][i]
                rows[chain].setdefault(key, {'chain_id': chain,
                    'residue_number': int(columns['auth_seq_id'][i]),
                    'insertion_code': '' if insertion in {'.', '?'} else insertion})
        else:
            for chain_rows in rows.values():
                for row in chain_rows.values():
                    row['residue_number'] = int(row['residue_number'])
        for component in components:
            residues = list(rows[component['id']].values())
            component['source_residues'] = residues if len(residues) == len(component['sequence']) else None
    return [by_id[chain] for chain in chain_ids]


def compile_selected_inputs(manifest: dict, staged_dir: Path, target_pdb: Path) -> list[dict]:
    """Compile exact selected identities into sequence-only native SPI components."""
    if set(manifest) != {'schema_version', 'target_chains', 'candidates'} or manifest['schema_version'] != 1:
        raise ValueError('Expected blind pose selection manifest v1')
    rows = manifest['candidates']
    if not isinstance(rows, list) or not rows:
        raise ValueError('Select at least one candidate')
    target_chains = manifest['target_chains']
    if not isinstance(target_chains, list):
        raise ValueError('target_chains must be a list')
    target = _source(target_pdb, target_chains, role='target')
    seen = set()
    compiled = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'candidate_key', 'source_pdb', 'binder_chains'}:
            raise ValueError('Candidate needs candidate_key, source_pdb, binder_chains')
        key, name, chains = row['candidate_key'], row['source_pdb'], row['binder_chains']
        if not isinstance(key, str) or not _KEY.fullmatch(key) or key in seen:
            raise ValueError('Invalid or duplicate candidate key')
        if not isinstance(name, str) or Path(name).suffix.lower() not in {'.pdb', '.cif', '.mmcif'} or Path(name).name != name:
            raise ValueError('source_pdb must be a staged structure basename')
        path = staged_dir / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f'Missing staged candidate: {name}')
        if not isinstance(chains, list):
            raise ValueError('binder_chains must be a list')
        binder = _source(path, chains, role='binder')
        if set(chains) & set(target_chains):
            raise ValueError('Binder and target chain IDs overlap in native complex')
        seen.add(key)
        components = [
            {'type': 'protein', 'id': c['id'], 'sequence': c['sequence'], 'source': role,
             **({'modifications': c.get('modifications', [])} if role == 'target_sequence_from_declared_target' else {})}
            for role, group in [('binder_sequence_from_candidate', binder), ('target_sequence_from_declared_target', target)]
            for c in group
        ]
        compiled.append({
            'candidate_key': key,
            'source_pdb': name,
            'source_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'target_sha256': hashlib.sha256(target_pdb.read_bytes()).hexdigest(),
            'binder_chains': chains,
            'target_chains': target_chains,
            'components': components,
            'conditioning': 'sequence_only_complex_cofold_no_templates_no_interface_restraints',
        })
    return compiled


def _run_colabfold_cuda_batch(
    requests: list[dict],
    *,
    num_diffusion_samples: int,
    cf_weights_dir: Path | str,
    cf_ccd: Path | str | None,
    ef2_featurise_bin: str | None,
    cf_ef2_bin: str | None,
    gpu_count: int,
) -> None:
    eff_gpus = int(gpu_count)
    if eff_gpus < 1:
        raise ValueError(f"gpu_count must be >= 1, got {eff_gpus}")
    featurise_bin = ef2_featurise_bin or os.environ.get("BMS_CF_EF2_FEATURISE_BIN") or "ef2-featurise"
    fold_bin = cf_ef2_bin or os.environ.get("BMS_CF_EF2_BIN") or "cf-ef2"
    total_folds = len(requests) * int(num_diffusion_samples)

    if eff_gpus == 1 and total_folds >= 2:
        from cf_serve_batch import SCHEMA_MANIFEST, run_batch_manifest

        serve_manifest = {
            "schema_name": SCHEMA_MANIFEST,
            "schema_version": 1,
            "family": "ef2",
            "gpus": 1,
            "requests": requests,
            "weights_dir": str(Path(cf_weights_dir)),
            "output_format": "cif",
            "ef2_featurise_bin": featurise_bin,
            "cf_ef2_bin": fold_bin,
        }
        if cf_ccd is not None and str(cf_ccd).strip():
            serve_manifest["ccd"] = str(Path(cf_ccd))
        run_batch_manifest(serve_manifest, fail_fast=True)
        return

    import run_cf_esmfold2_adapter as cf_ef2

    weights_dir = cf_ef2.resolve_weights_dir(str(cf_weights_dir))
    ccd = cf_ef2.resolve_ccd_path(str(cf_ccd) if cf_ccd is not None and str(cf_ccd).strip() else None)
    for req in requests:
        item_args, expected_hashes = cf_ef2.parse_and_validate_ef2_invocation(
            req["argv"],
            receipt_path=req.get("receipt"),
        )
        fold_bundle, esmc_bundle, resolved_model_id = cf_ef2.resolve_ef2_bundles(
            weights_dir,
            model_variant=item_args.model_variant,
            model_id_or_path=item_args.model_id_or_path,
        )
        cf_ef2.run_ef2_single_item(
            item_args,
            expected_hashes=expected_hashes,
            fold_bundle=fold_bundle,
            esmc_bundle=esmc_bundle,
            model_id_or_path=resolved_model_id,
            ccd=ccd,
            ef2_featurise_bin=featurise_bin,
            cf_ef2_bin=fold_bin,
            gpu_count=eff_gpus,
            output_format="cif",
        )


def run(manifest_path: Path, staged_dir: Path, target_pdb: Path, output_dir: Path, *,
        model_variant: str, model_id_or_path: str, num_loops: int, num_sampling_steps: int,
        num_diffusion_samples: int, seed: int | None, device: str,
        runner: Path, use_colabfold_cuda: bool = False,
        cf_weights_dir: Path | str = Path('/cf_weights'),
        cf_ccd: Path | str | None = None,
        ef2_featurise_bin: str | None = None,
        cf_ef2_bin: str | None = None,
        gpu_count: int = 1) -> dict:
    compiled = compile_selected_inputs(json.loads(manifest_path.read_text()), staged_dir, target_pdb)
    output_dir.mkdir(parents=True, exist_ok=True)
    records = []
    requests = []
    for item in compiled:
        key = item['candidate_key']
        sample_dir = output_dir / key
        sample_dir.mkdir(exist_ok=False)
        component_file = sample_dir / 'components.json'
        component_file.write_text(json.dumps(item['components'], indent=2) + '\n')
        command = [sys.executable, str(runner), '--complex-components-file', str(component_file),
                   '--sequence-name', key, '--output-dir', str(sample_dir),
                   '--model-variant', model_variant, '--num-loops', str(num_loops),
                   '--num-sampling-steps', str(num_sampling_steps),
                   '--num-diffusion-samples', str(num_diffusion_samples),
                   '--device', device, '--local-files-only', 'true']
        if model_id_or_path:
            command += ['--model-id-or-path', model_id_or_path]
        if seed is not None:
            command += ['--seed', str(seed)]
        requests.append({'argv': command[2:]})
    if use_colabfold_cuda:
        _run_colabfold_cuda_batch(
            requests,
            num_diffusion_samples=num_diffusion_samples,
            cf_weights_dir=cf_weights_dir,
            cf_ccd=cf_ccd,
            ef2_featurise_bin=ef2_featurise_bin,
            cf_ef2_bin=cf_ef2_bin,
            gpu_count=gpu_count,
        )
    else:
        batch_request = output_dir / 'native_batch_requests.json'
        batch_request.write_text(json.dumps(requests, indent=2))
        subprocess.run([sys.executable, str(runner.with_name('run_esmfold2_batch.py')),
                        '--request-file', str(batch_request)], check=True)
    for item in compiled:
        key = item['candidate_key']
        sample_dir = output_dir / key
        native = json.loads((sample_dir / 'manifest.json').read_text())
        samples = native.get('samples')
        if (native.get('workflow') != 'esmfold2' or native.get('sequence_name') != key
                or not isinstance(samples, list) or len(samples) != num_diffusion_samples
                or native.get('sample_count') != len(samples)):
            raise ValueError(f'Native sample roster disagrees for {key}')
        seen_samples = set()
        for sample in samples:
            sample_id = sample.get('sample_id')
            if (not isinstance(sample_id, str) or not sample_id.startswith(key + '_')
                    or not sample_id[len(key) + 1:].isdigit() or sample_id in seen_samples):
                raise ValueError(f'Native sample identity disagrees for {key}')
            seen_samples.add(sample_id)
            cif, metrics = sample.get('cif'), sample.get('metrics')
            if (cif != sample_id + '.cif' or metrics != sample_id + '.metrics.json'
                    or not (sample_dir / cif).is_file() or not (sample_dir / metrics).is_file()):
                raise ValueError(f'Native sample artifacts disagree for {sample_id}')
            native_metrics = json.loads((sample_dir / metrics).read_text())
            if native_metrics.get('sample_id') != sample_id or native_metrics.get('cif') != cif:
                raise ValueError(f'Native metrics disagree for {sample_id}')
            records.append({**{k: item[k] for k in ('candidate_key', 'source_pdb', 'source_sha256',
                                                    'target_sha256', 'binder_chains', 'target_chains',
                                                    'conditioning')},
                            'sample_id': sample_id, 'cif': f'{key}/{cif}', 'metrics': f'{key}/{metrics}',
                            'raw_metrics': native_metrics, 'classification': 'unclassified'})
    receipt = {'schema_version': 1, 'assessment': 'blind_pose_sequence_only_complex_cofold',
               'predictor': 'esmfold2', 'target_pdb': target_pdb.name,
               'requested_settings': {'model_variant': model_variant, 'model_id_or_path': model_id_or_path,
                                      'num_loops': num_loops, 'num_sampling_steps': num_sampling_steps,
                                      'num_diffusion_samples': num_diffusion_samples, 'seed': seed},
               'records': records}
    (output_dir / 'blind_pose_receipt.json').write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n')
    return receipt


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--selection-manifest', required=True, type=Path)
    parser.add_argument('--candidate-dir', required=True, type=Path)
    parser.add_argument('--target-pdb', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--model-variant', required=True)
    parser.add_argument('--model-id-or-path', default='')
    parser.add_argument('--num-loops', type=int, required=True)
    parser.add_argument('--num-sampling-steps', type=int, required=True)
    parser.add_argument('--num-diffusion-samples', type=int, required=True)
    parser.add_argument('--seed', type=int)
    parser.add_argument('--device', choices=('cpu', 'cuda'), default='cuda')
    parser.add_argument('--use-colabfold-cuda', action='store_true', default=False)
    parser.add_argument('--cf-weights-dir', type=Path, default=Path('/cf_weights'))
    parser.add_argument('--cf-ccd', type=Path, default=None)
    parser.add_argument('--ef2-featurise-bin', default=None)
    parser.add_argument('--cf-ef2-bin', default=None)
    parser.add_argument('--gpu-count', type=int, default=1)
    args = parser.parse_args(argv)
    run(args.selection_manifest, args.candidate_dir, args.target_pdb, args.output_dir,
        model_variant=args.model_variant, model_id_or_path=args.model_id_or_path,
        num_loops=args.num_loops, num_sampling_steps=args.num_sampling_steps,
        num_diffusion_samples=args.num_diffusion_samples, seed=args.seed, device=args.device,
        runner=Path(__file__).with_name('run_esmfold2_inference.py'),
        use_colabfold_cuda=args.use_colabfold_cuda,
        cf_weights_dir=args.cf_weights_dir,
        cf_ccd=args.cf_ccd,
        ef2_featurise_bin=args.ef2_featurise_bin,
        cf_ef2_bin=args.cf_ef2_bin,
        gpu_count=args.gpu_count)


if __name__ == '__main__':
    main()
