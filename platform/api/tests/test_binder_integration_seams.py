from __future__ import annotations

from pathlib import Path

import yaml

from services.opendde_design_service import (
    OpenDDEBackboneDesignSettings,
    _canonicalize_params,
    validate_backbone_design_params,
)


REPO_ROOT = Path(__file__).resolve().parents[3]


def test_opendde_model_number_forwarded_in_nextflow_service() -> None:
    nf_text = (REPO_ROOT / 'platform/api/services/nextflow.py').read_text(encoding='utf-8')
    assert "'opendde_target_model_number': 'opendde_target_model_number'" in nf_text
    assert "'opendde_motif_model_number': 'opendde_motif_model_number'" in nf_text


def test_opendde_design_service_accepts_and_canonicalizes_model_numbers() -> None:
    parsed = OpenDDEBackboneDesignSettings(
        opendde_design_task='binder_design',
        opendde_target_structure_path='inputs/target.cif',
        opendde_target_model_number=2,
        opendde_motif_structure_path='inputs/motif.cif',
        opendde_motif_model_number=3,
    )
    assert parsed.opendde_target_model_number == 2
    assert parsed.opendde_motif_model_number == 3
    canon = _canonicalize_params({
        'opendde_design_task': 'binder_design',
        'opendde_target_structure_path': 'inputs/target.cif',
        'opendde_target_model_number': 2,
        'opendde_motif_structure_path': 'inputs/motif.cif',
        'opendde_motif_model_number': 3,
    })
    assert canon['target_model_number'] == 2
    assert canon['motif_model_number'] == 3
    assert validate_backbone_design_params({
        'opendde_checkpoint': 'opendde_v2_co',
        'opendde_design_task': 'binder_design',
        'opendde_target_lengths': '60',
        'opendde_target_structure_path': 'inputs/target.cif',
        'opendde_target_model_number': 2,
        'opendde_target_chains': 'A',
    }) == []


def test_protein_modification_experimental_yaml_has_opendde_model_number_parity() -> None:
    exp_cfg = yaml.safe_load(
        (REPO_ROOT / 'platform/api/config/models/protein_modification_experimental.yaml').read_text(encoding='utf-8')
    )
    de_novo = next(m for m in exp_cfg['modes'] if m['id'] == 'de_novo_design')
    assert 'opendde_target_model_number' in de_novo['params']
    assert 'opendde_motif_model_number' in de_novo['params']
    param_names = {p['name'] for p in exp_cfg['params']}
    assert {'opendde_target_model_number', 'opendde_motif_model_number'} <= param_names
