'''End-to-end tests for optional, capped, and disabled CM PyTorch Frustratometer.'''

from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, ConformationalMappingRecord, Job
from routers import conformational_mapping as cm_router
from services.conformational_mapping.contracts import (
    AA_ORDER,
    ContractValidationError,
    candidate_id,
    canonical_json_bytes,
    canonical_sha256,
    validate_contract_bundle,
    validate_schema,
)
from services.conformational_mapping.frustratometer_adapter import (
    FrustratometerAdapterError,
    FrustratometerRuntimeError,
    build_cm_frustratometer_summary,
    default_cm_frustratometer_settings,
    normalize_cm_frustratometer_requiredness,
    normalize_cm_frustratometer_selection,
    select_cm_frustratometer_candidates,
)
from services.conformational_mapping.import_snapshot import build_import_snapshot_from_mmcif
from services.conformational_mapping.import_stager import (
    RegisteredArtifact,
    finalize_staged_import,
    stage_registered_artifacts,
)
from services.conformational_mapping.persistence import (
    ConformationalPersistenceError,
    ingest_result_bundle,
    load_cm_landscapes_from_job_artifacts,
    register_prepared_request,
)
from services.conformational_mapping.request_builder import (
    ConformationalMappingRequestError,
    bind_materialized_source_snapshot,
    canonical_launch_params,
    materialize_trusted_internal_request,
    validate_request_controls,
    validate_request_params,
)
from services.conformational_mapping.submission import (
    SubmitRequest,
    _canonical_analysis_policy,
    runtime_registry,
)
from services.frustratometer.settings import CONTRACT, MODEL_ID, RESULT_CONTRACT

REPO_ROOT = Path(__file__).resolve().parents[3]
NL = chr(10)
TAB = chr(9)


def _load_script_module(rel_path: str, name: str):
    script_path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _minimal_mmcif_bytes(label: str = 'minimal') -> bytes:
    lines = [
        f'data_{label}',
        '_entry.id TEST',
        '_entity.id 1',
        '_entity.type polymer',
        '_struct_asym.id A',
        '_struct_asym.entity_id 1',
        '_entity_poly.entity_id 1',
        '_entity_poly.type polypeptide(L)',
        '_entity_poly.pdbx_seq_one_letter_code_can GA',
        'loop_',
        '_entity_poly_seq.entity_id',
        '_entity_poly_seq.num',
        '_entity_poly_seq.mon_id',
        '_entity_poly_seq.hetero',
        '1 1 GLY n',
        '1 2 ALA n',
        'loop_',
        '_atom_site.group_PDB',
        '_atom_site.id',
        '_atom_site.type_symbol',
        '_atom_site.label_atom_id',
        '_atom_site.label_alt_id',
        '_atom_site.label_comp_id',
        '_atom_site.label_asym_id',
        '_atom_site.label_entity_id',
        '_atom_site.label_seq_id',
        '_atom_site.pdbx_PDB_ins_code',
        '_atom_site.Cartn_x',
        '_atom_site.Cartn_y',
        '_atom_site.Cartn_z',
        '_atom_site.occupancy',
        '_atom_site.B_iso_or_equiv',
        '_atom_site.auth_seq_id',
        '_atom_site.auth_comp_id',
        '_atom_site.auth_asym_id',
        '_atom_site.auth_atom_id',
        '_atom_site.pdbx_PDB_model_num',
        'ATOM 1 N N . GLY A 1 1 ? 0.000 0.000 0.000 1.00 20.00 10 GLY A N 1',
        'ATOM 2 C CA . GLY A 1 1 ? 1.450 0.000 0.000 1.00 20.00 10 GLY A CA 1',
        'ATOM 3 C C . GLY A 1 1 ? 2.000 1.400 0.000 1.00 20.00 10 GLY A C 1',
        'ATOM 4 O O . GLY A 1 1 ? 1.300 2.400 0.000 1.00 20.00 10 GLY A O 1',
        'ATOM 5 N N . ALA A 1 2 ? 3.300 1.400 0.000 1.00 20.00 11 ALA A N 1',
        'ATOM 6 C CA . ALA A 1 2 ? 4.000 2.600 0.000 1.00 20.00 11 ALA A CA 1',
        'ATOM 7 C C . ALA A 1 2 ? 5.500 2.500 0.000 1.00 20.00 11 ALA A C 1',
        'ATOM 8 O O . ALA A 1 2 ? 6.100 1.400 0.000 1.00 20.00 11 ALA A O 1',
        'ATOM 9 C CB . ALA A 1 2 ? 3.500 3.900 0.500 1.00 20.00 11 ALA A CB 1',
        '#',
    ]
    return (NL.join(lines) + NL).encode('utf-8')



def _make_registered_artifact(storage_root: Path, *, principal_id: str, filename: str, payload: bytes) -> RegisteredArtifact:
    storage_root.mkdir(parents=True, exist_ok=True)
    target = storage_root / filename
    target.write_bytes(payload)
    return RegisteredArtifact(
        artifact_id=f'art-{filename}',
        principal_id=principal_id,
        storage_root=storage_root,
        relative_path=filename,
        content_sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
    )


def _stage_single_import(req_root: Path, src_root: Path, *, principal_id: str, request_id: str, target_id: str, mmcif_bytes: bytes, requiredness: str):
    reg_art = _make_registered_artifact(src_root, principal_id=principal_id, filename='state0.cif', payload=mmcif_bytes)
    staged = stage_registered_artifacts(
        [reg_art], principal_id=principal_id, request_id=request_id,
        destination_root=req_root / 'registered_import',
    )
    entry = staged.receipt['entries'][0]
    receipt_sha = staged.receipt['receipt_sha256']
    params = {
        'backend': 'external_import',
        'targets': [{'target_id': target_id, 'target_order': 0}],
        'ordered_seeds': [0],
        'samples_per_seed': 1,
        'feature_policy': {'mode': 'features_disabled_control_v1'},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _canonical_analysis_policy(),
        'import_receipt_id': receipt_sha,
        'resolved_import_entries': [{
            'target_id': target_id,
            'staged_index': 0,
            'source_content_sha256': entry['source_content_sha256'],
            'staged_receipt_sha256': receipt_sha,
            'relative_path': entry['destination_relative_path'],
        }],
        'frustratometer_requiredness': requiredness,
    }
    mat = materialize_trusted_internal_request(
        params, output_dir=req_root, request_id=request_id, principal_id=principal_id
    )
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding='utf-8'))
    cid = candidate_id(plan_doc['coordinates'][0])
    snapshot = build_import_snapshot_from_mmcif(
        mmcif_bytes, target_id=target_id, candidate_id=cid,
        original_source_path='registered_import/' + entry['destination_relative_path'],
    )
    request_doc, plan_doc = bind_materialized_source_snapshot(
        mat, source_snapshot_sha256=canonical_sha256(snapshot)
    )
    (req_root / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([snapshot]))
    return staged, mat, request_doc, plan_doc, cid, snapshot


def _write_native_frustratometer_output(
    root: Path,
    *,
    residue_scores: dict[tuple[str, int, str], dict[str, float]],
    image_digest: str = 'a' * 64,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    done_dir = root / 'canonical_source.done'
    data_dir = done_dir / 'FrustrationData'
    data_dir.mkdir(parents=True, exist_ok=True)
    prefix = 'canonical_source.pdb'
    srm_lines = [TAB.join(['orig_idx', 'auth_asym_id', 'auth_seq_id', 'ins_code', 'label_asym_id', 'label_seq_id', 'res_name'])]
    rm_lines = [TAB.join(['new_idx', 'orig_idx', 'chain', 'res_idx', 'auth_seq', 'ins_code', 'status'])]
    sr_lines = ['Res ChainRes DensityRes AA NativeEnergy DecoyEnergy SDEnergy FrstIndex']
    mut_lines = ['Res ChainRes AA_native AA_mutant NativeEnergy MutantEnergy FrstIndex']
    for idx, ((chain, auth_seq, wt), scores_by_aa) in enumerate(residue_scores.items(), start=1):
        srm_lines.append(TAB.join([str(idx - 1), chain, str(auth_seq), '', chain, str(idx), wt]))
        rm_lines.append(TAB.join([str(idx - 1), str(idx - 1), chain, str(idx), str(auth_seq), '', 'original']))
        native_fi = float(scores_by_aa[wt])
        sr_lines.append(f'{idx} {chain} 1.0 {wt} -5.0 -2.0 1.5 {native_fi:.6f}')
        for mut_aa in AA_ORDER:
            fi = float(scores_by_aa[mut_aa])
            mut_lines.append(f'{idx} {chain} {wt} {mut_aa} -5.0 -3.0 {fi:.6f}')
    (data_dir / f'{prefix}_singleresidue').write_text(NL.join(sr_lines) + NL, encoding='utf-8')
    (data_dir / f'{prefix}_singleresidue_mutations').write_text(NL.join(mut_lines) + NL, encoding='utf-8')
    (data_dir / f'{prefix}.repair_map.tsv').write_text(NL.join(rm_lines) + NL, encoding='utf-8')
    (root / 'source_residue_map.tsv').write_text(NL.join(srm_lines) + NL, encoding='utf-8')
    receipt = {
        'contract': RESULT_CONTRACT,
        'request_contract': CONTRACT,
        'model_id': MODEL_ID,
        'package_version': '0.1.0',
        'image_digest': f'sha256:{image_digest}',
        'done_dir': 'canonical_source.done',
        'frustration_data_dir': 'canonical_source.done/FrustrationData',
        'source_residue_map': 'source_residue_map.tsv',
        'settings': default_cm_frustratometer_settings(),
        'available_modes': ['singleresidue'],
        'available_scans': {'singleresidue_mutations': True, 'mutational_contact_mutations': False},
        'source': {'filename': prefix, 'sha256': 'b' * 64},
    }
    (root / 'run_receipt.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    return root


def _base_import_params(target_id: str = 't1') -> dict:
    return {
        'backend': 'external_import',
        'targets': [{'target_id': target_id, 'target_order': 0}],
        'ordered_seeds': [0],
        'samples_per_seed': 1,
        'feature_policy': {'mode': 'features_disabled_control_v1'},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _canonical_analysis_policy(),
        'import_receipt_id': 'b' * 64,
        'resolved_import_entries': [{
            'target_id': target_id,
            'staged_index': 0,
            'source_content_sha256': 'a' * 64,
            'staged_receipt_sha256': 'b' * 64,
            'relative_path': 'inputs/t1.cif',
        }],
    }


def _make_fake_request():
    return SimpleNamespace(
        state=SimpleNamespace(),
        headers={},
        cookies={},
        url=SimpleNamespace(scheme='http'),
    )


def _make_fake_response():
    return SimpleNamespace(set_cookie=lambda *a, **kw: None)


def _resolve_java17_bin() -> str | None:
    candidates: list[str] = []
    java_home = os.environ.get('JAVA_HOME', '').strip()
    if java_home:
        candidates.append(str(Path(java_home) / 'bin' / 'java'))
    candidates.extend((
        '/usr/lib/jvm/java-17-openjdk/bin/java',
        '/usr/lib/jvm/java-17-openjdk-amd64/bin/java',
        '/usr/lib/jvm/java-21-openjdk/bin/java',
        '/usr/lib/jvm/java-21-openjdk-amd64/bin/java',
    ))
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    which_java = shutil.which('java')
    if not which_java:
        return None
    probe = subprocess.run([which_java, '-version'], capture_output=True, text=True)
    out = (probe.stdout or '') + (probe.stderr or '')
    for token in ('17.', '18.', '19.', '20.', '21.', '22.', '23.'):
        if token in out:
            return which_java
    return None


def test_cm_request_and_summary_schemas_and_legacy_hash_invariance(tmp_path: Path) -> None:
    legacy_params = _base_import_params()
    mat_legacy = materialize_trusted_internal_request(
        legacy_params,
        output_dir=tmp_path / 'req-legacy',
        request_id='11111111-1111-4111-8111-111111111111',
        principal_id='alice',
    )
    legacy_req = json.loads(mat_legacy.request_path.read_text(encoding='utf-8'))
    assert legacy_req['frustratometer_requiredness'] == 'required'
    assert 'frustratometer_selection' not in legacy_req
    assert legacy_req['frustratometer_settings'] == default_cm_frustratometer_settings()
    assert mat_legacy.launch_params == {
        'cm_request_path': str(mat_legacy.request_path),
        'run_frustratometer': True,
    }

    # Explicit required + omitted selection produces byte-identical request_sha256
    explicit_req_params = {**legacy_params, 'frustratometer_requiredness': 'required'}
    mat_explicit = materialize_trusted_internal_request(
        explicit_req_params,
        output_dir=tmp_path / 'req-explicit',
        request_id='11111111-1111-4111-8111-111111111111',
        principal_id='alice',
    )
    assert mat_explicit.request_sha256 == mat_legacy.request_sha256

    # Disabled omits frustratometer_settings and sets run_frustratometer=False
    disabled_params = {**legacy_params, 'frustratometer_requiredness': 'disabled'}
    mat_disabled = materialize_trusted_internal_request(
        disabled_params,
        output_dir=tmp_path / 'req-disabled',
        request_id='22222222-2222-4222-8222-222222222222',
        principal_id='alice',
    )
    disabled_req = json.loads(mat_disabled.request_path.read_text(encoding='utf-8'))
    assert disabled_req['frustratometer_requiredness'] == 'disabled'
    assert 'frustratometer_settings' not in disabled_req
    assert 'frustratometer_selection' not in disabled_req
    assert mat_disabled.launch_params['run_frustratometer'] is False
    assert canonical_launch_params(mat_disabled.request_path)['run_frustratometer'] is False

    # Disabled also accepts explicit null frustratometer_settings in schema
    disabled_null = copy.deepcopy(disabled_req)
    disabled_null['frustratometer_settings'] = None
    disabled_null['request_sha256'] = canonical_sha256({k: v for k, v in disabled_null.items() if k != 'request_sha256'})
    validate_schema('cm_request_v1', disabled_null)

    # Optional + capped selection normalizes selection_mode default to evenly_spaced
    capped_params = {
        **legacy_params,
        'frustratometer_requiredness': 'optional',
        'frustratometer_selection': {'max_candidates': 4},
    }
    validated = validate_request_params(capped_params)
    assert validated.request_fields['frustratometer_requiredness'] == 'optional'
    assert validated.request_fields['frustratometer_selection'] == {
        'max_candidates': 4,
        'selection_mode': 'evenly_spaced',
        'exclude_physicality_rejected': False,
    }

    # Invalid selection: finite max_candidates + selection_mode=all fails closed
    with pytest.raises(ConformationalMappingRequestError, match='selection_mode'):
        validate_request_controls({
            **legacy_params,
            'frustratometer_requiredness': 'optional',
            'frustratometer_selection': {'max_candidates': 3, 'selection_mode': 'all'},
        })

    # Summary schema positive and negative checks
    skipped_summary = build_cm_frustratometer_summary(
        requiredness='disabled',
        all_candidate_ids=['c0', 'c1'],
        selected_candidate_ids=[],
        scored_candidate_ids=[],
    )
    assert skipped_summary['status'] == 'skipped'
    assert skipped_summary['skipped_candidate_ids'] == ['c0', 'c1']

    partial_summary = build_cm_frustratometer_summary(
        requiredness='optional',
        all_candidate_ids=['c0', 'c1', 'c2'],
        selected_candidate_ids=['c0', 'c2'],
        scored_candidate_ids=['c0', 'c2'],
        selection={'max_candidates': 2, 'selection_mode': 'evenly_spaced'},
    )
    assert partial_summary['status'] == 'partial'
    assert partial_summary['skipped_candidate_ids'] == ['c1']

    bad_required_skipped = copy.deepcopy(skipped_summary)
    bad_required_skipped['requiredness'] = 'required'
    with pytest.raises(ContractValidationError):
        validate_schema('cm_frustratometer_summary_v1', bad_required_skipped)

    bad_extra = {**partial_summary, 'extra_field': 1}
    with pytest.raises(ContractValidationError):
        validate_schema('cm_frustratometer_summary_v1', bad_extra)

    # Bundle cross-check: disabled summary disagrees with required request
    with pytest.raises(ContractValidationError, match='requiredness'):
        validate_contract_bundle({
            'cm_request_v1': legacy_req,
            'cm_frustratometer_summary_v1': skipped_summary,
        })


def test_deterministic_candidate_selection_all_modes_and_edge_cases() -> None:
    candidates = [{'candidate_id': f'c{i}'} for i in range(10)]

    # disabled -> empty selected, all skipped
    sel, skip, eff = select_cm_frustratometer_candidates(candidates, requiredness='disabled')
    assert sel == []
    assert [c['candidate_id'] for c in skip] == [f'c{i}' for i in range(10)]
    assert eff == {'max_candidates': None, 'selection_mode': 'all', 'exclude_physicality_rejected': False}

    # first_n K=3
    sel, skip, _ = select_cm_frustratometer_candidates(
        candidates, requiredness='optional',
        selection={'max_candidates': 3, 'selection_mode': 'first_n'},
    )
    assert [c['candidate_id'] for c in sel] == ['c0', 'c1', 'c2']
    assert len(skip) == 7

    # evenly_spaced K=1
    sel, _, _ = select_cm_frustratometer_candidates(
        candidates, requiredness='optional',
        selection={'max_candidates': 1, 'selection_mode': 'evenly_spaced'},
    )
    assert [c['candidate_id'] for c in sel] == ['c0']

    # evenly_spaced K=4 on M=10 -> round(0, 3, 6, 9) = [0, 3, 6, 9]
    sel, skip, _ = select_cm_frustratometer_candidates(
        candidates, requiredness='optional',
        selection={'max_candidates': 4, 'selection_mode': 'evenly_spaced'},
    )
    assert [c['candidate_id'] for c in sel] == ['c0', 'c3', 'c6', 'c9']
    assert [c['candidate_id'] for c in skip] == ['c1', 'c2', 'c4', 'c5', 'c7', 'c8']

    # evenly_spaced K=3 on M=5 -> [0, 2, 4]
    sel, _, _ = select_cm_frustratometer_candidates(
        candidates[:5], requiredness='optional',
        selection={'max_candidates': 3},
    )
    assert [c['candidate_id'] for c in sel] == ['c0', 'c2', 'c4']

    # cap >= len(eligible) selects all eligible
    sel, skip, _ = select_cm_frustratometer_candidates(
        candidates[:3], requiredness='optional',
        selection={'max_candidates': 10, 'selection_mode': 'first_n'},
    )
    assert [c['candidate_id'] for c in sel] == ['c0', 'c1', 'c2']
    assert skip == []

    # exclude_physicality_rejected filters rejected candidates
    phys_candidates = [
        {'candidate_id': 'c0', 'physicality': {'status': 'rejected'}},
        {'candidate_id': 'c1', 'physicality': {'status': 'accepted'}},
        {'candidate_id': 'c2'},
        {'candidate_id': 'c3', 'physicality': {'status': 'rejected'}},
        {'candidate_id': 'c4', 'physicality': {'status': 'accepted'}},
    ]
    sel, skip, _ = select_cm_frustratometer_candidates(
        phys_candidates, requiredness='optional',
        selection={'max_candidates': 2, 'selection_mode': 'evenly_spaced', 'exclude_physicality_rejected': True},
    )
    assert [c['candidate_id'] for c in sel] == ['c1', 'c4']
    assert [c['candidate_id'] for c in skip] == ['c0', 'c2', 'c3']

    # Zero eligible: required fails closed, optional skips cleanly
    all_rejected = [
        {'candidate_id': 'c0', 'physicality': {'status': 'rejected'}},
        {'candidate_id': 'c1', 'physicality': {'status': 'rejected'}},
    ]
    with pytest.raises(FrustratometerAdapterError, match='zero eligible'):
        select_cm_frustratometer_candidates(
            all_rejected, requiredness='required',
            selection={'exclude_physicality_rejected': True},
        )
    sel, skip, _ = select_cm_frustratometer_candidates(
        all_rejected, requiredness='optional',
        selection={'exclude_physicality_rejected': True},
    )
    assert sel == []
    assert [c['candidate_id'] for c in skip] == ['c0', 'c1']


def test_state_landscape_comparison_rejected_when_disabled() -> None:
    payload = {
        'name': 'disabled-state-cmp',
        'backend': 'external_import',
        'ordered_seeds': [0],
        'samples_per_seed': 1,
        'feature_policy': {'mode': 'features_disabled_control_v1'},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _canonical_analysis_policy(),
        'registered_artifact_ids': ['src-1'],
        'frustratometer_requiredness': 'disabled',
        'state_landscape_comparison': {'mode': 'pairwise', 'target_id': 't1', 'scope': 'all_within_target'},
    }
    with pytest.raises(ValidationError, match='state_landscape_comparison requires PyTorch Frustratometer'):
        SubmitRequest.model_validate(payload)

    req_params = {
        **_base_import_params(),
        'frustratometer_requiredness': 'disabled',
        'state_landscape_comparison': {'mode': 'pairwise', 'target_id': 't1', 'scope': 'all_within_target'},
    }
    with pytest.raises(ConformationalMappingRequestError, match='state_landscape_comparison requires PyTorch Frustratometer'):
        validate_request_controls(req_params)


def test_runtime_registry_native_components_and_nextflow_gating_when_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from model_registry import selected_execution_metadata
    from services import nextflow as nf_service
    from services.conformational_mapping import frustratometer_adapter

    def _boom(_container_dir):
        raise FrustratometerRuntimeError('pytorch_frustratometer.sif is not installed')

    monkeypatch.setattr(frustratometer_adapter, 'cm_analysis_runtime_registry_v1', _boom)

    # Enabled requires Frustratometer runtime -> HTTP 503
    with pytest.raises(HTTPException) as exc_info:
        runtime_registry('external_import', run_frustratometer=True)
    assert exc_info.value.status_code == 503

    # Disabled bypasses Frustratometer runtime lookup completely -> no 503
    reg = runtime_registry('external_import', run_frustratometer=False)
    assert reg['analysis_runtime'] is None
    assert reg['model_id'] == 'external-import'

    # native_components / selected_execution_metadata omits SIF and fanout helper when disabled
    enabled_meta = selected_execution_metadata(
        'conformational_mapping', 'map',
        {'cm_request': {'backend': 'external_import', 'frustratometer_requiredness': 'required', 'targets': [], 'ordered_seeds': [0]}},
        'workflows/conformational_mapping.nf',
    )
    enabled_dep_paths = {dep.relative_path for dep in enabled_meta.dependencies}
    enabled_comp_keys = {comp.component_key for comp in enabled_meta.static_components}
    assert 'PrepareConformationalMappingFrustratometer' in enabled_comp_keys
    assert 'CanonicalConformationalAnalysisPlane' in enabled_comp_keys
    assert 'pytorch_frustratometer.sif' in enabled_dep_paths
    assert 'scripts/run_frustratometer_parent_fanout.py' in enabled_dep_paths

    disabled_meta = selected_execution_metadata(
        'conformational_mapping', 'map',
        {'cm_request': {'backend': 'external_import', 'frustratometer_requiredness': 'disabled', 'targets': [], 'ordered_seeds': [0]}},
        'workflows/conformational_mapping.nf',
    )
    disabled_dep_paths = {dep.relative_path for dep in disabled_meta.dependencies}
    disabled_comp_keys = {comp.component_key for comp in disabled_meta.static_components}
    assert disabled_meta.dependency_closure_complete
    assert 'FinalizeConformationalMappingEnsembleOnly' in disabled_comp_keys
    assert 'PrepareConformationalMappingFrustratometer' not in disabled_comp_keys
    assert 'CanonicalConformationalAnalysisPlane' not in disabled_comp_keys
    assert 'pytorch_frustratometer.sif' not in disabled_dep_paths
    assert 'scripts/run_frustratometer_parent_fanout.py' not in disabled_dep_paths

    # Nextflow command compilation omits --pytorch_frustratometer_container_path and projects --run_frustratometer false
    mat_disabled = materialize_trusted_internal_request(
        {**_base_import_params(), 'frustratometer_requiredness': 'disabled'},
        output_dir=tmp_path / 'nf-disabled',
        request_id='33333333-3333-4333-8333-333333333333',
        principal_id='alice',
    )
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF', '/fake/pytorch_frustratometer.sif')
    out_dir = tmp_path / 'nf-out'
    out_dir.mkdir()
    work_dir = tmp_path / 'nf-work'
    work_dir.mkdir()
    import paths as api_paths
    monkeypatch.setattr(nf_service, 'get_work_dir', lambda: work_dir)
    monkeypatch.setattr(api_paths, 'get_results_dir', lambda: tmp_path)
    monkeypatch.setattr(api_paths, 'get_data_root', lambda: tmp_path)
    compiled: dict = {}
    cmd = nf_service.build_nextflow_command(
        model_id='conformational_mapping',
        mode='map',
        params={'cm_request_path': str(mat_disabled.request_path), 'run_frustratometer': False, 'gpu_id': 0},
        output_dir=str(out_dir),
        job_id='33333333-3333-4333-8333-333333333333',
        compiled_parameters=compiled,
    )
    assert '--run_frustratometer' in cmd
    idx = cmd.index('--run_frustratometer')
    assert cmd[idx + 1] == 'false'
    assert '--pytorch_frustratometer_container_path' not in cmd
    assert 'pytorch_frustratometer_container_path' not in compiled
    assert compiled['run_frustratometer'] is False

    # Conflicting run_frustratometer=True on disabled request fails closed
    with pytest.raises(ValueError, match='conflicts with frustratometer_requiredness=disabled'):
        nf_service.build_nextflow_command(
            model_id='conformational_mapping',
            mode='map',
            params={'cm_request_path': str(mat_disabled.request_path), 'run_frustratometer': True, 'gpu_id': 0},
            output_dir=str(out_dir),
            job_id='33333333-3333-4333-8333-333333333333',
        )


@pytest.mark.asyncio
async def test_submit_disabled_route_succeeds_without_frustratometer_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.conformational_mapping import frustratometer_adapter

    monkeypatch.setenv('BMS_CM_AUTHORIZATION_ENABLED', '0')
    data_root = tmp_path / 'data'
    results_root = tmp_path / 'results'
    data_root.mkdir()
    results_root.mkdir()
    monkeypatch.setattr(cm_router, 'get_data_root', lambda: data_root)
    monkeypatch.setattr(cm_router, 'get_results_dir', lambda: results_root)
    monkeypatch.setattr(cm_router.cm_submission, 'get_data_root', lambda: data_root)
    monkeypatch.setattr(
        frustratometer_adapter,
        'cm_analysis_runtime_registry_v1',
        lambda _dir: (_ for _ in ()).throw(FrustratometerRuntimeError('missing SIF')),
    )

    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path}/cm-disabled-submit.db')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()
    try:
        uploaded = await cm_router.register_source(
            request=_make_fake_request(),
            source_kind='structure_upload',
            metadata_json='{}',
            file=UploadFile(filename='minimal.cif', file=io.BytesIO(_minimal_mmcif_bytes())),
            session=session,
        )
        body = SubmitRequest.model_validate({
            'name': 'disabled-import-run',
            'idempotency_key': 'disabled-import-v1',
            'backend': 'external_import',
            'ordered_seeds': [0],
            'samples_per_seed': 1,
            'feature_policy': {'mode': 'features_disabled_control_v1'},
            'runtime_policy': {'use_default_params': True},
            'analysis_policy': _canonical_analysis_policy(),
            'registered_artifact_ids': [uploaded['source_id']],
            'frustratometer_requiredness': 'disabled',
        })
        assert body.frustratometer_settings is None
        submitted = await cm_router.submit_request(
            body=body,
            request=_make_fake_request(),
            response=_make_fake_response(),
            session=session,
        )
        assert submitted['status'] == 'queued'
        req_id = submitted['request_id']
        job = await session.get(Job, req_id)
        assert job is not None
        assert job.params['run_frustratometer'] is False
        req_doc = json.loads((Path(job.output_dir) / 'cm_request_v1.json').read_text(encoding='utf-8'))
        assert req_doc['frustratometer_requiredness'] == 'disabled'
        assert 'frustratometer_settings' not in req_doc
        rt_reg = json.loads((Path(job.output_dir) / 'cm_runtime_registry_v1.json').read_text(encoding='utf-8'))
        assert rt_reg['analysis_runtime'] is None
    finally:
        await session.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_disabled_finalize_persist_results_and_analysis_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('BMS_CM_AUTHORIZATION_ENABLED', '0')
    postprocessor = _load_script_module(
        'scripts/postprocess_conformational_mapping_frustratometer.py',
        'postprocess_cm_frustra_disabled',
    )
    mmcif_bytes = _minimal_mmcif_bytes('disabled_one')
    src_root = tmp_path / 'src_storage'
    req_root = tmp_path / 'request_root'
    req_root.mkdir()
    request_id = '44444444-4444-4444-8444-444444444444'
    staged, mat, request_doc, plan_doc, cid, snapshot = _stage_single_import(
        req_root, src_root,
        principal_id='local-personal-workflow', request_id=request_id,
        target_id='t_disabled', mmcif_bytes=mmcif_bytes, requiredness='disabled',
    )
    canonical_dir = tmp_path / 'canonical_import'
    finalize_staged_import(request_doc, snapshot, staged.root, canonical_dir)

    final_result = tmp_path / 'canonical_result'
    index = postprocessor.finalize_ensemble_only(
        request_path=mat.request_path,
        canonical_dir=canonical_dir,
        output_dir=final_result,
    )
    assert index['landscapes'] == []
    assert index['analysis'] is None
    assert index['support'] is None
    assert index['missingness'] is None
    assert len(index['structure_maps']) == 1
    assert index['frustratometer_summary'] == {
        'schema_name': 'cm_frustratometer_summary',
        'schema_version': 1,
        'requiredness': 'disabled',
        'status': 'skipped',
        'total_candidates': 1,
        'selected_candidate_ids': [],
        'scored_candidate_ids': [],
        'skipped_candidate_ids': [cid],
        'max_candidates': None,
        'selection_mode': 'all',
        'exclude_physicality_rejected': False,
    }

    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path}/cm-disabled-persist.db')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()
    try:
        ensemble_doc = json.loads((final_result / 'cm_ensemble_v1.json').read_text(encoding='utf-8'))
        native_doc = json.loads((final_result / 'cm_native_artifacts_v1.json').read_text(encoding='utf-8'))
        record = await register_prepared_request(
            session,
            job=Job(
                id=request_id, name='disabled-run', model_id='conformational_mapping',
                mode='map', status='queued', params={'run_frustratometer': False},
                output_dir=str(req_root), created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            ),
            principal_id='local-personal-workflow',
            request=request_doc,
            coordinate_plan=plan_doc,
            resume_key='0' * 64,
            capability_sha256='d' * 64,
        )
        bundle = {
            'cm_ensemble_v1': ensemble_doc,
            'cm_native_artifacts_v1': native_doc,
            'cm_structure_maps': index['structure_maps'],
            'cm_frustration_landscapes': index['landscapes'],
            'cm_frustratometer_summary_v1': index['frustratometer_summary'],
            'cm_analysis_v1': index['analysis'],
            'cm_lineage': index['lineage'],
            'cm_derived_files': index['records'],
        }
        await ingest_result_bundle(session, record, bundle=bundle, result_root=final_result)
        await session.commit()

        rows = list((await session.execute(
            select(ConformationalMappingRecord).where(ConformationalMappingRecord.request_id == request_id)
        )).scalars().all())
        types = {r.record_type for r in rows}
        assert 'request' in types
        assert 'ensemble' in types
        assert 'structure_map' in types
        assert 'frustratometer_summary' in types
        assert 'landscape' not in types
        assert 'analysis' not in types
        summary_rows = [r for r in rows if r.record_type == 'frustratometer_summary']
        assert len(summary_rows) == 1
        assert summary_rows[0].record_key == 'cm_frustratometer_summary_v1'

        assert await load_cm_landscapes_from_job_artifacts(session, record) == {}

        # GET /results returns frustratometer_summary inline and zero landscape/analysis
        results_payload = await cm_router.request_results(
            request_id=request_id, request=_make_fake_request(), session=session
        )
        by_type = {rec['type']: rec for rec in results_payload['records']}
        assert 'request' in by_type
        assert by_type['request']['payload']['frustratometer_requiredness'] == 'disabled'
        assert 'frustratometer_summary' in by_type
        assert by_type['frustratometer_summary']['key'] == 'cm_frustratometer_summary_v1'
        assert by_type['frustratometer_summary']['payload']['status'] == 'skipped'
        assert 'landscape' not in by_type
        assert 'analysis' not in by_type

        # POST /analysis returns 409 for skipped run
        with pytest.raises(HTTPException) as exc_info:
            await cm_router.compute_analysis(
                request_id=request_id,
                _body=cm_router.AnalysisRequest(recompute=False),
                request=_make_fake_request(),
                session=session,
            )
        assert exc_info.value.status_code == 409
        assert 'skipped' in str(exc_info.value.detail).lower()
    finally:
        await session.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_capped_optional_prepare_postprocess_persist_and_fail_closed(
    tmp_path: Path,
) -> None:
    preparer = _load_script_module(
        'scripts/prepare_conformational_mapping_frustratometer.py',
        'prepare_cm_frustra_capped',
    )
    postprocessor = _load_script_module(
        'scripts/postprocess_conformational_mapping_frustratometer.py',
        'postprocess_cm_frustra_capped',
    )

    mmcif_bytes = _minimal_mmcif_bytes('capped_four')
    mmcif_sha = hashlib.sha256(mmcif_bytes).hexdigest()
    request_id = '55555555-5555-4555-8555-555555555555'
    receipt_sha = 'e' * 64
    coords = [
        {
            'backend': 'external_import',
            'target_id': 't_cap',
            'staged_index': i,
            'source_content_sha256': mmcif_sha,
            'staged_receipt_sha256': receipt_sha,
        }
        for i in range(4)
    ]
    cids = [candidate_id(c) for c in coords]
    request_without_hash = {
        'schema_name': 'cm_request',
        'schema_version': 1,
        'request_id': request_id,
        'backend': 'external_import',
        'targets': [{'target_id': 't_cap', 'target_order': 0}],
        'ordered_seeds': [0],
        'samples_per_seed': 1,
        'feature_policy': {'mode': 'features_disabled_control_v1'},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _canonical_analysis_policy(),
        'frustratometer_settings': default_cm_frustratometer_settings(),
        'frustratometer_requiredness': 'optional',
        'frustratometer_selection': {
            'max_candidates': 2,
            'selection_mode': 'evenly_spaced',
            'exclude_physicality_rejected': False,
        },
        'import_receipt_id': receipt_sha,
        'source': {'kind': 'api_submission_v1', 'sha256': '1' * 64},
        'created_by': {'principal_id': 'alice'},
    }
    request_doc = {**request_without_hash, 'request_sha256': canonical_sha256(request_without_hash)}
    validate_schema('cm_request_v1', request_doc)

    canonical_dir = tmp_path / 'canonical_import'
    (canonical_dir / 'inputs').mkdir(parents=True)
    native_files = []
    ensemble_candidates = []
    all_mappings = []
    base_snap = None
    for idx, (coord, cid) in enumerate(zip(coords, cids, strict=True)):
        rel_path = f'inputs/s{idx}.cif'
        p = canonical_dir / rel_path
        p.write_bytes(mmcif_bytes)
        snap = build_import_snapshot_from_mmcif(
            mmcif_bytes, target_id='t_cap', candidate_id=cid,
            original_source_path=rel_path, target_order=0,
        )
        if base_snap is None:
            base_snap = copy.deepcopy(snap)
            base_snap['instance_mappings'] = []
        all_mappings.extend(snap['instance_mappings'])
        native_files.append({
            'relative_path': rel_path,
            'sha256': mmcif_sha,
            'bytes': len(mmcif_bytes),
            'media_type': 'chemical/x-mmcif',
            'semantic_role': 'authoritative_cif',
            'candidate_id': cid,
            'backend_coordinates': coord,
            'provenance_sha256': mmcif_sha,
            'related_paths': [],
        })
        ensemble_candidates.append({
            'candidate_id': cid,
            'backend_coordinates': coord,
            'authoritative_structure_path': rel_path,
            'authoritative_structure_sha256': mmcif_sha,
            'sidecar_paths': [],
        })
    base_snap['instance_mappings'] = all_mappings
    receipt_rel = 'inputs/receipt.json'
    receipt_bytes = canonical_json_bytes({'receipt': 'ok'})
    (canonical_dir / receipt_rel).write_bytes(receipt_bytes)
    native_files.append({
        'relative_path': receipt_rel,
        'sha256': hashlib.sha256(receipt_bytes).hexdigest(),
        'bytes': len(receipt_bytes),
        'media_type': 'application/json',
        'semantic_role': 'receipt',
        'candidate_id': None,
        'backend_coordinates': None,
        'provenance_sha256': hashlib.sha256(receipt_bytes).hexdigest(),
        'related_paths': [],
    })
    native_doc = {
        'schema_name': 'cm_native_artifacts',
        'schema_version': 1,
        'request_id': request_id,
        'backend': 'external_import',
        'settings_sha256': '1' * 64,
        'files': native_files,
    }
    ensemble_doc = {
        'schema_name': 'cm_ensemble',
        'schema_version': 1,
        'request_id': request_id,
        'request_sha256': request_doc['request_sha256'],
        'source_snapshot_sha256': canonical_sha256(base_snap),
        'backend': 'external_import',
        'runtime_identity': 'descriptor-safe-import-v1',
        'container_digest': 'sha256:' + '0' * 64,
        'checkpoint_sha256': '0' * 64,
        'feature_policy_sha256': canonical_sha256(request_doc['feature_policy']),
        'expected_cardinality': 4,
        'expected_coordinates': coords,
        'candidates': ensemble_candidates,
        'native_manifest_path': 'cm_native_artifacts_v1.json',
        'native_manifest_sha256': canonical_sha256(native_doc),
        'warnings': [],
        'omissions': [],
        'terminal_status': 'complete',
        'started_at': '2026-12-01T00:00:00Z',
        'completed_at': '2026-12-01T00:01:00Z',
        'command': ['finalize_import_conformational_mapping.py'],
        'resumable': False,
        'resume_key': '0' * 64,
        'resume_descriptor': None,
    }
    validate_schema('cm_native_artifacts_v1', native_doc)
    validate_schema('cm_ensemble_v1', ensemble_doc)
    (canonical_dir / 'cm_native_artifacts_v1.json').write_bytes(canonical_json_bytes(native_doc))
    (canonical_dir / 'cm_ensemble_v1.json').write_bytes(canonical_json_bytes(ensemble_doc))
    (canonical_dir / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([base_snap]))

    req_dir = tmp_path / 'req'
    req_dir.mkdir()
    request_path = req_dir / 'cm_request_v1.json'
    request_path.write_bytes(canonical_json_bytes(request_doc))
    (req_dir / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([base_snap]))

    # 1. Prepare selects ONLY c0 and c3 (evenly_spaced K=2 of N=4)
    prepared_dir = tmp_path / 'prepared'
    manifest_path = tmp_path / 'prep_manifest.json'
    prep_manifest = preparer.prepare_ensemble_candidates(
        parent_job_id=request_id,
        request_path=request_path,
        snapshots_path=canonical_dir / 'cm_complex_snapshots_v1.json',
        canonical_dir=canonical_dir,
        output_dir=prepared_dir,
        manifest_path=manifest_path,
    )
    assert prep_manifest['status'] == 'partial'
    assert prep_manifest['total_candidates'] == 4
    assert prep_manifest['selected_cardinality'] == 2
    assert prep_manifest['selected_candidate_ids'] == [cids[0], cids[3]]
    assert prep_manifest['skipped_candidate_ids'] == [cids[1], cids[2]]
    assert prep_manifest['excluded_candidate_ids'] == [cids[1], cids[2]]
    assert [c['candidate_id'] for c in prep_manifest['candidates']] == [cids[0], cids[3]]

    # 2. Write Frustratometer outputs ONLY for the 2 selected candidates
    parent_out_dir = tmp_path / 'parent_out'
    parent_out_dir.mkdir()
    receipt_entries = []
    for idx, scored_cid in enumerate([cids[0], cids[3]]):
        out_root = parent_out_dir / 'frustra_children' / scored_cid
        base_val = 0.2 + 0.5 * idx
        scores = {
            ('A', 10, 'G'): {aa: base_val + (0.1 if aa != 'G' else 0.0) for aa in AA_ORDER},
            ('A', 11, 'A'): {aa: -0.6 + 0.3 * idx + (0.2 if aa != 'A' else 0.0) for aa in AA_ORDER},
        }
        _write_native_frustratometer_output(out_root, residue_scores=scores)
        receipt_entries.append({
            'candidate_id': scored_cid,
            'meta': {'candidate_id': scored_cid},
            'status': 'completed',
            'output_dir': str(out_root),
        })
    parent_receipt_path = parent_out_dir / 'frustratometer_parent_receipt.json'
    parent_receipt_path.write_text(json.dumps({
        'schema_name': 'bms_frustratometer_parent_receipt',
        'schema_version': 1,
        'model_id': MODEL_ID,
        'parent_job_id': request_id,
        'parent_workflow_id': 'conformational_mapping',
        'status': 'completed',
        'candidates': receipt_entries,
    }), encoding='utf-8')

    # 3. Postprocess produces partial landscapes, full structure_maps, Stats-Toolkit analysis, and partial summary
    final_result = parent_out_dir / 'final' / 'canonical_result'
    index = postprocessor.postprocess_frustratometer_results(
        request_path=request_path,
        canonical_dir=canonical_dir,
        prepared_dir=prepared_dir,
        preparation_manifest_path=manifest_path,
        parent_receipt_path=parent_receipt_path,
        parent_out_dir=parent_out_dir,
        output_dir=final_result,
    )
    assert len(index['structure_maps']) == 4
    assert [item['candidate_id'] for item in index['landscapes']] == sorted([cids[0], cids[3]])
    assert index['analysis']['source_ensemble_sha256'] == canonical_sha256(ensemble_doc)
    assert index['frustratometer_summary'] == {
        'schema_name': 'cm_frustratometer_summary',
        'schema_version': 1,
        'requiredness': 'optional',
        'status': 'partial',
        'total_candidates': 4,
        'selected_candidate_ids': [cids[0], cids[3]],
        'scored_candidate_ids': [cids[0], cids[3]],
        'skipped_candidate_ids': [cids[1], cids[2]],
        'max_candidates': 2,
        'selection_mode': 'evenly_spaced',
        'exclude_physicality_rejected': False,
    }

    # 4. Persistence admits partial bundle and rejects mismatched landscape coverage
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path}/cm-partial-persist.db')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)()
    try:
        record = await register_prepared_request(
            session,
            job=Job(
                id=request_id, name='partial-run', model_id='conformational_mapping',
                mode='map', status='queued', params={'run_frustratometer': True},
                output_dir=str(parent_out_dir), created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            ),
            principal_id='alice',
            request=request_doc,
            coordinate_plan={
                'coordinate_plan_sha256': 'c' * 64,
                'expected_cardinality': 4,
                'coordinates': coords,
            },
            resume_key='0' * 64,
            capability_sha256='d' * 64,
        )
        bundle = {
            'cm_ensemble_v1': ensemble_doc,
            'cm_native_artifacts_v1': native_doc,
            'cm_structure_maps': index['structure_maps'],
            'cm_frustration_landscapes': index['landscapes'],
            'cm_frustratometer_summary_v1': index['frustratometer_summary'],
            'cm_analysis_v1': index['analysis'],
            'cm_support': index['support'],
            'cm_missingness': index['missingness'],
            'cm_lineage': index['lineage'],
            'cm_derived_files': index['records'],
        }

        # Tampered partial bundle missing a scored landscape must fail closed
        bad_bundle = {**bundle, 'cm_frustration_landscapes': index['landscapes'][:1]}
        with pytest.raises(ConformationalPersistenceError, match='scored_candidate_ids'):
            await ingest_result_bundle(session, record, bundle=bad_bundle, result_root=final_result)

        await ingest_result_bundle(session, record, bundle=bundle, result_root=final_result)
        await session.commit()

        rows = list((await session.execute(
            select(ConformationalMappingRecord).where(ConformationalMappingRecord.request_id == request_id)
        )).scalars().all())
        landscape_keys = sorted(r.record_key for r in rows if r.record_type == 'landscape')
        assert landscape_keys == sorted([cids[0], cids[3]])
        smap_keys = sorted(r.record_key for r in rows if r.record_type == 'structure_map')
        assert smap_keys == sorted(cids)
        summary_rows = [r for r in rows if r.record_type == 'frustratometer_summary']
        assert len(summary_rows) == 1
        assert summary_rows[0].record_key == 'cm_frustratometer_summary_v1'
    finally:
        await session.close()
        await engine.dispose()


def test_real_nextflow_disabled_cm_workflow_skips_frustratometer_and_finalizes_ensemble(
    tmp_path: Path,
) -> None:
    java_bin = _resolve_java17_bin()
    jar = Path(
        os.environ.get('BMS_TEST_NEXTFLOW_JAR')
        or Path.home() / '.nextflow/framework/25.10.1/nextflow-25.10.1-one.jar'
    )
    if not java_bin or not jar.is_file():
        pytest.skip('offline Nextflow JAR and Java 17+ required; no downloads')

    mmcif_bytes = _minimal_mmcif_bytes('nf_disabled')
    src_root = tmp_path / 'src'
    req_root = tmp_path / 'request_root'
    req_root.mkdir()
    request_id = '66666666-6666-4666-8666-666666666666'
    staged, mat, _req_doc, _plan_doc, cid, _snap = _stage_single_import(
        req_root, src_root,
        principal_id='alice', request_id=request_id,
        target_id='t_nf_disabled', mmcif_bytes=mmcif_bytes, requiredness='disabled',
    )

    out_dir = tmp_path / 'nf_out'
    out_dir.mkdir()
    config = tmp_path / 'disabled.config'
    config.write_text(
        NL.join([
            f'params.code_root = {repr(str(REPO_ROOT))}',
            f'params.api_python = {repr(sys.executable)}',
            f'params.out_dir = {repr(str(out_dir))}',
            'process.executor = ' + repr('local'),
            'process.cpus = 1',
            'process.memory = ' + repr('512 MB'),
        ]) + NL,
        encoding='utf-8',
    )
    env = dict(
        os.environ,
        NXF_HOME=str(tmp_path / 'nxf'),
        NXF_VER='25.10.1',
        NXF_OFFLINE='true',
        NXF_DISABLE_CHECK_LATEST='true',
    )
    cmd = [
        java_bin,
        '--add-opens=java.base/java.lang=ALL-UNNAMED',
        '--add-opens=java.base/java.util=ALL-UNNAMED',
        '--add-opens=java.base/java.nio=ALL-UNNAMED',
        '-jar', str(jar),
        '-C', str(config),
        'run', str(REPO_ROOT / 'workflows/conformational_mapping.nf'),
        '-w', str(tmp_path / 'nf_work'),
        '-ansi-log', 'false',
        '--cm_request_path', str(mat.request_path),
        '--run_frustratometer', 'false',
        '--out_dir', str(out_dir),
    ]
    proc = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=180)
    combined = (proc.stdout or '') + (proc.stderr or '')
    assert proc.returncode == 0, combined
    assert 'CanonicalConformationalImport' in combined
    assert 'FinalizeConformationalMappingEnsembleOnly' in combined
    assert 'PrepareConformationalMappingFrustratometer' not in combined
    assert 'SubmitAndWaitFrustratometerChildren' not in combined
    assert 'CanonicalConformationalAnalysisPlane' not in combined

    index_path = out_dir / 'final' / 'conformational_mapping' / 'canonical_import' / 'canonical_result' / 'cm_derived_index_v1.json'
    assert index_path.is_file()
    index = json.loads(index_path.read_text(encoding='utf-8'))
    assert index['landscapes'] == []
    assert index['analysis'] is None
    assert len(index['structure_maps']) == 1
    assert index['frustratometer_summary']['requiredness'] == 'disabled'
    assert index['frustratometer_summary']['status'] == 'skipped'
    assert index['frustratometer_summary']['scored_candidate_ids'] == []
    assert index['frustratometer_summary']['skipped_candidate_ids'] == [cid]


def test_real_nextflow_optional_zero_eligible_and_capped_prepare_branching(
    tmp_path: Path,
) -> None:
    java_bin = _resolve_java17_bin()
    jar = Path(
        os.environ.get('BMS_TEST_NEXTFLOW_JAR')
        or Path.home() / '.nextflow/framework/25.10.1/nextflow-25.10.1-one.jar'
    )
    if not java_bin or not jar.is_file():
        pytest.skip('offline Nextflow JAR and Java 17+ required; no downloads')

    # Build a 2-candidate canonical ensemble where both are physicality-rejected (optional -> skip branch)
    mmcif_bytes = _minimal_mmcif_bytes('nf_opt_zero')
    mmcif_sha = hashlib.sha256(mmcif_bytes).hexdigest()
    request_id = '77777777-7777-4777-8777-777777777777'
    receipt_sha = 'f' * 64
    coords = [
        {
            'backend': 'external_import', 'target_id': 't_opt', 'staged_index': i,
            'source_content_sha256': mmcif_sha, 'staged_receipt_sha256': receipt_sha,
        }
        for i in range(2)
    ]
    cids = [candidate_id(c) for c in coords]
    req_unsigned = {
        'schema_name': 'cm_request', 'schema_version': 1, 'request_id': request_id,
        'backend': 'external_import', 'targets': [{'target_id': 't_opt', 'target_order': 0}],
        'ordered_seeds': [0], 'samples_per_seed': 1,
        'feature_policy': {'mode': 'features_disabled_control_v1'},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _canonical_analysis_policy(),
        'frustratometer_settings': default_cm_frustratometer_settings(),
        'frustratometer_requiredness': 'optional',
        'frustratometer_selection': {
            'max_candidates': 1, 'selection_mode': 'evenly_spaced', 'exclude_physicality_rejected': True,
        },
        'import_receipt_id': receipt_sha,
        'source': {'kind': 'api_submission_v1', 'sha256': '1' * 64},
        'created_by': {'principal_id': 'alice'},
    }
    req_doc = {**req_unsigned, 'request_sha256': canonical_sha256(req_unsigned)}
    req_root = tmp_path / 'req_root'
    req_root.mkdir()
    (req_root / 'cm_request_v1.json').write_bytes(canonical_json_bytes(req_doc))

    canonical_dir = tmp_path / 'canonical_dir'
    (canonical_dir / 'inputs').mkdir(parents=True)
    base_snap = None
    mappings = []
    ens_cands = []
    for idx, (coord, cid) in enumerate(zip(coords, cids, strict=True)):
        rel = f'inputs/c{idx}.cif'
        (canonical_dir / rel).write_bytes(mmcif_bytes)
        snap = build_import_snapshot_from_mmcif(
            mmcif_bytes, target_id='t_opt', candidate_id=cid,
            original_source_path=rel, target_order=0,
        )
        if base_snap is None:
            base_snap = copy.deepcopy(snap)
            base_snap['instance_mappings'] = []
        mappings.extend(snap['instance_mappings'])
        ens_cands.append({
            'candidate_id': cid, 'backend_coordinates': coord,
            'authoritative_structure_path': rel, 'authoritative_structure_sha256': mmcif_sha,
            'sidecar_paths': [], 'physicality': {'status': 'rejected'},
        })
    base_snap['instance_mappings'] = mappings
    (canonical_dir / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([base_snap]))
    (req_root / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([base_snap]))
    ens_doc = {
        'schema_name': 'cm_ensemble', 'schema_version': 1, 'request_id': request_id,
        'request_sha256': req_doc['request_sha256'], 'backend': 'external_import',
        'terminal_status': 'complete', 'expected_cardinality': 2, 'expected_coordinates': coords,
        'candidates': ens_cands, 'native_manifest_path': 'cm_native_artifacts_v1.json',
        'native_manifest_sha256': 'a' * 64, 'source_snapshot_sha256': canonical_sha256(base_snap),
        'resumable': False, 'resume_key': '0' * 64, 'resume_descriptor': None,
    }
    (canonical_dir / 'cm_ensemble_v1.json').write_bytes(canonical_json_bytes(ens_doc))

    out_dir = tmp_path / 'nf_opt_out'
    out_dir.mkdir()
    harness = tmp_path / 'opt_branch_harness.nf'
    mod_path = str(REPO_ROOT / 'modules/conformational_mapping_frustratometer.nf')
    harness.write_text(
        NL.join([
            'nextflow.enable.dsl = 2',
            f'include {{ PrepareConformationalMappingFrustratometer; FinalizeConformationalMappingEnsembleOnly }} from {repr(mod_path)}',
            'workflow {',
            f'    canonicalInputs = Channel.value(tuple({repr(request_id)}, {repr(str(chr(99) + chr(97) + chr(110) + chr(111) + chr(110) + chr(105) + chr(99) + chr(97) + chr(108) + chr(95) + chr(105) + chr(109) + chr(112) + chr(111) + chr(114) + chr(116)))}, file({repr(str(req_root))}), file({repr(str(canonical_dir))})))',
            '    PrepareConformationalMappingFrustratometer(canonicalInputs)',
            '    def split = PrepareConformationalMappingFrustratometer.out.prepared.branch {',
            '        req_id, b_dir, p_dir, p_man ->',
            '        def prep = new groovy.json.JsonSlurper().parse(p_man)',
            '        def clist = (prep.candidates instanceof List) ? prep.candidates : []',
            '        score: !clist.isEmpty()',
            '        skip: clist.isEmpty()',
            '    }',
            '    def skippedInputs = canonicalInputs.join(split.skip.map { req_id, b_dir, p_dir, p_man -> tuple(req_id) }, by: 0)',
            '    FinalizeConformationalMappingEnsembleOnly(skippedInputs)',
            '}',
        ]) + NL,
        encoding='utf-8',
    )
    config = tmp_path / 'opt.config'
    config.write_text(
        NL.join([
            f'params.code_root = {repr(str(REPO_ROOT))}',
            f'params.api_python = {repr(sys.executable)}',
            f'params.out_dir = {repr(str(out_dir))}',
            f'params.job_id = {repr(request_id)}',
            'process.executor = ' + repr('local'),
            'process.cpus = 1',
            'process.memory = ' + repr('512 MB'),
        ]) + NL,
        encoding='utf-8',
    )
    env = dict(
        os.environ,
        NXF_HOME=str(tmp_path / 'nxf_opt'),
        NXF_VER='25.10.1',
        NXF_OFFLINE='true',
        NXF_DISABLE_CHECK_LATEST='true',
    )
    cmd = [
        java_bin,
        '--add-opens=java.base/java.lang=ALL-UNNAMED',
        '--add-opens=java.base/java.util=ALL-UNNAMED',
        '--add-opens=java.base/java.nio=ALL-UNNAMED',
        '-jar', str(jar),
        '-C', str(config),
        'run', str(harness),
        '-w', str(tmp_path / 'nf_opt_work'),
        '-ansi-log', 'false',
    ]
    proc = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=180)
    combined = (proc.stdout or '') + (proc.stderr or '')
    assert proc.returncode == 0, combined
    assert 'PrepareConformationalMappingFrustratometer' in combined
    assert 'FinalizeConformationalMappingEnsembleOnly' in combined
    idx_path = out_dir / 'final' / 'conformational_mapping' / 'canonical_import' / 'canonical_result' / 'cm_derived_index_v1.json'
    assert idx_path.is_file()
    idx = json.loads(idx_path.read_text(encoding='utf-8'))
    assert idx['landscapes'] == []
    assert idx['analysis'] is None
    assert idx['frustratometer_summary']['requiredness'] == 'optional'
    assert idx['frustratometer_summary']['status'] == 'skipped'
    assert idx['frustratometer_summary']['skipped_candidate_ids'] == cids


def test_real_nextflow_capped_optional_workflow_scores_only_selected_subset(
    tmp_path: Path,
) -> None:
    java_bin = _resolve_java17_bin()
    jar = Path(
        os.environ.get('BMS_TEST_NEXTFLOW_JAR')
        or Path.home() / '.nextflow/framework/25.10.1/nextflow-25.10.1-one.jar'
    )
    if not java_bin or not jar.is_file():
        pytest.skip('offline Nextflow JAR and Java 17+ required; no downloads')

    mmcif_bytes = _minimal_mmcif_bytes('nf_capped_two')
    mmcif_sha = hashlib.sha256(mmcif_bytes).hexdigest()
    request_id = '88888888-8888-4888-8888-888888888888'
    receipt_sha = 'd' * 64
    coords = [
        {
            'backend': 'external_import', 'target_id': 't_nf_cap', 'staged_index': i,
            'source_content_sha256': mmcif_sha, 'staged_receipt_sha256': receipt_sha,
        }
        for i in range(2)
    ]
    cids = [candidate_id(c) for c in coords]
    req_unsigned = {
        'schema_name': 'cm_request', 'schema_version': 1, 'request_id': request_id,
        'backend': 'external_import', 'targets': [{'target_id': 't_nf_cap', 'target_order': 0}],
        'ordered_seeds': [0], 'samples_per_seed': 1,
        'feature_policy': {'mode': 'features_disabled_control_v1'},
        'runtime_policy': {'use_default_params': True},
        'analysis_policy': _canonical_analysis_policy(),
        'frustratometer_settings': default_cm_frustratometer_settings(),
        'frustratometer_requiredness': 'optional',
        'frustratometer_selection': {
            'max_candidates': 1, 'selection_mode': 'first_n', 'exclude_physicality_rejected': False,
        },
        'import_receipt_id': receipt_sha,
        'source': {'kind': 'api_submission_v1', 'sha256': '1' * 64},
        'created_by': {'principal_id': 'alice'},
    }
    req_doc = {**req_unsigned, 'request_sha256': canonical_sha256(req_unsigned)}
    req_root = tmp_path / 'req_root'
    req_root.mkdir()
    (req_root / 'cm_request_v1.json').write_bytes(canonical_json_bytes(req_doc))

    canonical_dir = tmp_path / 'canonical_dir'
    (canonical_dir / 'inputs').mkdir(parents=True)
    base_snap = None
    mappings = []
    ens_cands = []
    for idx, (coord, cid) in enumerate(zip(coords, cids, strict=True)):
        rel = f'inputs/c{idx}.cif'
        (canonical_dir / rel).write_bytes(mmcif_bytes)
        snap = build_import_snapshot_from_mmcif(
            mmcif_bytes, target_id='t_nf_cap', candidate_id=cid,
            original_source_path=rel, target_order=0,
        )
        if base_snap is None:
            base_snap = copy.deepcopy(snap)
            base_snap['instance_mappings'] = []
        mappings.extend(snap['instance_mappings'])
        ens_cands.append({
            'candidate_id': cid, 'backend_coordinates': coord,
            'authoritative_structure_path': rel, 'authoritative_structure_sha256': mmcif_sha,
            'sidecar_paths': [],
        })
    base_snap['instance_mappings'] = mappings
    (canonical_dir / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([base_snap]))
    (req_root / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([base_snap]))
    ens_doc = {
        'schema_name': 'cm_ensemble', 'schema_version': 1, 'request_id': request_id,
        'request_sha256': req_doc['request_sha256'], 'source_snapshot_sha256': canonical_sha256(base_snap),
        'backend': 'external_import', 'runtime_identity': 'descriptor-safe-import-v1',
        'container_digest': 'sha256:' + '0' * 64, 'checkpoint_sha256': '0' * 64,
        'feature_policy_sha256': canonical_sha256(req_doc['feature_policy']),
        'expected_cardinality': 2, 'expected_coordinates': coords, 'candidates': ens_cands,
        'native_manifest_path': 'cm_native_artifacts_v1.json', 'native_manifest_sha256': 'a' * 64,
        'warnings': [], 'omissions': [], 'terminal_status': 'complete',
        'started_at': '2026-12-01T00:00:00Z', 'completed_at': '2026-12-01T00:01:00Z',
        'command': ['finalize_import_conformational_mapping.py'],
        'resumable': False, 'resume_key': '0' * 64, 'resume_descriptor': None,
    }
    (canonical_dir / 'cm_ensemble_v1.json').write_bytes(canonical_json_bytes(ens_doc))

    # Pre-create native PyTorch Frustratometer output ONLY for cids[0] (first_n=1)
    out_dir = tmp_path / 'nf_cap_out'
    out_dir.mkdir()
    scored_out = out_dir / 'frustra_children' / cids[0]
    scores = {
        ('A', 10, 'G'): {aa: 0.3 + (0.1 if aa != 'G' else 0.0) for aa in AA_ORDER},
        ('A', 11, 'A'): {aa: -0.5 + (0.2 if aa != 'A' else 0.0) for aa in AA_ORDER},
    }
    _write_native_frustratometer_output(scored_out, residue_scores=scores)
    parent_receipt = out_dir / 'mock_parent_receipt.json'
    parent_receipt.write_text(json.dumps({
        'schema_name': 'bms_frustratometer_parent_receipt',
        'schema_version': 1,
        'model_id': MODEL_ID,
        'parent_job_id': request_id,
        'parent_workflow_id': 'conformational_mapping',
        'status': 'completed',
        'candidates': [{
            'candidate_id': cids[0],
            'meta': {'candidate_id': cids[0]},
            'status': 'completed',
            'output_dir': str(scored_out),
        }],
    }), encoding='utf-8')

    harness = tmp_path / 'capped_branch_harness.nf'
    mod_path = str(REPO_ROOT / 'modules/conformational_mapping_frustratometer.nf')
    harness.write_text(
        NL.join([
            'nextflow.enable.dsl = 2',
            f'include {{ PrepareConformationalMappingFrustratometer; CanonicalConformationalAnalysisPlane; FinalizeConformationalMappingEnsembleOnly }} from {repr(mod_path)}',
            'workflow {',
            f'    canonicalInputs = Channel.value(tuple({repr(request_id)}, {repr(str(chr(99) + chr(97) + chr(110) + chr(111) + chr(110) + chr(105) + chr(99) + chr(97) + chr(108) + chr(95) + chr(105) + chr(109) + chr(112) + chr(111) + chr(114) + chr(116)))}, file({repr(str(req_root))}), file({repr(str(canonical_dir))})))',
            '    PrepareConformationalMappingFrustratometer(canonicalInputs)',
            '    def split = PrepareConformationalMappingFrustratometer.out.prepared.branch {',
            '        req_id, b_dir, p_dir, p_man ->',
            '        def prep = new groovy.json.JsonSlurper().parse(p_man)',
            '        def clist = (prep.candidates instanceof List) ? prep.candidates : []',
            '        if (prep.selected_cardinality != 1 || clist.size() != 1) { error ' + repr('expected 1 selected candidate') + ' }',
            '        score: !clist.isEmpty()',
            '        skip: clist.isEmpty()',
            '    }',
            '    def skippedInputs = canonicalInputs.join(split.skip.map { req_id, b_dir, p_dir, p_man -> tuple(req_id) }, by: 0)',
            '    FinalizeConformationalMappingEnsembleOnly(skippedInputs)',
            '    def scoredInputs = canonicalInputs.join(split.score.map { req_id, b_dir, p_dir, p_man -> tuple(req_id) }, by: 0)',
            '    def prepDir = split.score.map { req_id, b_dir, p_dir, p_man -> p_dir }',
            '    def prepMan = split.score.map { req_id, b_dir, p_dir, p_man -> p_man }',
            f'    CanonicalConformationalAnalysisPlane(scoredInputs, prepDir, prepMan, Channel.value(file({repr(str(parent_receipt))})))',
            '}',
        ]) + NL,
        encoding='utf-8',
    )
    config = tmp_path / 'cap.config'
    config.write_text(
        NL.join([
            f'params.code_root = {repr(str(REPO_ROOT))}',
            f'params.api_python = {repr(sys.executable)}',
            f'params.out_dir = {repr(str(out_dir))}',
            f'params.job_id = {repr(request_id)}',
            'process.executor = ' + repr('local'),
            'process.cpus = 1',
            'process.memory = ' + repr('512 MB'),
        ]) + NL,
        encoding='utf-8',
    )
    env = dict(
        os.environ,
        NXF_HOME=str(tmp_path / 'nxf_cap'),
        NXF_VER='25.10.1',
        NXF_OFFLINE='true',
        NXF_DISABLE_CHECK_LATEST='true',
    )
    cmd = [
        java_bin,
        '--add-opens=java.base/java.lang=ALL-UNNAMED',
        '--add-opens=java.base/java.util=ALL-UNNAMED',
        '--add-opens=java.base/java.nio=ALL-UNNAMED',
        '-jar', str(jar),
        '-C', str(config),
        'run', str(harness),
        '-w', str(tmp_path / 'nf_cap_work'),
        '-ansi-log', 'false',
    ]
    proc = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=180)
    combined = (proc.stdout or '') + (proc.stderr or '')
    assert proc.returncode == 0, combined
    assert 'PrepareConformationalMappingFrustratometer' in combined
    assert 'CanonicalConformationalAnalysisPlane' in combined
    assert 'FinalizeConformationalMappingEnsembleOnly' not in combined
    idx_path = out_dir / 'final' / 'conformational_mapping' / 'canonical_import' / 'canonical_result' / 'cm_derived_index_v1.json'
    assert idx_path.is_file()
    idx = json.loads(idx_path.read_text(encoding='utf-8'))
    assert len(idx['structure_maps']) == 2
    assert [item['candidate_id'] for item in idx['landscapes']] == [cids[0]]
    assert idx['frustratometer_summary']['requiredness'] == 'optional'
    assert idx['frustratometer_summary']['status'] == 'partial'
    assert idx['frustratometer_summary']['scored_candidate_ids'] == [cids[0]]
    assert idx['frustratometer_summary']['skipped_candidate_ids'] == [cids[1]]
