"""Publication metadata drives all download selections and warm runtime rows."""
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import paths
from services.remote_execution import bundle, cache, hf_assets, images
from services.remote_execution.contracts import ProvisionSelection


@pytest.fixture
def publication(tmp_path, monkeypatch):
    containers, weights = tmp_path / 'containers', tmp_path / 'weights'
    containers.mkdir()
    weights.mkdir()
    # Image classification requires a real leaf; metadata tests never execute it.
    image = containers / 'fixture.sif'
    image.write_bytes(b'inert' * 199 + b'leaf')
    image.chmod(0o555)
    for owner in (paths, bundle):
        monkeypatch.setattr(owner, 'get_container_dir', lambda: containers)
        monkeypatch.setattr(owner, 'get_weights_root', lambda: weights)
    monkeypatch.setattr(paths, 'get_data_root', lambda: tmp_path)
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(tmp_path / 'images'))
    monkeypatch.setenv('BMS_HF_WEIGHT_ARCHIVE', 'a' * 64 + ':123')
    index = dict(schema=hf_assets.NAMED_INDEX_SCHEMA,
        archive=dict(sha256='a' * 64, size_bytes=123), digest_sizes={},
        dependencies=['containers/fixture.sif', 'weights/fixture'], artifacts=[
            dict(name='containers/fixture.sif', sha256='b' * 64, size_bytes=999, mode=0o555,
                 source=str(containers / 'fixture.sif')),
            dict(name='weights/fixture/model', sha256='c' * 64, size_bytes=1000, mode=0o444)])
    path = hf_assets.publication_index_path()
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_text(json.dumps(index))
    path.chmod(0o444)
    refs = (SimpleNamespace(kind='image', relative_path='fixture.sif'),
            SimpleNamespace(kind='weights', relative_path='fixture'))
    monkeypatch.setattr(cache, '_independent_dependencies', lambda _: refs)
    return SimpleNamespace(index=index, path=path, containers=containers, weights=weights)


def fail(*args, **kwargs):
    raise AssertionError('Shared asset bytes must not be inventoried')


@pytest.mark.parametrize('kind', ['model', 'image'])
def test_named_planning_uses_no_asset_bodies_or_recursive_inventory(publication, monkeypatch, kind):
    monkeypatch.setattr(cache, '_records_for_source', fail)
    monkeypatch.setattr(bundle, '_records_for_source', fail)
    monkeypatch.setattr(images, 'verify_image', fail)
    monkeypatch.setattr(Path, 'rglob', fail)
    monkeypatch.setattr(hf_assets, 'prepare_sources', fail)
    entries = cache.independent_plan(ProvisionSelection(kind=kind, model_id='fixture'))
    assert len(entries) == (1 if kind == 'image' else 2)
    assert entries[0].sha256 == 'b' * 64
    assert entries[0].size_bytes == 999
    assert entries[0].mode == 0o555


def test_warm_bundle_rows_reuse_declarations_but_custom_inputs_do_not(publication, monkeypatch):
    p = publication
    monkeypatch.setattr(bundle, '_records_for_source', fail)
    rows = bundle._runtime_records(p.weights / 'fixture', 'runtime/weights/fixture')
    assert rows[0].relative_path == 'runtime/weights/fixture/model'
    assert rows[0].sha256 == 'c' * 64
    assert bundle._published_runtime_records(p.weights / 'custom', 'weights/fixture') is None
    with pytest.raises(AssertionError):
        bundle._runtime_records(p.weights / 'custom', 'weights/fixture')
    with pytest.raises(AssertionError):
        bundle._records_for_source(p.weights, 'inputs/fixture', 'input')


@pytest.mark.parametrize('fault', ['missing', 'old', 'writable', 'identity', 'malformed'])
def test_legacy_metadata_falls_back_without_new_gate(publication, monkeypatch, fault):
    p = publication
    p.path.chmod(0o600)
    if fault == 'missing':
        p.path.unlink()
    elif fault == 'old':
        p.index.pop('schema')
    elif fault == 'identity':
        p.index['archive']['size_bytes'] = 124
    elif fault == 'malformed':
        p.index['artifacts'][0]['name'] = 'containers/../fixture.sif'
    if fault != 'missing':
        p.path.write_text(json.dumps(p.index))
        p.path.chmod(0o666 if fault == 'writable' else 0o444)
    calls = []
    def legacy(path, prefix, role, **kwargs):
        calls.append(prefix)
        return []
    monkeypatch.setattr(bundle, '_records_for_source', legacy)
    cache.independent_plan(ProvisionSelection(kind='model', model_id='fixture'))
    assert 'containers/fixture.sif' in calls


def test_image_authority_change_does_not_reuse_old_named_identity(publication, monkeypatch):
    p = publication
    image = p.containers / 'fixture.sif'
    image.write_bytes(b'new')
    monkeypatch.setattr(images, 'image_reference', lambda *args: (image, 'd' * 64))
    rows = bundle._runtime_records(image, 'containers/fixture.sif')
    assert [(r.sha256, r.size_bytes) for r in rows] == [('d' * 64, 3)]


@pytest.mark.parametrize('binding', ['published', 'absent', 'mismatch', 'leaf', 'ancestor', 'managed'])
def test_published_legacy_image_binding_preserves_path_authority(publication, monkeypatch, binding):
    """Inert Boltz bytes exercise the same local/remote selected-runtime owner."""
    import hashlib
    from component_runtime import SourceIdentity, canonical_bytes
    from services.nextflow import build_selected_execution_plan
    from lib.shared_runtime_images import publish_image
    from lib.runtime_image_lifecycle import transaction, commit_release

    p = publication
    monkeypatch.setattr(bundle, 'get_data_root', lambda: p.weights.parent)
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_LANE', 'production')
    source = p.containers / 'boltz2-version.sif'
    source.write_bytes(b'INERT IMAGE BINDING FIXTURE, NOT SCIENCE')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    alias = p.containers / 'boltz2.sif'
    alias.symlink_to(source.name)
    row = dict(name='containers/boltz2.sif', kind='runtime_image', source=str(source),
               sha256=digest, size_bytes=source.stat().st_size, mode=0o644)
    index = dict(dependencies=['containers/boltz2.sif'], artifacts=[row])
    if binding == 'absent':
        index = {}
    elif binding == 'mismatch':
        row['source'] = str(p.containers / 'other.sif')
    elif binding in {'leaf', 'ancestor'}:
        link = p.containers / 'published-link'
        link.symlink_to(source if binding == 'leaf' else p.containers,
                        target_is_directory=binding == 'ancestor')
        row['source'] = str(link if binding == 'leaf' else link / source.name)
    elif binding == 'managed':
        store = Path(os.environ['BMS_RUNTIME_IMAGE_STORE'])
        newer = p.containers / 'approved.sif'
        newer.write_bytes(b'ANOTHER APPROVED INERT GENERATION')
        digest = hashlib.sha256(newer.read_bytes()).hexdigest()
        source = publish_image(newer, store, digest)
        with transaction(store):
            commit_release(store, 'production', {'BMS_RUNTIME_IMAGE_BOLTZ2_SIF':
                dict(path=str(source), sha256=digest)})
    params = dict(sequence='AAAA', boltz_use_msa=False, run_frustratometer=False)
    plan = build_selected_execution_plan(model_id='boltz2', mode='predict',
        entrypoint='structure_prediction.nf', requested=canonical_bytes(params),
        effective=canonical_bytes(params), native_parameters=params,
        source_identity=SourceIdentity('a' * 40, 'b' * 40))
    def selected():
        return bundle._runtime_assets('boltz2', 'predict', params, selected_plan=plan,
            only_kinds=frozenset({'image'}), publication=index)
    if binding not in {'published', 'managed'}:
        with pytest.raises(bundle.RemoteBundleError, match='no-follow'):
            selected()
        return
    assets = selected()
    assert (source, 'containers/boltz2.sif') in assets
    records = bundle._runtime_records(source, 'containers/boltz2.sif', publication=index)
    assert [(r.relative_path, r.sha256, r.size_bytes) for r in records] == [
        ('containers/boltz2.sif', digest, source.stat().st_size)]
    assert alias.is_symlink() and alias.readlink() == Path('boltz2-version.sif')


def test_preview_digest_binds_named_modes_and_endpoint(publication, monkeypatch):
    monkeypatch.setattr(cache, 'current_source_identity', lambda: ('a' * 40, 'b' * 40))
    selection = ProvisionSelection(kind='model', model_id='fixture')
    target = SimpleNamespace(id='worker', host='host', port=22, username='user',
                            remote_root='/worker', host_key_sha256='e' * 64)
    first, _ = cache.independent_preview(selection, target)
    again, _ = cache.independent_preview(selection, target)
    assert first.preview_sha256 == again.preview_sha256
    target.port = 23
    changed, _ = cache.independent_preview(selection, target)
    assert first.preview_sha256 != changed.preview_sha256
    publication.index['artifacts'][0]['mode'] = 0o444
    publication.path.chmod(0o600)
    publication.path.write_text(json.dumps(publication.index))
    publication.path.chmod(0o444)
    mode_changed, _ = cache.independent_preview(selection, target)
    assert changed.preview_sha256 != mode_changed.preview_sha256


@pytest.mark.parametrize('directory_mode', [0o700, 0o775])
def test_adoption_uses_retained_manifest_modes_and_not_asset_files(publication, monkeypatch, directory_mode):
    p = publication
    p.path.parent.chmod(directory_mode)
    script = Path(__file__).resolve().parents[3] / 'scripts/adopt_hf_archive_index.py'
    spec = importlib.util.spec_from_file_location('adopt_index', script)
    owner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owner)
    manifest = dict(selection=dict(kind='model', model_id='fixture'), source_revision='a' * 40,
        source_tree='b' * 40, artifacts=[{k: v for k, v in r.items() if k != 'source'}
                                       for r in p.index['artifacts']])
    manifest['artifacts'][0]['kind'] = 'runtime_image'
    preview = dict(selection=dict(kind='model', model_id='fixture'),
        dependencies=[dict(name=name) for name in p.index['dependencies']],
        artifacts=[{k: r[k] for k in ('name', 'sha256', 'size_bytes')} for r in manifest['artifacts']])
    p.path.chmod(0o600)
    p.path.write_text(json.dumps(dict(archive=p.index['archive'], digest_sizes={})))
    monkeypatch.setattr(bundle, '_sha256_file', fail)
    adopted = owner.adopt(preview, [manifest])
    index = json.loads(adopted.read_bytes())
    assert index['schema'] == hf_assets.NAMED_INDEX_SCHEMA
    assert index['artifacts'][0]['mode'] == 0o555
    assert len(cache.independent_plan(ProvisionSelection(kind='model', model_id='fixture'))) == 2
    assert adopted.stat().st_mode & 0o777 == 0o444
    assert index['digest_sizes'] == {}
    wrong = json.loads(json.dumps(preview))
    wrong['artifacts'][0]['sha256'] = 'd' * 64
    with pytest.raises(ValueError, match='exactly match'):
        owner.adopt(wrong, [manifest])


@pytest.mark.parametrize('membership', ['verified', 'empty', 'missing', 'no_sidecar'])
def test_independent_adoption_preserves_physical_membership_and_named_scopes(
        publication, monkeypatch, membership):
    p = publication
    monkeypatch.setattr(cache, 'get_data_root', paths.get_data_root)
    script = Path(__file__).resolve().parents[3] / 'scripts/adopt_hf_archive_index.py'
    spec = importlib.util.spec_from_file_location('adopt_index', script)
    owner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owner)
    # Both exceed the archive's size: cost heuristics must not hide false membership.
    boltz = dict(name='weights/boltz/boltz/model', sha256='d' * 64,
                 size_bytes=2000, mode=0o444)
    esmfold = dict(name='weights/esmfold2/model', sha256='e' * 64,
                   size_bytes=3000, mode=0o444)
    physical = {boltz['sha256']: boltz['size_bytes']} if membership == 'verified' else {}
    initial = dict(archive=p.index['archive'], publication_note='retain advisory metadata')
    if membership in {'verified', 'empty'}:
        initial['digest_sizes'] = physical
    p.path.chmod(0o600)
    p.path.write_text(json.dumps(initial))
    if membership == 'no_sidecar':
        p.path.unlink()
    monkeypatch.setattr(bundle, '_sha256_file', fail)
    expected_rows = {}
    for scientific_row in (boltz, esmfold, esmfold, boltz):
        root = '/'.join(scientific_row['name'].split('/')[:2])
        monkeypatch.setattr(cache, '_independent_dependencies', lambda _, root=root: (
            SimpleNamespace(kind='weights', relative_path=root.removeprefix('weights/')),))
        selection = dict(kind='model', model_id=root.removeprefix('weights/'))
        manifest = dict(selection=selection, source_revision='a' * 40, source_tree='b' * 40,
                        artifacts=[scientific_row])
        preview = dict(selection=selection, dependencies=[dict(name=root)], artifacts=[
            {k: scientific_row[k] for k in ('name', 'sha256', 'size_bytes')}])
        owner.adopt(preview, [manifest])
        expected_rows[scientific_row['name']] = scientific_row
        adopted = json.loads(p.path.read_bytes())
        assert adopted['digest_sizes'] == physical
        assert adopted['artifacts'] == [expected_rows[name] for name in sorted(expected_rows)]
        assert adopted['dependencies'] == sorted({
            '/'.join(name.split('/')[:2]) for name in expected_rows})
        assert adopted['archive'] == initial['archive']
        if membership != 'no_sidecar':
            assert adopted['publication_note'] == initial['publication_note']
        # Exercise the actual controller owner, not a replica of its selection logic.
        assert cache._weights_archive_artifact([SimpleNamespace(**esmfold)]) is None
        selected = cache._weights_archive_artifact([SimpleNamespace(**boltz)])
        if physical:
            assert selected.sha256 == initial['archive']['sha256']
        else:
            assert selected is None
        assert cache.independent_plan(ProvisionSelection.model_validate(selection))[0].sha256 == scientific_row['sha256']

def test_c105_named_index_drives_generic_warming_and_stage_decisions_without_rglob_or_body_hashing(
    tmp_path, monkeypatch
):
    """C1.05: Controller-minimal host resolves compact CF assets purely via NAMED_INDEX_SCHEMA (no rglob, no body hash)."""
    from model_registry import RuntimeDependencyRef

    containers, weights = tmp_path / 'containers', tmp_path / 'weights'
    containers.mkdir()
    weights.mkdir()
    # Inert container leaf only (no weight files exist anywhere on controller disk!)
    cf_sif = containers / 'colabfold_cuda.sif'
    cf_sif.write_bytes(b'inert-cf-sif')
    cf_sif.chmod(0o555)
    for owner in (paths, bundle):
        monkeypatch.setattr(owner, 'get_container_dir', lambda: containers)
        monkeypatch.setattr(owner, 'get_weights_root', lambda: weights)
    monkeypatch.setattr(paths, 'get_data_root', lambda: tmp_path)
    monkeypatch.delenv('BMS_COLABFOLD_CUDA_DISABLE', raising=False)
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_STORE', str(tmp_path / 'images'))
    monkeypatch.setenv('BMS_HF_WEIGHT_ARCHIVE', 'a' * 64 + ':9999')

    index = dict(
        schema=hf_assets.NAMED_INDEX_SCHEMA,
        archive=dict(sha256='a' * 64, size_bytes=9999),
        digest_sizes={},
        dependencies=[
            'containers/colabfold_cuda.sif',
            'weights/colabfold_cuda/af3am-esmc',
            'weights/colabfold_cuda/af3am-esmfold2_1_fast',
            'weights/colabfold_cuda/af3am-esmfold2_1',
            'weights/protenix/common/components.cif',
        ],
        artifacts=[
            dict(name='containers/colabfold_cuda.sif', sha256='1' * 64, size_bytes=500, mode=0o555, source=str(cf_sif)),
            dict(name='weights/colabfold_cuda/af3am-esmc/esmc.bin.zst', sha256='2' * 64, size_bytes=600, mode=0o444),
            dict(name='weights/colabfold_cuda/af3am-esmfold2_1_fast/esmfold2_1_fast.int8.bin.zst', sha256='3' * 64, size_bytes=700, mode=0o444),
            dict(name='weights/colabfold_cuda/af3am-esmfold2_1/esmfold2_1.int8.bin.zst', sha256='4' * 64, size_bytes=800, mode=0o444),
            dict(name='weights/protenix/common/components.cif', sha256='5' * 64, size_bytes=100, mode=0o444),
        ],
    )
    idx_path = hf_assets.publication_index_path()
    idx_path.parent.mkdir(parents=True, mode=0o700)
    idx_path.write_text(json.dumps(index))
    idx_path.chmod(0o444)

    # Strictly forbid body hashing, disk inventory, and recursive rglob
    monkeypatch.setattr(bundle, '_sha256_file', fail)
    monkeypatch.setattr(bundle, '_records_for_source', fail)
    monkeypatch.setattr(cache, '_records_for_source', fail)
    monkeypatch.setattr(images, 'verify_image', fail)
    monkeypatch.setattr(Path, 'rglob', fail)

    # 1. Generic warming on controller-minimal host resolves via NAMED_INDEX_SCHEMA with zero local weights
    warm_entries = cache.independent_plan(ProvisionSelection(kind='model', model_id='esmfold2'))
    warm_dests = {e.remote_destination for e in warm_entries}
    assert warm_dests == {
        'containers/colabfold_cuda.sif',
        'weights/colabfold_cuda/af3am-esmc/esmc.bin.zst',
        'weights/colabfold_cuda/af3am-esmfold2_1_fast/esmfold2_1_fast.int8.bin.zst',
        'weights/colabfold_cuda/af3am-esmfold2_1/esmfold2_1.int8.bin.zst',
        'weights/protenix/common/components.cif',
    }

    # 2. Finalized R1.04 Fast stage decision plans ONLY Fast + ESMC + common components (excludes Full!)
    fast_refs = cache.resolve_stage_decision_asset_refs(
        {
            'esmfold2': {
                'stage_id': 'esmfold2',
                'model_key': 'esmfold2',
                'backend': 'colabfold_cuda',
                'image_role': 'colabfold_cuda.sif',
                'weight_keys': ('esmc', 'esmfold2_1_fast'),
                'common_asset_roles': ('protenix/common/components.cif',),
                'postprocessor_roles': (),
            }
        },
        base_refs=(
            RuntimeDependencyRef(kind='image', relative_path='esmfold2.sif'),
            RuntimeDependencyRef(kind='weights', relative_path='esmfold2'),
        ),
    )
    fast_entries = cache.independent_plan(
        ProvisionSelection(kind='model', model_id='esmfold2'),
        dependencies=fast_refs,
    )
    fast_dests = {e.remote_destination for e in fast_entries}
    assert fast_dests == {
        'containers/colabfold_cuda.sif',
        'weights/colabfold_cuda/af3am-esmc/esmc.bin.zst',
        'weights/colabfold_cuda/af3am-esmfold2_1_fast/esmfold2_1_fast.int8.bin.zst',
        'weights/protenix/common/components.cif',
    }
    assert 'weights/colabfold_cuda/af3am-esmfold2_1/esmfold2_1.int8.bin.zst' not in fast_dests
