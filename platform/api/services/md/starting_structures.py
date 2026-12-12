from __future__ import annotations

import copy

import base64
import codecs
import hashlib
import io
import json
import math
import os
import re
import stat
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Mapping
from urllib.parse import quote

import Bio
import httpx
import rfc8785
from Bio.PDB import MMCIFIO, MMCIFParser, PDBParser
from Bio.PDB.MMCIF2Dict import MMCIF2Dict
from pydantic import BaseModel, ConfigDict, Field, StrictStr, StrictInt, StrictFloat, model_validator, model_serializer
from sqlalchemy import select

from scripts.bms_md.chemistry.prepare import profile_preparation_owner
from services.md.chemistry_catalog import (
    cphmd_backend_for_profile,
    effective_profile_preparation_owner,
)

from database import Design, Job, MdRun
from schemas import CandidateRef
from paths import get_allowed_roots, get_inputs_dir, resolve_runtime_data_path, to_allowed_relative

MAX_STARTING_STRUCTURE_BYTES = 100 * 1024 * 1024
HASH_CHUNK_BYTES = 1024 * 1024
MAX_STRUCTURE_LINE_CHARS = 1024 * 1024
API_ROOT = Path(__file__).resolve().parents[2]
MANAGED_FIXTURE_CATALOG = API_ROOT / "config" / "md_admitted_structures_v1.json"
SOURCE_KINDS = Literal[
    "rcsb",
    "design",
    "upload",
    "managed_fixture",
    "prior_md_input",
    "server_file",
    "candidate",
    "cm_candidate",
]
PUBLIC_STRUCTURE_FORMAT = Literal["pdb", "cif"]
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ARCHIVE_MAGICS = (b"PK\x03\x04", b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00", b"Rar!")
_MAX_SERVER_FILE_INVENTORY_ENTRIES = 5000


class StartingStructureError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(message)


class _ClosedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, populate_by_name=True)


class StartingStructureSourceRef(_ClosedModel):
    kind: SOURCE_KINDS
    id: str = Field(min_length=1, max_length=256)
    candidate_ref: CandidateRef | None = None
    cm_candidate_id: str | None = Field(default=None, min_length=1, max_length=256)
    model_number: int | None = None
    snapshot_job_id: str | None = None

    @model_serializer(mode="wrap")
    def source_wire(self, handler):
        data = handler(self)
        for field in ("candidate_ref", "cm_candidate_id", "model_number", "snapshot_job_id"):
            if data.get(field) is None:
                data.pop(field, None)
        return data

    @model_validator(mode="after")
    def exact_candidate(self):
        if self.kind == "candidate":
            if self.candidate_ref is None or self.id != self.candidate_ref.job_id:
                raise ValueError("Candidate source must name its exact owning Job")
            if self.candidate_ref.kind not in {"design", "native_document"}:
                raise ValueError("Select a structure document, not a sequence or observation")
        elif self.candidate_ref is not None:
            raise ValueError("candidate_ref belongs to candidate sources")
        if self.kind == "cm_candidate":
            if self.cm_candidate_id is None or not self.cm_candidate_id.strip():
                raise ValueError("cm_candidate source requires cm_candidate_id")
        elif self.cm_candidate_id is not None:
            raise ValueError("cm_candidate_id belongs to cm_candidate sources")
        return self


class StartingStructureInspectRequest(_ClosedModel):
    source_ref: StartingStructureSourceRef
    chemistry_profile_id: str | None = Field(default=None, min_length=1, max_length=96)


class StartingStructureIdentity(_ClosedModel):
    label: str
    format: PUBLIC_STRUCTURE_FORMAT
    size_bytes: int = Field(ge=1, le=MAX_STARTING_STRUCTURE_BYTES)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    pdb_id: str | None
    producer_job_id: str | None
    design_id: str | None


class StartingStructureViewer(_ClosedModel):
    url: str
    format: PUBLIC_STRUCTURE_FORMAT
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class StartingStructureParser(_ClosedModel):
    name: Literal["biopython"] = "biopython"
    version: str


class StartingStructureInspectionSummary(_ClosedModel):
    model_count: int = Field(ge=1)
    chains: list[str]
    atom_count: int = Field(ge=1)
    hetero_components: list[str]
    parser: StartingStructureParser


class StartingStructureAdmission(_ClosedModel):
    state: Literal["profile_required", "admitted", "blocked"]
    profile_id: str | None
    code: str | None
    message: str


class StartingStructureInspection(_ClosedModel):
    schema_version: Literal["bms.md.starting-structure-inspection.v1"]
    source_ref: StartingStructureSourceRef
    identity: StartingStructureIdentity
    viewer: StartingStructureViewer
    inspection: StartingStructureInspectionSummary
    admission: StartingStructureAdmission


class StartingStructureServerFile(_ClosedModel):
    id: str = Field(min_length=1, max_length=256)
    label: str
    format: PUBLIC_STRUCTURE_FORMAT
    size_bytes: int = Field(
        ge=1,
        le=MAX_STARTING_STRUCTURE_BYTES,
        alias="bytes",
        serialization_alias="bytes",
    )


class StartingStructureServerFilePage(_ClosedModel):
    items: list[StartingStructureServerFile]
    next_cursor: str | None
    count: int = Field(ge=0)


class PredictionSourceFailure(_ClosedModel):
    code: str
    message: str


class PredictionSourceJob(_ClosedModel):
    id: str
    name: str
    status: Literal[
        "queued", "preparing", "running", "awaiting_input", "completed", "failed", "cancelled"
    ]
    model_id: str
    mode: str
    created_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    failure: PredictionSourceFailure | None


class PredictionSourceMetrics(_ClosedModel):
    plddt: float | None
    ptm: float | None
    iptm: float | None
    confidence: float | None


class PredictionSourceCandidate(_ClosedModel):
    source_ref: StartingStructureSourceRef
    name: str
    format: PUBLIC_STRUCTURE_FORMAT
    eligible: bool
    blocker_code: str | None
    metrics: PredictionSourceMetrics
    created_at: datetime | None


class PredictionSourceCandidatePage(_ClosedModel):
    schema_version: Literal["bms.md.prediction-source-candidates.v1"]
    job: PredictionSourceJob
    candidates: list[PredictionSourceCandidate]
    next_cursor: str | None


def _default_guided_box_type(profile_id: str | None) -> Literal["cubic", "triclinic", "dodecahedron", "octahedron"]:
    if cphmd_backend_for_profile(profile_id) is not None:
        return "cubic"
    return "octahedron" if effective_profile_preparation_owner(profile_id) == "amber" else "dodecahedron"


def _default_guided_padding_nm(profile_id: str | None) -> float:
    return 1.5 if cphmd_backend_for_profile(profile_id) is not None else 1.0


def _validate_ph_controls(
    *,
    ph: float | None,
    ph_values: list[float] | None,
    titratable_groups: list[str] | None,
) -> None:
    if ph is not None:
        if isinstance(ph, bool) or not math.isfinite(float(ph)) or not (0.0 <= float(ph) <= 14.0):
            raise ValueError("ph must be a finite number between 0 and 14")
    if ph_values is not None:
        seen_ids: set[str] = set()
        for value in ph_values:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ValueError("ph_values entries must be finite numbers between 0 and 14")
            fval = float(value)
            if not (0.0 <= fval <= 14.0):
                raise ValueError("ph_values entries must be between 0 and 14")
            wid = f"ph_{fval:g}"
            if wid in seen_ids:
                raise ValueError(f"duplicate pH value in ph_values: {fval:g}")
            seen_ids.add(wid)
    if titratable_groups is not None:
        for group in titratable_groups:
            if not isinstance(group, str) or not group.strip():
                raise ValueError("titratable_groups entries must be non-empty strings")


def _build_cphmd_preparation(
    *,
    backend: str,
    box_type: str,
    padding_nm: float,
    salt_molar: float,
    neutralize: bool,
    ph: float,
    titratable_groups: list[str] | None = None,
) -> dict[str, Any]:
    constant_ph: dict[str, Any] = {
        "backend": backend,
        "ph": float(ph),
    }
    if titratable_groups:
        cleaned = [str(item).strip() for item in titratable_groups if str(item).strip()]
        if cleaned:
            constant_ph["titratable_groups"] = cleaned
    if backend == "fmm":
        constant_ph["fmm_tree_depth"] = 3
        constant_ph["fmm_multipole_order"] = 8
    return {
        "box_type": box_type,
        "padding_nm": float(padding_nm),
        "salt_molar": float(salt_molar),
        "neutralize": bool(neutralize),
        "ph": float(ph),
        "protonation_method": "cphmd",
        "constant_ph": constant_ph,
    }


def _build_cphmd_windows(
    ph_values: list[float] | None,
    *,
    backend: str,
    stage_names: list[str],
) -> list[dict[str, Any]] | None:
    if not ph_values or len(ph_values) < 2:
        return None
    mdp_key = "constantph-fixed-ph" if backend == "fmm" else "lambda-dynamics-simulation-ph"
    dynamic_stages = [name for name in stage_names if name not in {"em", "minimization"}]
    return [
        {
            "id": f"ph_{float(val):g}",
            "ph": float(val),
            "mdp": {stage_name: {mdp_key: float(val)} for stage_name in dynamic_stages},
        }
        for val in ph_values
    ]


def _build_cphmd_v3_stages(
    *,
    backend: str,
    ph: float,
    minimization_steps: int,
    minimization_emtol: float,
    nvt_steps: int,
    npt_steps: int,
    production_steps: int,
    timestep_fs: float,
    temperature_k: float,
    pressure_bar: float,
    trajectory_interval_steps: int,
    energy_interval_steps: int,
    checkpoint_interval_minutes: float,
    random_seed: int,
    force_field_family: str,
) -> list[dict[str, Any]]:
    from scripts.bms_md.native_config import (
        _nonbonded_mdp,
        _nstcalcenergy_for,
        build_guided_v3_stages,
        replica_seed,
    )

    if backend == "phbuilder":
        stages = build_guided_v3_stages(
            minimization_steps=minimization_steps,
            minimization_emtol=minimization_emtol,
            nvt_steps=nvt_steps,
            npt_steps=npt_steps,
            production_steps=production_steps,
            timestep_fs=timestep_fs,
            temperature_k=temperature_k,
            pressure_bar=pressure_bar,
            trajectory_interval_steps=trajectory_interval_steps,
            energy_interval_steps=energy_interval_steps,
            checkpoint_interval_minutes=checkpoint_interval_minutes,
            random_seed=random_seed,
            replica_index=0,
            force_field_family=force_field_family,
        )
        for stage in stages:
            if stage["name"] == "minimization":
                stage["name"] = "em"
            else:
                stage["mdp"].update(
                    {
                        "lambda-dynamics": "yes",
                        "lambda-dynamics-simulation-ph": float(ph),
                    }
                )
        return stages

    # FMM constant-pH stages: em, equil_lambda, equil_structure, production
    dt_ps = round(float(timestep_fs) / 1000.0, 6)
    nonbonded = {
        **_nonbonded_mdp(force_field_family),
        "coulombtype": "FMM",
        "fmm-override-tree-depth": 3,
        "fmm-override-multipole-order": 8,
    }
    cphmd_mdp: dict[str, Any] = {
        "constantph-enable": "yes",
        "lambda-updater-enable": "yes",
        "constantph-mode": "dynamics",
        "constantph-ph-mode": "fixed",
        "constantph-fixed-ph": float(ph),
        "constantph-output-lambda-as-protonation": "yes",
    }
    em_nb = {k: v for k, v in nonbonded.items() if k != "DispCorr"}

    def _fmm_dynamics(steps: int, nstenergy: int, nstxout_compressed: int, *, first: bool) -> dict[str, Any]:
        nstenergy = max(1, int(nstenergy))
        mdp: dict[str, Any] = {
            "integrator": "md",
            "dt": dt_ps,
            "nsteps": int(steps),
            **nonbonded,
            **cphmd_mdp,
            "constraints": "h-bonds",
            "constraint-algorithm": "lincs",
            "lincs-iter": 1,
            "lincs-order": 4,
            "tcoupl": "V-rescale",
            "tc-grps": "System",
            "tau-t": 1.0,
            "ref-t": float(temperature_k),
            "nstxout": 0,
            "nstvout": 0,
            "nstfout": 0,
            "nstxout-compressed": max(1, int(nstxout_compressed)),
            "compressed-x-grps": "System",
            "nstcalcenergy": _nstcalcenergy_for(nstenergy),
            "nstenergy": nstenergy,
            "nstlog": nstenergy,
        }
        if first:
            mdp.update(
                {
                    "continuation": "no",
                    "gen-vel": "yes",
                    "gen-temp": float(temperature_k),
                    "gen-seed": replica_seed(random_seed, 0),
                }
            )
        else:
            mdp.update({"continuation": "yes", "gen-vel": "no"})
        return mdp

    nvt_nstenergy = max(1, int(nvt_steps) // 100)
    npt_nstenergy = max(1, int(npt_steps) // 100)
    equil_lambda_mdp = _fmm_dynamics(nvt_steps, nvt_nstenergy, max(1, int(nvt_steps) // 10), first=True)
    equil_lambda_mdp.update(
        {
            "define": "-DPOSRES",
            "pcoupl": "no",
            "constantph-bias-initial-barrier": 1.0,
        }
    )
    equil_structure_mdp = _fmm_dynamics(npt_steps, npt_nstenergy, max(1, int(npt_steps) // 10), first=False)
    equil_structure_mdp.update(
        {
            "pcoupl": "no",
            "constantph-bias-initial-barrier": 6.0,
        }
    )
    production_mdp = _fmm_dynamics(production_steps, energy_interval_steps, trajectory_interval_steps, first=False)
    production_mdp.update(
        {
            "pcoupl": "no",
            "constantph-bias-initial-barrier": 6.0,
            "constantph-online-well-position-adjustment": "yes",
            "constantph-online-barrier-height-adjustment": "yes",
            "constantph-target-protonation-in-transition-fraction": 0.15,
            "constantph-target-tautomer-in-transition-fraction": 0.15,
            "constantph-in-transition-fraction-tolerance": 0.05,
        }
    )
    return [
        {
            "name": "em",
            "mdp": {
                "integrator": "steep",
                "nsteps": int(minimization_steps),
                "emtol": float(minimization_emtol),
                "emstep": 0.01,
                **em_nb,
                "constraints": "none",
                "nstenergy": 100,
                "nstcalcenergy": 100,
                "nstlog": 100,
            },
        },
        {"name": "equil_lambda", "mdp": equil_lambda_mdp, "checkpoint_interval_minutes": 15.0},
        {"name": "equil_structure", "mdp": equil_structure_mdp, "checkpoint_interval_minutes": 15.0},
        {
            "name": "production",
            "mdp": production_mdp,
            "checkpoint_interval_minutes": float(checkpoint_interval_minutes),
        },
    ]


class MdRequestedSettings(_ClosedModel):
    replicas: int = Field(ge=1, le=8)
    random_seed: int = Field(ge=1, le=2147483647)
    padding_nm: float = Field(gt=0)
    salt_molar: float = Field(ge=0)
    neutralize: bool
    temperature_k: float = Field(gt=0)
    pressure_bar: float = Field(gt=0)
    timestep_fs: float = Field(gt=0, le=4)
    minimization_steps: int = Field(ge=1, le=5_000_000)
    nvt_ps: float = Field(gt=0)
    npt_ps: float = Field(gt=0)
    production_ns: float = Field(gt=0)
    trajectory_interval_ps: float = Field(gt=0)
    energy_interval_ps: float = Field(gt=0)
    checkpoint_interval_minutes: float = Field(ge=1.0, le=1440)
    ntomp: int = Field(ge=1, le=128)
    ph: float | None = Field(default=None, ge=0.0, le=14.0)
    ph_values: list[float] | None = None
    titratable_groups: list[str] | None = None

    @model_validator(mode="after")
    def intervals_fit_production(self) -> "MdRequestedSettings":
        production_ps = self.production_ns * 1000.0
        if self.trajectory_interval_ps > production_ps:
            raise ValueError("trajectory_interval_ps cannot exceed production duration")
        if self.energy_interval_ps > production_ps:
            raise ValueError("energy_interval_ps cannot exceed production duration")
        _validate_ph_controls(
            ph=self.ph,
            ph_values=self.ph_values,
            titratable_groups=self.titratable_groups,
        )
        return self

    @model_serializer(mode="wrap")
    def settings_wire(self, handler):
        data = handler(self)
        for field in ("ph", "ph_values", "titratable_groups"):
            if field not in self.model_fields_set and data.get(field) is None:
                data.pop(field, None)
        return data


from schemas import ExecutionPolicy


class MdLaunchIntent(_ClosedModel):
    @model_serializer(mode="wrap")
    def intent_wire(self, handler):
        data = handler(self)
        if "return_to" not in self.model_fields_set:
            data.pop("return_to", None)
        return data

    return_to: str | None = Field(default=None, pattern=r"^/[^/\\\s?#][^\\\s?#]*(?:[?#][^\\\r\n]*)?$")
    schema_version: Literal["bms.md.launch-intent.v1"]
    name: str = Field(min_length=1, max_length=255)
    source_ref: StartingStructureSourceRef
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    chemistry_profile_id: str = Field(min_length=1, max_length=96)
    chemistry_profile_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    catalog_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    requested_settings: MdRequestedSettings
    launch_context_id: str | None = Field(default=None, min_length=1, max_length=128)
    execution_target_id: str | None = Field(default=None, min_length=1, max_length=160)
    execution_policy: ExecutionPolicy = Field(default_factory=ExecutionPolicy)


class MdNativeStage(_ClosedModel):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    mdp: dict[str, StrictStr | StrictInt | StrictFloat] | None = None
    mdp_file: str | None = None
    checkpoint_interval_minutes: float | None = Field(default=None, gt=0)
    plumed: str | None = Field(default=None, min_length=1)
    plumed_file: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def one_document(self) -> "MdNativeStage":
        if (self.mdp is None) == (self.mdp_file is None):
            raise ValueError("supply exactly one mdp document or mdp_file")
        if self.plumed is not None and self.plumed_file is not None:
            raise ValueError("supply at most one of plumed or plumed_file")
        return self

    @model_serializer(mode="wrap")
    def stage_wire(self, handler):
        data = handler(self)
        for field in ("plumed", "plumed_file"):
            if field not in self.model_fields_set and data.get(field) is None:
                data.pop(field, None)
        return data


class MdNativeExecution(_ClosedModel):
    ntmpi: Literal[1] = 1
    ntomp: int = Field(default=8, ge=1, le=128)
    gpu_offload: Literal["full", "full_forces", "auto", "none"] = "auto"
    pin: Literal["on", "off", "auto"] = "on"


class MdGuidedNativeInput(_ClosedModel):
    kind: Literal["guided"]
    index: str | None = None
    restraint_reference: str | None = None
    source_ref: StartingStructureSourceRef
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    chemistry_profile_id: str
    chemistry_profile_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    catalog_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    box_type: Literal["cubic", "triclinic", "dodecahedron", "octahedron"] = Field(
        default_factory=lambda data: _default_guided_box_type(data["chemistry_profile_id"]),
    )
    padding_nm: float = Field(
        default_factory=lambda data: _default_guided_padding_nm(data.get("chemistry_profile_id")),
        gt=0,
    )
    salt_molar: float = Field(default=0.15, ge=0)
    neutralize: bool = True
    ph: float | None = Field(default=None, ge=0.0, le=14.0)
    ph_values: list[float] | None = None
    titratable_groups: list[str] | None = None

    @model_validator(mode="after")
    def validate_guided_ph(self) -> "MdGuidedNativeInput":
        _validate_ph_controls(
            ph=self.ph,
            ph_values=self.ph_values,
            titratable_groups=self.titratable_groups,
        )
        return self

    @model_serializer(mode="wrap")
    def input_wire(self, handler):
        data = handler(self)
        if "box_type" not in self.model_fields_set:
            data.pop("box_type", None)
        for field in ("ph", "ph_values", "titratable_groups"):
            if field not in self.model_fields_set and data.get(field) is None:
                data.pop(field, None)
        return data


class MdPreparedNativeInput(_ClosedModel):
    kind: Literal["prepared"]
    coordinates: str = Field(min_length=1)
    topology: str = Field(min_length=1)
    index: str | None = None
    restraint_reference: str | None = None
    checkpoint: str | None = None


class MdCompiledNativeInput(_ClosedModel):
    kind: Literal["compiled"]
    tpr: str = Field(min_length=1)
    checkpoint: str | None = None


class MdNativeWindow(_ClosedModel):
    id: str = Field(min_length=1)
    coordinates: str | None = None
    mdp: dict[str, dict[str, StrictStr | StrictInt | StrictFloat]] | None = None
    ph: float | None = Field(default=None, ge=0.0, le=14.0)

    @model_serializer(mode="wrap")
    def window_wire(self, handler):
        data = handler(self)
        if "ph" not in self.model_fields_set and data.get("ph") is None:
            data.pop("ph", None)
        return data


class MdNativeLaunchIntent(_ClosedModel):
    return_to: str | None = Field(default=None, pattern=r"^/[^/\\\s?#][^\\\s?#]*(?:[?#][^\\\r\n]*)?$")
    schema_version: Literal["bms.md.launch-intent.v2"]
    launch_context_id: str | None = None
    name: str = Field(min_length=1, max_length=255)
    input: MdGuidedNativeInput | MdPreparedNativeInput | MdCompiledNativeInput = Field(discriminator="kind")
    replicas: int = Field(default=1, ge=1)
    random_seed: int = Field(default=20260717, ge=1, le=2147483647)
    stages: list[MdNativeStage]
    windows: list[MdNativeWindow] | None = None
    execution: MdNativeExecution = Field(default_factory=MdNativeExecution)
    analysis: dict[str, Any] | None = None
    execution_target_id: str | None = Field(default=None, min_length=1, max_length=160)
    execution_policy: ExecutionPolicy = Field(default_factory=ExecutionPolicy)


class MdLaunchPreviewRequest(_ClosedModel):
    schema_version: Literal["bms.md.launch-preview-request.v1"]
    intent: MdLaunchIntent | MdNativeLaunchIntent = Field(discriminator="schema_version")


class MdLaunchRequest(_ClosedModel):
    schema_version: Literal["bms.md.launch-request.v1"]
    intent: MdLaunchIntent | MdNativeLaunchIntent = Field(discriminator="schema_version")
    preview_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class MdPublicPreparation(_ClosedModel):
    box_type: Literal["cubic", "triclinic", "dodecahedron", "octahedron"] = "dodecahedron"
    padding_nm: float
    salt_molar: float
    neutralize: bool
    ph: float | None = Field(default=None, ge=0.0, le=14.0)
    protonation_method: Literal["default", "propka", "cphmd"] | None = None
    constant_ph: dict[str, Any] | None = None

    @model_serializer(mode="wrap")
    def preparation_wire(self, handler):
        data = handler(self)
        for field in ("ph", "protonation_method", "constant_ph"):
            if data.get(field) is None:
                data.pop(field, None)
        return data


class MdPublicMinimization(_ClosedModel):
    enabled: Literal[True] = True
    steps: int
    force_tolerance_kj_mol_nm: float = 1000.0


class MdPublicNvt(_ClosedModel):
    enabled: Literal[True] = True
    steps: int
    temperature_k: float


class MdPublicNpt(_ClosedModel):
    enabled: Literal[True] = True
    steps: int
    temperature_k: float
    pressure_bar: float


class MdPublicProduction(_ClosedModel):
    enabled: Literal[True] = True
    steps: int
    timestep_fs: float
    temperature_k: float
    pressure_bar: float
    checkpoint_interval_minutes: float = Field(ge=1.0, le=1440)
    trajectory_interval_steps: int
    energy_interval_steps: int


class MdPublicStages(_ClosedModel):
    minimization: MdPublicMinimization
    nvt: MdPublicNvt
    npt: MdPublicNpt
    production: MdPublicProduction


class MdPublicExecution(_ClosedModel):
    ntmpi: Literal[1] = 1
    ntomp: int
    gpu_offload: Literal["full", "full_forces", "auto", "none"] = "auto"
    pin: Literal["on", "off", "auto"] = "auto"
    placement_authority: Literal["global_scheduler"] = "global_scheduler"


class MdPublicEffectiveRequest(_ClosedModel):
    engine: Literal["gromacs"] = "gromacs"
    replicas: int
    random_seed: int
    preparation: MdPublicPreparation
    stages: MdPublicStages
    execution: MdPublicExecution


class MdLaunchSourceIdentity(_ClosedModel):
    source_ref: StartingStructureSourceRef
    label: str
    format: PUBLIC_STRUCTURE_FORMAT
    size_bytes: int
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    pdb_id: str | None
    producer_job_id: str | None
    design_id: str | None


class MdLaunchChemistryIdentity(_ClosedModel):
    profile_id: str
    profile_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    catalog_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    admitted: bool


class MdLaunchNotice(_ClosedModel):
    code: str
    message: str


class MdLaunchPreview(_ClosedModel):
    execution_plan: dict[str, Any] | None = None
    execution_target_id: str | None = None
    execution_policy: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    schema_version: Literal["bms.md.launch-preview.v1"]
    source: MdLaunchSourceIdentity
    chemistry: MdLaunchChemistryIdentity
    requested_settings: MdRequestedSettings
    effective_request: MdPublicEffectiveRequest
    warnings: list[MdLaunchNotice]
    blockers: list[MdLaunchNotice]
    preview_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class MdNativeLaunchPreview(_ClosedModel):
    schema_version: Literal["bms.md.launch-preview.v2"] = "bms.md.launch-preview.v2"
    effective_request: dict[str, Any]
    input_identity: dict[str, Any]
    source: MdLaunchSourceIdentity | None = None
    warnings: list[MdLaunchNotice] = Field(default_factory=list)
    blockers: list[MdLaunchNotice] = Field(default_factory=list)
    preview_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    execution_plan: dict[str, Any] | None = None
    execution_target_id: str | None = None
    execution_policy: ExecutionPolicy = Field(default_factory=ExecutionPolicy)


def compile_native_job_intent(
    intent: MdNativeLaunchIntent, *, profile: Mapping[str, Any] | None = None,
    source_token: str = "bms-md-starting-structure:selected",
) -> dict[str, Any]:
    """Project typed controls directly into the native job document."""
    config: dict[str, Any] = {
        "schema": "bms.md.job.v3", "job_id": "assigned-by-server", "engine": "gromacs",
        "replicas": intent.replicas, "random_seed": intent.random_seed,
        "stages": [stage.model_dump(mode="json", exclude_none=True) for stage in intent.stages],
        "execution": {**intent.execution.model_dump(mode="json"), "gpu_id": "0"},
    }
    if intent.windows is not None:
        config["windows"] = [window.model_dump(mode="json", exclude_none=True) for window in intent.windows]
    source = intent.input
    if isinstance(source, MdGuidedNativeInput):
        if profile is None:
            raise _error("MD_CHEMISTRY_PROFILE_UNAVAILABLE", "The guided preparation profile is unavailable.", 409)
        config["input"] = {"structure": source_token}
        for field in ("index", "restraint_reference"):
            if getattr(source, field) is not None:
                config["input"][field] = getattr(source, field)
        config["chemistry"] = {
            "profile_id": source.chemistry_profile_id, "profile_sha256": source.chemistry_profile_sha256,
            "catalog_digest": source.catalog_digest,
            "requested_scope": profile["scientific_validation"]["scope"]["launch_scope"],
        }
        cphmd_backend = cphmd_backend_for_profile(source.chemistry_profile_id)
        if cphmd_backend is not None:
            target_ph = (
                float(source.ph)
                if source.ph is not None
                else (float(source.ph_values[0]) if source.ph_values else 7.0)
            )
            config["preparation"] = _build_cphmd_preparation(
                backend=cphmd_backend,
                box_type="cubic" if "box_type" not in source.model_fields_set else source.box_type,
                padding_nm=max(float(source.padding_nm), 1.5),
                salt_molar=float(source.salt_molar),
                neutralize=bool(source.neutralize),
                ph=target_ph,
                titratable_groups=source.titratable_groups,
            )
            if source.ph_values and len(source.ph_values) >= 2 and intent.windows is None:
                windows = _build_cphmd_windows(
                    source.ph_values,
                    backend=cphmd_backend,
                    stage_names=[str(stage["name"]) for stage in config["stages"]],
                )
                if windows:
                    config["windows"] = windows
        else:
            if source.ph_values:
                raise _error(
                    "MD_SETTING_UNSUPPORTED_BY_PROFILE",
                    "Multi-pH titration windows (ph_values) require a constant-pH MD profile.",
                    422,
                )
            if source.titratable_groups:
                raise _error(
                    "MD_SETTING_UNSUPPORTED_BY_PROFILE",
                    "titratable_groups requires a constant-pH MD profile.",
                    422,
                )
            prep: dict[str, Any] = {
                field: getattr(source, field)
                for field in ("box_type", "padding_nm", "salt_molar", "neutralize")
            }
            if source.ph is not None:
                prep["ph"] = float(source.ph)
                prep["protonation_method"] = "propka"
            config["preparation"] = prep
    else:
        config["input"] = source.model_dump(mode="json", exclude={"kind"}, exclude_none=True)
    if "analysis" in intent.model_fields_set:
        config["analysis"] = copy.deepcopy(intent.analysis)
    return config


@dataclass(frozen=True)
class StructureFile:
    data: bytes
    format: PUBLIC_STRUCTURE_FORMAT
    media_type: str
    canonical_suffix: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class _ServerFileInventoryEntry:
    handle: str
    label: str
    format: PUBLIC_STRUCTURE_FORMAT
    size_bytes: int


@dataclass(frozen=True)
class _StructureMetadata:
    format: PUBLIC_STRUCTURE_FORMAT
    size_bytes: int


@dataclass
class VerifiedStructureSnapshot:
    handle: Any
    format: PUBLIC_STRUCTURE_FORMAT
    media_type: str
    canonical_suffix: str
    sha256: str
    size_bytes: int

    def iter_chunks(self):
        try:
            self.handle.seek(0)
            while True:
                chunk = self.handle.read(HASH_CHUNK_BYTES)
                if not chunk:
                    break
                yield chunk
        finally:
            self.handle.close()


@dataclass
class ResolvedStartingStructure:
    source_ref: StartingStructureSourceRef
    path: Path | None
    label: str
    pdb_id: str | None = None
    producer_job_id: str | None = None
    design_id: str | None = None
    source_provenance: dict[str, Any] | None = None
    descriptor: int | None = None
    suffix: str | None = None
    retained_handles: list[Any] | None = None
    original_runtime_path: str | None = None
    format: PUBLIC_STRUCTURE_FORMAT | None = None

    def close(self) -> None:
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None
        for handle in self.retained_handles or []:
            handle.close()
        self.retained_handles = None


def _error(code: str, message: str, status_code: int = 422) -> StartingStructureError:
    return StartingStructureError(code, message, status_code=status_code)


def _is_pdb_atom_record(line: str) -> bool:
    # mmCIF atom-site rows also start with ATOM/HETATM (including Fold-CP
    # ligands). Those whitespace-delimited rows are not a second PDB document.
    # Recognize PDB's fixed-width identity columns, then leave coordinate
    # validation (including malformed/truncated records) to the existing reader.
    if not line.startswith(("ATOM  ", "HETATM")) or len(line) < 27 or line[11] != " " or line[20] != " ":
        return False
    try:
        int(line[22:26])
    except ValueError:
        return False
    return True


def _detect_structure_format(data: bytes) -> PUBLIC_STRUCTURE_FORMAT:
    if not data:
        raise _error("MD_STARTING_STRUCTURE_EMPTY", "The starting structure is empty.")
    if data.startswith(_ARCHIVE_MAGICS):
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "Archives and compressed starting structures are not supported.",
        )
    if b"\x00" in data:
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "The starting structure is not supported safe text content.",
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "The starting structure is not valid supported text content.",
        ) from exc
    lines = text.splitlines()
    pdb_content = any(_is_pdb_atom_record(line) for line in lines)
    non_comment = next((line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")), "")
    cif_content = non_comment.lower().startswith("data_") and any(
        line.lstrip().lower().startswith("_atom_site.") for line in lines
    )
    if pdb_content == cif_content:
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "The starting-structure format is empty, ambiguous, or unsupported.",
        )
    return "pdb" if pdb_content else "cif"


def _suffix_structure_format(suffix: str) -> PUBLIC_STRUCTURE_FORMAT | None:
    normalized = suffix.lower()
    return (
        "pdb"
        if normalized == ".pdb"
        else "cif"
        if normalized in {".cif", ".mmcif"}
        else None
    )


def _scan_structure_descriptor(
    descriptor: int,
    *,
    suffix: str,
    collect_bytes: bool = False,
    copy_to: Any = None,
) -> tuple[PUBLIC_STRUCTURE_FORMAT, int, str, bytes]:
    """Single streaming PDB/mmCIF validator & hasher for descriptors.

    Checks archive magics BEFORE UTF-8 decoding so compressed archives receive a
    clear format error instead of a spurious UTF-8 decode failure.
    """
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode):
        raise _error(
            "MD_STARTING_STRUCTURE_UNSAFE",
            "The starting structure is not a regular file.",
            409,
        )
    if info.st_size > MAX_STARTING_STRUCTURE_BYTES:
        raise _error(
            "MD_STARTING_STRUCTURE_TOO_LARGE",
            "The starting structure exceeds 100 MiB.",
            413,
        )
    suffix_format = _suffix_structure_format(suffix)
    if suffix_format is None:
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "The starting structure must use .pdb, .cif, or .mmcif.",
        )

    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    digest = hashlib.sha256()
    chunks: list[bytes] = []
    pending_text = ""
    first_non_comment = ""
    pdb_content = False
    cif_atom_content = False
    leading_bytes = b""
    consumed = 0
    offset = 0

    def observe_line(line: str) -> None:
        nonlocal first_non_comment, pdb_content, cif_atom_content
        logical = line.rstrip("\r\n")
        if _is_pdb_atom_record(logical):
            pdb_content = True
        stripped = logical.strip()
        if not first_non_comment and stripped and not logical.lstrip().startswith("#"):
            first_non_comment = stripped
        if logical.lstrip().lower().startswith("_atom_site."):
            cif_atom_content = True

    while True:
        chunk = os.pread(descriptor, HASH_CHUNK_BYTES, offset)
        if not chunk:
            break
        offset += len(chunk)
        consumed += len(chunk)
        if consumed > MAX_STARTING_STRUCTURE_BYTES:
            raise _error(
                "MD_STARTING_STRUCTURE_TOO_LARGE",
                "The starting structure exceeds 100 MiB.",
                413,
            )
        if len(leading_bytes) < 8:
            leading_bytes = (leading_bytes + chunk)[:8]
            if leading_bytes.startswith(_ARCHIVE_MAGICS):
                raise _error(
                    "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
                    "Archives and compressed starting structures are not supported.",
                )
        if b"\x00" in chunk:
            raise _error(
                "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
                "The starting structure is not supported safe text content.",
            )
        try:
            decoded = decoder.decode(chunk)
        except UnicodeDecodeError as exc:
            raise _error(
                "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
                "The starting structure is not valid supported text content.",
            ) from exc
        pending_text += decoded
        lines = pending_text.splitlines(keepends=True)
        pending_text = ""
        if lines and not lines[-1].endswith(("\n", "\r")):
            pending_text = lines.pop()
            if len(pending_text) > MAX_STRUCTURE_LINE_CHARS:
                raise _error(
                    "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
                    "The starting structure contains an overlong text record.",
                )
        for line in lines:
            observe_line(line)
        digest.update(chunk)
        if collect_bytes:
            chunks.append(chunk)
        if copy_to is not None:
            copy_to.write(chunk)
    try:
        pending_text += decoder.decode(b"", final=True)
    except UnicodeDecodeError as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "The starting structure is not valid supported text content.",
        ) from exc
    if pending_text:
        observe_line(pending_text)
    if consumed != info.st_size:
        raise _error(
            "MD_STARTING_STRUCTURE_CHANGED",
            "The starting-structure bytes changed during verification.",
            409,
        )
    if consumed == 0:
        raise _error("MD_STARTING_STRUCTURE_EMPTY", "The starting structure is empty.")
    if leading_bytes.startswith(_ARCHIVE_MAGICS):
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "Archives and compressed starting structures are not supported.",
        )
    cif_content = first_non_comment.lower().startswith("data_") and cif_atom_content
    if pdb_content == cif_content:
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "The starting-structure format is empty, ambiguous, or unsupported.",
        )
    detected: PUBLIC_STRUCTURE_FORMAT = "pdb" if pdb_content else "cif"
    if suffix_format != detected:
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_MISMATCH",
            "The starting-structure suffix does not match its actual content.",
        )
    return detected, consumed, digest.hexdigest(), (b"".join(chunks) if collect_bytes else b"")


def _read_structure_metadata_descriptor(
    descriptor: int, *, suffix: str
) -> _StructureMetadata:
    detected, consumed, _sha, _data = _scan_structure_descriptor(descriptor, suffix=suffix)
    return _StructureMetadata(format=detected, size_bytes=consumed)


def _read_structure_descriptor(descriptor: int, *, suffix: str) -> StructureFile:
    detected, consumed, actual_sha256, data = _scan_structure_descriptor(
        descriptor, suffix=suffix, collect_bytes=True
    )
    return StructureFile(
        data=data,
        format=detected,
        media_type="chemical/x-pdb" if detected == "pdb" else "chemical/x-mmcif",
        canonical_suffix=".pdb" if detected == "pdb" else ".cif",
        sha256=actual_sha256,
        size_bytes=consumed,
    )


def _open_structure_nofollow(path: Path) -> int:
    lexical = Path(path)
    if lexical.is_symlink():
        raise _error(
            "MD_STARTING_STRUCTURE_UNSAFE",
            "Symlinked starting structures are not supported.",
            409,
        )
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        return os.open(lexical, flags)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The starting structure is unavailable.",
            404,
        ) from exc
    except OSError as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_UNSAFE",
            "The starting structure cannot be opened safely.",
            409,
        ) from exc


def read_structure_file(path: Path) -> StructureFile:
    descriptor = _open_structure_nofollow(path)
    try:
        return _read_structure_descriptor(descriptor, suffix=Path(path).suffix)
    finally:
        os.close(descriptor)


def open_verified_structure_snapshot(
    path: Path, *, expected_sha256: str
) -> VerifiedStructureSnapshot:
    lexical = Path(path)
    if _suffix_structure_format(lexical.suffix) is None:
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "The starting structure must use .pdb, .cif, or .mmcif.",
        )
    descriptor = _open_structure_nofollow(lexical)
    snapshot = tempfile.TemporaryFile(mode="w+b")
    try:
        detected, consumed, actual_sha256, _data = _scan_structure_descriptor(
            descriptor, suffix=lexical.suffix, copy_to=snapshot
        )
        if actual_sha256 != expected_sha256:
            raise _error(
                "MD_STARTING_STRUCTURE_CHANGED",
                "The starting-structure bytes changed after inspection.",
                409,
            )
        snapshot.flush()
        snapshot.seek(0)
        return VerifiedStructureSnapshot(
            handle=snapshot,
            format=detected,
            media_type="chemical/x-pdb" if detected == "pdb" else "chemical/x-mmcif",
            canonical_suffix=".pdb" if detected == "pdb" else ".cif",
            sha256=actual_sha256,
            size_bytes=consumed,
        )
    except Exception:
        snapshot.close()
        raise
    finally:
        os.close(descriptor)


def read_resolved_structure(resolved: ResolvedStartingStructure) -> StructureFile:
    if resolved.descriptor is not None:
        return _read_structure_descriptor(
            resolved.descriptor,
            suffix=str(resolved.suffix or Path(resolved.label).suffix),
        )
    if resolved.path is None:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The starting structure is unavailable.",
            404,
        )
    return read_structure_file(resolved.path)


def open_resolved_structure_snapshot(
    resolved: ResolvedStartingStructure, *, expected_sha256: str
) -> VerifiedStructureSnapshot:
    if resolved.descriptor is None:
        if resolved.path is None:
            raise _error(
                "MD_STARTING_STRUCTURE_NOT_FOUND",
                "The starting structure is unavailable.",
                404,
            )
        return open_verified_structure_snapshot(
            resolved.path, expected_sha256=expected_sha256
        )
    structure = read_resolved_structure(resolved)
    if structure.sha256 != expected_sha256:
        raise _error(
            "MD_STARTING_STRUCTURE_CHANGED",
            "The starting-structure bytes changed after inspection.",
            409,
        )
    snapshot = tempfile.TemporaryFile(mode="w+b")
    try:
        snapshot.write(structure.data)
        snapshot.flush()
        snapshot.seek(0)
        return VerifiedStructureSnapshot(
            handle=snapshot,
            format=structure.format,
            media_type=structure.media_type,
            canonical_suffix=structure.canonical_suffix,
            sha256=structure.sha256,
            size_bytes=structure.size_bytes,
        )
    except Exception:
        snapshot.close()
        raise


def resolved_runtime_path(resolved: ResolvedStartingStructure) -> str:
    if resolved.descriptor is not None:
        return f"/proc/self/fd/{resolved.descriptor}"
    if resolved.path is None:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The starting structure is unavailable.",
            404,
        )
    return str(resolved.path)


def _load_managed_fixture(fixture_id: str) -> tuple[dict[str, Any], Path]:
    try:
        if MANAGED_FIXTURE_CATALOG.is_symlink():
            raise OSError("catalog is symlinked")
        document = json.loads(MANAGED_FIXTURE_CATALOG.read_text(encoding="utf-8"))
        records = document.get("fixtures") if isinstance(document, Mapping) else None
        record = next(
            (item for item in records if isinstance(item, Mapping) and item.get("id") == fixture_id),
            None,
        ) if isinstance(records, list) else None
        if not isinstance(record, Mapping):
            raise KeyError(fixture_id)
        relative = Path(str(record["product_relative_path"]))
        if relative.is_absolute() or ".." in relative.parts:
            raise OSError("unsafe fixture path")
        path = API_ROOT / relative
        path.resolve(strict=False).relative_to(API_ROOT.resolve())
        structure = read_structure_file(path)
        if (
            structure.sha256 != record.get("sha256")
            or structure.size_bytes != record.get("size_bytes")
            or structure.format != record.get("format")
        ):
            raise OSError("fixture identity drift")
        return dict(record), path
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, StopIteration, ValueError) as exc:
        raise _error(
            "MD_MANAGED_FIXTURE_UNAVAILABLE",
            "The requested managed starting-structure fixture is unavailable.",
            404,
        ) from exc


def resolve_product_source(source_ref: StartingStructureSourceRef) -> ResolvedStartingStructure:
    if source_ref.kind != "managed_fixture":
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_UNSUPPORTED",
            "This source kind requires server resolution.",
            404,
        )
    record, path = _load_managed_fixture(source_ref.id)
    return ResolvedStartingStructure(
        source_ref=source_ref,
        path=path,
        label=str(record["label"]),
        pdb_id=str(record.get("accession") or "") or None,
    )


def _safe_label(value: str, *, fallback: str = "starting-structure") -> str:
    label = re.sub(r"[^A-Za-z0-9._ -]+", "-", str(value or "")).strip(" .-_")
    return label[:180] or fallback


def inline_filename(label: str, suffix: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "-", label).strip("-")[:180] or "starting-structure"
    return f"{stem}{suffix}"


def _require_uuid(value: str, *, code: str) -> str:
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise _error(code, "The requested starting-structure source identifier is invalid.", 404) from exc
    if str(parsed) != value.lower():
        raise _error(code, "The requested starting-structure source identifier is invalid.", 404)
    return str(parsed)


def _require_allowed_source_path(path: Path) -> Path:
    lexical = Path(path).expanduser()
    if lexical.is_symlink():
        raise _error("MD_STARTING_STRUCTURE_UNSAFE", "The starting structure is symlinked.", 409)
    try:
        resolved = lexical.resolve(strict=True)
        if not any(
            resolved.is_relative_to(root.expanduser().resolve(strict=False))
            for root in get_allowed_roots().values()
        ):
            raise ValueError("outside roots")
    except (OSError, ValueError) as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_FORBIDDEN",
            "The starting structure is outside the current allowed-root policy.",
            404,
        ) from exc
    return resolved


async def fetch_rcsb_entry(accession: str) -> Path:
    normalized = accession.strip().upper()
    if re.fullmatch(r"[A-Z0-9]{4}", normalized) is None:
        raise _error("MD_RCSB_ACCESSION_INVALID", "RCSB accession must be four letters or digits.")
    from services import rcsb_cache

    cache_path = rcsb_cache.RCSB_CACHE_DIR / f"{normalized.lower()}.pdb"
    if cache_path.is_file() and not cache_path.is_symlink():
        read_structure_file(cache_path)
        rcsb_cache.touch_last_used(cache_path)
        return cache_path
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{normalized.lower()}.", suffix=".pdb", dir=cache_path.parent
    )
    temporary = Path(temporary_name)
    try:
        size = 0
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            async with client.stream(
                "GET", f"{rcsb_cache.RCSB_BASE_URL}/{normalized}.pdb"
            ) as response:
                if response.status_code == 404:
                    raise _error("MD_RCSB_NOT_FOUND", "The requested RCSB entry was not found.", 404)
                if response.status_code != 200:
                    raise _error(
                        "MD_RCSB_UNAVAILABLE", "RCSB retrieval is temporarily unavailable.", 502
                    )
                declared = response.headers.get("content-length")
                if declared and int(declared) > MAX_STARTING_STRUCTURE_BYTES:
                    raise _error(
                        "MD_STARTING_STRUCTURE_TOO_LARGE", "The RCSB entry exceeds 100 MiB.", 413
                    )
                with os.fdopen(descriptor, "wb") as handle:
                    descriptor = -1
                    async for chunk in response.aiter_bytes(HASH_CHUNK_BYTES):
                        size += len(chunk)
                        if size > MAX_STARTING_STRUCTURE_BYTES:
                            raise _error(
                                "MD_STARTING_STRUCTURE_TOO_LARGE",
                                "The RCSB entry exceeds 100 MiB.",
                                413,
                            )
                        handle.write(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
        read_structure_file(temporary)
        os.chmod(temporary, 0o444)
        try:
            os.link(temporary, cache_path, follow_symlinks=False)
        except FileExistsError:
            pass
        now_iso = rcsb_cache.isoformat_timestamp(time.time())
        rcsb_cache.write_cache_metadata(cache_path, cached_at=now_iso, last_used_at=now_iso)
        return cache_path
    except (httpx.HTTPError, ValueError) as exc:
        if isinstance(exc, StartingStructureError):
            raise
        raise _error(
            "MD_RCSB_UNAVAILABLE", "RCSB retrieval is temporarily unavailable.", 502
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)


def _upload_root() -> Path:
    return get_inputs_dir() / "md_starting_structures" / "uploads"


def publish_upload(*, filename: str, file_object: Any) -> ResolvedStartingStructure:
    plain_name = Path(str(filename or ""))
    if (
        not plain_name.name
        or plain_name.name != str(filename)
        or plain_name.name in {".", ".."}
    ):
        raise _error(
            "MD_STARTING_STRUCTURE_UPLOAD_INVALID",
            "Upload filename must be one plain basename.",
        )
    suffix = plain_name.suffix.lower()
    if suffix not in {".pdb", ".cif", ".mmcif"}:
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "Upload must use .pdb, .cif, or .mmcif.",
        )
    root = _upload_root()
    root.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".upload.", suffix=suffix, dir=root)
    temporary = Path(temporary_name)
    try:
        size = 0
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            while True:
                chunk = file_object.read(HASH_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_STARTING_STRUCTURE_BYTES:
                    raise _error(
                        "MD_STARTING_STRUCTURE_TOO_LARGE", "The upload exceeds 100 MiB.", 413
                    )
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        structure = read_structure_file(temporary)
        source_id = str(uuid.uuid4())
        label = _safe_label(plain_name.stem)
        destination = root / f"{source_id}--{label}{structure.canonical_suffix}"
        os.chmod(temporary, 0o444)
        os.link(temporary, destination, follow_symlinks=False)
        directory_descriptor = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
        return ResolvedStartingStructure(
            source_ref=StartingStructureSourceRef(kind="upload", id=source_id),
            path=destination,
            label=label,
        )
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)


def _resolve_upload(source_ref: StartingStructureSourceRef) -> ResolvedStartingStructure:
    source_id = _require_uuid(source_ref.id, code="MD_STARTING_STRUCTURE_NOT_FOUND")
    root = _upload_root()
    candidates = list(root.glob(f"{source_id}--*")) if root.is_dir() and not root.is_symlink() else []
    if len(candidates) != 1:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND", "The immutable upload is unavailable.", 404
        )
    path = candidates[0]
    marker = path.name.find("--")
    label = path.name[marker + 2 : -len(path.suffix)]
    return ResolvedStartingStructure(source_ref=source_ref, path=path, label=label)


def _encode_server_file(root_name: str, relative_parts: tuple[str, ...]) -> str:
    relative = "/".join(relative_parts)
    digest = hashlib.sha256(
        b"bms.md.server-file-handle.v1\0"
        + root_name.encode("utf-8")
        + b"\0"
        + relative.encode("utf-8")
    ).hexdigest()
    return f"sf1_{digest}"


def server_file_browser_enabled() -> bool:
    return os.getenv("BMS_MD_SERVER_FILE_BROWSER_ENABLED", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _require_server_file_capability() -> None:
    if not server_file_browser_enabled():
        raise _error(
            "MD_SERVER_FILE_BROWSER_DISABLED",
            "Starting-structure server browsing is disabled.",
            404,
        )


def _open_pinned_directory(path: Path) -> int:
    absolute = Path(os.path.abspath(os.path.expanduser(os.fspath(path))))
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = os.open(os.path.sep, flags)
    try:
        for component in absolute.parts[1:]:
            next_descriptor = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise NotADirectoryError(os.fspath(path))
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _scan_server_files(
    *,
    search: str = "",
    target_handle: str | None = None,
) -> tuple[list[_ServerFileInventoryEntry], ResolvedStartingStructure | None]:
    query = search.strip().casefold()
    candidates: list[_ServerFileInventoryEntry] = []
    examined = 0
    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    file_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)

    def visit(
        root_name: str,
        directory_descriptor: int,
        relative_directory: tuple[str, ...],
    ) -> ResolvedStartingStructure | None:
        nonlocal examined
        try:
            names = sorted(os.listdir(directory_descriptor), key=lambda value: value.casefold())
        except OSError:
            return None
        for name in names:
            examined += 1
            if examined > _MAX_SERVER_FILE_INVENTORY_ENTRIES:
                return None
            try:
                info = os.stat(
                    name,
                    dir_fd=directory_descriptor,
                    follow_symlinks=False,
                )
            except OSError:
                continue
            relative_parts = (*relative_directory, name)
            if stat.S_ISDIR(info.st_mode):
                try:
                    child_descriptor = os.open(
                        name,
                        directory_flags,
                        dir_fd=directory_descriptor,
                    )
                except OSError:
                    continue
                try:
                    resolved = visit(root_name, child_descriptor, relative_parts)
                finally:
                    os.close(child_descriptor)
                if resolved is not None:
                    return resolved
                if examined >= _MAX_SERVER_FILE_INVENTORY_ENTRIES:
                    return None
                continue
            suffix = Path(name).suffix.lower()
            if (
                not stat.S_ISREG(info.st_mode)
                or suffix not in {".pdb", ".cif", ".mmcif"}
                or (query and query not in name.casefold())
            ):
                continue
            handle = _encode_server_file(root_name, relative_parts)
            if target_handle is not None and handle != target_handle:
                continue
            leaf_descriptor = -1
            try:
                leaf_descriptor = os.open(
                    name,
                    file_flags,
                    dir_fd=directory_descriptor,
                )
                opened = os.fstat(leaf_descriptor)
                if not stat.S_ISREG(opened.st_mode):
                    continue
                metadata = _read_structure_metadata_descriptor(
                    leaf_descriptor, suffix=suffix
                )
                if target_handle is not None:
                    resolved = ResolvedStartingStructure(
                        source_ref=StartingStructureSourceRef(
                            kind="server_file", id=target_handle
                        ),
                        path=None,
                        label=name,
                        descriptor=leaf_descriptor,
                        suffix=suffix,
                    )
                    leaf_descriptor = -1
                    return resolved
                candidates.append(
                    _ServerFileInventoryEntry(
                        handle=handle,
                        label=name,
                        format=metadata.format,
                        size_bytes=metadata.size_bytes,
                    )
                )
            except StartingStructureError:
                if target_handle is not None:
                    raise
            except OSError:
                continue
            finally:
                if leaf_descriptor >= 0:
                    os.close(leaf_descriptor)
        return None

    for root_name, root in sorted(get_allowed_roots().items()):
        if examined >= _MAX_SERVER_FILE_INVENTORY_ENTRIES:
            break
        try:
            root_descriptor = _open_pinned_directory(root)
        except OSError:
            continue
        try:
            resolved = visit(str(root_name), root_descriptor, ())
        finally:
            os.close(root_descriptor)
        if resolved is not None:
            return candidates, resolved
    candidates.sort(key=lambda item: (item.label.casefold(), item.handle))
    return candidates, None


def _resolve_server_file(handle: str) -> ResolvedStartingStructure:
    _require_server_file_capability()
    if re.fullmatch(r"sf1_[0-9a-f]{64}", handle) is None:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The opaque server-file handle is unavailable.",
            404,
        )
    _candidates, resolved = _scan_server_files(target_handle=handle)
    if resolved is None:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The opaque server-file handle is unavailable.",
            404,
        )
    return resolved


def _server_file_inventory(
    *, search: str = ""
) -> list[_ServerFileInventoryEntry]:
    candidates, _resolved = _scan_server_files(search=search)
    return candidates


def list_server_files(
    *, search: str, cursor: str | None, limit: int
) -> StartingStructureServerFilePage:
    _require_server_file_capability()
    candidates = _server_file_inventory(search=search)
    offset = 0
    if cursor:
        try:
            offset = int(
                base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii")
            )
        except (ValueError, UnicodeError) as exc:
            raise _error(
                "MD_SERVER_FILE_CURSOR_INVALID", "The server-file cursor is invalid."
            ) from exc
        if offset < 0 or offset > len(candidates):
            raise _error(
                "MD_SERVER_FILE_CURSOR_INVALID", "The server-file cursor is invalid."
            )
    page = candidates[offset : offset + limit]
    next_offset = offset + len(page)
    next_cursor = (
        base64.urlsafe_b64encode(str(next_offset).encode("ascii"))
        .decode("ascii")
        .rstrip("=")
        if next_offset < len(candidates)
        else None
    )
    items = [
        StartingStructureServerFile(
            id=entry.handle,
            label=entry.label,
            format=entry.format,
            bytes=entry.size_bytes,
        )
        for entry in page
    ]
    return StartingStructureServerFilePage(
        items=items, next_cursor=next_cursor, count=len(items)
    )


def _declared_pdb_accession(structure: StructureFile) -> str | None:
    if structure.format != "pdb":
        return None
    for line in structure.data.decode("utf-8", errors="replace").splitlines():
        if line.startswith("HEADER") and len(line) >= 66:
            accession = line[62:66].strip().upper()
            if re.fullmatch(r"[A-Z0-9]{4}", accession):
                return accession
    return None


_CM_CANONICAL_BACKEND_DIRS: dict[str, str] = {
    "bioemu2_ensemble": "canonical_bioemu2",
    "protenix_v2_ensemble": "canonical_protenix",
    "confornets": "canonical_confornets",
    "external_import": "canonical_import",
    "opendde": "canonical_opendde",
}


def _resolve_safe_cm_subdir(base: Path, rel_parts: tuple[str, ...]) -> Path | None:
    current = base
    for part in rel_parts:
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return None
        if stat.S_ISLNK(info.st_mode):
            raise _error(
                "MD_STARTING_STRUCTURE_UNSAFE",
                "A conformational-mapping result path component is symlinked.",
                409,
            )
        if not stat.S_ISDIR(info.st_mode):
            return None
    resolved = current.resolve(strict=True)
    if not resolved.is_relative_to(base):
        raise _error(
            "MD_STARTING_STRUCTURE_UNSAFE",
            "The conformational-mapping canonical result directory escapes job output_dir.",
            409,
        )
    return resolved


def _locate_cm_canonical_result_dir(job_output_root: Path, backend: str | None) -> Path:
    candidate_parts: list[tuple[str, ...]] = []
    backend_dir = _CM_CANONICAL_BACKEND_DIRS.get(str(backend or "").strip())
    if backend_dir:
        candidate_parts.extend([
            ("final", "conformational_mapping", backend_dir, "canonical_result"),
            ("final", "conformational_mapping", backend_dir),
            (backend_dir, "canonical_result"),
            (backend_dir,),
        ])
    candidate_parts.append(())
    cm_parent = _resolve_safe_cm_subdir(job_output_root, ("final", "conformational_mapping"))
    if cm_parent is not None:
        for child in sorted(cm_parent.iterdir(), key=lambda p: p.name):
            if not child.name.startswith("canonical_") or child.name == backend_dir:
                continue
            candidate_parts.append(("final", "conformational_mapping", child.name, "canonical_result"))
            candidate_parts.append(("final", "conformational_mapping", child.name))
    for parts in candidate_parts:
        target = job_output_root if not parts else _resolve_safe_cm_subdir(job_output_root, parts)
        if target is None:
            continue
        manifest = target / "cm_ensemble_v1.json"
        try:
            info = os.lstat(manifest)
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise _error(
                "MD_STARTING_STRUCTURE_UNSAFE",
                "The conformational-mapping manifest cm_ensemble_v1.json is symlinked.",
                409,
            )
        if stat.S_ISREG(info.st_mode):
            return target
    return job_output_root


def _load_cm_manifest_json(result_root: Path, filename: str) -> dict[str, Any]:
    path = result_root / filename
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            f"The conformational-mapping manifest {filename} is unavailable.",
            404,
        ) from exc
    if stat.S_ISLNK(info.st_mode):
        raise _error(
            "MD_STARTING_STRUCTURE_UNSAFE",
            f"The conformational-mapping manifest {filename} is symlinked.",
            409,
        )
    if not stat.S_ISREG(info.st_mode):
        raise _error(
            "MD_STARTING_STRUCTURE_UNSAFE",
            f"The conformational-mapping manifest {filename} is not a regular file.",
            409,
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            f"The conformational-mapping manifest {filename} could not be parsed.",
            422,
        ) from exc
    if not isinstance(payload, dict):
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            f"The conformational-mapping manifest {filename} must be a JSON object.",
            422,
        )
    return payload


async def _resolve_cm_candidate(
    source_ref: StartingStructureSourceRef, session: Any
) -> ResolvedStartingStructure:
    from paths import resolve_runtime_data_path
    from services.conformational_mapping.contracts import canonical_sha256
    from services.conformational_mapping.persistence import get_request

    request_id = source_ref.id.strip()
    candidate_id = (source_ref.cm_candidate_id or "").strip()
    if not request_id or not candidate_id:
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            "Conformational-mapping candidate source requires request_id and cm_candidate_id.",
        )
    record = await get_request(session, request_id)
    if record is None:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The conformational-mapping request was not found.",
            404,
        )
    job = await session.get(Job, record.job_id)
    if job is None or not job.output_dir:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The conformational-mapping result directory is unavailable.",
            404,
        )
    from services.storage_paths import resolve_lexical_storage_path
    try:
        raw_root = resolve_lexical_storage_path(str(job.output_dir))
    except ValueError as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The conformational-mapping result directory is unavailable.",
            404,
        ) from exc
    if raw_root.is_symlink():
        raise _error(
            "MD_STARTING_STRUCTURE_UNSAFE",
            "The conformational-mapping result directory is symlinked.",
            409,
        )
    root_candidate = raw_root
    if not root_candidate.exists():
        remapped = resolve_runtime_data_path(raw_root)
        if remapped.is_symlink():
            raise _error(
                "MD_STARTING_STRUCTURE_UNSAFE",
                "The conformational-mapping result directory is symlinked.",
                409,
            )
        root_candidate = remapped
    try:
        root_stat = os.lstat(root_candidate)
    except OSError as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The conformational-mapping result directory is unavailable.",
            404,
        ) from exc
    if stat.S_ISLNK(root_stat.st_mode):
        raise _error(
            "MD_STARTING_STRUCTURE_UNSAFE",
            "The conformational-mapping result directory is symlinked.",
            409,
        )
    if not stat.S_ISDIR(root_stat.st_mode):
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            "The conformational-mapping result directory is unavailable.",
            404,
        )
    job_output_root = root_candidate.resolve(strict=True)
    result_root = _locate_cm_canonical_result_dir(job_output_root, getattr(record, "backend", None))

    ensemble = _load_cm_manifest_json(result_root, "cm_ensemble_v1.json")
    native = _load_cm_manifest_json(result_root, "cm_native_artifacts_v1.json")
    if ensemble.get("schema_name") != "cm_ensemble" or ensemble.get("schema_version") != 1:
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            "cm_ensemble_v1.json schema header is unsupported.",
            422,
        )
    if native.get("schema_name") != "cm_native_artifacts" or native.get("schema_version") != 1:
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            "cm_native_artifacts_v1.json schema header is unsupported.",
            422,
        )
    if ensemble.get("request_id") != request_id or native.get("request_id") != request_id:
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_ID_MISMATCH",
            "Conformational-mapping manifests do not match the requested request_id.",
            409,
        )
    expected_manifest_sha = ensemble.get("native_manifest_sha256")
    if expected_manifest_sha is not None and expected_manifest_sha != canonical_sha256(native):
        raise _error(
            "MD_STARTING_STRUCTURE_CHANGED",
            "cm_native_artifacts_v1.json digest does not match cm_ensemble_v1.json.",
            409,
        )

    candidates = ensemble.get("candidates")
    if not isinstance(candidates, list):
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            "cm_ensemble_v1.json candidates list is invalid.",
            422,
        )
    matches = [
        item for item in candidates
        if isinstance(item, Mapping) and item.get("candidate_id") == candidate_id
    ]
    if not matches:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            f"Conformational-mapping candidate {candidate_id!r} was not found.",
            404,
        )
    if len(matches) > 1:
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            f"Conformational-mapping candidate {candidate_id!r} is ambiguous in cm_ensemble_v1.json.",
            422,
        )
    candidate = matches[0]
    expected_sha256 = candidate.get("authoritative_structure_sha256")
    if not isinstance(expected_sha256, str) or _SHA256_RE.fullmatch(expected_sha256) is None:
        raise _error(
            "MD_STARTING_STRUCTURE_DIGEST_INVALID",
            "Conformational-mapping candidate has an invalid authoritative_structure_sha256.",
            422,
        )
    rel_path = candidate.get("authoritative_structure_path")
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            "Conformational-mapping candidate is missing authoritative_structure_path.",
            422,
        )

    native_files = native.get("files")
    if not isinstance(native_files, list):
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            "cm_native_artifacts_v1.json files list is invalid.",
            422,
        )
    cif_entries = [
        item for item in native_files
        if isinstance(item, Mapping)
        and item.get("semantic_role") == "authoritative_cif"
        and item.get("candidate_id") == candidate_id
    ]
    if len(cif_entries) != 1:
        raise _error(
            "MD_STARTING_STRUCTURE_NOT_FOUND",
            f"Conformational-mapping candidate {candidate_id!r} has no unique authoritative_cif manifest entry.",
            404,
        )
    native_entry = cif_entries[0]
    if native_entry.get("relative_path") != rel_path:
        raise _error(
            "MD_STARTING_STRUCTURE_SOURCE_INVALID",
            "Conformational-mapping candidate structure path disagrees with cm_native_artifacts_v1.json.",
            422,
        )
    if native_entry.get("sha256") != expected_sha256:
        raise _error(
            "MD_STARTING_STRUCTURE_CHANGED",
            "Conformational-mapping candidate SHA-256 disagrees with cm_native_artifacts_v1.json.",
            409,
        )

    pure = PurePosixPath(rel_path)
    if (
        pure.is_absolute()
        or str(pure) != rel_path
        or chr(92) in rel_path
        or not pure.parts
        or any(part in {"", ".", ".."} for part in pure.parts)
    ):
        raise _error(
            "MD_STARTING_STRUCTURE_FORBIDDEN",
            "Conformational-mapping candidate structure path is unsafe.",
            422,
        )
    current = result_root
    for part in pure.parts:
        current = current / part
        try:
            part_stat = os.lstat(current)
        except OSError as exc:
            raise _error(
                "MD_STARTING_STRUCTURE_NOT_FOUND",
                "Conformational-mapping candidate structure file is missing.",
                404,
            ) from exc
        if stat.S_ISLNK(part_stat.st_mode):
            raise _error(
                "MD_STARTING_STRUCTURE_UNSAFE",
                "Conformational-mapping candidate structure path is symlinked.",
                409,
            )
    try:
        resolved_cif = current.resolve(strict=True)
        resolved_cif.relative_to(result_root)
    except (OSError, ValueError) as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_FORBIDDEN",
            "Conformational-mapping candidate structure path escapes the request directory.",
            422,
        ) from exc
    if not resolved_cif.is_file():
        raise _error(
            "MD_STARTING_STRUCTURE_UNSAFE",
            "Conformational-mapping candidate structure path is not a regular file.",
            409,
        )

    structure = read_structure_file(resolved_cif)
    if structure.format != "cif":
        raise _error(
            "MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED",
            "Conformational-mapping authoritative candidate structure must be mmCIF.",
            422,
        )
    if structure.sha256 != expected_sha256:
        raise _error(
            "MD_STARTING_STRUCTURE_CHANGED",
            "Conformational-mapping candidate structure SHA-256 does not match authoritative_structure_sha256.",
            409,
        )
    expected_bytes = native_entry.get("bytes")
    if isinstance(expected_bytes, int) and not isinstance(expected_bytes, bool) and structure.size_bytes != expected_bytes:
        raise _error(
            "MD_STARTING_STRUCTURE_CHANGED",
            "Conformational-mapping candidate structure byte size does not match cm_native_artifacts_v1.json.",
            409,
        )

    backend = str(ensemble.get("backend") or record.backend or "")
    raw_label = f"{job.name} - {candidate_id}" if str(job.name or "").strip() else f"CM {candidate_id}"
    label = _safe_label(raw_label, fallback=f"cm-{candidate_id}")
    source_provenance: dict[str, Any] = {
        "cm_request_id": request_id,
        "cm_candidate_id": candidate_id,
        "authoritative_structure_sha256": expected_sha256,
        "backend": backend,
        "source_job_id": str(job.id),
        "lineage_root_job_id": getattr(job, "lineage_root_job_id", None) or str(job.id),
        "source_stage_family": getattr(job, "stage_family", None) or "conformational_mapping",
        "source_stage_mode": getattr(job, "stage_mode", None) or backend or getattr(job, "mode", None),
        "selection_source_type": "structure",
        "authoritative_structure_path": rel_path,
    }
    if isinstance(candidate.get("backend_coordinates"), Mapping):
        source_provenance["backend_coordinates"] = copy.deepcopy(dict(candidate["backend_coordinates"]))
    return ResolvedStartingStructure(
        source_ref=source_ref,
        path=resolved_cif,
        label=label,
        producer_job_id=str(job.id),
        source_provenance=source_provenance,
        suffix=".cif",
        format="cif",
    )


async def _resolve_source(
    source_ref: StartingStructureSourceRef, session: Any
) -> ResolvedStartingStructure:
    if source_ref.kind == "cm_candidate":
        return await _resolve_cm_candidate(source_ref, session)
    if source_ref.kind == "candidate":
        from services.binder_source_materialization import StructureSourceRequest, resolve_structure_source
        from services.binder_diagnostic_selection import CandidateDocument
        ref = source_ref.candidate_ref
        if ref is None:
            raise _error("MD_STARTING_STRUCTURE_SOURCE_INVALID", "Candidate source requires a candidate_ref.")
        document = ref.document
        selected = CandidateDocument(
            artifact_id=document.artifact_id if document else ref.artifact_id,
            target_state=document.target_state if document else ref.target_state,
        ) if document or ref.artifact_id else None
        try:
            path, identity = await resolve_structure_source(StructureSourceRequest(
                job_id=ref.job_id, design_id=ref.design_id, document=selected,
            ), session)
        except ValueError as exc:
            raise _error("MD_STARTING_STRUCTURE_NOT_FOUND", str(exc), 404) from exc
        producer_job_id = str(identity.get("owner_job_id") or ref.job_id)
        producer_job = await session.get(Job, producer_job_id) if producer_job_id else None
        design_row = await session.get(Design, ref.design_id) if ref.design_id else None
        lineage_root = (
            identity.get("lineage_root_job_id")
            or getattr(design_row, "lineage_root_job_id", None)
            or getattr(producer_job, "lineage_root_job_id", None)
            or (str(producer_job.id) if producer_job is not None else None)
            or producer_job_id
        )
        stage_family = (
            identity.get("source_stage_family")
            or getattr(design_row, "stage_family", None)
            or getattr(producer_job, "stage_family", None)
        )
        stage_mode = (
            identity.get("source_stage_mode")
            or getattr(design_row, "stage_mode", None)
            or getattr(producer_job, "stage_mode", None)
            or getattr(producer_job, "mode", None)
        )
        source_artifact_id = identity.get("artifact_id") or (selected.artifact_id if selected is not None else None)
        source_provenance = {
            **identity,
            "source_job_id": producer_job_id,
            "lineage_root_job_id": lineage_root,
            "source_stage_family": stage_family,
            "source_stage_mode": stage_mode,
            "source_artifact_id": source_artifact_id,
            "selection_source_type": "structure",
            **({"source_design_id": str(ref.design_id)} if ref.design_id else {}),
            "candidate_ref": ref.model_dump(mode="json", exclude_none=True),
        }
        return ResolvedStartingStructure(
            source_ref=source_ref, path=_require_allowed_source_path(path), label=path.name,
            producer_job_id=producer_job_id, design_id=ref.design_id,
            source_provenance=source_provenance,
        )
    if source_ref.kind == "managed_fixture":
        return resolve_product_source(source_ref)
    if source_ref.kind == "upload":
        return _resolve_upload(source_ref)
    if source_ref.kind == "rcsb":
        accession = source_ref.id.strip().upper()
        if re.fullmatch(r"[A-Z0-9]{4}", accession) is None:
            raise _error(
                "MD_RCSB_ACCESSION_INVALID", "RCSB accession must be four letters or digits."
            )
        normalized_ref = StartingStructureSourceRef(kind="rcsb", id=accession)
        path = await fetch_rcsb_entry(accession)
        structure = read_structure_file(path)
        if _declared_pdb_accession(structure) != accession:
            raise _error(
                "MD_STARTING_STRUCTURE_SOURCE_ID_MISMATCH",
                "The retrieved structure bytes do not declare the requested RCSB accession.",
                409,
            )
        return ResolvedStartingStructure(
            source_ref=normalized_ref,
            path=path,
            label=f"RCSB {accession}",
            pdb_id=accession,
        )
    if source_ref.kind == "server_file":
        return _resolve_server_file(source_ref.id)
    if source_ref.kind == "design":
        design_id = _require_uuid(source_ref.id, code="MD_STARTING_STRUCTURE_NOT_FOUND")
        design = await session.get(Design, design_id)
        job = await session.get(Job, design.job_id) if design is not None else None
        if design is None or job is None or job.status != "completed":
            raise _error(
                "MD_STARTING_STRUCTURE_NOT_FOUND", "The completed Design is unavailable.", 404
            )
        if not design.pdb_path:
            raise _error("MD_STARTING_STRUCTURE_NOT_FOUND", "The completed Design structure is unavailable.", 404)
        path = _require_allowed_source_path(resolve_runtime_data_path(str(design.pdb_path)))
        return ResolvedStartingStructure(
            source_ref=source_ref,
            path=path,
            label=str(design.name),
            producer_job_id=str(job.id),
            design_id=str(design.id),
            # Scientific ancestry is descriptive; it is not MD coordinator
            # topology and absent publication details do not block launch.
            source_provenance={
                "source_job_id": str(job.id),
                "source_design_id": str(design.id),
                "lineage_root_job_id": design.lineage_root_job_id or job.lineage_root_job_id or job.id,
                "parent_design_id": design.parent_design_id,
                "origin_design_id": design.origin_design_id,
                "origin_job_id": design.origin_job_id,
                "origin_backbone_design_id": design.origin_backbone_design_id,
                "source_parent_job_id": job.parent_job_id,
                "source_stage_family": design.stage_family or job.stage_family,
                "source_stage_mode": design.stage_mode or job.stage_mode or job.mode,
                **{
                    key: value for key, value in (design.provenance or {}).items()
                    if key in {"primary_artifact_id", "primary_target_state"}
                },
            },
        )
    if source_ref.kind == "prior_md_input":
        job_id = _require_uuid(source_ref.id, code="MD_STARTING_STRUCTURE_NOT_FOUND")
        job = await session.get(Job, job_id)
        run = await session.get(MdRun, job_id)
        raw_input = (run.normalized_request or {}).get("input") if run is not None else None
        structure_path = raw_input.get("structure") if isinstance(raw_input, Mapping) else None
        if (
            job is None
            or run is None
            or job.model_id != "molecular_dynamics"
            or not structure_path
        ):
            raise _error(
                "MD_STARTING_STRUCTURE_NOT_FOUND", "The prior MD input is unavailable.", 404
            )
        from services.storage_paths import resolve_lexical_storage_path
        try:
            path = resolve_lexical_storage_path(str(structure_path))
            output_root = resolve_runtime_data_path(str(job.output_dir)).resolve(strict=True)
            resolved = path.resolve(strict=True)
            resolved.relative_to(output_root / "inputs")
        except (OSError, ValueError) as exc:
            raise _error(
                "MD_STARTING_STRUCTURE_FORBIDDEN", "The prior MD input is not job-owned.", 404
            ) from exc
        if path.is_symlink():
            raise _error(
                "MD_STARTING_STRUCTURE_UNSAFE", "The prior MD input is symlinked.", 409
            )
        return ResolvedStartingStructure(
            source_ref=source_ref,
            path=resolved,
            label=f"Prior MD input {job.name}",
            producer_job_id=str(job.id),
            source_provenance={
                "source_job_id": str(job.id),
                "lineage_root_job_id": getattr(job, "lineage_root_job_id", None) or str(job.id),
                "source_stage_family": getattr(job, "stage_family", None),
                "source_stage_mode": getattr(job, "stage_mode", None) or getattr(job, "mode", None),
                "selection_source_type": "structure",
            },
        )
    raise _error(
        "MD_STARTING_STRUCTURE_SOURCE_UNSUPPORTED", "The source kind is unsupported.", 404
    )


async def _resolve_retained_source(source_ref: StartingStructureSourceRef, session: Any) -> ResolvedStartingStructure:
    """Reopen the exact Job-owned source without consulting a deleted producer."""
    job_id = _require_uuid(source_ref.snapshot_job_id or "", code="MD_STARTING_STRUCTURE_NOT_FOUND")
    job = await session.get(Job, job_id)
    if job is None or job.model_id != "molecular_dynamics":
        raise _error("MD_STARTING_STRUCTURE_NOT_FOUND", "The retained MD source is unavailable.", 404)
    try:
        if not job.output_dir:
            raise OSError("missing output_dir")
        root = resolve_runtime_data_path(str(job.output_dir)).resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise _error("MD_STARTING_STRUCTURE_NOT_FOUND", "The retained MD source is unavailable.", 404) from exc
    provenance = dict((job.params or {}).get("md_source_provenance") or {})
    sidecar = root / "retained_source.json"
    if sidecar.is_file() and not sidecar.is_symlink():
        provenance = json.loads(sidecar.read_text(encoding="utf-8"))
    expected = StartingStructureSourceRef.model_validate(provenance.get("source_ref") or {}).model_dump(mode="json")
    requested = source_ref.model_dump(mode="json")
    expected.pop("snapshot_job_id", None)
    requested.pop("snapshot_job_id", None)
    if requested != expected:
        raise _error("MD_STARTING_STRUCTURE_FORBIDDEN", "The retained source belongs to a different selection.", 404)
    original = provenance.get("original_snapshot") or {}
    snapshot = provenance.get("snapshot") or {}

    def retained_path(raw: str | None) -> Path:
        path = root / (raw or '')
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(root / 'inputs')
        except (OSError, ValueError) as exc:
            raise _error('MD_STARTING_STRUCTURE_FORBIDDEN', 'The retained source is not Job-owned.', 404) from exc
        if path != resolved or not path.is_file():
            raise _error('MD_STARTING_STRUCTURE_UNSAFE', 'The retained source is not a regular Job-owned file.', 409)
        return path

    selected_path = retained_path(snapshot.get('structure')) if snapshot else None
    original_path = retained_path(original.get('path')) if original else None
    path = selected_path or original_path
    if path is None:
        raise _error('MD_STARTING_STRUCTURE_NOT_FOUND', 'The retained source is unavailable.', 404)
    if selected_path and original_path and selected_path.samefile(original_path):
        raise _error('MD_STARTING_STRUCTURE_UNSAFE', 'The retained sources are not independent files.', 409)
    result = ResolvedStartingStructure(source_ref=source_ref, path=path, label=path.name,
                                      source_provenance=provenance,
                                      producer_job_id=provenance.get('source_job_id') or provenance.get('owner_job_id'),
                                      design_id=provenance.get('source_design_id') or provenance.get('design_id'))
    try:
        if original_path:
            # The digest is for the stored bytes, including any compression.
            with os.fdopen(os.open(original_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise _error('MD_STARTING_STRUCTURE_UNSAFE', 'The retained original is not a regular file.', 409)
                raw = handle.read(MAX_STARTING_STRUCTURE_BYTES + 1)
            if (len(raw) > MAX_STARTING_STRUCTURE_BYTES or hashlib.sha256(raw).hexdigest() != original.get('sha256')
                    or original.get('bytes', len(raw)) != len(raw)):
                raise _error('MD_STARTING_STRUCTURE_CHANGED', 'The retained original bytes changed.', 409)
            copy = tempfile.TemporaryFile(mode='w+b')
            result.retained_handles = [copy]
            copy.write(raw)
            copy.seek(0)
            result.source_provenance = {**provenance, 'original_sha256': original['sha256']}
            if selected_path:
                result.original_runtime_path = f'/proc/self/fd/{copy.fileno()}'
            else:
                # Original-only record: resolve_source may explicitly derive a member.
                result.descriptor = os.dup(copy.fileno())
                result.suffix = provenance.get('original_suffix') or original_path.suffix
                copy.close()
                result.retained_handles = None
                return result
        # Consume the published selected file itself, never a reconstruction of it.
        digest = snapshot.get('structure_sha256') or provenance.get('source_sha256')
        if not digest and not original:
            digest = read_resolved_structure(result).sha256  # historical record
        selected = open_verified_structure_snapshot(path, expected_sha256=digest)
        try:
            if (snapshot.get('structure_bytes', selected.size_bytes) != selected.size_bytes
                    or any(provenance.get(key) not in (None, selected.sha256)
                           for key in ('consumed_sha256', 'source_sha256'))):
                raise _error('MD_STARTING_STRUCTURE_CHANGED', 'The retained selected bytes changed.', 409)
            result.descriptor = os.dup(selected.handle.fileno())
            result.suffix = selected.canonical_suffix
            result.source_provenance = {**result.source_provenance, 'consumed_sha256': selected.sha256}
        finally:
            selected.handle.close()
        return result
    except Exception:
        result.close()
        raise


def md_lineage_params(
    resolved: ResolvedStartingStructure | None,
    source_provenance: Mapping[str, Any],
    *,
    producer_job: Job | None = None,
) -> dict[str, Any]:
    """Populate durable Job lineage columns whenever an MD starting structure has a producer Job."""
    if resolved is None or not resolved.producer_job_id:
        return {}
    lineage_root = (
        source_provenance.get("lineage_root_job_id")
        or getattr(producer_job, "lineage_root_job_id", None)
        or (str(producer_job.id) if producer_job is not None else None)
        or resolved.producer_job_id
    )
    stage_family = (
        source_provenance.get("source_stage_family")
        or getattr(producer_job, "stage_family", None)
    )
    stage_mode = (
        source_provenance.get("source_stage_mode")
        or getattr(producer_job, "stage_mode", None)
        or getattr(producer_job, "mode", None)
    )
    lineage: dict[str, Any] = {
        "lineage_root_job_id": lineage_root,
        "selection_source_job_id": resolved.producer_job_id,
        "selection_source_type": "structure",
        "source_stage_job_id": resolved.producer_job_id,
        "source_stage_family": stage_family,
        "source_stage_mode": stage_mode,
        "source_selection_count": 1,
    }
    if resolved.design_id is not None:
        lineage["source_design_id"] = resolved.design_id
    return lineage


def _read_encoded_source(resolved: ResolvedStartingStructure) -> bytes:
    """Read bounded stored bytes through the same no-symlink descriptor boundary."""
    if resolved.descriptor is None and resolved.path is None:
        raise _error('MD_STARTING_STRUCTURE_NOT_FOUND', 'The selected document is unavailable.', 404)
    descriptor = (os.dup(resolved.descriptor) if resolved.descriptor is not None else
                  os.open(str(resolved.path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK))
    with os.fdopen(descriptor, 'rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise _error('MD_STARTING_STRUCTURE_UNSAFE', 'The selected document is not a regular file.', 409)
        handle.seek(0)
        raw = handle.read(MAX_STARTING_STRUCTURE_BYTES + 1)
    if len(raw) > MAX_STARTING_STRUCTURE_BYTES:
        raise _error('MD_STARTING_STRUCTURE_TOO_LARGE', 'Structure exceeds the supported byte limit.')
    return raw


async def resolve_source(source_ref: StartingStructureSourceRef, session: Any) -> ResolvedStartingStructure:
    resolved = (await _resolve_retained_source(source_ref, session) if source_ref.snapshot_job_id
                else await _resolve_source(source_ref, session))
    # Source identity is not reconstructed from mutable primary metadata later.
    resolved.source_ref = source_ref if source_ref.kind != "rcsb" else resolved.source_ref.model_copy(update={"model_number": source_ref.model_number})
    ref = source_ref.candidate_ref
    member = (ref.document.model if ref and ref.document else ref.model if ref else None)
    if source_ref.model_number is not None:
        if member is not None and member != source_ref.model_number:
            resolved.close()
            raise _error("MD_STARTING_STRUCTURE_MODEL_INVALID", "Conflicting selected model numbers.")
        member = source_ref.model_number
    if source_ref.snapshot_job_id and (resolved.source_provenance or {}).get("snapshot"):
        return resolved  # already the verified consumed file, including historical selected-only records
    suffix = resolved.suffix or ''.join(Path(resolved.label).suffixes[-2:])
    encoded = suffix.lower().endswith(('.gz', '.zst', '.bcif'))
    if member is None and not encoded:
        return resolved
    try:
        if encoded:
            original_bytes = _read_encoded_source(resolved)
            from services.binder_source_materialization import materialize_source_bytes
            from paths import resolve_allowed_path
            # Reuse the native document decoder; this private staging directory
            # is removed after acquiring descriptor-owned bytes, not a new cache.
            staging_root = get_inputs_dir() / 'md_starting_structures'
            staging_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='.decode-', dir=staging_root) as directory:
                document = materialize_source_bytes(original_bytes, suffix, Path(directory), output_format='native')
                native = Path(resolve_allowed_path(document['decoded_path'])).read_bytes()
            original_digest = document['original_sha256']
            format = 'pdb' if document['native_format'] == 'pdb' else 'cif'
            original = StructureFile(native, format, 'chemical/x-pdb' if format == 'pdb' else 'chemical/x-mmcif',
                                     '.' + format, document['decoded_sha256'], len(native))
            resolved.source_provenance = {**(resolved.source_provenance or {}),
                'stored_encoding': document['stored_encoding'], 'original_suffix': suffix,
                'native_sha256': document['native_sha256'], 'decoded_sha256': document['decoded_sha256']}
        else:
            original = read_resolved_structure(resolved)
            original_bytes = original.data
            original_digest = original.sha256
        selected = select_structure_model(original.data, original.format, member) if member is not None else original.data
        selected_digest = hashlib.sha256(selected).hexdigest()
        if source_ref.snapshot_job_id and any(
            digest and digest != selected_digest for digest in
            ((resolved.source_provenance or {}).get(key) for key in ('consumed_sha256', 'source_sha256'))
        ):
            raise _error('MD_STARTING_STRUCTURE_CHANGED', 'The recovered member differs from the consumed bytes.', 409)
        original_handle = tempfile.TemporaryFile(mode="w+b")
        resolved.retained_handles = [original_handle]
        derivative = tempfile.TemporaryFile(mode="w+b")
        resolved.retained_handles.append(derivative)
        original_handle.write(original_bytes); original_handle.flush(); original_handle.seek(0)
        derivative.write(selected); derivative.flush(); derivative.seek(0)
        if resolved.descriptor is not None:
            os.close(resolved.descriptor)
        resolved.descriptor = os.dup(derivative.fileno())
        resolved.suffix = original.canonical_suffix
        resolved.original_runtime_path = f"/proc/self/fd/{original_handle.fileno()}"
        resolved.source_provenance = {**(resolved.source_provenance or {}),
            "original_sha256": original_digest, "original_format": original.format,
            "model_number": member, "consumed_sha256": selected_digest}
        return resolved
    except StartingStructureError:
        resolved.close()
        raise
    except (ValueError, OSError) as exc:
        resolved.close()
        raise _error("MD_STARTING_STRUCTURE_FORMAT_UNSUPPORTED", str(exc)) from exc
    except Exception:
        resolved.close()
        raise


def select_structure_model(raw: bytes, format: str, model_number: int) -> bytes:
    """Named derivative only; preserve original atom records and author identity."""
    text = raw.decode("utf-8")
    if format == "cif":
        columns = MMCIF2Dict(io.StringIO(text))
        count = len(columns["_atom_site.id"])
        models = columns.get("_atom_site.pdbx_PDB_model_num", ["1"] * count)
        rows = [i for i, value in enumerate(models) if int(value) == model_number]
        if not rows:
            raise _error("MD_STARTING_STRUCTURE_MODEL_INVALID", "Requested model is absent from the exact document.")
        from services.binder_source_materialization import _select_cif_model
        writer = MMCIFIO(); writer.set_dict(_select_cif_model(columns, model_number))
        output = io.StringIO(); writer.save(output)
        return output.getvalue().encode("utf-8")
    lines = text.splitlines(keepends=True)
    has_models = any(line.startswith("MODEL ") for line in lines)
    if not has_models:
        if model_number != 1:
            raise _error("MD_STARTING_STRUCTURE_MODEL_INVALID", "Requested model is absent from the exact document.")
        return raw
    output = []
    selected = False
    in_model = False
    found = False
    for line in lines:
        if line.startswith("MODEL "):
            in_model = True
            selected = int(line[10:14].strip()) == model_number
            found |= selected
        if selected or not in_model:
            output.append(line)
        if line.startswith("ENDMDL"):
            selected = False
            in_model = False
    if not found:
        raise _error("MD_STARTING_STRUCTURE_MODEL_INVALID", "Requested model is absent from the exact document.")
    return "".join(output).encode("utf-8")


_ACCEPTED_PREDICTION_PRODUCERS = frozenset(
    {
        ("esmfold2", "predict"),
        # Fold-CP's retained prediction transport uses mode="design".
        ("boltz_cp_experimental", "design"),
        ("boltz2", "predict"),
        ("boltz2", "complex"),
        ("protenix", "predict"),
        ("protenix", "complex"),
    }
)
_PUBLIC_JOB_STATUSES = frozenset(
    {"queued", "preparing", "running", "awaiting_input", "completed", "failed", "cancelled"}
)


def _candidate_cursor(*, job_id: str, limit: int, offset: int) -> str:
    raw = json.dumps(
        {"job_id": job_id, "limit": limit, "offset": offset},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _candidate_offset(cursor: str | None, *, job_id: str, limit: int) -> int:
    if cursor is None:
        return 0
    try:
        payload = json.loads(
            base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("utf-8")
        )
        if set(payload) != {"job_id", "limit", "offset"}:
            raise ValueError("cursor shape")
        if payload["job_id"] != job_id or payload["limit"] != limit:
            raise ValueError("cursor scope")
        offset = payload["offset"]
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("cursor offset")
        return offset
    except (UnicodeError, ValueError, json.JSONDecodeError, TypeError) as exc:
        raise _error(
            "MD_PREDICTION_SOURCE_CURSOR_INVALID",
            "The prediction-source cursor is invalid for this request.",
        ) from exc


async def prediction_source_candidates(
    session: Any,
    *,
    job_id: str,
    cursor: str | None,
    limit: int,
) -> PredictionSourceCandidatePage:
    normalized_job_id = _require_uuid(job_id, code="MD_PREDICTION_JOB_NOT_FOUND")
    job = await session.get(Job, normalized_job_id)
    if job is None:
        raise _error("MD_PREDICTION_JOB_NOT_FOUND", "The prediction Job was not found.", 404)
    producer = (str(job.model_id), str(job.mode))
    if producer not in _ACCEPTED_PREDICTION_PRODUCERS:
        raise _error(
            "MD_PREDICTION_PRODUCER_UNSUPPORTED",
            "The Job is not an accepted Structure Prediction producer.",
            409,
        )
    status = str(job.status)
    if status not in _PUBLIC_JOB_STATUSES:
        raise _error(
            "MD_PREDICTION_JOB_STATE_UNSUPPORTED",
            "The prediction Job has no supported public status.",
            409,
        )
    offset = _candidate_offset(cursor, job_id=normalized_job_id, limit=limit)
    rows = list(
        (
            await session.scalars(
                select(Design)
                .where(Design.job_id == normalized_job_id)
                .order_by(Design.name, Design.id)
                .offset(offset)
                .limit(limit + 1)
            )
        ).all()
    )
    page_rows = rows[:limit]
    candidates: list[PredictionSourceCandidate] = []
    for design in page_rows:
        try:
            if not design.pdb_path:
                continue
            path = _require_allowed_source_path(resolve_runtime_data_path(str(design.pdb_path)))
            structure = read_structure_file(path)
        except StartingStructureError:
            continue
        eligible = status == "completed"
        candidates.append(
            PredictionSourceCandidate(
                source_ref=StartingStructureSourceRef(kind="design", id=str(design.id)),
                name=str(design.name),
                format=structure.format,
                eligible=eligible,
                blocker_code=None if eligible else "MD_PREDICTION_JOB_NOT_COMPLETED",
                metrics=PredictionSourceMetrics(
                    plddt=design.plddt_overall,
                    ptm=design.ptm,
                    iptm=design.iptm,
                    confidence=design.conf_score,
                ),
                created_at=job.completed_at or job.created_at,
            )
        )
    failure = (
        PredictionSourceFailure(
            code="STRUCTURE_PREDICTION_FAILED",
            message="Structure prediction failed.",
        )
        if status == "failed"
        else None
    )
    next_cursor = (
        _candidate_cursor(job_id=normalized_job_id, limit=limit, offset=offset + limit)
        if len(rows) > limit
        else None
    )
    return PredictionSourceCandidatePage(
        schema_version="bms.md.prediction-source-candidates.v1",
        job=PredictionSourceJob(
            id=normalized_job_id,
            name=str(job.name),
            status=status,
            model_id=str(job.model_id),
            mode=str(job.mode),
            created_at=job.created_at,
            started_at=job.started_at,
            completed_at=job.completed_at,
            failure=failure,
        ),
        candidates=candidates,
        next_cursor=next_cursor,
    )


def _profile_number(
    constraints: Mapping[str, Any], field: str, requested: int | float
) -> int | float:
    value = constraints.get(field, requested)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _error(
            "MD_CHEMISTRY_PROFILE_UNAVAILABLE",
            "The selected chemistry profile has invalid launch constraints.",
            409,
        )
    return value


def _step_count(value: float, scale: float, timestep_fs: float) -> int:
    return round(value * scale / timestep_fs)


def normalize_typed_launch_settings(
    *, intent: MdLaunchIntent, profile: Mapping[str, Any] | None,
    current_catalog_digest: str,
) -> tuple[MdPublicEffectiveRequest, list[MdLaunchNotice], list[MdLaunchNotice]]:
    """Native typed control authority shared with dependency-only provisioning.

    Does not resolve sources or claim source-byte admission. Profile generation,
    fixed values, defaults, duration conversion and resource checks are identical
    to the scientific launch preview.
    """
    if current_catalog_digest != intent.catalog_digest:
        raise _error(
            "MD_CHEMISTRY_CATALOG_STALE",
            "The selected molecular-dynamics chemistry catalog generation is stale.",
            409,
        )
    if (
        not isinstance(profile, Mapping)
        or profile.get("id") != intent.chemistry_profile_id
        or profile.get("profile_sha256") != intent.chemistry_profile_sha256
    ):
        raise _error(
            "MD_CHEMISTRY_PROFILE_STALE",
            "The selected molecular-dynamics chemistry profile identity is stale.",
            409,
        )
    states = profile.get("states")
    constraints = profile.get("launch_constraints")
    validation = profile.get("scientific_validation")
    scope = validation.get("scope") if isinstance(validation, Mapping) else None
    if (
        not isinstance(states, Mapping)
        or states.get("selectable") is not True
        or not isinstance(constraints, Mapping)
        or not isinstance(scope, Mapping)
        or not isinstance(scope.get("launch_scope"), str)
        or constraints.get("engine") != "gromacs"
    ):
        raise _error(
            "MD_CHEMISTRY_PROFILE_UNAVAILABLE",
            "The selected molecular-dynamics chemistry profile is unavailable for typed launch.",
            409,
        )

    requested = intent.requested_settings
    if not requested.neutralize:
        raise _error(
            "MD_SETTING_FIXED_BY_PROFILE",
            "Curated preparation profiles require charge neutralization.",
            422,
        )
    warnings: list[MdLaunchNotice] = []
    blockers: list[MdLaunchNotice] = []
    max_replicas = int(_profile_number(constraints, "replicas", 8))
    if requested.replicas < 1 or requested.replicas > max_replicas:
        blockers.append(
            MdLaunchNotice(
                code="MD_RESOURCE_CONTRACT_VIOLATION",
                message=f"Replicas ({requested.replicas}) exceeds the profile maximum ({max_replicas}).",
            )
        )
    if not (0.5 <= requested.padding_nm <= 5.0):
        raise _error("MD_RESOURCE_CONTRACT_VIOLATION", "padding_nm must be between 0.5 and 5.0 nm.", 422)
    if not (0.0 <= requested.salt_molar <= 2.0):
        raise _error("MD_RESOURCE_CONTRACT_VIOLATION", "salt_molar must be between 0.0 and 2.0 M.", 422)
    if not (200.0 <= requested.temperature_k <= 500.0):
        raise _error("MD_RESOURCE_CONTRACT_VIOLATION", "temperature_k must be between 200 and 500 K.", 422)
    if not (0.1 <= requested.pressure_bar <= 1000.0):
        raise _error("MD_RESOURCE_CONTRACT_VIOLATION", "pressure_bar must be between 0.1 and 1000 bar.", 422)
    if not (0.5 <= requested.timestep_fs <= 2.0):
        raise _error("MD_RESOURCE_CONTRACT_VIOLATION", "Guided timestep_fs must be between 0.5 and 2.0 fs (use native mode with HMR for >2 fs).", 422)

    timestep_fs = float(requested.timestep_fs)
    nvt_steps = _step_count(requested.nvt_ps, 1000.0, timestep_fs)
    npt_steps = _step_count(requested.npt_ps, 1000.0, timestep_fs)
    production_steps = _step_count(requested.production_ns, 1_000_000.0, timestep_fs)
    trajectory_steps = _step_count(requested.trajectory_interval_ps, 1000.0, timestep_fs)
    energy_steps = _step_count(requested.energy_interval_ps, 1000.0, timestep_fs)
    step_values = {
        "minimization": requested.minimization_steps,
        "nvt": nvt_steps,
        "npt": npt_steps,
        "production": production_steps,
    }
    current_maxima = {
        "minimization": 5_000_000,
        "nvt": 5_000_000,
        "npt": 5_000_000,
        "production": 50_000_000,
    }
    profile_maxima = {
        "minimization": constraints.get("max_minimization_steps"),
        "nvt": constraints.get("max_nvt_steps"),
        "npt": constraints.get("max_npt_steps"),
        "production": constraints.get("max_production_steps"),
    }
    for stage, steps in step_values.items():
        maximum = profile_maxima[stage]
        if (
            steps < 1
            or steps > current_maxima[stage]
            or isinstance(maximum, bool)
            or not isinstance(maximum, int)
            or steps > maximum
        ):
            blockers.append(
                MdLaunchNotice(
                    code="MD_RESOURCE_CONTRACT_VIOLATION",
                    message=f"The requested {stage} duration exceeds the current schema or profile maximum.",
                )
            )
    if (
        trajectory_steps < 1
        or energy_steps < 1
        or trajectory_steps > production_steps
        or energy_steps > production_steps
    ):
        blockers.append(
            MdLaunchNotice(
                code="MD_RESOURCE_CONTRACT_VIOLATION",
                message="Production output intervals must be positive and cannot exceed production.",
            )
        )
    profile_id = str(profile["id"])
    cphmd_backend = cphmd_backend_for_profile(profile_id)
    if cphmd_backend is not None:
        target_ph = (
            float(requested.ph)
            if requested.ph is not None
            else (float(requested.ph_values[0]) if requested.ph_values else 7.0)
        )
        effective_padding = max(float(requested.padding_nm), 1.5)
        if float(requested.padding_nm) < 1.5:
            warnings.append(
                MdLaunchNotice(
                    code="MD_CPHMD_PADDING_RAISED",
                    message="Constant-pH MD requires at least 1.5 nm solvent padding; raised padding_nm to 1.5 nm.",
                )
            )
        prep_payload = _build_cphmd_preparation(
            backend=cphmd_backend,
            box_type="cubic",
            padding_nm=effective_padding,
            salt_molar=float(requested.salt_molar),
            neutralize=requested.neutralize,
            ph=target_ph,
            titratable_groups=requested.titratable_groups,
        )
    else:
        if requested.ph_values:
            raise _error(
                "MD_SETTING_UNSUPPORTED_BY_PROFILE",
                "Multi-pH titration windows (ph_values) require a constant-pH MD profile.",
                422,
            )
        if requested.titratable_groups:
            raise _error(
                "MD_SETTING_UNSUPPORTED_BY_PROFILE",
                "titratable_groups requires a constant-pH MD profile.",
                422,
            )
        prep_payload = {
            "box_type": _default_guided_box_type(profile_id),
            "padding_nm": float(requested.padding_nm),
            "salt_molar": float(requested.salt_molar),
            "neutralize": requested.neutralize,
        }
        if requested.ph is not None:
            prep_payload["ph"] = float(requested.ph)
            prep_payload["protonation_method"] = "propka"
    effective = MdPublicEffectiveRequest(
        replicas=requested.replicas,
        random_seed=requested.random_seed,
        preparation=MdPublicPreparation(**prep_payload),
        stages=MdPublicStages(
            minimization=MdPublicMinimization(steps=requested.minimization_steps),
            nvt=MdPublicNvt(
                steps=nvt_steps,
                temperature_k=float(requested.temperature_k),
            ),
            npt=MdPublicNpt(
                steps=npt_steps,
                temperature_k=float(requested.temperature_k),
                pressure_bar=float(requested.pressure_bar),
            ),
            production=MdPublicProduction(
                steps=production_steps,
                timestep_fs=timestep_fs,
                temperature_k=float(requested.temperature_k),
                pressure_bar=float(requested.pressure_bar),
                checkpoint_interval_minutes=requested.checkpoint_interval_minutes,
                trajectory_interval_steps=trajectory_steps,
                energy_interval_steps=energy_steps,
            ),
        ),
        execution=MdPublicExecution(ntomp=requested.ntomp),
    )
    return effective, warnings, blockers


def compile_launch_preview(
    *,
    intent: MdLaunchIntent,
    resolved: ResolvedStartingStructure,
    profile: Mapping[str, Any] | None,
    current_catalog_digest: str,
) -> MdLaunchPreview:
    structure = read_resolved_structure(resolved)
    if structure.sha256 != intent.expected_source_sha256:
        raise _error(
            "MD_STARTING_STRUCTURE_CHANGED",
            "The starting-structure bytes changed after the caller selected them.",
            409,
        )
    effective, warnings, blockers = normalize_typed_launch_settings(
        intent=intent, profile=profile, current_catalog_digest=current_catalog_digest,
    )
    requested = intent.requested_settings
    if not isinstance(profile, Mapping):
        raise _error("MD_CHEMISTRY_PROFILE_UNAVAILABLE", "The selected chemistry profile is unavailable.", 409)
    # Profile fixture identity describes its acceptance evidence, not which
    # operator-selected coordinates GROMACS may simulate.
    admitted = True

    source = MdLaunchSourceIdentity(
        source_ref=resolved.source_ref,
        label=resolved.label,
        format=structure.format,
        size_bytes=structure.size_bytes,
        sha256=structure.sha256,
        pdb_id=resolved.pdb_id,
        producer_job_id=resolved.producer_job_id,
        design_id=resolved.design_id,
    )
    chemistry = MdLaunchChemistryIdentity(
        profile_id=intent.chemistry_profile_id,
        profile_sha256=intent.chemistry_profile_sha256,
        catalog_digest=current_catalog_digest,
        admitted=admitted,
    )
    preimage = {
        "schema_version": "bms.md.launch-preview-preimage.v1",
        **({"return_to": intent.return_to} if intent.return_to is not None else {}),
        "execution_target_id": intent.execution_target_id,
        "execution_policy": intent.execution_policy.model_dump(mode="json"),
        "source_ref": resolved.source_ref.model_dump(mode="json"),
        "source_sha256": structure.sha256,
        "source_size_bytes": structure.size_bytes,
        **({"original_sha256": resolved.source_provenance["original_sha256"]} if resolved.original_runtime_path and resolved.source_provenance else {}),
        "chemistry": {
            "profile_id": intent.chemistry_profile_id,
            "profile_sha256": intent.chemistry_profile_sha256,
            "catalog_digest": current_catalog_digest,
        },
        "requested_settings": requested.model_dump(mode="json"),
        "effective_request": effective.model_dump(mode="json"),
    }
    try:
        digest = hashlib.sha256(rfc8785.dumps(preimage)).hexdigest()
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as exc:
        raise _error(
            "MD_LAUNCH_PREVIEW_INVALID",
            "The launch preview could not be canonicalized.",
            422,
        ) from exc
    return MdLaunchPreview(
        schema_version="bms.md.launch-preview.v1",
        execution_target_id=intent.execution_target_id,
        execution_policy=intent.execution_policy,
        source=source,
        chemistry=chemistry,
        requested_settings=requested,
        effective_request=effective,
        warnings=warnings,
        blockers=blockers,
        preview_digest=digest,
    )


def compile_guided_md_job_v3(
    *,
    preview: MdLaunchPreview,
    profile: Mapping[str, Any],
    job_id: str,
    source_token: str,
) -> dict[str, Any]:
    """Compile a guided launch preview straight into canonical bms.md.job.v3."""
    if preview.blockers:
        raise _error(
            "MD_LAUNCH_BLOCKED",
            "The molecular-dynamics launch preview contains blockers.",
            409,
        )
    from scripts.bms_md.native_config import build_guided_v3_stages

    scope = profile["scientific_validation"]["scope"]["launch_scope"]
    effective = preview.effective_request.model_dump(mode="json")
    stages_cfg = effective["stages"]
    min_cfg = stages_cfg["minimization"]
    nvt_cfg = stages_cfg["nvt"]
    npt_cfg = stages_cfg["npt"]
    prod_cfg = stages_cfg["production"]
    cphmd_backend = cphmd_backend_for_profile(preview.chemistry.profile_id)
    preparation = dict(effective["preparation"])
    windows: list[dict[str, Any]] | None = None
    if cphmd_backend is not None:
        target_ph = float(
            preparation["ph"]
            if preparation.get("ph") is not None
            else (
                preview.requested_settings.ph
                if preview.requested_settings.ph is not None
                else (
                    preview.requested_settings.ph_values[0]
                    if preview.requested_settings.ph_values
                    else 7.0
                )
            )
        )
        preparation = _build_cphmd_preparation(
            backend=cphmd_backend,
            box_type="cubic",
            padding_nm=max(float(preparation["padding_nm"]), 1.5),
            salt_molar=float(preparation["salt_molar"]),
            neutralize=bool(preparation["neutralize"]),
            ph=target_ph,
            titratable_groups=preview.requested_settings.titratable_groups,
        )
        v3_stages = _build_cphmd_v3_stages(
            backend=cphmd_backend,
            ph=target_ph,
            minimization_steps=int(min_cfg["steps"]),
            minimization_emtol=float(min_cfg.get("force_tolerance_kj_mol_nm", 1000.0)),
            nvt_steps=int(nvt_cfg["steps"]),
            npt_steps=int(npt_cfg["steps"]),
            production_steps=int(prod_cfg["steps"]),
            timestep_fs=float(prod_cfg["timestep_fs"]),
            temperature_k=float(prod_cfg["temperature_k"]),
            pressure_bar=float(prod_cfg["pressure_bar"]),
            trajectory_interval_steps=int(prod_cfg["trajectory_interval_steps"]),
            energy_interval_steps=int(prod_cfg["energy_interval_steps"]),
            checkpoint_interval_minutes=float(prod_cfg["checkpoint_interval_minutes"]),
            random_seed=int(effective["random_seed"]),
            force_field_family=str(profile.get("family") or "amber"),
        )
        windows = _build_cphmd_windows(
            preview.requested_settings.ph_values,
            backend=cphmd_backend,
            stage_names=[str(stage["name"]) for stage in v3_stages],
        )
    else:
        if preview.requested_settings.ph is not None:
            preparation["ph"] = float(preview.requested_settings.ph)
            preparation["protonation_method"] = "propka"
        v3_stages = build_guided_v3_stages(
            minimization_steps=int(min_cfg["steps"]),
            minimization_emtol=float(min_cfg.get("force_tolerance_kj_mol_nm", 1000.0)),
            nvt_steps=int(nvt_cfg["steps"]),
            npt_steps=int(npt_cfg["steps"]),
            production_steps=int(prod_cfg["steps"]),
            timestep_fs=float(prod_cfg["timestep_fs"]),
            temperature_k=float(prod_cfg["temperature_k"]),
            pressure_bar=float(prod_cfg["pressure_bar"]),
            trajectory_interval_steps=int(prod_cfg["trajectory_interval_steps"]),
            energy_interval_steps=int(prod_cfg["energy_interval_steps"]),
            checkpoint_interval_minutes=float(prod_cfg["checkpoint_interval_minutes"]),
            random_seed=int(effective["random_seed"]),
            replica_index=0,
            force_field_family=str(profile.get("family") or "amber"),
        )
    execution = dict(effective["execution"])
    execution.pop("placement_authority", None)
    execution["gpu_id"] = "0"
    document: dict[str, Any] = {
        "schema": "bms.md.job.v3",
        "job_id": job_id,
        "engine": effective["engine"],
        "replicas": effective["replicas"],
        "random_seed": effective["random_seed"],
        "input": {"structure": source_token},
        "chemistry": {
            "profile_id": preview.chemistry.profile_id,
            "profile_sha256": preview.chemistry.profile_sha256,
            "catalog_digest": preview.chemistry.catalog_digest,
            "requested_scope": scope,
        },
        "preparation": preparation,
        "stages": v3_stages,
        "execution": execution,
    }
    if windows:
        document["windows"] = windows
    return document


def _parse_mmcif_structure(data: bytes):
    if re.search(rb"(?im)^[ \t]*_atom_site\.occupancy(?:[ \t\r]+|$)", data):
        return MMCIFParser(QUIET=True).get_structure(
            "starting-structure", io.StringIO(data.decode("utf-8"))
        )
    mmcif = MMCIF2Dict(io.StringIO(data.decode("utf-8")))
    atom_ids = mmcif.get("_atom_site.id")
    if not isinstance(atom_ids, list) or not atom_ids:
        raise ValueError("The mmCIF atom-site loop is incomplete.")
    # ESMFold2 omits occupancy. Supply the conventional fully occupied value
    # only to Biopython's in-memory parser representation; source bytes stay exact.
    mmcif["_atom_site.occupancy"] = ["1.0"] * len(atom_ids)
    normalized = io.StringIO()
    writer = MMCIFIO()
    writer.set_dict(mmcif)
    writer.save(normalized)
    del atom_ids, writer, mmcif
    normalized.seek(0)
    return MMCIFParser(QUIET=True).get_structure("starting-structure", normalized)


def _structure_summary(structure_file: StructureFile) -> StartingStructureInspectionSummary:
    try:
        structure = (
            _parse_mmcif_structure(structure_file.data)
            if structure_file.format == "cif"
            else PDBParser(QUIET=True).get_structure(
                "starting-structure", io.StringIO(structure_file.data.decode("utf-8"))
            )
        )
        models = list(structure.get_models())
        chains = sorted({str(chain.id) for chain in structure.get_chains()})
        atoms = list(structure.get_atoms())
        hetero = sorted({
            str(residue.resname).strip()
            for residue in structure.get_residues()
            if str(residue.id[0]).strip() not in {"", " "}
        })
    except Exception as exc:
        raise _error(
            "MD_STARTING_STRUCTURE_PARSE_FAILED",
            "The starting structure could not be parsed safely.",
        ) from exc
    if not models or not chains or not atoms:
        raise _error(
            "MD_STARTING_STRUCTURE_PARSE_FAILED",
            "The starting structure has no parseable models, chains, or atoms.",
        )
    return StartingStructureInspectionSummary(
        model_count=len(models),
        chains=chains,
        atom_count=len(atoms),
        hetero_components=hetero,
        parser=StartingStructureParser(version=str(Bio.__version__)),
    )


def _admission(
    *,
    structure_file: StructureFile,
    chemistry_profile_id: str | None,
    profile: Mapping[str, Any] | None,
) -> StartingStructureAdmission:
    if chemistry_profile_id is None:
        return StartingStructureAdmission(
            state="profile_required",
            profile_id=None,
            code="MD_CHEMISTRY_PROFILE_REQUIRED",
            message="Select a chemistry profile for this starting structure.",
        )
    constraints = profile.get("launch_constraints") if isinstance(profile, Mapping) else None
    states = profile.get("states") if isinstance(profile, Mapping) else None
    if (
        not isinstance(profile, Mapping)
        or profile.get("id") != chemistry_profile_id
        or not isinstance(constraints, Mapping)
        or not isinstance(states, Mapping)
        or states.get("selectable") is not True
    ):
        return StartingStructureAdmission(
            state="blocked",
            profile_id=chemistry_profile_id,
            code="MD_CHEMISTRY_PROFILE_UNAVAILABLE",
            message="The selected chemistry profile is unavailable for launch.",
        )
    return StartingStructureAdmission(
        state="admitted",
        profile_id=chemistry_profile_id,
        code=None,
        message="The selected chemistry profile is available for this starting structure.",
    )


def inspect_resolved_structure(
    resolved: ResolvedStartingStructure,
    *,
    chemistry_profile_id: str | None = None,
    profile: Mapping[str, Any] | None = None,
) -> StartingStructureInspection:
    structure_file = read_resolved_structure(resolved)
    encoded_kind = quote(resolved.source_ref.kind, safe="")
    encoded_id = quote(resolved.source_ref.id, safe="")
    viewer_url = (
        f"/api/molecular-dynamics/starting-structures/{encoded_kind}/{encoded_id}/content"
        f"?expected_sha256={structure_file.sha256}"
    )
    if (resolved.source_ref.candidate_ref is not None or resolved.source_ref.cm_candidate_id is not None
            or resolved.source_ref.model_number is not None or resolved.source_ref.snapshot_job_id is not None):
        viewer_url += "&selection=" + quote(resolved.source_ref.model_dump_json(exclude_none=True), safe="")
    return StartingStructureInspection(
        schema_version="bms.md.starting-structure-inspection.v1",
        source_ref=resolved.source_ref,
        identity=StartingStructureIdentity(
            label=resolved.label,
            format=structure_file.format,
            size_bytes=structure_file.size_bytes,
            sha256=structure_file.sha256,
            pdb_id=resolved.pdb_id,
            producer_job_id=resolved.producer_job_id,
            design_id=resolved.design_id,
        ),
        viewer=StartingStructureViewer(
            url=viewer_url,
            format=structure_file.format,
            sha256=structure_file.sha256,
        ),
        inspection=_structure_summary(structure_file),
        admission=_admission(
            structure_file=structure_file,
            chemistry_profile_id=chemistry_profile_id,
            profile=profile,
        ),
    )


def require_expected_sha256(value: str) -> str:
    if _SHA256_RE.fullmatch(value) is None:
        raise _error(
            "MD_STARTING_STRUCTURE_DIGEST_INVALID",
            "expected_sha256 must be 64 lowercase hexadecimal characters.",
        )
    return value


__all__ = [
    "MAX_STARTING_STRUCTURE_BYTES",
    "PUBLIC_STRUCTURE_FORMAT",
    "ResolvedStartingStructure",
    "StartingStructureAdmission",
    "StartingStructureError",
    "StartingStructureInspectRequest",
    "StartingStructureInspection",
    "StartingStructureSourceRef",
    "StructureFile",
    "inspect_resolved_structure",
    "read_structure_file",
    "require_expected_sha256",
    "resolve_product_source",
]
