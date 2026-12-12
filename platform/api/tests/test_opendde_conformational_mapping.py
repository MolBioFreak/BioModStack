"""Tests for Conformational Mapping OpenDDE v2 ensemble backend (Slice 2)."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from typing import Any

import pytest

from services.conformational_mapping.contracts import (
    candidate_id,
    canonical_json_bytes,
    canonical_sha256,
    parse_backend_coordinates,
    validate_contract_bundle,
    validate_schema,
)
from services.conformational_mapping.opendde import (
    OPENDDE_CODE_LICENSE,
    OPENDDE_KERNEL_COMMIT,
    OPENDDE_UPSTREAM_COMMIT,
    OPENDDE_V2_CHECKPOINT_REL,
    OPENDDE_WEIGHTS_LICENSE,
    OpenDDEMappingError,
    build_opendde_runtime_bundle,
    build_sealed_opendde_runtime_attestation,
    emit_opendde_coordinate_ledger,
    finalize_opendde,
    snapshot_to_opendde,
    validate_opendde_runtime_attestation,
)
from services.conformational_mapping.persistence import RESULT_CONTRACT_BY_BACKEND
from services.conformational_mapping.request_builder import (
    ConformationalMappingRequestError,
    canonical_msa_params,
    default_cm_opendde_settings,
    materialize_trusted_internal_request,
    validate_request_controls,
)
from services.conformational_mapping.submission import (
    SubmitRequest,
    _bind_runtime_policy,
    cm_job_admission,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_script(name: str):
    path = REPO_ROOT / 'scripts' / name
    spec = importlib.util.spec_from_file_location(f'test_cm_{path.stem}', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sample_snapshot(target_id: str = 'target_1', *, with_ligand_and_bond: bool = False) -> dict[str, Any]:
    entities: list[dict[str, Any]] = [
        {
            'source_entity_id': 'prot_1',
            'entity_type': 'protein',
            'sequence': 'MKTAYIAKQR',
            'count': 1,
            'ordered_instance_ids': ['A'],
            'modifications': [],
        }
    ]
    bonds: list[dict[str, Any]] = []
    if with_ligand_and_bond:
        entities[0]['modifications'] = [{'position': 2, 'modification': 'SEP'}]
        entities.extend([
            {
                'source_entity_id': 'lig_1',
                'entity_type': 'ligand_ccd',
                'ccd': 'ATP',
                'count': 1,
                'ordered_instance_ids': ['L'],
            },
            {
                'source_entity_id': 'ion_1',
                'entity_type': 'ion',
                'ccd': 'MG',
                'count': 1,
                'ordered_instance_ids': ['M'],
            },
        ])
        bonds.append({
            'left': {'instance_id': 'A', 'position': 1, 'atom': 'CB'},
            'right': {'instance_id': 'L', 'position': 1, 'atom': 'C1'},
        })
    base: dict[str, Any] = {
        'schema_name': 'cm_complex_snapshot',
        'schema_version': 1,
        'target_id': target_id,
        'target_order': 0,
        'source_format': 'bms_complex_json',
        'source_sha256': 'a' * 64,
        'entities': entities,
        'bonds': bonds,
        'unsupported_fields': [],
        'admission': {'conversion_omissions': []},
    }
    base['normalized_source_sha256'] = canonical_sha256(base)
    return base


def _canonical_analysis_policy() -> dict[str, Any]:
    return {
        'sign_zero_epsilon': 0.000001,
        'clash_detector_id': 'bms_clash',
        'clash_detector_version': '1',
        'outer_support_minimum': 0.8,
        'inner_support_minimum': 0.6,
        'sign_consistency_minimum': 0.8,
        'clash_free_minimum': 0.9,
        'rank_stability_minimum': 0.6,
        'minimum_common_ranked_universe_size': 3,
    }


def _opendde_request_params(
    *,
    ordered_seeds: list[int] | None = None,
    samples_per_seed: int = 2,
    opendde: dict[str, Any] | None = None,
    feature_policy: dict[str, Any] | None = None,
    runtime_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        'backend': 'opendde_v2_ensemble',
        'targets': [{'target_id': 'target_1', 'target_order': 0}],
        'ordered_seeds': ordered_seeds if ordered_seeds is not None else [101, 202],
        'samples_per_seed': samples_per_seed,
        'feature_policy': feature_policy or {
            'mode': 'regenerate_mutated_protein_v1',
            'protein_msa_enabled': True,
            'templates_enabled': False,
            'rna_msa_enabled': False,
        },
        'runtime_policy': runtime_policy or {'use_default_params': True},
        'analysis_policy': _canonical_analysis_policy(),
        'opendde_snapshot_id': 'snap-opendde-01',
    }
    if opendde is not None:
        params['opendde'] = opendde
    return params


def _minimal_mmcif(
    chain_rows: list[tuple[str, str, str, int, str]],
    bonds: list[tuple[str, int, str, str, int, str]] | None = None,
) -> str:
    lines = [
        'data_opendde_test',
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
    ]
    for idx, (auth_asym, label_asym, comp, seq_id, atom) in enumerate(chain_rows, start=1):
        lines.append(
            f'ATOM {idx} C {atom} . {comp} {label_asym} 1 {seq_id} ? 1.0 2.0 3.0 1.00 85.0 {seq_id} {comp} {auth_asym} {atom} 1'
        )
    if bonds:
        lines.extend([
            'loop_',
            '_struct_conn.ptnr1_auth_asym_id',
            '_struct_conn.ptnr1_auth_seq_id',
            '_struct_conn.ptnr1_label_atom_id',
            '_struct_conn.ptnr2_auth_asym_id',
            '_struct_conn.ptnr2_auth_seq_id',
            '_struct_conn.ptnr2_label_atom_id',
        ])
        for b in bonds:
            lines.append(f'{b[0]} {b[1]} {b[2]} {b[3]} {b[4]} {b[5]}')
    return '\n'.join(lines) + '\n'


def _build_provenance() -> dict[str, Any]:
    return {
        'schema_name': 'opendde_build_provenance',
        'schema_version': 1,
        'v2_only': True,
        'opendde_version': '2.0.0',
        'opendde_kernel_version': '1.0.0',
        'upstream_commit': OPENDDE_UPSTREAM_COMMIT,
        'opendde_kernel_commit': OPENDDE_KERNEL_COMMIT,
    }


class TestOpenDDECMRequestAndSchemas:
    def test_validate_and_materialize_opendde_request(self, tmp_path: Path) -> None:
        params = _opendde_request_params(
            ordered_seeds=[101, 202],
            samples_per_seed=2,
            opendde={'dtype': 'bf16', 'kernel_mode': 'auto', 'cp_size': 2},
            runtime_policy={'use_default_params': False, 'n_cycle': 10, 'n_step': 200},
        )
        validated = validate_request_controls(params)
        assert len(validated.coordinate_plan) == 4
        assert validated.coordinate_plan[0] == {
            'backend': 'opendde_v2_ensemble',
            'target_id': 'target_1',
            'ordered_seed': 101,
            'sample_index': 0,
        }
        assert validated.request_fields['opendde']['checkpoint'] == 'opendde_v2'
        assert validated.request_fields['opendde']['cp_size'] == 2
        assert validated.request_fields['opendde_snapshot_id'] == 'snap-opendde-01'

        materialized = materialize_trusted_internal_request(
            params,
            output_dir=tmp_path / 'req',
            request_id='11111111-1111-4111-8111-111111111111',
            principal_id='local-personal-workflow',
        )
        req_doc = json.loads(materialized.request_path.read_text(encoding='utf-8'))
        plan_doc = json.loads(materialized.coordinate_plan_path.read_text(encoding='utf-8'))
        validate_schema('cm_request_v1', req_doc)
        validate_schema('cm_coordinate_plan_v1', plan_doc)
        assert req_doc['backend'] == 'opendde_v2_ensemble'
        assert plan_doc['expected_cardinality'] == 4

    def test_v1_checkpoint_and_invalid_feature_controls_fail_closed(self) -> None:
        for bad_ckpt in ('opendde_v1', 'opendde', 'opendde_abag', 'opendde_v2_co'):
            with pytest.raises(ConformationalMappingRequestError):
                validate_request_controls(_opendde_request_params(opendde={'checkpoint': bad_ckpt}))

        with pytest.raises(ConformationalMappingRequestError, match='templates_enabled=false'):
            validate_request_controls(_opendde_request_params(feature_policy={
                'mode': 'regenerate_mutated_protein_v1',
                'protein_msa_enabled': True,
                'templates_enabled': True,
                'rna_msa_enabled': False,
            }))
        with pytest.raises(ConformationalMappingRequestError, match='rna_msa_enabled=false'):
            validate_request_controls(_opendde_request_params(feature_policy={
                'mode': 'regenerate_mutated_protein_v1',
                'protein_msa_enabled': True,
                'templates_enabled': False,
                'rna_msa_enabled': True,
            }))

    def test_foreign_backend_fields_rejected(self) -> None:
        bad = _opendde_request_params()
        bad['protenix_snapshot_id'] = 'snap-wrong'
        with pytest.raises(ConformationalMappingRequestError):
            validate_request_controls(bad)

        ptx = {
            'backend': 'protenix_v2_ensemble',
            'targets': [{'target_id': 'target_1', 'target_order': 0}],
            'ordered_seeds': [101],
            'samples_per_seed': 1,
            'feature_policy': {
                'mode': 'regenerate_mutated_protein_v1',
                'protein_msa_enabled': True,
                'templates_enabled': False,
                'rna_msa_enabled': False,
            },
            'runtime_policy': {'use_default_params': True},
            'analysis_policy': _canonical_analysis_policy(),
            'protenix_snapshot_id': 'snap-ptx',
            'opendde': default_cm_opendde_settings(),
        }
        with pytest.raises(ConformationalMappingRequestError):
            validate_request_controls(ptx)

    def test_coordinate_parsing_and_candidate_id_prefix(self) -> None:
        coord = {
            'backend': 'opendde_v2_ensemble',
            'target_id': 'target_1',
            'ordered_seed': 101,
            'sample_index': 0,
        }
        parsed = parse_backend_coordinates(coord)
        assert parsed.backend == 'opendde_v2_ensemble'
        cid = candidate_id(coord)
        assert cid.startswith('cm_ode_target-1_')
        assert RESULT_CONTRACT_BY_BACKEND['opendde_v2_ensemble'] == 'conformational_mapping_opendde_v1'

    def test_msa_params_runtime_policy_and_admission(self) -> None:
        req = _opendde_request_params()
        msa = canonical_msa_params(req)
        assert msa['protenix_use_msa'] is True
        assert msa['protenix_use_template'] is False
        assert msa['protenix_use_rna_msa'] is False
        assert _bind_runtime_policy('opendde_v2_ensemble', {'use_default_params': False, 'n_cycle': 10, 'n_step': 200}) == {
            'use_default_params': False, 'n_cycle': 10, 'n_step': 200,
        }
        admission = cm_job_admission('opendde_v2_ensemble', req)
        assert admission['vram_estimate_mb'] >= 16_000
        submit = SubmitRequest(
            name='OpenDDE CM test',
            backend='opendde_v2_ensemble',
            ordered_seeds=[101],
            samples_per_seed=1,
            feature_policy=req['feature_policy'],
            runtime_policy={'use_default_params': True},
            analysis_policy=_canonical_analysis_policy(),
            registered_snapshot_id='snap-1',
            opendde=default_cm_opendde_settings(),
        )
        assert submit.backend == 'opendde_v2_ensemble'


class TestOpenDDEExecutionSnapshotOneCopy:
    def test_one_copy_checkpoint_measurement_and_wrapper_snapshot(self, tmp_path: Path) -> None:
        snap_mod = _load_script('prepare_opendde_execution_snapshot.py')
        weights_root = tmp_path / 'weights'
        ckpt = weights_root / 'checkpoint' / 'opendde_v2.pt'
        ckpt.parent.mkdir(parents=True)
        ckpt_bytes = b'OPENDDE-V2-CHECKPOINT-FIXTURE-BYTES' * 32
        ckpt.write_bytes(ckpt_bytes)
        ckpt.chmod(0o444)
        ckpt_sha = hashlib.sha256(ckpt_bytes).hexdigest()
        ckpt_stat_before = os.stat(ckpt)

        wrapper = tmp_path / 'run_opendde_inference.py'
        wrapper.write_text('#!/usr/bin/env python3\nprint(1)\n', encoding='utf-8')

        registry_path = tmp_path / 'cm_runtime_registry_v1.json'
        registry_path.write_text(
            json.dumps({
                'schema_name': 'cm_runtime_registry',
                'schema_version': 1,
                'model_id': 'opendde_v2',
                'checkpoint_relative_path': OPENDDE_V2_CHECKPOINT_REL,
                'checkpoint_sha256': ckpt_sha,
            }),
            encoding='utf-8',
        )

        runtime_root = tmp_path / 'execution-snapshot'
        receipt_path = tmp_path / 'execution-snapshot-receipt.json'
        receipt = snap_mod.prepare_execution_snapshot(
            registry_path=registry_path,
            weights_root=weights_root,
            wrapper=wrapper,
            runtime_root=runtime_root,
            receipt_path=receipt_path,
        )
        validate_schema('cm_opendde_execution_snapshot_v1', receipt)
        assert receipt['v2_only'] is True
        assert receipt['checkpoint_name'] == 'opendde_v2'
        assert receipt['checkpoint']['source_path'] == OPENDDE_V2_CHECKPOINT_REL
        assert receipt['checkpoint']['snapshot_path'] == OPENDDE_V2_CHECKPOINT_REL
        assert receipt['checkpoint']['observed_source']['inode'] == ckpt_stat_before.st_ino
        assert not (runtime_root / 'checkpoint').exists()
        assert (runtime_root / 'bms-wrapper' / 'run_opendde_inference.py').is_file()

        verified = snap_mod.verify_execution_snapshot_receipt(
            receipt_path, ckpt, runtime_root / 'bms-wrapper' / 'run_opendde_inference.py'
        )
        assert verified['receipt']['checkpoint_sha256'] == ckpt_sha

    def test_snapshot_rejects_v1_wrong_hash_and_escaped_symlink(self, tmp_path: Path) -> None:
        snap_mod = _load_script('prepare_opendde_execution_snapshot.py')
        weights_root = tmp_path / 'weights'
        ckpt_dir = weights_root / 'checkpoint'
        ckpt_dir.mkdir(parents=True)
        wrapper = tmp_path / 'run_opendde_inference.py'
        wrapper.write_text('print(1)\n', encoding='utf-8')

        v1_reg = tmp_path / 'reg_v1.json'
        v1_reg.write_text(json.dumps({
            'model_id': 'opendde_v2',
            'checkpoint_relative_path': 'checkpoint/opendde.pt',
            'checkpoint_sha256': '0' * 64,
        }))
        with pytest.raises(snap_mod.OpenDDEExecutionSnapshotError, match='v1'):
            snap_mod.prepare_execution_snapshot(
                registry_path=v1_reg,
                weights_root=weights_root,
                wrapper=wrapper,
                runtime_root=tmp_path / 'snap_v1',
                receipt_path=tmp_path / 'rec_v1.json',
            )

        ckpt = ckpt_dir / 'opendde_v2.pt'
        ckpt.write_bytes(b'actual-bytes')
        bad_hash_reg = tmp_path / 'reg_badhash.json'
        bad_hash_reg.write_text(json.dumps({
            'model_id': 'opendde_v2',
            'checkpoint_relative_path': OPENDDE_V2_CHECKPOINT_REL,
            'checkpoint_sha256': 'f' * 64,
        }))
        with pytest.raises(snap_mod.OpenDDEExecutionSnapshotError, match='digest mismatch'):
            snap_mod.prepare_execution_snapshot(
                registry_path=bad_hash_reg,
                weights_root=weights_root,
                wrapper=wrapper,
                runtime_root=tmp_path / 'snap_badhash',
                receipt_path=tmp_path / 'rec_badhash.json',
            )

        outside = tmp_path / 'outside.pt'
        outside.write_bytes(b'outside-bytes')
        ckpt.unlink()
        ckpt.symlink_to(outside)
        esc_reg = tmp_path / 'reg_esc.json'
        esc_reg.write_text(json.dumps({
            'model_id': 'opendde_v2',
            'checkpoint_relative_path': OPENDDE_V2_CHECKPOINT_REL,
            'checkpoint_sha256': hashlib.sha256(b'outside-bytes').hexdigest(),
        }))
        with pytest.raises(snap_mod.OpenDDEExecutionSnapshotError, match='escapes'):
            snap_mod.prepare_execution_snapshot(
                registry_path=esc_reg,
                weights_root=weights_root,
                wrapper=wrapper,
                runtime_root=tmp_path / 'snap_esc',
                receipt_path=tmp_path / 'rec_esc.json',
            )


class TestOpenDDEBundleAttestationAndFinalization:
    def test_lossless_snapshot_conversion_is_unconstrained(self) -> None:
        snap = _sample_snapshot('target_1', with_ligand_and_bond=True)
        task, audit = snapshot_to_opendde(snap, [101, 202])
        assert task['name'] == 'target_1'
        assert task['modelSeeds'] == [101, 202]
        assert 'distance_constraint' not in task
        assert 'constraint' not in task
        assert len(task['sequences']) == 3
        assert task['sequences'][0]['proteinChain']['modifications'] == [{'ptmType': 'CCD_SEP', 'ptmPosition': 2}]
        assert task['sequences'][1]['ligand']['ligand'] == 'CCD_ATP'
        assert task['sequences'][2]['ion']['ion'] == 'MG'
        assert len(task['covalent_bonds']) == 1
        assert audit['schema_name'] == 'cm_opendde_input_composition'

    def test_end_to_end_prepare_ledger_attest_and_finalize(self, tmp_path: Path) -> None:
        snap_mod = _load_script('prepare_opendde_execution_snapshot.py')
        snapshot = _sample_snapshot('target_1', with_ligand_and_bond=True)
        params = _opendde_request_params(ordered_seeds=[101, 202], samples_per_seed=1)
        materialized = materialize_trusted_internal_request(
            params,
            output_dir=tmp_path / 'request',
            request_id='22222222-2222-4222-8222-222222222222',
            principal_id='local-personal-workflow',
        )
        request = json.loads(materialized.request_path.read_text(encoding='utf-8'))
        bundle = build_opendde_runtime_bundle(request, [snapshot])
        assert len(bundle['input']) == 1

        weights_root = tmp_path / 'weights'
        ckpt = weights_root / 'checkpoint' / 'opendde_v2.pt'
        ckpt.parent.mkdir(parents=True)
        ckpt.write_bytes(b'OPENDDE-V2-WEIGHTS' * 16)
        ckpt_sha = hashlib.sha256(ckpt.read_bytes()).hexdigest()

        sif = tmp_path / 'opendde.sif'
        sif.write_bytes(b'FAKE-SIF-IMAGE-PAYLOAD')
        sif_sha = hashlib.sha256(sif.read_bytes()).hexdigest()
        sif_size = sif.stat().st_size

        wrapper_src = tmp_path / 'run_opendde_inference.py'
        wrapper_src.write_text('#!/usr/bin/env python3\nprint(1)\n', encoding='utf-8')

        registry = {
            'schema_name': 'cm_runtime_registry',
            'schema_version': 1,
            'backend_version': '2.0.0',
            'backend_commit': OPENDDE_UPSTREAM_COMMIT,
            'runtime_identity': 'installed-opendde-v2',
            'model_id': 'opendde_v2',
            'weights_license': OPENDDE_WEIGHTS_LICENSE,
            'code_license': OPENDDE_CODE_LICENSE,
            'container_digest': f'sha256:{sif_sha}',
            'checkpoint_sha256': ckpt_sha,
            'expected_checkpoint_sha256': ckpt_sha,
            'checkpoint_relative_path': OPENDDE_V2_CHECKPOINT_REL,
        }
        reg_path = tmp_path / 'cm_runtime_registry_v1.json'
        reg_path.write_text(json.dumps(registry), encoding='utf-8')

        exec_root = tmp_path / 'execution-snapshot'
        exec_receipt = tmp_path / 'execution-snapshot-receipt.json'
        snap_mod.prepare_execution_snapshot(
            registry_path=reg_path,
            weights_root=weights_root,
            wrapper=wrapper_src,
            runtime_root=exec_root,
            receipt_path=exec_receipt,
        )
        wrapper_snap = exec_root / 'bms-wrapper' / 'run_opendde_inference.py'

        image_receipt = tmp_path / 'runtime-image-receipt.json'
        image_receipt.write_text(json.dumps({
            'schema_name': 'cm_runtime_image_receipt',
            'schema_version': 1,
            'status': 'verified_immutable_snapshot',
            'measurement_method': 'sha256',
            'expected_sha256': sif_sha,
            'observed_source': {'sha256': sif_sha, 'bytes': sif_size},
            'verified_snapshot': {'sha256': sif_sha, 'bytes': sif_size},
        }), encoding='utf-8')

        native_root = tmp_path / 'native_opendde'
        runtime_dir = native_root / 'runtime'
        runtime_dir.mkdir(parents=True)
        (runtime_dir / 'input.json').write_bytes(canonical_json_bytes(bundle['input']))
        (runtime_dir / 'feature-policy.json').write_bytes(canonical_json_bytes(request['feature_policy']))
        (runtime_dir / 'process.log').write_text('opendde complete\n', encoding='utf-8')
        (runtime_dir / 'config.json').write_bytes(canonical_json_bytes({'runtime_policy': request['runtime_policy']}))
        (runtime_dir / 'composition-audit.json').write_bytes(canonical_json_bytes(bundle['composition_audits']))
        (runtime_dir / 'coordinate-context.json').write_bytes(canonical_json_bytes(bundle['coordinate_context']))
        (runtime_dir / 'preprocessing-record.json').write_text('{}', encoding='utf-8')
        (runtime_dir / 'msa-record.json').write_text('{}', encoding='utf-8')
        (runtime_dir / 'template-record.json').write_text('{}', encoding='utf-8')
        (runtime_dir / 'runtime-image-receipt.json').write_bytes(image_receipt.read_bytes())
        (runtime_dir / 'execution-snapshot-receipt.json').write_bytes(exec_receipt.read_bytes())

        cif_text = _minimal_mmcif(
            [
                ('A', 'A', 'MET', 1, 'CB'),
                ('A', 'A', 'SEP', 2, 'CA'),
                ('L', 'B', 'ATP', 1, 'C1'),
                ('M', 'C', 'MG', 1, 'MG'),
            ],
            bonds=[('A', 1, 'CB', 'L', 1, 'C1')],
        )
        for seed in (101, 202):
            pred_dir = native_root / 'predictions' / 'target_1' / f'seed_{seed}' / 'predictions'
            pred_dir.mkdir(parents=True)
            (pred_dir / 'target_1_sample_0.cif').write_text(cif_text, encoding='utf-8')
            (pred_dir / 'target_1_summary_confidence_sample_0.json').write_text(
                json.dumps({'plddt': 88.4, 'gpde': 1.2, 'ptm': 0.85, 'iptm': 0.81, 'ranking_score': 0.84}),
                encoding='utf-8',
            )
            (pred_dir / 'target_1_full_data_sample_0.json').write_text(
                json.dumps({'atom_plddt': [88.4], 'token_pair_pae': [[0.5]]}),
                encoding='utf-8',
            )

        ledger_records = emit_opendde_coordinate_ledger(
            request,
            bundle['coordinate_context'],
            native_root,
            native_root / 'cm_opendde_coordinate_ledger_v1.jsonl',
        )
        assert len(ledger_records) == 2

        global_artifacts = [
            {'semantic_role': 'runtime_input', 'relative_path': 'runtime/input.json'},
            {'semantic_role': 'feature_policy', 'relative_path': 'runtime/feature-policy.json'},
            {'semantic_role': 'log', 'relative_path': 'runtime/process.log'},
            {'semantic_role': 'runtime_config', 'relative_path': 'runtime/config.json'},
            {'semantic_role': 'composition_audit', 'relative_path': 'runtime/composition-audit.json'},
            {'semantic_role': 'coordinate_ledger', 'relative_path': 'cm_opendde_coordinate_ledger_v1.jsonl'},
            {'semantic_role': 'coordinate_context', 'relative_path': 'runtime/coordinate-context.json'},
            {'semantic_role': 'preprocessing_record', 'relative_path': 'runtime/preprocessing-record.json'},
            {'semantic_role': 'msa_record', 'relative_path': 'runtime/msa-record.json'},
            {'semantic_role': 'template_record', 'relative_path': 'runtime/template-record.json'},
            {'semantic_role': 'runtime_attestation', 'relative_path': 'runtime/opendde-runtime-attestation.json'},
            {'semantic_role': 'runtime_image_receipt', 'relative_path': 'runtime/runtime-image-receipt.json'},
            {'semantic_role': 'execution_snapshot_receipt', 'relative_path': 'runtime/execution-snapshot-receipt.json'},
        ]
        attestation = build_sealed_opendde_runtime_attestation(
            registry=registry,
            image_receipt_path=image_receipt,
            runtime_image=sif,
            checkpoint=ckpt,
            build_provenance=_build_provenance(),
            wrapper=wrapper_snap,
            execution_receipt_path=exec_receipt,
            command=['run_opendde_inference.py', '--checkpoint', 'opendde_v2'],
            global_artifacts=global_artifacts,
            started_at='2026-12-01T00:00:00Z',
            completed_at='2026-12-01T00:01:00Z',
        )
        (runtime_dir / 'opendde-runtime-attestation.json').write_bytes(canonical_json_bytes(attestation))
        validate_opendde_runtime_attestation(attestation)
        assert attestation['weights_license'] == OPENDDE_WEIGHTS_LICENSE
        assert attestation['v2_only'] is True

        out_dir = tmp_path / 'canonical_opendde'
        native_manifest, ensemble_manifest = finalize_opendde(
            request, [snapshot], native_root, out_dir, attestation
        )
        assert ensemble_manifest['backend'] == 'opendde_v2_ensemble'
        assert ensemble_manifest['expected_cardinality'] == 2
        assert len(ensemble_manifest['candidates']) == 2
        assert (out_dir / 'cm_native_artifacts_v1.json').is_file()
        assert (out_dir / 'cm_ensemble_v1.json').is_file()
        validate_contract_bundle({'cm_ensemble_v1': ensemble_manifest, 'cm_native_artifacts_v1': native_manifest})

        bad_attest = copy.deepcopy(attestation)
        bad_attest['weights_license'] = 'MIT'
        with pytest.raises(OpenDDEMappingError):
            validate_opendde_runtime_attestation(bad_attest)


def test_emit_coordinate_ledger_allows_opendde_preprocessed_metadata(tmp_path: Path) -> None:
    params = _opendde_request_params(ordered_seeds=[101], samples_per_seed=1)
    materialize_trusted_internal_request(
        params,
        output_dir=tmp_path / 'req',
        request_id='33333333-3333-4333-8333-333333333333',
    )
    request = json.loads((tmp_path / 'req' / 'cm_request_v1.json').read_text(encoding='utf-8'))
    native_root = tmp_path / 'native_opendde'
    pred_dir = native_root / 'predictions' / 'target_1' / 'seed_101' / 'predictions'
    pred_dir.mkdir(parents=True)
    (pred_dir / 'target_1_sample_0.cif').write_text('data_target_1\n#\n', encoding='utf-8')
    (pred_dir / 'target_1_summary_confidence_sample_0.json').write_text(json.dumps({'plddt': 90.0}), encoding='utf-8')
    (pred_dir / 'target_1_full_data_sample_0.json').write_text(json.dumps({'token_pair_pae': [[0.0]]}), encoding='utf-8')
    prep_dir = native_root / 'predictions' / '.opendde_preprocessed'
    prep_dir.mkdir(parents=True)
    (prep_dir / 'jobs_rank0.json').write_text(json.dumps([{'name': 'target_1'}]), encoding='utf-8')

    ctx = {'schema_name': 'cm_opendde_coordinate_context', 'schema_version': 1, 'target_by_pdb_id': {'target_1': 'target_1'}}
    ledger = tmp_path / 'ledger.jsonl'
    records = emit_opendde_coordinate_ledger(request, ctx, native_root, ledger)
    assert len(records) == 1
    assert ledger.is_file()

    (pred_dir / 'target_1_sample_99.cif').write_text('data_stray\n#\n', encoding='utf-8')
    with pytest.raises(OpenDDEMappingError, match='unexpected extra files'):
        emit_opendde_coordinate_ledger(request, ctx, native_root, tmp_path / 'ledger2.jsonl')


def test_cm_opendde_rejects_multigpu_cp_with_kernel_mode_zero() -> None:
    from services.conformational_mapping.request_builder import _normalize_opendde_settings

    with pytest.raises(
        ConformationalMappingRequestError,
        match=r'Multi-GPU context parallelism \(opendde\.cp_size > 1\) requires opendde\.kernel_mode != 0',
    ):
        _normalize_opendde_settings({'cp_size': 2, 'kernel_mode': '0'})

    with pytest.raises(
        ConformationalMappingRequestError,
        match=r'Multi-GPU context parallelism \(opendde\.cp_size > 1\) requires opendde\.kernel_mode != 0',
    ):
        validate_request_controls(_opendde_request_params(opendde={'cp_size': 2, 'kernel_mode': '0'}))

    # Allowed combinations
    ok_auto = validate_request_controls(_opendde_request_params(opendde={'cp_size': 2, 'kernel_mode': 'auto'}))
    assert ok_auto.request_fields['opendde']['cp_size'] == 2
    assert ok_auto.request_fields['opendde']['kernel_mode'] == 'auto'

    ok_one = validate_request_controls(_opendde_request_params(opendde={'cp_size': 2, 'kernel_mode': '1'}))
    assert ok_one.request_fields['opendde']['cp_size'] == 2
    assert ok_one.request_fields['opendde']['kernel_mode'] == '1'

    ok_single_zero = validate_request_controls(_opendde_request_params(opendde={'cp_size': 1, 'kernel_mode': '0'}))
    assert ok_single_zero.request_fields['opendde']['cp_size'] == 1
    assert ok_single_zero.request_fields['opendde']['kernel_mode'] == '0'


def test_build_runtime_attestation_fails_closed_against_pinned_or_expected_checkpoint(tmp_path: Path) -> None:
    attest_mod = _load_script('attest_opendde_runtime.py')
    snap_mod = _load_script('prepare_opendde_execution_snapshot.py')

    weights_root = tmp_path / 'weights'
    ckpt = weights_root / 'checkpoint' / 'opendde_v2.pt'
    ckpt.parent.mkdir(parents=True)
    ckpt.write_bytes(b'FORGED-OPENDDE-V2-BYTES' * 16)
    forged_sha = hashlib.sha256(ckpt.read_bytes()).hexdigest()

    sif = tmp_path / 'opendde.sif'
    sif.write_bytes(b'FAKE-SIF-IMAGE-PAYLOAD')
    sif_sha = hashlib.sha256(sif.read_bytes()).hexdigest()
    sif_size = sif.stat().st_size

    wrapper_src = tmp_path / 'run_opendde_inference.py'
    wrapper_src.write_text('#!/usr/bin/env python3\nprint(1)\n', encoding='utf-8')

    forged_registry = {
        'schema_name': 'cm_runtime_registry',
        'schema_version': 1,
        'backend_version': '2.0.0',
        'backend_commit': OPENDDE_UPSTREAM_COMMIT,
        'runtime_identity': 'installed-opendde-v2',
        'model_id': 'opendde_v2',
        'weights_license': OPENDDE_WEIGHTS_LICENSE,
        'code_license': OPENDDE_CODE_LICENSE,
        'container_digest': f'sha256:{sif_sha}',
        'checkpoint_sha256': forged_sha,
        'checkpoint_relative_path': OPENDDE_V2_CHECKPOINT_REL,
    }
    reg_path = tmp_path / 'cm_runtime_registry_v1.json'
    reg_path.write_text(json.dumps(forged_registry), encoding='utf-8')

    exec_root = tmp_path / 'execution-snapshot'
    exec_receipt = tmp_path / 'execution-snapshot-receipt.json'
    snap_mod.prepare_execution_snapshot(
        registry_path=reg_path,
        weights_root=weights_root,
        wrapper=wrapper_src,
        runtime_root=exec_root,
        receipt_path=exec_receipt,
    )
    wrapper_snap = exec_root / 'bms-wrapper' / 'run_opendde_inference.py'

    image_receipt = tmp_path / 'runtime-image-receipt.json'
    image_receipt.write_text(json.dumps({
        'schema_name': 'cm_runtime_image_receipt',
        'schema_version': 1,
        'status': 'verified_immutable_snapshot',
        'measurement_method': 'sha256',
        'expected_sha256': sif_sha,
        'observed_source': {'sha256': sif_sha, 'bytes': sif_size},
        'verified_snapshot': {'sha256': sif_sha, 'bytes': sif_size},
    }), encoding='utf-8')

    # Forged checkpoint_sha256 matching disk bytes must fail closed against PINNED_CHECKPOINTS
    with pytest.raises(attest_mod.OpenDDERuntimeAttestationError, match='pinned'):
        attest_mod.build_runtime_attestation(
            registry=forged_registry,
            image_receipt_path=image_receipt,
            runtime_image=sif,
            checkpoint=ckpt,
            build_provenance=_build_provenance(),
            wrapper=wrapper_snap,
            execution_receipt_path=exec_receipt,
        )

    # Mismatched expected_checkpoint_sha256 must also fail closed
    with pytest.raises(attest_mod.OpenDDERuntimeAttestationError, match='pinned'):
        attest_mod.build_runtime_attestation(
            registry={**forged_registry, 'expected_checkpoint_sha256': '0' * 64},
            image_receipt_path=image_receipt,
            runtime_image=sif,
            checkpoint=ckpt,
            build_provenance=_build_provenance(),
            wrapper=wrapper_snap,
            execution_receipt_path=exec_receipt,
        )

    # Mismatched registry checkpoint_sha256 must still fail closed even if expected_checkpoint_sha256 matches
    with pytest.raises(attest_mod.OpenDDERuntimeAttestationError, match='differs from registry'):
        attest_mod.build_runtime_attestation(
            registry={
                **forged_registry,
                'checkpoint_sha256': 'f' * 64,
                'expected_checkpoint_sha256': forged_sha,
            },
            image_receipt_path=image_receipt,
            runtime_image=sif,
            checkpoint=ckpt,
            build_provenance=_build_provenance(),
            wrapper=wrapper_snap,
            execution_receipt_path=exec_receipt,
        )


def test_runtime_registry_opendde_v2_rejects_unpinned_checkpoint_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException
    from services.conformational_mapping import submission as cm_submission

    weights_root = tmp_path / 'weights'
    ckpt = weights_root / 'opendde' / 'checkpoint' / 'opendde_v2.pt'
    ckpt.parent.mkdir(parents=True)
    wrong_bytes = b'WRONG-OPENDDE-V2-CHECKPOINT-BYTES'
    ckpt.write_bytes(wrong_bytes)
    wrong_sha = hashlib.sha256(wrong_bytes).hexdigest()

    fake_img_digest = 'a' * 64
    monkeypatch.setattr(cm_submission, '_registered_image_digest', lambda selector: fake_img_digest)
    monkeypatch.setattr(cm_submission, 'get_weights_root', lambda: weights_root)

    with pytest.raises(HTTPException) as exc_info:
        cm_submission.runtime_registry('opendde_v2_ensemble', run_frustratometer=False)
    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == 'registered OpenDDE v2 checkpoint digest does not match pinned opendde_v2.pt'

    # Matching pinned digest succeeds and emits expected_checkpoint_sha256
    monkeypatch.setattr(cm_submission, 'PINNED_OPENDDE_V2_SHA256', wrong_sha)
    reg = cm_submission.runtime_registry('opendde_v2_ensemble', run_frustratometer=False)
    assert reg['checkpoint_sha256'] == wrong_sha
    assert reg['expected_checkpoint_sha256'] == wrong_sha
    assert reg['container_digest'] == f'sha256:{fake_img_digest}'
