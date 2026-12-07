"""WF-10/WF-16/PUB-08 inert custody qualification; no native inference."""
from pathlib import Path
import gzip
import json
import os
import shutil
import subprocess
import sys

import pyarrow as pa
import pytest

from services.frustratometer import reader as frustra_reader
from services.scientific_artifacts import writer
from scripts.lib.local_msa import cache
from test_remote_close_confornets import (
    _resolve_java_17_plus,
    adapter,
    compiled as confor_compiled,
    package_fixture,
    staged,
    upstream_namespace,
)

ROOT = Path(__file__).resolve().parents[3]
JAR = Path(os.environ.get('BMS_TEST_NEXTFLOW_JAR', str(Path.home() / '.nextflow' / 'framework' / '25.10.1' / 'nextflow-25.10.1-one.jar')))


def test_cm_delivered_retainer_real_shared_manifest_receiver(tmp_path, monkeypatch, record_property):
    from test_frustratometer_backend import _stage_fixture_publication
    from scripts import postprocess_conformational_mapping_frustratometer as cm
    assert Path(cm.__file__).resolve() == ROOT / 'scripts/postprocess_conformational_mapping_frustratometer.py'
    native = _stage_fixture_publication(tmp_path / 'native', 'pdb')
    expected = frustra_reader.read_summary(native)
    staged_dir = tmp_path / 'staged'; staged_dir.symlink_to(native, target_is_directory=True)
    assert frustra_reader.read_summary(staged_dir.resolve(strict=True)) == expected
    retained = tmp_path / 'cm_retained'
    shutil.copytree(staged_dir, retained, copy_function=cm._retain_result_file)
    for src in native.rglob('*'):
        if src.is_file():
            assert src.samefile(retained / src.relative_to(native))
    shutil.rmtree(native); staged_dir.unlink()
    assert frustra_reader.read_summary(retained) == expected
    from services.frustratometer.jobs import read_frustratometer_result
    assert read_frustratometer_result(retained)['summary'] == expected
    bad = retained / '1UBQ.done' / 'FrustrationData' / '1UBQ.pdb_singleresidue'
    bad.unlink()
    with pytest.raises(ValueError, match='missing'):
        read_frustratometer_result(retained)
    receipt = retained / 'run_receipt.json'
    receipt.chmod(0o644); receipt.write_bytes(b'{corrupt')
    with pytest.raises((ValueError, frustra_reader.FrustratometerReadError)):
        frustra_reader.read_summary(retained)
    record_property('cm_tested_source', str(Path(cm.__file__).resolve()))
    record_property('shared_manifest_receiver_mocked', False)


@pytest.mark.parametrize('module,process', [('conformational_mapping_confornets', 'RunCanonicalConforNets')])
def test_existing_confornets_groovy_with_cached_jar(confor_compiled, tmp_path, monkeypatch, module, process):
    configured_jar = os.environ.get('BMS_TEST_NEXTFLOW_JAR', '').strip()
    jar = Path(configured_jar) if configured_jar else JAR
    if configured_jar:
        assert jar.is_file(), f'BMS_TEST_NEXTFLOW_JAR missing: {jar}'
    elif not jar.is_file():
        pytest.skip('offline Nextflow jar not installed; set BMS_TEST_NEXTFLOW_JAR')
    from test_remote_close_confornets import test_native_groovy_caller_uses_managed_source_and_service
    monkeypatch.setenv('BMS_TEST_NEXTFLOW_JAR', str(jar))
    monkeypatch.setenv('NXF_HOME', str(tmp_path / 'nxfhome'))
    test_native_groovy_caller_uses_managed_source_and_service(confor_compiled, tmp_path, module, process, monkeypatch)

def test_confornets_unchanged_assets_private_rewrites_and_reader_lifetime(tmp_path):
    request = staged(tmp_path)
    assets = tmp_path / 'assets'; bench = assets / request['benchmark']
    donor = bench / 'native_payload.json'; donor.write_text(json.dumps({'native': list(range(100))}))
    donor.chmod(0o444)
    old_query = bench / 'query.json'; old_query.write_text('{}'); original = old_query.read_bytes(); old_query.chmod(0o444)
    mutable = bench / 'mutable.txt'; mutable.write_text('legacy')
    batch = bench / 'batch'; batch.mkdir(exist_ok=True)
    (batch / 'native.pt').write_bytes(b'old batch'); (batch / 'native.pt').chmod(0o444)
    source, sha = package_fixture(tmp_path, request)
    output = adapter.prepare(request, assets, tmp_path / 'prepared', source=source, sha256=sha)
    assert donor.samefile(output.parent / donor.name)
    assert not old_query.samefile(output.parent / 'query.json')
    assert old_query.read_bytes() == original
    assert not mutable.samefile(output.parent / mutable.name)
    assert not (batch / 'native.pt').samefile(output.parent / 'batch/native.pt')
    shutil.rmtree(assets); shutil.rmtree(source)
    ns = upstream_namespace()
    chain = ns['InferenceQuerySet'].from_json(output).queries[request['query_id']].chains[0]
    assert ''.join(ns['parse_a3m'](chain.main_msa_file_paths[0].read_text()).msa[0]) == 'ACDE'
    assert json.loads((output.parent / donor.name).read_text())['native'] == list(range(100))


def test_cache_migration_keeps_deepest_generation_and_freshness(tmp_path):
    digest = cache.compute_sequence_hash('ACDE')
    deepest = cache.get_cache_path(str(tmp_path), digest, 'maximum')
    deepest.parent.mkdir(parents=True)
    with gzip.open(deepest, 'wt') as handle: handle.write('>query\nACDE\n>hit\nACDE\n')
    inode = deepest.stat().st_ino
    shallow = cache.get_cache_path(str(tmp_path), digest, 'fast')
    with gzip.open(shallow, 'wt') as handle: handle.write('>query\nACDE\n')
    path, profile = cache.check_cache(str(tmp_path), digest, 30)
    assert profile == 'single' and path.stat().st_ino == inode
    assert not deepest.exists() and not shallow.exists()
    assert cache.load_from_cache(path, str(tmp_path / 'read.a3m')) == '>query\nACDE\n>hit\nACDE\n'
    assert cache.check_cache(str(tmp_path), digest, 30) == (path, 'single')




def test_artifact_digest_link_churn_then_same_mtime_tamper(tmp_path, monkeypatch):
    rows = [{'residue': 1, 'energy': 0.125}, {'residue': 2, 'energy': None}]
    schema = pa.schema([('residue', pa.int64()), ('energy', pa.float64())])
    artifact = writer.install_parquet_rows(root=tmp_path / 'artifacts', owner_kind='job', owner_id='one',
        role='landscape', schema_id='native.v1', schema_version=1, source_sha256='a'*64,
        rows=rows, schema=schema)
    native = artifact.storage_path
    real = os.pread
    called = False
    def churn(fd, count, offset):
        nonlocal called
        if not called:
            called = True
            os.link(native, tmp_path / 'sibling.parquet')
        return real(fd, count, offset)
    with monkeypatch.context() as context:
        context.setattr(writer.os, 'pread', churn)
        assert writer.read_rows(artifact, root=tmp_path / 'artifacts') == rows
    before = native.stat()
    native.chmod(0o644)
    payload = native.read_bytes(); native.write_bytes(b'XXXX' + payload[4:]); native.chmod(0o444)
    os.utime(native, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(writer.ScientificArtifactError):
        writer.read_rows(artifact, root=tmp_path / 'artifacts')


def test_real_nextflow_parent_stage_preview_and_shell(tmp_path, record_property):
    configured_jar = os.environ.get('BMS_TEST_NEXTFLOW_JAR', '').strip()
    jar = Path(configured_jar) if configured_jar else JAR
    if configured_jar:
        assert jar.is_file(), f'BMS_TEST_NEXTFLOW_JAR missing: {jar}'
    elif not jar.is_file():
        pytest.skip('offline Nextflow jar not installed; set BMS_TEST_NEXTFLOW_JAR')
    java_bin = _resolve_java_17_plus()
    if java_bin is None:
        pytest.skip('Java 17+ runtime not available for Nextflow execution')
    source = tmp_path / 'source.pdb'; source.write_bytes(b'ATOM\n'); source.chmod(0o444)
    pipeline = tmp_path / 'probe.nf'
    pipeline.write_text(
        'nextflow.enable.dsl=2\n'
        f'params.api_python = {chr(39)}{sys.executable}{chr(39)}\n'
        f'params.code_root = {chr(39)}{ROOT}{chr(39)}\n'
        f'include {{ StageFrustratometerParentCandidate }} from {chr(39)}{ROOT}/modules/frustratometer_parent.nf{chr(39)}\n'
        f'workflow {{ StageFrustratometerParentCandidate(Channel.of(tuple([candidate_id:{chr(39)}c1{chr(39)}, parent_job_id:{chr(39)}p1{chr(39)}, parent_workflow_id:{chr(39)}structure_prediction{chr(39)}, producer_stage:{chr(39)}native{chr(39)}, producer_candidate_key:{chr(39)}c1{chr(39)}], file({chr(39)}{source}{chr(39)})))) }}\n'
    )
    config = tmp_path / 'probe.config'; config.write_text('process.executor = "local"\n')
    java_home = str(java_bin.resolve().parent.parent)
    env = dict(
        os.environ,
        NXF_HOME=str(tmp_path / 'nxfhome'),
        JAVA_HOME=java_home,
        PATH=f"{java_bin.parent}:{os.environ.get('PATH', '')}",
    )
    command = [str(java_bin), '-jar', str(jar), '-log', str(tmp_path / 'nextflow.log'), 'run', str(pipeline),
               '-c', str(config), '-work-dir', str(tmp_path / 'work')]
    for extra in (['-preview'], []):
        result = subprocess.run(command + extra, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
    outputs = list((tmp_path / 'work').rglob('candidate_c1/source.pdb'))
    assert len(outputs) == 1
    scripts = list((tmp_path / 'work').rglob('.command.run'))
    assert len(scripts) == 1 and 'ln -s' in scripts[0].read_text()
    metadata = json.loads((outputs[0].parent / 'candidate_meta.json').read_text())
    source.unlink()
    assert metadata['candidate_id'] == 'c1' and outputs[0].read_bytes() == b'ATOM\n'
    record_property('nextflow_version', '25.10.1')
    record_property('actual_stage_shell', str(scripts[0]))
