"""P1 retained counterexamples through real converters, CLIs and publication."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from lib.filtering.evidence import csv_metadata, native_metadata
from filter_boltzgen import run_strict_filter
from test_boltzgen_native_scalars import observed_source

PDB = 'ATOM      1  CA  ALA A   1       1.000   2.000   3.000  1.00 80.00           C\nEND\n'


def test_duplicate_csv_rejected_before_any_conversion(tmp_path):
    source = tmp_path / 'metrics.csv'
    source.write_text('id,design_ptm,affinity_probability_binary1,filter_rmsd\na,.1,.1,5\na,.9,.9,0\n')
    with pytest.raises(ValueError, match='duplicate'):
        csv_metadata(source, tmp_path, {'a'})
    assert not list(tmp_path.glob('confidence_*.json'))
    assert not list(tmp_path.glob('native_*.csv'))


@pytest.mark.parametrize('value', [.1, None, True])
def test_affinity_alias_conflicts_not_overwritten(value):
    data = native_metadata({'affinity_probability': value, 'affinity_probability_binary1': .9}, 'a', b'fixture', 'csv')
    assert data['metric_evidence']['affinity_probability']['state'] == 'invalid'


@pytest.mark.parametrize('payload', ['{"ptm":0.9,"pTM":0.1}', '{"ptm":0.1,"ptm":0.9}'])
def test_prediction_alias_cli(tmp_path, payload):
    (tmp_path / 'a.pdb').write_text(PDB)
    (tmp_path / 'a.json').write_text(payload)
    result = subprocess.run([sys.executable, str(SCRIPTS / 'filter_structures.py'), 'prediction',
        '--input-dir', str(tmp_path), '--output-dir', str(tmp_path / 'out'), '--min-ptm', '.8',
        '--core-protein-scientific-contract', '1'], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    row = json.loads((tmp_path / 'filtered.jsonl').read_text())
    assert row['disposition'] == 'invalid_evidence'
    assert not list((tmp_path / 'out').glob('*.pdb'))


@pytest.mark.parametrize('dialect', ['csv', 'npz'])
@pytest.mark.parametrize('conflict', [False, True])
def test_converter_measurement_aliases(tmp_path, dialect, conflict):
    import run_boltzgen_wrapper as wrapper
    values = {'design_ptm': .9, 'affinity_probability_binary1': .9,
              'affinity_probability': .1 if conflict else .9, 'filter_rmsd': 0}
    if dialect == 'npz':
        np.savez(tmp_path / 'a.npz', **values)
        wrapper.extract_metrics_from_npz(tmp_path, tmp_path, core_protein_scientific_contract=1)
    else:
        source = tmp_path / 'metrics.csv'
        source.write_text('id,' + ','.join(values) + '\na,' + ','.join(str(v) for v in values.values()) + '\n')
        wrapper.create_metadata_json(source, tmp_path, core_protein_scientific_contract=1)
    data = json.loads((tmp_path / 'confidence_a.json').read_text())
    assert data['metric_evidence']['affinity_probability']['state'] == ('invalid' if conflict else 'ok')


def test_publication_rechecks_native_decisive_source(tmp_path):
    from services.boltzgen_candidate_publication import prepare
    filter_native(tmp_path)
    out = tmp_path / 'collected/boltzgen_filtered'
    report = json.loads((out / 'filter_summary.json').read_text())
    meta = out / 'confidence_a.json'
    payload = json.loads(meta.read_text())
    native = out / payload['native_scalar_source']['artifact']['path']
    with native.open('ab') as stream: stream.write(b'a,.1,.1,5\n')
    digest = hashlib.sha256(native.read_bytes()).hexdigest()
    payload['native_scalar_source']['artifact']['sha256'] = digest
    report['publication']['a']['native']['sha256'] = digest
    meta.write_text(json.dumps(payload))
    report['publication']['a']['metrics']['sha256'] = hashlib.sha256(meta.read_bytes()).hexdigest()
    (out / 'filter_summary.json').write_text(json.dumps(report))
    from services.core_protein_result_contract import CandidateIntegrityError
    with pytest.raises(CandidateIntegrityError, match='decisive native'):
        prepare(SimpleNamespace(provenance={}), tmp_path)


def filter_native(tmp_path, *, damage=None):
    identity, _ = observed_source(tmp_path)
    (tmp_path / 'a.pdb').write_text(PDB)
    source = tmp_path / 'metrics.csv'
    source.write_text('id,design_ptm,affinity_probability_binary1,filter_rmsd\na,.9,.9,0\n')
    csv_metadata(source, tmp_path, {'a'}, producer_identity=identity, filter_from_inverse_folded=True)
    meta = tmp_path / 'confidence_a.json'
    data = json.loads(meta.read_text())
    if damage == 'sidecar':
        data['design_ptm'] = .1  # Evidence block still claims .9.
    elif damage == 'duplicate':
        native = tmp_path / data['native_scalar_source']['artifact']['path']
        native.write_bytes(source.read_bytes() + b'a,.1,.1,5\n')
        data['native_scalar_source']['artifact']['sha256'] = hashlib.sha256(native.read_bytes()).hexdigest()
    meta.write_text(json.dumps(data))
    out = tmp_path / 'collected/boltzgen_filtered'; out.mkdir(parents=True)
    run_strict_filter(SimpleNamespace(pdbs=[str(tmp_path / 'a.pdb')], jsons=[str(meta)], out_dir=str(out),
        filter_biased='false', metrics_override=None, additional_filters=None, size_buckets=None,
        boltzgen_min_plddt=None, boltzgen_min_conf_score=.8, boltzgen_max_rmsd=1, budget=1, alpha=0))
    return json.loads((out / 'filter_summary.json').read_text())


@pytest.mark.parametrize('damage', ['sidecar', 'duplicate'])
def test_decisive_native_evidence_revalidated_before_selection(tmp_path, damage):
    report = filter_native(tmp_path, damage=damage)
    assert report['dispositions'][0]['disposition'] == 'invalid_evidence'
    assert report['final_count'] == 0
