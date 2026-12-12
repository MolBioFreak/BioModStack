"""
Nextflow job launcher service.

Handles launching and managing Nextflow pipeline processes.
"""

import asyncio
import copy
import codecs
from collections import deque
import subprocess
import os
import signal
import json
import hashlib
import csv
import yaml
import shutil
import uuid
from pathlib import Path
from datetime import datetime
from typing import Callable, Deque, Dict, Any, Iterable, Iterator, Optional, List, Tuple, Set, Literal, TYPE_CHECKING, overload
import logging

from services import ont_submission_trust, stage_reporting
from services.canonical_json import canonical_json_bytes

if TYPE_CHECKING:
    from component_runtime import NativeInvocation, NativeInvocationPreview



logger = logging.getLogger(__name__)

CPU_RESERVED_THREADS = 4
MIN_DYNAMIC_GPU_CPUS = 2
DEFAULT_BOLTZ_CP_COMPAT_CONTAINER = "fold-cp.sif"
DEFAULT_NEXTFLOW_JAVA_HOME = Path.home() / ".local/jdks/temurin-17"
DEFAULT_NEXTFLOW_RETAINED_LOG_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_NEXTFLOW_RETAINED_LOG_MAX_LINES = 4_000
DEFAULT_NEXTFLOW_LOG_READ_BYTES = 256 * 1024
NEXTFLOW_LOG_TAIL_MAX_LINES = 2_048
NEXTFLOW_ATTEMPT_LOG_MAX_LINES = 1_024
NEXTFLOW_LOG_MAX_LINE_CHARS = 16_384
GPU_REQUIRED_MODEL_IDS: Set[str] = set()


def capture_terminal_job_publication_snapshot(job: Any) -> dict[str, Any]:
    """Capture every persisted Job column for terminal publication CAS."""
    from database import Job

    return {
        column.name: copy.deepcopy(getattr(job, column.name))
        for column in Job.__table__.columns
    }


async def publish_terminal_job_changes(
    session: Any,
    *,
    job_id: str,
    snapshot: dict[str, Any],
    changes: dict[str, Any],
) -> int:
    """Apply terminal changes only when the complete Job snapshot is unchanged."""
    from sqlalchemy import JSON, and_, bindparam, text, update
    from database import Job

    columns = {column.name: column for column in Job.__table__.columns}
    if set(snapshot) != set(columns):
        raise ValueError("terminal publication snapshot does not cover every Job column")
    if any(field not in columns for field in changes):
        raise ValueError("terminal publication contains an unknown Job column")
    # A gate the workflow opened itself leaves the row running with awaiting_input set; the only
    # change allowed through for that shape is the move to awaiting_input.
    gate_to_review = (
        snapshot.get("awaiting_input") is True
        and bool(snapshot.get("awaiting_stage"))
        and changes.get("status") == "awaiting_input"
    )
    if (
        snapshot.get("status") != "running"
        or snapshot.get("queue_status") != "running"
        or snapshot.get("paused") is not False
        or (snapshot.get("awaiting_input") is not False and not gate_to_review)
        or (snapshot.get("awaiting_stage") not in (None, "") and not gate_to_review)
        or (snapshot.get("awaiting_payload") not in (None, {}) and not gate_to_review)
    ):
        return 0
    from db_dialect import is_sqlite_dialect

    sqlite_backend = is_sqlite_dialect(session)
    predicates = [Job.id == job_id]
    for index, (field, value) in enumerate(snapshot.items()):
        column = columns[field]
        if isinstance(column.type, JSON):
            parameter_name = f"snapshot_json_{index}"
            expected_json = json.dumps(value, sort_keys=True, separators=(",", ":"))
            column_name = f'jobs."{field}"'
            if sqlite_backend:
                json_predicate = text(
                    f"""
                    (
                      ({column_name} IS NULL AND json_type(:{parameter_name}) = 'null')
                      OR (
                        {column_name} IS NOT NULL
                        AND json_valid({column_name})
                        AND NOT EXISTS (
                          SELECT 1
                          FROM json_tree({column_name}) AS current_json
                          LEFT JOIN json_tree(:{parameter_name}) AS expected_json
                            ON expected_json.fullkey = current_json.fullkey
                          WHERE expected_json.fullkey IS NULL
                             OR current_json.type IS NOT expected_json.type
                             OR current_json.atom IS NOT expected_json.atom
                        )
                        AND NOT EXISTS (
                          SELECT 1
                          FROM json_tree(:{parameter_name}) AS expected_json
                          LEFT JOIN json_tree({column_name}) AS current_json
                            ON current_json.fullkey = expected_json.fullkey
                          WHERE current_json.fullkey IS NULL
                             OR current_json.type IS NOT expected_json.type
                             OR current_json.atom IS NOT expected_json.atom
                        )
                      )
                    )
                    """
                ).bindparams(bindparam(parameter_name, expected_json))
            else:
                json_predicate = text(
                    f"""
                    (
                      ({column_name} IS NULL AND CAST(:{parameter_name} AS jsonb) = 'null'::jsonb)
                      OR (
                        {column_name} IS NOT NULL
                        AND ({column_name})::jsonb = CAST(:{parameter_name} AS jsonb)
                      )
                    )
                    """
                ).bindparams(bindparam(parameter_name, expected_json))
            predicates.append(json_predicate)
        else:
            predicates.append(column.is_(None) if value is None else column == value)
    result = await session.execute(
        update(Job)
        .where(and_(*predicates))
        .values(**copy.deepcopy(changes))
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)


def _parse_gpu_authority(raw_value: Any) -> int:
    if isinstance(raw_value, int) and not isinstance(raw_value, bool):
        value = raw_value
    elif isinstance(raw_value, str):
        token = raw_value.strip()
        if not token or any(character not in "0123456789" for character in token):
            raise ValueError("GPU authority must be a non-negative integer")
        value = int(token)
    else:
        raise ValueError("GPU authority must be a non-negative integer")
    if value < 0:
        raise ValueError("GPU authority must be a non-negative integer")
    return value


def _resolve_launch_gpu_id(job: Any, launch_params: Dict[str, Any], model_id: str) -> Optional[int]:
    """Resolve the physical GPU from durable scheduler authority."""
    normalized_model_id = str(model_id or "").strip().lower()
    gpu_required = normalized_model_id in GPU_REQUIRED_MODEL_IDS
    raw_assigned = getattr(job, "assigned_gpu", None)
    raw_pinned = getattr(job, "pinned_gpu", None)
    raw_launch = launch_params.get("gpu_id")

    if raw_assigned in (None, ""):
        if gpu_required:
            raise RuntimeError("GPU-required workflow has no authoritative scheduler GPU assignment")
        return None

    try:
        assigned_gpu = _parse_gpu_authority(raw_assigned)
    except ValueError as exc:
        raise RuntimeError("Workflow has an invalid Job.assigned_gpu scheduler authority") from exc

    if gpu_required and raw_pinned in (None, ""):
        raise RuntimeError("GPU-required workflow has no authoritative pinned GPU")

    for field, raw_expected in (("pinned_gpu", raw_pinned), ("launch gpu_id", raw_launch)):
        if raw_expected in (None, ""):
            continue
        try:
            expected_gpu = _parse_gpu_authority(raw_expected)
        except ValueError as exc:
            raise RuntimeError(f"Workflow has an invalid {field} GPU authority") from exc
        if expected_gpu != assigned_gpu:
            raise RuntimeError(
                f"Assigned GPU {assigned_gpu} does not match authoritative {field}={expected_gpu}"
            )

    return assigned_gpu


def _bounded_env_int(name: str, default: int, minimum: int) -> int:
    """Read a positive integer limit from the environment with a safe floor."""
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def read_incremental_log_chunk(log_path: Path, offset: int, max_bytes: int) -> Tuple[bytes, int]:
    """Read at most ``max_bytes`` from an append-only durable log."""
    if not log_path.exists():
        return b"", max(0, offset)
    safe_offset = max(0, offset)
    with open(log_path, "rb") as reader:
        reader.seek(safe_offset)
        chunk = reader.read(max(1, max_bytes))
    return chunk, safe_offset + len(chunk)


class _BoundedLogTail:
    """Retain a diagnostic tail bounded by lines, line length, and UTF-8 bytes."""

    def __init__(self, *, max_lines: int, max_line_chars: int, max_bytes: int) -> None:
        self.max_lines = max(1, int(max_lines))
        self.max_line_chars = max(1, int(max_line_chars))
        self.max_bytes = max(1, int(max_bytes))
        self._lines: Deque[Tuple[str, int]] = deque()
        self.byte_size = 0

    def _truncate_to_byte_limit(self, text: str) -> str:
        encoded = text.encode("utf-8", errors="replace")
        if len(encoded) <= self.max_bytes:
            return text
        newline = "\n" if text.endswith("\n") else ""
        body = text[:-1] if newline else text
        marker = "...[truncated]..."
        fixed_bytes = len((marker + newline).encode("utf-8"))
        if fixed_bytes >= self.max_bytes:
            return (marker + newline).encode("utf-8")[-self.max_bytes :].decode(
                "utf-8", errors="ignore"
            )
        budget = self.max_bytes - fixed_bytes
        body_bytes = body.encode("utf-8", errors="replace")
        prefix = body_bytes[: budget // 2].decode("utf-8", errors="ignore")
        suffix = body_bytes[-(budget - budget // 2) :].decode("utf-8", errors="ignore")
        return prefix + marker + suffix + newline

    def append(self, line: str) -> None:
        text = str(line)
        if len(text) > self.max_line_chars:
            newline = "\n" if text.endswith("\n") else ""
            body = text[:-1] if newline else text
            marker = "...[truncated]..."
            available = self.max_line_chars - len(marker) - len(newline)
            if available <= 1:
                text = (marker + newline)[-self.max_line_chars :]
            else:
                prefix_len = available // 2
                suffix_len = available - prefix_len
                text = body[:prefix_len] + marker + body[-suffix_len:] + newline
        text = self._truncate_to_byte_limit(text)
        size = len(text.encode("utf-8", errors="replace"))
        self._lines.append((text, size))
        self.byte_size += size
        while len(self._lines) > self.max_lines or self.byte_size > self.max_bytes:
            _discarded, discarded_size = self._lines.popleft()
            self.byte_size -= discarded_size

    def __iter__(self) -> Iterator[str]:
        return (line for line, _size in self._lines)

    def __len__(self) -> int:
        return len(self._lines)

    def tail(self, count: int) -> List[str]:
        if count <= 0:
            return []
        return [line for line, _size in list(self._lines)[-count:]]


class _IncrementalLogReader:
    """Decode bounded chunks without splitting UTF-8 or duplicating final EOF data."""

    def __init__(self, log_path: Path, *, offset: int, max_read_bytes: int, max_line_chars: int) -> None:
        self.log_path = log_path
        self.offset = max(0, int(offset))
        self.max_read_bytes = max(1, int(max_read_bytes))
        self.max_line_chars = max(1, int(max_line_chars))
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._pending = ""
        self._finished = False

    def _take_complete_lines(self, text: str, *, final: bool) -> List[str]:
        combined = self._pending + text
        self._pending = ""
        lines = combined.splitlines(keepends=True)
        if lines and not lines[-1].endswith(("\n", "\r")):
            self._pending = lines.pop()
        while len(self._pending) > self.max_line_chars:
            lines.append(self._pending[: self.max_line_chars])
            self._pending = self._pending[self.max_line_chars :]
        if final and self._pending:
            lines.append(self._pending)
            self._pending = ""
        return lines

    def read_available(self, *, final: bool = False) -> List[str]:
        if self._finished:
            return []
        lines: List[str] = []
        while True:
            chunk, self.offset = read_incremental_log_chunk(
                self.log_path, self.offset, self.max_read_bytes
            )
            if chunk:
                lines.extend(self._take_complete_lines(self._decoder.decode(chunk), final=False))
                if not final:
                    break
                continue
            if final:
                lines.extend(self._take_complete_lines(self._decoder.decode(b"", final=True), final=True))
                self._finished = True
            break
        return lines


def _java_patch_version(text: str) -> Optional[str]:
    """Extract a Java 17.0.x patch token from java/jspawnhelper output."""
    import re

    match = re.search(r"17\.0\.\d+", text or "")
    return match.group(0) if match else None


def _path_is_java_home(path: Path) -> bool:
    return bool(path) and (path / "bin" / "java").exists()


def resolve_nextflow_java_env(base_env: Dict[str, str]) -> Tuple[Dict[str, str], List[str]]:
    """Pin Nextflow launches to a consistent JDK when one is available.

    BMS has observed system OpenJDK package drift where the active JVM and
    lib/jspawnhelper came from different patch versions. Nextflow uses Java
    ProcessBuilder heavily, so that mismatch can wedge local workflow tasks.
    """
    env = dict(base_env)
    notes: List[str] = []
    explicit = (os.getenv("BMS_NEXTFLOW_JAVA_HOME") or "").strip()
    candidates: List[Tuple[str, Path]] = []
    if explicit:
        candidates.append(("BMS_NEXTFLOW_JAVA_HOME", Path(explicit).expanduser()))
    candidates.append(("default Temurin JDK", DEFAULT_NEXTFLOW_JAVA_HOME))
    inherited = (env.get("JAVA_HOME") or "").strip()
    if inherited:
        candidates.append(("inherited JAVA_HOME", Path(inherited).expanduser()))

    for label, candidate in candidates:
        if _path_is_java_home(candidate):
            resolved = str(candidate)
            env["JAVA_HOME"] = resolved
            java_bin = str(candidate / "bin")
            old_path = env.get("PATH", "")
            env["PATH"] = java_bin if not old_path else f"{java_bin}:{old_path}"
            notes.append(f"Nextflow Java pinned from {label}: {resolved}")
            return env, notes

    notes.append("No explicit/default JAVA_HOME found for Nextflow; using existing PATH")
    return env, notes


def preflight_nextflow_java(env: Dict[str, str]) -> Tuple[bool, str]:
    """Validate that the selected Java runtime is internally consistent."""
    java_home = (env.get("JAVA_HOME") or "").strip()
    java_bin = Path(java_home) / "bin" / "java" if java_home else Path("java")
    try:
        result = subprocess.run(
            [str(java_bin), "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )
    except Exception as exc:
        return False, f"java -version failed for {java_bin}: {exc}"

    java_output = result.stdout or ""
    if result.returncode != 0:
        return False, f"java -version exited {result.returncode}: {java_output.strip()}"

    java_version = _java_patch_version(java_output)
    if java_home:
        helper = Path(java_home) / "lib" / "jspawnhelper"
        if helper.exists():
            try:
                helper_text = helper.read_bytes().decode("utf-8", errors="ignore")
            except Exception as exc:
                return False, f"Could not read jspawnhelper {helper}: {exc}"
            helper_version = _java_patch_version(helper_text)
            if java_version and helper_version and java_version != helper_version:
                return (
                    False,
                    "Java/jspawnhelper version mismatch: "
                    f"java={java_version} helper={helper_version} JAVA_HOME={java_home}",
                )
            return True, f"Java preflight ok: java={java_version or 'unknown'} JAVA_HOME={java_home}"
        return True, f"Java preflight ok: java={java_version or 'unknown'} JAVA_HOME={java_home}; no jspawnhelper found"

    return True, f"Java preflight ok from PATH: java={java_version or 'unknown'}"

# Track running processes
_running_processes: Dict[str, asyncio.subprocess.Process] = {}
_running_units: Dict[str, str] = {}
_launching_jobs: Set[str] = set()
_launching_job_counts: Dict[str, int] = {}
_detached_launch_tasks: Set[asyncio.Task] = set()

from paths import (
    get_code_root,
    get_db_path,
    get_data_root,
    get_work_dir,
    get_results_dir,
    get_weights_root,
    get_rfd_models_dir,
    get_colabfold_db,
    get_msa_cache_dir,
)
from antibody_pipeline_contract import (
    ANTIBODY_DENOVO_PIPELINE,
    ANTIBODY_REFINEMENT_PIPELINE,
    is_antibody_pipeline_mode,
)

from .boltzgen_scaffolding import prepare_boltzgen_params_for_launch
from .gpu_config import read_scheduler_config

from .ont_ngs_contract import normalize_ont_launch_params, resolve_ont_workflow_alias
from .workflow_adapter import (
    cancel_via_workflow_adapter,
    get_adapter_running_jobs,
    launch_via_workflow_adapter,
    workflow_adapter_enabled,
)
from .execution_ownership import (
    DuplicateUnitError,
    ExecutionOwnershipError,
    LaneIdentityError,
    UnitNotFoundError,
    adapter_identity_from_environment,
    build_systemd_run_command,
    cancel_systemd_workflow_unit,
    configured_lane,
    create_systemd_workflow_unit,
    discover_active_workflow_units,
    is_legacy_numeric_run_id,
    owner_receipt,
    release_scheduler_gpu_assignment,
    show_unit_properties,
    unit_has_empty_cgroup,
    TRANSIENT_WORKFLOW_UNIT_ENV,
    TRANSIENT_WORKFLOW_UNIT_NAME_ENV,
    TRANSIENT_WORKFLOW_OWNER_NONCE_ENV,
    assert_unit_lane,
)
from runtime_policy import assert_workflow_launch_allowed

# Project root (parent of platform directory)
PROJECT_ROOT = get_code_root()


def transient_workflow_runner_mode() -> bool:
    """Return true only inside the adapter-owned transient runner service."""
    return os.getenv(TRANSIENT_WORKFLOW_UNIT_ENV) == "1"

LEGACY_MAIN_ENTRYPOINT = "main.nf"
DEFAULT_WORKFLOW_ENTRYPOINT = "workflows/protein_design.nf"
COMPLEX_PREDICTION_ENTRYPOINT = "workflows/complex_prediction.nf"
STRUCTURE_PREDICTION_ENTRYPOINT = "workflows/structure_prediction.nf"

PUBLIC_SEQUENCE_MODES = frozenset({
    ('fampnn', 'design'), ('fampnn', 'fixed_backbone'),
    ('fampnn', 'binder_design'), ('proteinmpnn', 'design'),
})

# Workflow/product-specific Nextflow entrypoints that have been intentionally
# migrated away from the legacy global main.nf router. Keep this keyed by the
# resolved BioModStack workflow/profile identity only when the profile is not a
# shared engine. Profiles such as "boltz" and "protenix" are reused by ordinary
# structure prediction, antibody validation, PPiFlow, mutagenesis, and core
# protein-design contexts; those route through MODEL_MODE_WORKFLOW_ENTRYPOINTS.
WORKFLOW_ENTRYPOINTS: Dict[str, str] = {
    "ont_basecall_dna": "workflows/ngs/ont_basecall_dna.nf",
    "ont_basecall_rna": "workflows/ngs/ont_basecall_rna.nf",
    "ont_plasmid_qc": "workflows/ngs/ont_plasmid_qc.nf",
    "ont_construct_screening": "workflows/ngs/ont_construct_screening.nf",
    "ont_methylation_analysis": "workflows/ngs/ont_methylation_analysis.nf",
    "ont_fastq_qc": "workflows/ngs/ont_fastq_qc.nf",
    "ont_pooled_reference_assignment": "workflows/ngs/ont_pooled_reference_assignment.nf",
    "wf_clone_validation": "workflows/ngs/wf_clone_validation.nf",
    "wf_bacterial_genomes": "workflows/ngs/epi2me_workflow.nf",
    "wf_amplicon": "workflows/ngs/epi2me_workflow.nf",
    "wf_aav_qc": "workflows/ngs/epi2me_workflow.nf",
    "wf_metagenomics": "workflows/ngs/epi2me_workflow.nf",
    "wf_16s": "workflows/ngs/epi2me_workflow.nf",
    "wf_transcriptomes": "workflows/ngs/epi2me_workflow.nf",
    "wf_single_cell": "workflows/ngs/epi2me_workflow.nf",
    "wf_human_variation": "workflows/ngs/epi2me_workflow.nf",
    "wf_somatic_variation": "workflows/ngs/epi2me_workflow.nf",
    "region_redesign": "workflows/region_redesign.nf",
    "denovo_generation": "workflows/denovo_generation.nf",


    "boltz_cp_experimental": "workflows/boltz_cp_experimental.nf",
    "conformational_mapping": "workflows/conformational_mapping.nf",
    "molecular_dynamics": "workflows/experimental/molecular_dynamics/orchestrator.nf",

    "ppiflow_generator": "workflows/ppiflow_generator_design.nf",
    "antibody_child": "workflows/antibody_child.nf",
    "maturation_child": "workflows/maturation_child.nf",
}

from services.bindcraft2_runtime import NATIVE_ACTIONS as BC2_NATIVE_ACTIONS
from services.caliby_native import SUPPORTED_MODES as CALIBY_NATIVE_MODES
from services.ligandmpnn_design import MODES as LIGANDMPNN_DESIGN_MODES

MODEL_MODE_WORKFLOW_ENTRYPOINTS: Dict[Tuple[str, str], str] = {
    ('laproteina', 'evaluate'): 'workflows/laproteina_evaluation.nf',
    ('protonpottsmpnn', 'redesign'): 'workflows/protonpottsmpnn_design.nf',
    ('pytorch_frustratometer', 'analyze'): 'workflows/frustratometer_analysis.nf',
    **{('bindcraft2', native_mode): 'workflows/bindcraft2.nf'
       for native_mode in ('campaign', *BC2_NATIVE_ACTIONS)},
    ('binder_refinement', 'refine'): 'workflows/binder_refinement.nf',
    ('caliby_binder', 'design'): 'workflows/caliby_binder.nf',
    **{('caliby_experimental', native_mode): 'workflows/caliby_native.nf'
       for native_mode in CALIBY_NATIVE_MODES},
    **{('boltzgen', generation_mode): 'workflows/boltzgen_generation.nf'
       for generation_mode in ('protein_binder', 'peptide_binder', 'nanobody_binder', 'antibody_binder', 'ligand_binder', 'ntp_binder', 'scaffold_around_ligand', 'backbone_docking')},
    **{('ppiflow', generation_mode): 'workflows/ppiflow_generation.nf'
       for generation_mode in ('protein_binder', 'antibody_binder', 'nanobody_binder')},
    **{pair: 'workflows/protein_sequence_design.nf' for pair in PUBLIC_SEQUENCE_MODES},
    # Selected post-round diagnostic only; not a sequence-design mode. The
    # enabled LigandMPNN YAML must not advertise it before the parent submits
    # its sealed, nonempty selection manifest through this exact route.
    ('ligandmpnn', 'interface_context'): 'workflows/ligandmpnn_interface_context.nf',
    **{('ligandmpnn', native_mode): 'workflows/ligandmpnn_design.nf'
       for native_mode in LIGANDMPNN_DESIGN_MODES},
    ("antibody_denovo", ANTIBODY_DENOVO_PIPELINE): "workflows/antibody_denovo.nf",
    ("antibody_denovo", ANTIBODY_REFINEMENT_PIPELINE): "workflows/antibody_denovo.nf",
    ("antibody_denovo", "default"): "workflows/antibody_denovo.nf",
    ("template_antibody_denovo", ANTIBODY_DENOVO_PIPELINE): "workflows/antibody_denovo.nf",
    ("template_antibody_denovo", ANTIBODY_REFINEMENT_PIPELINE): "workflows/antibody_denovo.nf",
    ("template_antibody_denovo", "default"): "workflows/antibody_denovo.nf",
    ("template_antibody_denovo", "maturation_child"): "workflows/maturation_child.nf",

    ("boltz2", "predict"): STRUCTURE_PREDICTION_ENTRYPOINT,
    ("protenix", "predict"): STRUCTURE_PREDICTION_ENTRYPOINT,
    ("esmfold2", "predict"): STRUCTURE_PREDICTION_ENTRYPOINT,
    ("esmfold2", "complex"): STRUCTURE_PREDICTION_ENTRYPOINT,
    ("esmfold2", "blind_pose"): "workflows/binder_blind_pose.nf",
    ("boltz2", "complex"): COMPLEX_PREDICTION_ENTRYPOINT,
    ("protenix", "complex"): COMPLEX_PREDICTION_ENTRYPOINT,
    ("opendde", "predict"): STRUCTURE_PREDICTION_ENTRYPOINT,
    ("opendde", "complex"): COMPLEX_PREDICTION_ENTRYPOINT,
    ("opendde", "design_backbone"): "workflows/denovo_generation.nf",

    # Internal generators selected through the supported antibody parent only.
    ("antibody_denovo", "nanobody_binder"): "workflows/protein_design.nf",
    ("antibody_denovo", "generator_backbone_refine"): "workflows/ppiflow_generator_design.nf",

    ("antibody_child", "validation_batch"): "workflows/antibody_child.nf",
    ("fampnn_child", "sequence_design"): "workflows/fampnn_child.nf",
    **{('boltzgen_child', mode): 'workflows/boltzgen_child.nf'
       for mode in ('nanobody_binder', 'peptide_binder', 'protein_binder')},
    ("protein_modification_experimental", "de_novo_design"): "workflows/rfd4_proteina.nf",
    ("protein_modification_experimental", "region_redesign"): "workflows/region_redesign.nf",
    ("molecular_dynamics", "simulate"): "workflows/experimental/molecular_dynamics/orchestrator.nf",
    ("molecular_dynamics", "replica"): "workflows/experimental/molecular_dynamics/replica.nf",
    ("molecular_dynamics", "analyze"): "workflows/experimental/molecular_dynamics/analyze.nf",
    ("conformational_mapping", "map"): "workflows/conformational_mapping.nf",
    ("family_msa_protein", "family_msa"): "workflows/family_msa.nf",
    ("family_msa_nucleic", "family_msa"): "workflows/family_msa.nf",
}


def _params_request_complex_prediction(params: Optional[Dict[str, Any]]) -> bool:
    if not params:
        return False
    return any(
        params.get(key)
        for key in (
            "complex_components",
            "complex_json_path",
            "complex_batch_dir",
            "opendde_complex_components_file",
        )
    )


def resolve_nextflow_entrypoint(
    *,
    effective_profile: str,
    model_id: Optional[str] = None,
    mode: Optional[str] = None,
    params: Optional[Dict[str, Any]] = None,
) -> str:
    """Return the workflow-specific Nextflow entrypoint for a launch.

    Entrypoint selection is by product/workflow intent, not by shared engine
    profile alone. Unknown legacy protein-design modes route to
    workflows/protein_design.nf; main.nf is only a thin CLI compatibility wrapper.
    """
    normalized_model_id = str(model_id or "").strip()
    normalized_mode = str(mode or "").strip()
    if normalized_model_id.lower() == "bind" + "craft":
        raise ValueError("This retired workflow has been permanently removed")

    selected_generator = (((params or {}).get('generator') or 'rfd4_proteina')
        if normalized_model_id == 'protein_modification_experimental' and normalized_mode == 'de_novo_design'
        else normalized_model_id)
    if normalized_model_id == 'laproteina' and normalized_mode == 'evaluate':
        return 'workflows/laproteina_evaluation.nf'
    if selected_generator in {'rfd4_proteina', 'complexa'}:
        if normalized_model_id == selected_generator and normalized_mode not in {'generate', 'evaluate'}:
            raise ValueError(f'Unsupported {selected_generator} mode: {normalized_mode}')
        return f'workflows/{selected_generator}.nf'

    if normalized_model_id in {"boltzgen", "ppiflow"}:
        # Initial generation has its own typed native path. Historical seeded
        # partial flow stays under its existing antibody parent identity; an
        # unknown mode must not fall through to an unrelated protein workflow.
        generation_entrypoint = MODEL_MODE_WORKFLOW_ENTRYPOINTS.get(
            (normalized_model_id, normalized_mode)
        )
        if generation_entrypoint is None:
            raise ValueError(
                f"Unsupported generation mode '{normalized_mode}' for '{normalized_model_id}'"
            )
        return generation_entrypoint

    if (
        normalized_model_id == "protein_modification_experimental"
        and normalized_mode == "de_novo_design"
    ):
        gen = str((params or {}).get("generator") or "rfd4_proteina").strip().lower()
        if gen in {"disco", "laproteina", "opendde_co"}:
            return "workflows/denovo_generation.nf"
        raise ValueError(f"Unsupported de_novo_design generator: '{gen}'")

    if (
        normalized_model_id in {"boltz2", "protenix", "opendde"}
        and normalized_mode != "design_backbone"
        and _params_request_complex_prediction(params)
    ):
        return COMPLEX_PREDICTION_ENTRYPOINT

    model_mode_entrypoint = MODEL_MODE_WORKFLOW_ENTRYPOINTS.get((normalized_model_id, normalized_mode))
    if model_mode_entrypoint:
        return model_mode_entrypoint

    legacy_profile_aliases = {
        "nanopore_methylation": "ont_methylation_analysis",
    }
    requested_profile = str(effective_profile or "").strip()
    if requested_profile == "esmfold2":
        return STRUCTURE_PREDICTION_ENTRYPOINT
    if requested_profile == "boltzgen":
        raise ValueError(
            "This is an internal de-novo engine; launch the antibody_denovo workflow"
        )
    normalized_profile = legacy_profile_aliases.get(
        requested_profile,
        resolve_ont_workflow_alias(requested_profile),
    )
    return WORKFLOW_ENTRYPOINTS.get(normalized_profile, DEFAULT_WORKFLOW_ENTRYPOINT)


def _read_recent_progress_lines(log_path: Path, max_lines: int = 200) -> str:
    """Read the existing progress window without rescanning an entire native log.

    Native tqdm output may use carriage returns rather than newline bytes. Keep
    TextIO's universal-newline semantics, including CRLF split across chunks.
    This is display-only progress parsing, never execution or completion truth.
    """
    import io

    if max_lines <= 0:
        return ""
    chunks: list[bytes] = []
    separators = 0
    newer_first_byte = b""
    with log_path.open("rb") as reader:
        position = reader.seek(0, os.SEEK_END)
        while position > 0 and separators <= max_lines:
            size = min(position, 64 * 1024)
            position -= size
            reader.seek(position)
            chunk = reader.read(size)
            separators += chunk.count(b"\n") + chunk.count(b"\r") - chunk.count(b"\r\n")
            if chunk.endswith(b"\r") and newer_first_byte == b"\n":
                separators -= 1
            newer_first_byte = chunk[:1]
            chunks.append(chunk)
    text = b"".join(reversed(chunks)).decode("utf-8", errors="replace")
    return "".join(io.StringIO(text, newline=None).readlines()[-max_lines:])


def parse_stage_progress(work_dir: str, stage: str, total_designs: int = None) -> Optional[str]:
    """
    Parse progress from a Nextflow work directory's .command.log.
    
    Returns a string like "5/30" or None if progress can't be determined.
    
    Each stage has different log patterns:
    - RFAntibody: "Making design antibody_job_X" / "Finished design"
    - FAMPNN/RunFAMPNN: "Processing design X" / pdb file counts
    - Boltz2: "[step X/1000]" or completed sample counts
    """
    import re
    
    if not work_dir:
        return None
    
    try:
        content_chunks = []
        for candidate in (".command.log", ".command.out", ".command.err"):
            log_path = Path(work_dir) / candidate
            if not log_path.exists():
                continue
            content_chunks.append(_read_recent_progress_lines(log_path))
        if not content_chunks:
            return None
        content = '\n'.join(content_chunks)
        
        stage_lower = stage.lower() if stage else ""
        
        # RFAntibody: Count "Making design" or "Finished design"
        if 'rfantibody' in stage_lower:
            output_dir = Path(work_dir) / "output"
            completed_outputs = 0
            if output_dir.exists():
                completed_outputs = len(list(output_dir.glob("rfantibody_child_*.pdb")))

            # Count completed designs from recent logs as a fallback only.
            finished = len(re.findall(r'Finished design in', content))
            completed = max(completed_outputs, finished)
            timestep_match = re.findall(r'Timestep\s+(\d+)', content, re.IGNORECASE)
            making_match = re.findall(r'Making design .*?_(\d+)(?:\D|$)', content)
            if timestep_match:
                current_timestep = timestep_match[-1]
                if making_match:
                    current_design = int(making_match[-1]) + 1
                else:
                    current_design = completed + 1
                if total_designs:
                    current_design = min(current_design, total_designs)
                if total_designs:
                    return f"design {current_design}/{total_designs}, diffusion t={current_timestep}"
                return f"design {current_design}, diffusion t={current_timestep}"
            # Try to get total from params or estimate from log
            if total_designs:
                return f"{completed}/{total_designs}"
            # Look for "Making design antibody_job_X" to estimate
            making = re.findall(r'Making design.*antibody_job_(\d+)', content)
            if making:
                max_idx = max(int(m) for m in making) + 1  # 0-indexed
                return f"{completed}/{max_idx}"
            return f"{completed}/?" if completed else None
        
        # FAMPNN: Check for tqdm progress bar or completed designs
        elif 'fampnn' in stage_lower:
            # Check for tqdm progress bar: "Sampling...:  13%|█▎ | 67/500"
            tqdm_match = re.findall(r'\|\s*(\d+)/(\d+)\s*\[', content)
            if tqdm_match:
                last_progress = tqdm_match[-1]
                return f"step {last_progress[0]}/{last_progress[1]}"
            # Fallback: count completed designs
            completed = len(re.findall(r'Saved design', content, re.IGNORECASE))
            if completed and total_designs:
                return f"{completed}/{total_designs}"
            return None

        # Wait stages: child orchestration progress
        elif 'waitfor' in stage_lower and 'children' in stage_lower:
            wait_matches = re.findall(
                r'Progress:\s*(\d+)/(\d+)\s+done,\s*(\d+)\s+running,\s*(\d+)\s+pending,\s*(\d+)\s+failed,\s*(\d+)\s+cancelled',
                content,
                re.IGNORECASE,
            )
            if wait_matches:
                done, total, running, pending, failed, cancelled = wait_matches[-1]
                detail_bits = [f"{done}/{total} done"]
                if int(running) > 0:
                    detail_bits.append(f"{running} running")
                if int(pending) > 0:
                    detail_bits.append(f"{pending} pending")
                if int(failed) > 0:
                    detail_bits.append(f"{failed} failed")
                if int(cancelled) > 0:
                    detail_bits.append(f"{cancelled} cancelled")
                return ", ".join(detail_bits)
            if re.search(r'All children complete!', content, re.IGNORECASE):
                return "complete"
            return None
        
        # PPIFlow / maturation partial-flow: Lightning tqdm progress and output samples
        elif 'ppiflow' in stage_lower or 'partialflow' in stage_lower or 'maturation' in stage_lower:
            # tqdm-style progress, e.g.:
            # "Testing DataLoader 0:  25%|██▌ | 2/8 [05:20<16:00, 0.01it/s]"
            ppiflow_matches = re.findall(
                r'Testing DataLoader\s+\d+:\s+(\d+)%\|.*?\|\s*(\d+)/(\d+)\s*\[',
                content,
            )
            if ppiflow_matches:
                percent, done, total = ppiflow_matches[-1]
                return f"PPIFlow sample {done}/{total} ({percent}%)"

            # Fallback to produced sample files. This is useful because PPIFlow
            # only prints tqdm carriage-return lines and the API may poll between
            # full line refreshes.
            ppiflow_out = Path(work_dir) / "ppiflow_out"
            if ppiflow_out.exists():
                completed = len(list(ppiflow_out.glob("sample*.pdb")))
                if completed:
                    total_match = re.findall(r'samples_per_target[=\s:]+(\d+)', content)
                    total = total_match[-1] if total_match else "?"
                    return f"PPIFlow sample {completed}/{total}"
            return None

        # Boltz2: Look for step counters or sample completion
        elif 'boltz' in stage_lower:
            # Check for diffusion steps [500/1000]
            step_match = re.findall(r'\[(\d+)/(\d+)\]', content)
            if step_match:
                last_step = step_match[-1]
                return f"step {last_step[0]}/{last_step[1]}"
            # Count completed samples
            samples = len(re.findall(r'Saved prediction|Completed sample', content, re.IGNORECASE))
            if samples and total_designs:
                return f"{samples}/{total_designs}"
            return None

        return None
        
    except Exception as e:
        logger.debug(f"Error parsing progress from {work_dir}: {e}")
        return None


def infer_task_work_dir(task_bucket: str, task_prefix: str) -> Optional[str]:
    if not task_bucket or not task_prefix:
        return None
    work_roots = [Path(get_work_dir()), PROJECT_ROOT / "work"]
    seen_roots = set()
    for work_root in work_roots:
        root_key = str(work_root)
        if root_key in seen_roots:
            continue
        seen_roots.add(root_key)
        bucket_dir = work_root / task_bucket
        if not bucket_dir.exists():
            continue
        try:
            matches = sorted(bucket_dir.glob(f"{task_prefix}*"))
        except Exception:
            continue
        for candidate in matches:
            if candidate.is_dir():
                return str(candidate)
    return None


def sanitize_filename(name: str) -> str:
    """
    Sanitize a string for use as a filename in shell commands.
    
    - Replaces spaces with underscores
    - Removes special characters that could break shell commands
    - Preserves alphanumeric, underscore, hyphen, and dot
    """
    import re
    if not name:
        return "unnamed"
    # Replace spaces with underscores
    sanitized = name.replace(' ', '_')
    # Remove any characters that aren't alphanumeric, underscore, hyphen, or dot
    sanitized = re.sub(r'[^\w\-.]', '', sanitized)
    # Collapse multiple underscores
    sanitized = re.sub(r'_+', '_', sanitized)
    # Remove leading/trailing underscores
    sanitized = sanitized.strip('_')
    # Ensure not empty
    return sanitized if sanitized else "unnamed"


def _normalize_sequence_batch_entries(raw: object, *, prefix: str = "variant") -> List[Dict[str, str]]:
    if not isinstance(raw, list):
        return []

    safe_prefix = sanitize_filename(prefix) or "variant"
    entries: List[Dict[str, str]] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        sequence = str(item.get("sequence") or "").strip().upper()
        sequence = "".join(char for char in sequence if char.isalpha())
        if not sequence:
            continue
        raw_name = str(item.get("name") or "").strip()
        safe_name = sanitize_filename(raw_name) if raw_name else ""
        safe_suffix = safe_name[:48] if safe_name else "seq"
        runtime_name = f"{safe_prefix}_{index:03d}"
        if safe_suffix:
            runtime_name = f"{runtime_name}_{safe_suffix}"
        entries.append(
            {
                "name": runtime_name,
                "sequence": sequence,
                "label": raw_name or runtime_name,
                "original_name": raw_name or "",
                "batch_index": str(index),
            }
        )
    return entries


def _write_sequence_batch_name_map(
    *,
    output_dir: Path,
    entries: List[Dict[str, Any]],
    write_input=None,
) -> None:
    if not entries:
        return

    csv_path = output_dir / "sequence_batch_manifest.csv"
    from io import StringIO
    from component_runtime import durable_write
    write_input = write_input or durable_write
    with StringIO(newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "batch_index",
                "runtime_name",
                "label",
                "original_name",
                "sequence_length",
                "sequence",
                "complex_json",
            ],
        )
        writer.writeheader()
        for entry in entries:
            writer.writerow(
                {
                    "batch_index": entry.get("batch_index", ""),
                    "runtime_name": entry.get("name", ""),
                    "label": entry.get("label", ""),
                    "original_name": entry.get("original_name", ""),
                    "sequence_length": len(str(entry.get("sequence") or "")),
                    "sequence": entry.get("sequence", ""),
                    "complex_json": entry.get("complex_json", ""),
                }
            )
        write_input(csv_path, handle.getvalue().encode('utf-8'))


def _sequence_batch_prefix(params):
    return str(
        params.get("sequence_batch_prefix")
        or params.get("sequence_name")
        or params.get("job_name")
        or params.get("name")
        or "variant"
    ).strip()


def sequence_batch_roster(params):
    return _normalize_sequence_batch_entries(
        params.get("sequence_batch_entries", None),
        prefix=_sequence_batch_prefix(params),
    )


def _write_sequence_batch_payloads(
    *,
    output_dir: str,
    params: Dict[str, Any],
    complex_components: Optional[List[Dict[str, Any]]],
    write_input=None,
    task_chemistry=None,
) -> Tuple[Optional[Path], Optional[Path], Optional[List[Dict[str, Any]]]]:
    from component_runtime import durable_write
    write_input = write_input or durable_write
    batch_entries = sequence_batch_roster(params)
    params.pop('sequence_batch_entries', None)
    if not batch_entries:
        return None, None, complex_components

    out_root = Path(output_dir)

    sequence_batch_json_path: Optional[Path] = None
    complex_batch_dir: Optional[Path] = None

    if complex_components:
        normalized_components: List[Dict[str, Any]] = [dict(component) for component in complex_components]
        protein_components = [
            component
            for component in normalized_components
            if str(component.get("type") or "").strip().lower() in {"protein", "peptide"}
        ]

        if len(protein_components) == 1 and not any(
            params.get(key) for key in ('sequence_batch_component_id', 'binder_chains', 'primary_chain_id')
        ):
            used_ids = set()
            for component in normalized_components:
                identities = component.get('id') or []
                identities = identities if isinstance(identities, list) else [identities]
                used_ids.update(str(value).strip() for value in identities if str(value).strip())
                used_ids.update(component.get('copy_ids') or [])
            implicit_component_id = ""
            for candidate_ord in range(ord("A"), ord("Z") + 1):
                candidate = chr(candidate_ord)
                if candidate not in used_ids:
                    implicit_component_id = candidate
                    break
            if not implicit_component_id:
                implicit_component_id = f"P{len(used_ids) + 1}"

            batch_binder_name = (
                str(params.get("sequence_batch_component_name") or "").strip()
                or f"{_sequence_batch_prefix(params)} binder"
            )
            normalized_components.append(
                {
                    "type": "protein",
                    "id": implicit_component_id,
                    "sequence": batch_entries[0]["sequence"],
                    "name": batch_binder_name,
                }
            )
            params["sequence_batch_component_id"] = implicit_component_id

        replace_component_id = str(
            params.get("sequence_batch_component_id")
            or params.get("binder_chains")
            or params.get("primary_chain_id")
            or ""
        ).split(",")[0].strip()
        if not replace_component_id:
            protein_ids = [
                str(component.get("id") or "").strip()
                for component in normalized_components
                if str(component.get("type") or "").strip().lower() in {"protein", "peptide"}
            ]
            replace_component_id = protein_ids[-1] if protein_ids else ""
        if not replace_component_id:
            raise ValueError("Could not determine which complex protein component should be replaced by sequence_batch_entries")

        complex_batch_dir = out_root / "complex_batch_inputs"
        batch_manifest: List[Dict[str, Any]] = []
        for index, entry in enumerate(batch_entries, start=1):
            variant_name = sanitize_filename(f"{entry['name']}")
            variant_components: List[Dict[str, Any]] = []
            replaced = False
            invalidated_annotations = {}
            for component in normalized_components:
                copied = dict(component)
                component_ids = copied.get('id') or []
                component_ids = component_ids if isinstance(component_ids, list) else [component_ids]
                component_ids = [str(value).strip() for value in component_ids] + list(copied.get('copy_ids') or [])
                component_type = str(copied.get("type") or "").strip().lower()
                if replace_component_id in component_ids and component_type in {"protein", "peptide"}:
                    if copied.get('sequence') != entry['sequence']:
                        # These records describe the old sequence, not the new
                        # variant. Keep their original values in the manifest
                        # for provenance, without feeding stale conditioning.
                        for key in ('modifications', 'msa', 'msa_path', 'unpairedMsa', 'pairedMsa',
                                    'unpairedMsaPath', 'pairedMsaPath', 'templatesPath'):
                            if key in copied:
                                invalidated_annotations[key] = copied.pop(key)
                    copied["sequence"] = entry["sequence"]
                    replaced = True
                variant_components.append(copied)
            if not replaced:
                raise ValueError(
                    f"sequence_batch_component_id={replace_component_id!r} did not match a protein/peptide component in complex_components"
                )
            variant_payload = {
                "name": variant_name,
                "components": variant_components,
                **(task_chemistry or {}),
            }
            variant_path = complex_batch_dir / f"{index:03d}_{variant_name}.json"
            write_input(variant_path, json.dumps(variant_payload, indent=2).encode('utf-8'))
            batch_manifest.append(
                {
                    "name": variant_name,
                    "label": entry["label"],
                    "sequence": entry["sequence"],
                    "complex_json": str(variant_path),
                    "replaced_component_id": replace_component_id,
                    "invalidated_sequence_annotations": invalidated_annotations,
                }
            )
        sequence_batch_json_path = out_root / "sequence_batch_manifest.json"
        write_input(sequence_batch_json_path, json.dumps(batch_manifest, indent=2).encode('utf-8'))
        _write_sequence_batch_name_map(output_dir=out_root, entries=batch_manifest, write_input=write_input)
        complex_components = normalized_components
    else:
        sequence_batch_json_path = Path(output_dir) / "sequence_batch_manifest.json"
        write_input(sequence_batch_json_path, json.dumps(batch_entries, indent=2).encode('utf-8'))
        _write_sequence_batch_name_map(output_dir=out_root, entries=batch_entries, write_input=write_input)

    return sequence_batch_json_path, complex_batch_dir, complex_components


def _parse_boltz_cp_gpu_ids(value: object) -> List[int]:
    raw_values = value if isinstance(value, list) else str(value or "").split(",")
    seen: Set[int] = set()
    parsed: List[int] = []
    for raw_value in raw_values:
        try:
            gpu_id = int(raw_value)
        except (TypeError, ValueError):
            continue
        if gpu_id < 0 or gpu_id in seen:
            continue
        seen.add(gpu_id)
        parsed.append(gpu_id)
    return parsed


def _largest_square_divisor(gpu_count: int, requested_size_cp: object) -> int:
    if gpu_count < 1:
        return 1
    requested = _coerce_int(requested_size_cp, gpu_count)
    if requested < 1:
        requested = gpu_count
    best = 1
    for candidate in range(1, gpu_count + 1):
        if gpu_count % candidate != 0:
            continue
        root = int(candidate ** 0.5)
        if root * root != candidate or candidate > requested:
            continue
        best = candidate
    return best


def _derive_boltz_cp_gpu_launch_settings(
    *,
    pinned_gpus: object,
    requested_size_cp: object,
    fallback_gpu_ids: object = None,
    scheduler_gpu_id: object = None,
    cp_topology: str = "2d",
) -> Tuple[str, int]:
    """Resolve the physical CP launch bridge without assuming host GPU ordinals."""
    raw_gpu_ids = None
    if isinstance(pinned_gpus, list) and pinned_gpus:
        raw_gpu_ids = pinned_gpus
    elif fallback_gpu_ids not in (None, ""):
        raw_gpu_ids = fallback_gpu_ids
    elif scheduler_gpu_id not in (None, ""):
        raw_gpu_ids = scheduler_gpu_id

    parsed_gpu_ids = _parse_boltz_cp_gpu_ids(raw_gpu_ids)
    if cp_topology not in ("2d", "1d"):
        raise ValueError("Fold-CP cp_topology must be one of: 2d, 1d")
    if cp_topology == "1d":
        gpu_count = len(parsed_gpu_ids)
        if requested_size_cp in (None, ""):
            size_cp = next((size for size in range(min(gpu_count, 16), 0, -1)
                            if gpu_count % size == 0), 1)
        else:
            requested = _coerce_int(requested_size_cp, 0)
            if (isinstance(requested_size_cp, bool) or str(requested) != str(requested_size_cp)
                    or not 1 <= requested <= 16 or (gpu_count and gpu_count % requested != 0)
                    or (requested > 1 and not parsed_gpu_ids)):
                raise ValueError(
                    f"Fold-CP size_cp {requested_size_cp} requires a positive integer up to 16 "
                    "and an explicit GPU selection divisible by that CP size; CP cannot be reduced automatically"
                )
            size_cp = requested
        return ",".join(str(gpu_id) for gpu_id in parsed_gpu_ids), size_cp
    size_cp = _largest_square_divisor(len(parsed_gpu_ids), requested_size_cp)
    if requested_size_cp not in (None, ""):
        requested = _coerce_int(requested_size_cp, 0)
        if requested < 1 or requested != size_cp or (requested > 1 and not parsed_gpu_ids):
            raise ValueError(
                f"Fold-CP size_cp {requested_size_cp} requires an explicit GPU selection "
                "divisible by that square CP size; CP cannot be reduced automatically"
            )
    return ",".join(str(gpu_id) for gpu_id in parsed_gpu_ids), size_cp


def _normalize_boltz_cp_component_id(value: object, fallback: str) -> List[str]:
    component_id = str(value or fallback).strip() or fallback
    return [component_id]


def _normalize_boltz_cp_sequence(value: object) -> str:
    return str(value or "").strip().upper()


def _build_boltz_cp_sequence_entry(
    component: Dict[str, Any],
    index: int,
    *,
    use_msa: bool = False,
) -> Dict[str, Any]:
    component_type = str(component.get("type") or "protein").strip().lower()
    if component_type == "ion":
        component_type = "ligand"
    fallback_id = chr(ord("A") + (index % 26))
    component_id = _normalize_boltz_cp_component_id(component.get("id"), fallback_id)

    if component_type in {"protein", "peptide"}:
        sequence = _normalize_boltz_cp_sequence(component.get("sequence"))
        if not sequence:
            raise ValueError(f"Boltz-CP protein component {component_id[0]!r} is missing a sequence")
        protein_payload: Dict[str, Any] = {
            "id": component_id,
            "sequence": sequence,
        }
        if component.get("msa_path"):
            protein_payload["msa"] = str(component["msa_path"])
        elif not use_msa:
            protein_payload["msa"] = "empty"
        for key in ("cyclic", "modifications"):
            if key in component:
                protein_payload[key] = component[key]
        return {"protein": protein_payload}

    if component_type == "dna":
        sequence = _normalize_boltz_cp_sequence(component.get("sequence"))
        if not sequence:
            raise ValueError(f"Boltz-CP DNA component {component_id[0]!r} is missing a sequence")
        payload = {"id": component_id, "sequence": sequence}
        for key in ("cyclic", "modifications"):
            if key in component:
                payload[key] = component[key]
        return {"dna": payload}

    if component_type == "rna":
        sequence = _normalize_boltz_cp_sequence(component.get("sequence"))
        if not sequence:
            raise ValueError(f"Boltz-CP RNA component {component_id[0]!r} is missing a sequence")
        payload = {"id": component_id, "sequence": sequence}
        for key in ("cyclic", "modifications"):
            if key in component:
                payload[key] = component[key]
        return {"rna": payload}

    if component_type in {"ligand", "small_molecule"}:
        ligand_payload: Dict[str, Any] = {"id": component_id}
        for field_name in ("smiles", "ccd", "path", "name"):
            field_value = component.get(field_name)
            if field_value not in (None, ""):
                ligand_payload[field_name] = field_value
        if not any(field in ligand_payload for field in ("smiles", "ccd", "path")):
            raise ValueError(
                f"Boltz-CP ligand component {component_id[0]!r} requires one of smiles, ccd, or path"
            )
        return {"ligand": ligand_payload}

    raise ValueError(f"Unsupported Boltz-CP component type: {component_type!r}")


def _write_boltz_cp_input_yaml(
    *,
    output_dir: str,
    params: Dict[str, Any],
    complex_components: Optional[List[Dict[str, Any]]],
    write_input=None,
    filename="boltz_cp_input.yaml",
) -> Optional[Path]:
    if params.get("bcp_input_path") or params.get("input_path"):
        return None

    use_msa = _coerce_bool(params.get("boltz_use_msa"), default=False)

    if complex_components:
        sequences = [
            _build_boltz_cp_sequence_entry(component, index, use_msa=use_msa)
            for index, component in enumerate(complex_components)
        ]
    else:
        sequence = _normalize_boltz_cp_sequence(params.get("sequence") or params.get("sequence_input"))
        if not sequence:
            return None
        primary_chain_id = str(
            params.get("primary_chain_id")
            or params.get("target_chains")
            or "A"
        ).split(",")[0].strip() or "A"
        protein_payload: Dict[str, Any] = {
            "id": [primary_chain_id],
            "sequence": sequence,
        }
        if params.get("msa_path"):
            protein_payload["msa"] = str(params["msa_path"])
        elif not use_msa:
            protein_payload["msa"] = "empty"
        sequences = [{"protein": protein_payload}]

    out_root = Path(output_dir)
    yaml_path = out_root / filename
    from component_runtime import durable_write
    (write_input or durable_write)(yaml_path,
        yaml.safe_dump({"version": 1, "sequences": sequences}, sort_keys=False).encode('utf-8'))
    return yaml_path


def _coerce_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _coerce_int(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _is_protenix_job(model_id: str, params: Dict[str, Any]) -> bool:
    if (model_id or "").lower() == "protenix":
        return True
    pred_method = str(params.get("pred_method", "")).strip().lower()
    return pred_method == "protenix"


def _is_esm_model(model_name: str) -> bool:
    lowered = (model_name or "").lower()
    return "esm" in lowered or "ism" in lowered


def _normalize_msa_preset(value: object) -> str:
    preset = str(value).strip().lower() if value is not None else "fast"
    if preset in {"maximum", "max"}:
        return "maximum"
    if preset in {"balanced", "balance", "medium"}:
        return "balanced"
    if preset in {"fast", "quick", "default"}:
        return "fast"
    return "fast"


def _normalize_protenix_msa_backend(value: object) -> str:
    backend = str(value).strip().lower() if value is not None else ""
    if backend in {"auto", "local", "colabfold_api", "neurosnap_api", "none", "esm"}:
        return backend
    return ""


def _is_opendde_job(model_id: str, params: Dict[str, Any]) -> bool:
    if (model_id or "").lower() == "opendde":
        return True
    pred_method = str(params.get("pred_method", "")).strip().lower()
    if pred_method in {"opendde", "opendde_v2", "opendde_v2_co"}:
        return True
    structure_validator = str(params.get("structure_validator", "")).strip().lower()
    if structure_validator in {"opendde", "opendde_v2", "opendde_v2_co"}:
        return True
    if str(params.get("pcad_backend", "")).strip().lower() == "opendde_co":
        return True
    if (
        (model_id or "").lower() == "protein_modification_experimental"
        and str(params.get("generator", "")).strip().lower() == "opendde_co"
    ):
        return True
    raw_validators = params.get("structure_validators") or params.get("plr_structure_validators")
    if isinstance(raw_validators, list):
        tokens = [str(v).strip().lower() for v in raw_validators]
    elif isinstance(raw_validators, str):
        tokens = [v.strip().lower() for v in raw_validators.split(",") if v.strip()]
    else:
        tokens = []
    return any(tok in {"opendde", "opendde_v2", "opendde_v2_co"} for tok in tokens)


def _normalize_opendde_msa_backend(value: object) -> str:
    if value is None:
        return ""
    backend = str(value).strip().lower()
    if not backend:
        return ""
    if backend == "local":
        raise ValueError("OpenDDE local MSA search is forbidden; use Neurosnap or ColabFold API controller preparation")
    if backend == "neurosnap":
        return "neurosnap_api"
    if backend in {"auto", "colabfold_api", "neurosnap_api", "none"}:
        return backend
    raise ValueError(f"Unsupported opendde_msa_backend: {value!r}; expected auto, colabfold_api, neurosnap_api, or none")


def _dynamic_gpu_cpu_pool_threads() -> int:
    from biomodstack_local_resources import applied_local_policy
    return applied_local_policy().cpu_threads


async def _resolve_dynamic_gpu_cpu_share(session, job, launch_params: Dict[str, Any]) -> Optional[int]:
    # Remote instance capacity is owned by its execution target, not this controller.
    if getattr(job, "execution_target_id", None):
        return None
    local_limit = _dynamic_gpu_cpu_pool_threads()
    scheduler_config = read_scheduler_config()
    global_config = scheduler_config.get("global", {})
    configured_share = global_config.get("cpu_threads_per_job")
    auto_cpu_threads = bool(global_config.get("auto_cpu_threads", True))
    auto_cpu_thread_job_threshold = global_config.get("auto_cpu_thread_job_threshold", 2)
    try:
        if not auto_cpu_threads and configured_share is not None:
            return max(1, min(local_limit, int(configured_share)))
    except (TypeError, ValueError):
        pass

    try:
        max_cpu_share = max(1, min(local_limit, int(configured_share))) if configured_share is not None else local_limit
    except (TypeError, ValueError):
        max_cpu_share = local_limit
    try:
        job_threshold = max(1, int(auto_cpu_thread_job_threshold))
    except (TypeError, ValueError):
        job_threshold = 2

    from sqlalchemy import select
    from database import Job

    gpu_id = launch_params.get("gpu_id")
    if gpu_id in (None, "") and getattr(job, "assigned_gpu", None) is None:
        return None

    concurrency_target = 0
    batch_id = getattr(job, "batch_id", None)

    if batch_id:
        sibling_rows = await session.execute(
            select(Job.id).where(
                Job.batch_id == batch_id,
                Job.queue_status.in_(["queued", "running"]),
            )
        )
        concurrency_target = len(list(sibling_rows.scalars().all()))
    else:
        running_rows = await session.execute(
            select(Job.id).where(
                Job.queue_status == "running",
                Job.assigned_gpu.isnot(None),
            )
        )
        concurrency_target = len(list(running_rows.scalars().all()))

    concurrency_target = max(1, concurrency_target)
    if concurrency_target <= job_threshold:
        cpu_share = max_cpu_share
    else:
        cpu_share = max(MIN_DYNAMIC_GPU_CPUS, _dynamic_gpu_cpu_pool_threads() // concurrency_target)
        cpu_share = min(max_cpu_share, cpu_share)
    return cpu_share


def _estimate_protenix_token_count(params: Dict[str, Any]) -> int:
    """
    Approximate Protenix token count from input payload.

    Protenix memory scales primarily with total tokens over protein/DNA/RNA/peptide
    entities, not with only the longest chain.
    """
    components = params.get("complex_components")
    total_tokens = 0
    if isinstance(components, list):
        for comp in components:
            if not isinstance(comp, dict):
                continue
            comp_type = str(comp.get("type", "")).strip().lower()
            if comp_type not in {"protein", "peptide", "dna", "rna"}:
                continue
            seq = comp.get("sequence")
            if not isinstance(seq, str):
                continue
            count = max(1, _coerce_int(comp.get("count", 1), 1))
            total_tokens += len(seq) * count

    if total_tokens > 0:
        return total_tokens

    for key in ("sequence_input", "sequence"):
        seq = params.get(key)
        if isinstance(seq, str) and seq:
            return len(seq)

    return 300


def _apply_protenix_preflight(params: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """
    Report conservative Protenix recommendations without changing science.

    Resource admission owns capacity; token heuristics cannot rewrite samples,
    cycles, grouping or defaults after the operator has approved a request.
    """
    tuned = dict(params)
    notes: List[str] = []

    token_count = _estimate_protenix_token_count(tuned)
    use_msa = _coerce_bool(tuned.get("protenix_use_msa", True), default=True)
    msa_preset = _normalize_msa_preset(tuned.get("msa_preset", "fast"))

    n_sample = max(1, _coerce_int(tuned.get("protenix_n_sample", 5), 5))
    n_cycle = max(1, _coerce_int(tuned.get("protenix_n_cycle", 10), 10))

    tier = "low"
    if use_msa:
        if token_count >= 1700 or (token_count >= 1400 and msa_preset in {"balanced", "maximum"}):
            tier = "high"
        elif token_count >= 1200:
            tier = "medium"
    else:
        if token_count >= 2400:
            tier = "high"
        elif token_count >= 1800:
            tier = "medium"

    if tier == "medium":
        if n_sample > 3:
            notes.append(f"recommend protenix_n_sample <= 3; requested {n_sample} retained")
        if n_cycle > 8:
            notes.append(f"recommend protenix_n_cycle <= 8; requested {n_cycle} retained")

    if tier == "high":
        if n_sample > 1:
            notes.append(f"recommend protenix_n_sample <= 1; requested {n_sample} retained")
        if n_cycle > 4:
            notes.append(f"recommend protenix_n_cycle <= 4; requested {n_cycle} retained")

    if use_msa:
        backend = _normalize_protenix_msa_backend(tuned.get("protenix_msa_backend")) or "auto"
        msa_cache_only = _coerce_bool(tuned.get("msa_cache_only", False), default=False)
        requested_validation_batch = max(1, _coerce_int(tuned.get("seqs_per_validation_job", tuned.get("seqs_per_boltz_job", 10)), 10))
        batch_cap_key = "protenix_local_msa_max_seqs_per_validation_job" if backend == "local" else "protenix_msa_max_seqs_per_validation_job"
        batch_cap_default = 1
        batch_cap = max(1, _coerce_int(tuned.get(batch_cap_key, batch_cap_default), batch_cap_default))
        if backend == "local" and msa_cache_only:
            batch_cap = requested_validation_batch
        if requested_validation_batch > batch_cap:
            notes.append(f"recommend seqs_per_validation_job <= {batch_cap}; requested {requested_validation_batch} retained")

    if notes:
        notes.insert(0, f"tier={tier}, token_estimate={token_count}, use_msa={use_msa}")
    return tuned, notes


def _nextflow_failure_summary(lines: Iterable[str], *, limit: int = 400) -> Optional[str]:
    """Name the failing process and its last error line from Nextflow's own report.

    Reads only the retained log tail. Returns None when Nextflow printed no
    process error, so the caller keeps its generic message.
    """
    import re

    process: Optional[str] = None
    error_lines: List[str] = []
    in_error = False
    for raw in lines:
        line = str(raw).rstrip("\n")
        marker = re.search(r"Error executing process > '([^']+)'", line)
        if marker:
            process, error_lines, in_error = marker.group(1), [], False
            continue
        if process is None:
            continue
        stripped = line.strip()
        if stripped == "Command error:":
            in_error = True
            continue
        if in_error:
            if stripped.startswith(("Work dir:", "Tip:", "Container:")):
                in_error = False
            elif stripped and set(stripped) - set("^~ "):
                error_lines.append(stripped)
    if process is None:
        return None
    detail = error_lines[-1] if error_lines else ""
    if detail in ("(empty)", ""):
        return f"process {process} failed"[:limit]
    return f"process {process} failed: {detail}"[:limit]


def _attempt_has_cuda_oom(lines: Iterable[str]) -> bool:
    oom_markers = (
        "CUDA out of memory",
        "torch.OutOfMemoryError",
        "OutOfMemoryError",
        "CUBLAS_STATUS_ALLOC_FAILED",
    )
    joined = "\n".join(lines)
    return any(marker in joined for marker in oom_markers)


def _apply_protenix_oom_retry_downshift(params: Dict[str, Any], rung: int) -> Tuple[Dict[str, Any], List[str]]:
    """
    OOM retry ladder for Protenix.

    rung=1: reduce sample/cycle and force fast MSA.
    rung=2: disable MSA to remove the memory-heavy MSA representation.
    rung=3: reduce diffusion/inference steps.
    """
    tuned = dict(params)
    changes: List[str] = []

    n_sample = max(1, _coerce_int(tuned.get("protenix_n_sample", 5), 5))
    n_cycle = max(1, _coerce_int(tuned.get("protenix_n_cycle", 10), 10))
    n_step = max(1, _coerce_int(tuned.get("protenix_n_step", 200), 200))
    use_msa = _coerce_bool(tuned.get("protenix_use_msa", True), default=True)
    msa_preset = _normalize_msa_preset(tuned.get("msa_preset", "fast"))

    if rung >= 1:
        if n_sample > 1:
            tuned["protenix_n_sample"] = 1
            changes.append(f"protenix_n_sample: {n_sample} -> 1")
        if n_cycle > 4:
            tuned["protenix_n_cycle"] = 4
            changes.append(f"protenix_n_cycle: {n_cycle} -> 4")
        if use_msa and msa_preset != "fast":
            tuned["msa_preset"] = "fast"
            changes.append(f"msa_preset: {msa_preset} -> fast")

    if rung >= 2:
        if use_msa:
            tuned["protenix_use_msa"] = False
            changes.append("protenix_use_msa: true -> false")

    if rung >= 3:
        if n_step > 100:
            tuned["protenix_n_step"] = 100
            changes.append(f"protenix_n_step: {n_step} -> 100")

    return tuned, changes


def _is_antibody_job(job) -> bool:
    model_id = (job.model_id or "").lower()
    mode = (job.mode or "").lower()
    name = (job.name or "").lower()
    return (
        model_id in {"rfantibody", "antibody_denovo", "template_antibody_denovo", "antibody_child"} or
        "antibody" in model_id or
        "antibody" in mode or
        "nanobody" in mode or
        "vhh" in mode or
        "antibody" in name or
        "nanobody" in name or
        "vhh" in name
    )


async def maybe_auto_annotate_cdrs(job, session) -> None:
    """
    Backward-compatible wrapper for the newer viewer-minimum analysis autorun.
    """
    try:
        from services.analysis_autorun import schedule_viewer_minimum_analyses_for_job

        schedule_viewer_minimum_analyses_for_job(str(job.id))
    except Exception as e:
        logger.warning(f"[CDR AUTO] Failed to schedule viewer-minimum analyses: {e}")



async def maybe_trigger_mutation_seed_refinement(job, session) -> None:
    """
    Trigger a follow-on antibody refinement round after a mutagenesis batch
    finishes generating structural seeds.

    This is used for mutation-seeded refinement of CDR indel batches: first we
    rebuild structures for the mutated sequences, then we feed the successful
    rebuilt structures back into the antibody workflow orchestrator.
    """
    if not job.batch_id:
        return

    from database import Job, Design
    from sqlalchemy import select, func, or_, update
    from uuid import uuid5, NAMESPACE_URL
    from paths import get_inputs_dir

    try:
        # Callers may hold a stale ORM object after terminal publication. Bind
        # this hook to the exact persisted completion, not just its batch id.
        identity = (job.remote_attempt_id, job.nextflow_run_id, job.execution_target_id, job.retry_count)
        current = (await session.execute(select(
            Job.status, Job.remote_attempt_id, Job.nextflow_run_id, Job.execution_target_id,
            Job.retry_count, Job.awaiting_input,
        ).where(Job.id == job.id))).one_or_none()
        if (current is None or current[0] not in {"completed", "failed"}
                or tuple(current[1:5]) != identity or current[5]):
            return
        msa_result = await session.execute(
            select(Job).where(
                Job.batch_id == job.batch_id,
                Job.job_phase == "msa_generation",
            ).execution_options(populate_existing=True)
        )
        msa_job = msa_result.scalar_one_or_none()
        if not msa_job:
            # Hosted preparation has no legacy msa_batch Job. Its existing
            # first canonical variant retains the reviewed once-only expansion.
            from services.declared_job_expansion import KEY
            candidates = list((await session.scalars(select(Job).where(
                Job.batch_id == job.batch_id, Job.job_phase == 'inference')
                .execution_options(populate_existing=True))).all())
            owners = [row for row in candidates if KEY in (row.provenance or {})]
            if len(owners) == 1:
                msa_job = owners[0]
        if not msa_job:
            return

        trigger_cfg = msa_job.params.get("mutation_seed_refinement_trigger") if isinstance(msa_job.params, dict) else None
        if not isinstance(trigger_cfg, dict):
            return
        if msa_job.params.get("_mutation_seed_refinement_triggered"):
            return

        if msa_job.execution_target_id:
            from services.declared_job_expansion import validate
            await validate(msa_job, session)

        variant_result = await session.execute(
            select(func.count(Job.id)).where(
                Job.batch_id == job.batch_id,
                Job.job_phase == "inference",
            )
        )
        total_variants = variant_result.scalar() or 0
        terminal_result = await session.execute(
            select(func.count(Job.id)).where(
                Job.batch_id == job.batch_id,
                Job.job_phase == "inference",
                or_(Job.status == "completed", Job.status == "failed"),
            )
        )
        terminal_variants = terminal_result.scalar() or 0
        logger.info(
            f"[MUT-SEED] Variant progress: {terminal_variants}/{total_variants} for batch {job.batch_id[:8]}"
        )
        if total_variants == 0 or terminal_variants < total_variants:
            return

        successful_jobs_result = await session.execute(
            select(Job)
            .where(
                Job.batch_id == job.batch_id,
                Job.job_phase == "inference",
                Job.status == "completed",
            )
            .order_by(Job.created_at.asc(), Job.id.asc())
        )
        successful_jobs = successful_jobs_result.scalars().all()
        from services.declared_job_expansion import KEY
        retained = (msa_job.provenance or {}).get(KEY)
        if retained:
            order = {row['id']: index for index, row in enumerate(retained['members'])}
            successful_jobs.sort(key=lambda row: order[row.id])

        if not successful_jobs:
            logger.warning(f"[MUT-SEED] No successful variant jobs found for batch {job.batch_id[:8]}")
            return

        design_result = await session.execute(
            select(Design).where(Design.job_id.in_([variant_job.id for variant_job in successful_jobs]))
        )
        found_designs = design_result.scalars().all()
        if not found_designs:
            logger.warning(f"[MUT-SEED] No ingested designs found for successful batch {job.batch_id[:8]}")
            return

        design_by_job: Dict[str, List[Design]] = {}
        for design in found_designs:
            design_by_job.setdefault(str(design.job_id), []).append(design)

        # Remote inference completion precedes native import. Wait for every
        # successful variant, rather than launching from a partially pulled set.
        if any(str(variant.id) not in design_by_job for variant in successful_jobs):
            return

        ordered_designs: List[Design] = []
        design_job_map: Dict[str, Job] = {}
        for variant_job in successful_jobs:
            matched_designs = sorted(design_by_job.get(str(variant_job.id), []), key=lambda row: row.id)
            for design in matched_designs:
                ordered_designs.append(design)
                design_job_map[str(design.job_id)] = variant_job

        if not ordered_designs:
            logger.warning(f"[MUT-SEED] Successful batch {job.batch_id[:8]} had no ordered designs to seed refinement")
            return

        source_job_id = str(trigger_cfg.get("source_job_id") or "").strip()
        root_job_id = str(trigger_cfg.get("root_job_id") or "").strip()
        if not source_job_id or not root_job_id:
            logger.warning(f"[MUT-SEED] Missing source/root job ids in trigger config for batch {job.batch_id[:8]}")
            return

        source_job = await session.get(Job, source_job_id)
        root_job = await session.get(Job, root_job_id)
        if not source_job or not root_job:
            logger.warning(f"[MUT-SEED] Could not resolve source/root jobs for batch {job.batch_id[:8]}")
            return

        from fastapi import BackgroundTasks
        from services.job_submission import submit_job
        from services.binder_continuation import _materialize_seed_selection_from_completed_designs, _build_antibody_iteration_job

        # The batch claim and canonical follow-on insertion commit together.
        # A competing finalizer loses the CAS; a crash rolls it back. UUID5
        # also binds retries to the same canonical Job/output identity.
        follow_on_id = str(uuid5(NAMESPACE_URL, f"bms:mutation-seed-refinement:{msa_job.id}"))
        claim = await session.execute(update(Job).where(
            Job.id == msa_job.id, Job.params == msa_job.params,
            select(Job.id).where(
                Job.id == job.id, Job.status.in_(["completed", "failed"]),
                Job.awaiting_input.is_(False),
                Job.remote_attempt_id == identity[0], Job.nextflow_run_id == identity[1],
                Job.execution_target_id == identity[2],
                Job.retry_count == identity[3],
            ).correlate(None).exists(),
            ~select(Job.id).where(
                Job.batch_id == job.batch_id, Job.job_phase == "inference",
                Job.status.not_in(["completed", "failed"]),
            ).correlate(None).exists(),
        ).values(params={**msa_job.params, "_mutation_seed_refinement_triggered": True})
            .execution_options(synchronize_session=False))
        if claim.rowcount != 1:
            await session.rollback()
            return

        selection_dir, fixed_json_path = _materialize_seed_selection_from_completed_designs(
            root_job=root_job,
            source_job=source_job,
            designs=ordered_designs,
            design_job_map=design_job_map,
            action="mutation_seeded_refinement",
            selection_dir=(get_inputs_dir() / 'design_selections' / 'antibody' / follow_on_id)
                if retained else None,
        )
        param_overrides = dict(trigger_cfg.get("param_overrides") or {})
        param_overrides.update({
            "manual_mutation_mode": "seeded_refinement",
            "manual_mutation_method": str(trigger_cfg.get("manual_mutation_method") or "cdr_indels"),
            "manual_mutation_fixed_positions_json": str(fixed_json_path),
        })
        launch_request = _build_antibody_iteration_job(
            root_job=root_job,
            source_job=source_job,
            action="ui_refinement",
            selection_dir=selection_dir,
            design_ids=[design.id for design in ordered_designs],
            name_suffix=str(trigger_cfg.get("name_suffix") or "mutation_seeded_refinement"),
            param_overrides=param_overrides,
        )

        logger.info(
            f"[MUT-SEED] Launching seeded refinement from {len(ordered_designs)} rebuilt designs for batch {job.batch_id[:8]}"
        )
        approved = None
        if msa_job.execution_target_id:
            from services.declared_job_expansion import approve_derived
            approved = await approve_derived(launch_request, msa_job, session)
        await submit_job(launch_request, BackgroundTasks(), session,
                         _preallocated_job_id=follow_on_id, _commit=False,
                         _approved_execution_plan=approved)
        await session.commit()

    except Exception as e:
        await session.rollback()
        logger.error(f"[MUT-SEED] Error triggering seeded refinement: {e}", exc_info=True)


async def apply_msa_manifest_to_child_jobs(
    session: Any,
    msa_job_id: str,
    manifest_path: str,
) -> int:
    """Validate one MSA manifest and atomically prepare every waiting child."""

    from database import Job
    from sqlalchemy import select

    path = Path(manifest_path).expanduser()
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("MSA manifest is missing or is a symlink")
    if path.stat().st_size > 16 * 1024 * 1024:
        raise RuntimeError("MSA manifest exceeds the 16 MiB validation limit")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    sequences = manifest.get("sequences") if isinstance(manifest, dict) else None
    if not isinstance(sequences, list):
        raise RuntimeError("MSA manifest has no sequences array")

    output_root = path.parent.resolve()
    msa_paths: dict[str, str] = {}
    for entry in sequences:
        if not isinstance(entry, dict) or not entry.get("success"):
            continue
        sequence_hash = entry.get("sequence_hash")
        msa_path_value = entry.get("msa_path")
        if (
            not isinstance(sequence_hash, str)
            or len(sequence_hash) != 64
            or any(char not in "0123456789abcdef" for char in sequence_hash)
            or not isinstance(msa_path_value, str)
            or not msa_path_value
        ):
            raise RuntimeError("MSA manifest contains an invalid successful sequence record")
        msa_path = Path(msa_path_value).expanduser()
        resolved_msa = msa_path.resolve()
        if (
            msa_path.is_symlink()
            or not resolved_msa.is_file()
            or (resolved_msa != output_root and output_root not in resolved_msa.parents)
        ):
            raise RuntimeError("MSA manifest references an invalid or external MSA artifact")
        prior = msa_paths.get(sequence_hash)
        if prior is not None and prior != str(resolved_msa):
            raise RuntimeError("MSA manifest has conflicting paths for one sequence")
        msa_paths[sequence_hash] = str(resolved_msa)

    result = await session.execute(
        select(Job).where(
            Job.parent_job_id == msa_job_id,
            Job.queue_status == "pending_msa",
        )
    )
    child_jobs = list(result.scalars().all())
    updates: list[tuple[Any, str]] = []
    for child in child_jobs:
        params = dict(child.params or {})
        sequence_hash = params.get("msa_sequence_hash")
        if not isinstance(sequence_hash, str) or not sequence_hash:
            sequence = params.get("sequence") or params.get("sequence_input") or ""
            reference = params.get("msa_reference_sequence") or ""
            hash_source = str(reference or sequence)
            sequence_hash = hashlib.sha256(hash_source.encode()).hexdigest() if hash_source else ""
        msa_path = msa_paths.get(sequence_hash)
        if not msa_path:
            raise RuntimeError(f"MSA manifest has no successful artifact for child {child.id}")
        updates.append((child, msa_path))

    for child, msa_path in updates:
        child.params = {**dict(child.params or {}), "msa_path": msa_path}
        child.queue_status = "queued"
    return len(updates)


async def unlock_child_inference_jobs(msa_job_id: str, manifest_path: str) -> None:
    """Validate the MSA manifest and unlock all waiting children atomically."""

    from database import async_session

    async with async_session() as session:
        unlocked = await apply_msa_manifest_to_child_jobs(session, msa_job_id, manifest_path)
        await session.commit()
    logger.info("[MSA COMPLETE] Unlocked %s inference jobs", unlocked)



def _optional_terminal_resource_receipt(factory):
    """Observations never decide whether native scientific work succeeded."""
    if factory is None:
        return None
    try:
        return factory()
    except Exception:
        logger.warning("ONT resource observations are unavailable; preserving scientific completion", exc_info=True)
        return None


async def _validate_ont_fastq_qc_terminal_completion(
    job: Any,
    terminal_resource_receipt_factory: Optional[Callable[[], Dict[str, Any]]],
) -> Dict[str, Any]:
    """Bind producer resource evidence through the production completion validator."""

    from services.ont_ngs_completion import validate_and_prepare_ont_fastq_qc_completion

    resource_usage_receipt = _optional_terminal_resource_receipt(terminal_resource_receipt_factory)
    return await validate_and_prepare_ont_fastq_qc_completion(
        job,
        resource_usage_receipt=resource_usage_receipt,
    )


async def _persist_boltz_launch_authority(session, job, command, *, compiled_transport=None):
    """Commit trusted inputs before any remote handoff or scientific spawn."""
    from services.boltz_launch_authority import KEY, build_authority, transport, validate_launch_settings, command_params
    from services.canonical_json import canonical_json_bytes
    authority = build_authority(job, command)
    if authority is None:
        return list(command)
    validate_launch_settings(job)
    persisted_command = build_job_nextflow_command(job, job.params, job.output_dir)
    persisted_authority = build_authority(job, persisted_command)
    # Prepared MSA custody is verified by the native plan binder, not a
    # requested scientific setting. Compare every other Boltz value unchanged.
    compiled_settings = [{key:value for key,value in command_params(cmd).items()
        if (key.startswith('boltz_') or key in ('pred_method', 'num_parallel_jobs'))
        and key not in {'boltz_prepared_msa_dir', 'boltz_prepared_msa_sha256'}}
        for cmd in (command, persisted_command)]
    if compiled_settings[0] != compiled_settings[1]:
        raise ValueError('Boltz compiled settings differ from persisted request')
    if canonical_json_bytes(authority) != canonical_json_bytes(persisted_authority):
        raise ValueError('Boltz launch input differs from persisted request')
    previous = (job.provenance or {}).get(KEY)
    if previous is not None and previous.get('job_id') == authority['job_id'] and previous.get('attempt') == authority['attempt']:
        if canonical_json_bytes(previous) != canonical_json_bytes(authority):
            raise ValueError('Boltz same-attempt input authority changed')
        authority = previous
    else:
        job.provenance = {**(job.provenance or {}), KEY: authority}
    await session.commit()
    authority_transport = transport(authority)
    if compiled_transport is not None:
        # This is only the native adapter's server-owned transport, never a
        # reconstruction of scientific settings from the rendered command.
        compiled_transport['protein_science_contract_revision'] = 1
        compiled_transport.update({flag.removeprefix('--'): value
            for flag, value in zip(authority_transport[::2], authority_transport[1::2])})
    return list(command) + ['--protein_science_contract_revision', '1'] + authority_transport


async def _prepare_launch_msa_on_controller(session, job, model_id, params, destination, authority=None, *, native_invocation=None):
    """One hosted operation, explicit waiting, and joined local cancellation.

    No provider switch or POST retry is implemented here. Pending requests
    resume through the existing durable client. Ordinary scientific components
    do not call this controller boundary.
    """
    import threading
    from biomodstack_msa_api import ClientConfig, PendingMSA, preparation_stop_scope
    from services.model_msa_handoff import prepare_launch_msa
    from component_runtime import canonical_bytes
    from schemas import JobStatus

    input_revision = canonical_bytes(getattr(job, 'params', {}) or {})
    provenance_revision = canonical_bytes({k: v for k, v in dict(job.provenance or {}).items()
                                           if k != 'msa_preparation'})

    async def current():
        await session.refresh(job)
        if (job.status == JobStatus.CANCELLED.value
                or canonical_bytes(getattr(job, 'params', {}) or {}) != input_revision
                or canonical_bytes({k: v for k, v in dict(job.provenance or {}).items()
                                    if k != 'msa_preparation'}) != provenance_revision):
            raise asyncio.CancelledError()
        if authority is not None:
            observed = (job.execution_target_id, job.remote_attempt_id, job.nextflow_run_id,
                        dict((job.provenance or {}).get('remote_execution_assignment') or {}))
            if (observed != authority or job.status != 'queued'
                    or job.queue_status != 'preparing' or job.remote_state not in {'preparing', 'staging'}):
                raise asyncio.CancelledError()
            from types import SimpleNamespace
            from sqlalchemy import select as sa_select
            from database import ExecutionTarget
            target_row = (await session.execute(
                sa_select(ExecutionTarget.id, ExecutionTarget.leased_job_id)
                .where(ExecutionTarget.id == job.execution_target_id)
            )).first()
            target = SimpleNamespace(id=target_row[0], leased_job_id=target_row[1]) if target_row is not None else None
            from services.remote_execution.claims import job_has_claim
            if target is None or not job_has_claim(target, job):
                raise asyncio.CancelledError()

    async def publish(state, operation=None):
        await current()
        provenance = {**dict(job.provenance or {}), 'msa_preparation': {
            'state': state, 'operation': operation or {}}}
        values = {'provenance': provenance,
                  'current_stage': 'waiting_for_msa' if state == 'pending' else 'preparing'}
        if authority is not None:
            from services.remote_execution.executor import _publish_remote_transition
            if not await _publish_remote_transition(session, job, values):
                raise asyncio.CancelledError()
        else:
            for key, value in values.items():
                setattr(job, key, value)
            await session.commit()

    waited = False
    while True:
        await current()
        stop = threading.Event()
        with preparation_stop_scope(stop):
            bindings = {'native_invocation': native_invocation} if native_invocation is not None else {}
            task = asyncio.create_task(asyncio.to_thread(prepare_launch_msa, model_id, params, destination, **bindings))
        try:
            # Poll only this preparation's ownership/cancellation, never the DB
            # tree or scientific state. Shield retains the thread join handle.
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=1.0)
                if not done:
                    await current()
            result = await asyncio.shield(task)
        except PendingMSA as exc:
            waited = True
            await publish('pending', exc.operation)
            delay = (exc.operation or {}).get('retry_after_seconds', ClientConfig().poll_seconds)
            deadline = asyncio.get_running_loop().time() + max(1.0, delay)
            while (remaining := deadline - asyncio.get_running_loop().time()) > 0:
                await asyncio.sleep(min(1.0, remaining))
                await current()
            continue
        except BaseException:
            stop.set()
            # Never claim preparation quiescent while a provider thread can
            # still write inputs. Its current bounded HTTP call may finish;
            # no additional poll/download or submission role is started.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except BaseException:
                    break
            if task.done() and not task.cancelled():
                task.exception()  # Consume a final worker exception without replacing cancellation.
            raise
        await current()
        if waited:
            await publish('ready')
        return result


def _local_nextflow_source_root(invocation, params, environment):
    """Bind the compiled retained source and the original cache at local spawn."""
    root = (Path(invocation.native_parameters['code_root'])
        if invocation.model_id == 'nanopore' and params.get('resume_work_dir')
        else PROJECT_ROOT)
    if root != PROJECT_ROOT:
        environment['BMS_HOME'] = str(root)
        if invocation.native_parameters.get('resume_source_dir'):
            environment['NXF_CACHE_DIR'] = str(Path(invocation.native_parameters['resume_source_dir']) / '.nextflow')
    return root


async def _compile_launch_nextflow_invocation(session, job, params, output_dir, *, prepared_invocation=None, cf_policy_decision=None):
    """One execution-owner handoff for local retry and ordinary remote launch."""
    from dataclasses import replace
    from component_runtime import canonical_bytes

    if prepared_invocation is None:
        invocation = compile_job_nextflow_invocation(job, params, output_dir, cf_policy_decision=cf_policy_decision)
        invocation.materialize_inputs(Path(output_dir))
    else:
        # The same compiler-produced input roster was materialized for hosted
        # MSA. Do not compile the scientific request or rewrite its files again.
        invocation = prepared_invocation
        if (invocation.model_id, invocation.mode) != (job.model_id, job.mode):
            raise ValueError('Prepared invocation belongs to another workflow')
        invocation = _bind_protenix_msa_transport(invocation, params)
    compiled_transport = {}
    command = await _persist_boltz_launch_authority(session, job, list(invocation.command),
                                                   compiled_transport=compiled_transport)
    if not compiled_transport and tuple(command) == invocation.command:
        return invocation
    return replace(invocation, command=tuple(command), native_parameters_json=canonical_bytes(
        {**invocation.native_parameters, **compiled_transport}))


async def _pin_local_invocation_images(session, job, invocation):
    """Bind the same selected image projection to both local spawn paths.

    The existing ledger retains recoverable uses; process exit is not permission
    to release an image that a retry or retained execution may still need.
    """
    from paths import get_container_dir
    from services.remote_execution.bundle import _runtime_assets, _is_runtime_image
    from services.remote_execution.images import bind_local_image_references

    def pin():
        plan = invocation.execution_plan
        if plan is None:
            raise ValueError('Local image admission requires the selected native plan')
        from component_runtime import canonical_bytes
        from services.remote_execution.images import image_environment_key, load_state
        from services.remote_execution.bundle import verify_selected_runtime_hashes, verify_selected_preparation_inputs
        from model_registry import _native_metadata_bytes
        from paths import get_weights_root
        import hashlib
        metadata_hashes = {}
        # The selected native closure also declares hashed image/runtime leaves.
        # Resolve those through the same owner as remote staging, not weights.
        hashed_kinds = frozenset(d.kind for d in plan.dependencies
            if d.kind != 'weights' and str(d.semantic_release or '').startswith('sha256:'))
        if hashed_kinds:
            from services.remote_execution.bundle import _sha256_file
            hashed_paths = {d.relative_path for d in plan.dependencies
                            if str(d.semantic_release or '').startswith('sha256:')}
            for path, relative in _runtime_assets(invocation.model_id, invocation.mode,
                    invocation.native_parameters, native_invocation=invocation,
                    only_kinds=hashed_kinds):
                if relative.partition('/')[2] in hashed_paths and path.is_file():
                    metadata_hashes[relative] = _sha256_file(path)
        for dependency in plan.dependencies:
            if not str(dependency.semantic_release or '').startswith('sha256:'):
                continue
            if dependency.kind != 'weights':
                continue
            if not dependency.relative_path:
                raise ValueError('Local runtime metadata has no declared weights binding')
            data = _native_metadata_bytes(get_weights_root(), dependency.relative_path)
            metadata_hashes['weights/' + dependency.relative_path] = hashlib.sha256(data).hexdigest()
        verify_selected_runtime_hashes(plan, metadata_hashes)
        verify_selected_preparation_inputs(plan)
        containers = get_container_dir()
        root = Path(os.environ.get('BMS_RUNTIME_IMAGE_STORE', '').strip() or containers / '.image-store')
        previous = (job.provenance or {}).get('runtime_image_references', {}).get(plan.plan_sha256)
        selected = {}
        if previous and not previous.get('legacy_images') and previous.get('identities'):
            # Replay the retained byte selection, not a newly promoted lane.
            # The mapping hash is part of the ledger owner so provenance cannot
            # swap two semantic image names sharing a multi-image lease.
            for dependency in plan.dependencies:
                if dependency.kind == 'image':
                    if not dependency.relative_path:
                        raise ValueError('Retained image lacks its declared semantic name')
                    if not dependency.relative_path.lower().endswith('.sif'):
                        continue  # Nested clone .img leaves stay native-lock owned.
                    name = Path(dependency.relative_path).name
                    selected[name] = Path(previous['environment'][image_environment_key(name)])
            if previous.get('store_root') != str(root):
                raise ValueError('Retained image store changed')
        else:
            for path, relative in _runtime_assets(invocation.model_id, invocation.mode,
                    invocation.native_parameters, native_invocation=invocation,
                    only_kinds=frozenset({'image'})):
                if not _is_runtime_image(path, relative):
                    continue  # Same regular nested-image boundary as remote bundling.
                name = Path(relative).name
                existing = selected.setdefault(name, path)
                if existing != path:
                    raise ValueError('Selected images have conflicting semantic names')
        mapping = {name: str(path) for name, path in sorted(selected.items())}
        mapping_sha = hashlib.sha256(canonical_bytes(mapping)).hexdigest()
        owner = f'local-job:{job.id}:plan:{plan.plan_sha256}:images:{mapping_sha}'
        if previous and not previous.get('legacy_images') and previous.get('identities'):
            lease = load_state(root)['leases'].get(previous.get('lease_token'))
            if (not lease or lease['owner'] != owner or previous.get('owner') != owner
                    or lease['identities'] != previous.get('identities')):
                raise ValueError('Retained local image lease does not match execution identity')
        return bind_local_image_references(selected, containers, owner=owner)

    task = asyncio.create_task(asyncio.to_thread(pin))
    try:
        receipt = await asyncio.shield(task)
    except BaseException:
        # A cancelled caller must not leave an unobserved ledger publisher.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        if not task.cancelled():
            task.exception()
        raise
    from services.native_generation_sources import selected_model
    if selected_model(job) == 'rfd4_proteina':
        from services.rfd4_proteina import resolve_oracle_runtime
        native_mode = job.mode if job.model_id == 'rfd4_proteina' else 'generate'
        oracle_runtime = resolve_oracle_runtime(native_mode, invocation.native_parameters,
            image_environment=receipt['environment'])
        receipt = {**receipt, 'environment': {**receipt['environment'],
            'BMS_RFD4_ORACLE_RUNTIME': json.dumps(oracle_runtime, sort_keys=True)}}
    provenance = dict(job.provenance or {})
    retained = dict(provenance.get('runtime_image_references') or {})
    retained[invocation.execution_plan.plan_sha256] = receipt
    provenance['runtime_image_references'] = retained
    job.provenance = provenance
    await session.commit()
    return receipt['environment']



def component_launch_context(invocation, job, *, command, context_path, artifact_root,
                             working_directory, attempt_id, target_id, lease_id,
                             resources):
    """Bind the ordinary native invocation to the shared attempt owner."""
    from schemas import ExecutionPolicy
    plan = invocation.execution_plan
    context = {
        'ledger_path': str(Path(context_path).with_suffix('.sqlite')),
        'artifact_root': str(artifact_root), 'attempt_id': str(attempt_id),
        'root_job_id': str(getattr(job, 'root_job_id', None) or job.id),
        'target_id': str(target_id), 'lease_id': str(lease_id),
        'source_identity': {'revision': invocation.source_identity.revision,
                            'tree': invocation.source_identity.tree},
        'plan_sha256': plan.plan_sha256, 'execution_plan': plan.to_dict(),
        'root_command': list(command), 'working_directory': str(working_directory),
        'child_work_root': str(Path(context_path).parent / 'component-work'),
        'resource_lock_path': str(Path(context_path).parent / 'compute.lock'),
        'resources': dict(resources),
        'parent': {'id': str(job.id), 'model_id': job.model_id, 'mode': job.mode,
                   'params': invocation.native_parameters,
                   'provenance': dict(job.provenance or {}),
                   'execution_target_id': None if str(target_id) == 'local' else str(target_id),
                   'execution_policy': ExecutionPolicy.from_params(job.params).model_dump(mode='json'),
                   'output_dir': str(artifact_root),
                   'child_output_dir': str(getattr(job, 'child_output_dir', None) or '')},
    }
    if 'anarcii_execution_mode' not in invocation.native_parameters:
        effective = json.loads(invocation.effective_json) if invocation.effective_json else {}
        assigned = resources.get('gpu_id')
        permitted = resources.get('gpu_ids') or ([] if assigned is None else [assigned])
        anarcii_mode = effective.get('anarcii_execution_mode')
        anarcii_gpu = effective.get('anarcii_gpu_id') if anarcii_mode == 'gpu' else None
        if anarcii_mode not in {'cpu', 'gpu'} or (anarcii_mode == 'gpu' and anarcii_gpu not in permitted):
            anarcii_mode, anarcii_gpu = 'cpu', None
        context['native_runtime'] = {
            'anarcii_execution_mode': anarcii_mode,
            'anarcii_gpu_id': anarcii_gpu,
        }
    return context


def needs_component_runtime(invocation):
    metadata = invocation.execution_plan.metadata
    return bool(metadata.dynamic_templates or
            any(component.authority.rsplit(':', 1)[-1].startswith('OpenInteractive')
                for component in metadata.static_components) or
            any(dependency.kind == 'support_tool' and
                dependency.relative_path == 'scripts/lib/component_adapter.py'
                for dependency in metadata.dependencies) or
            any(blocker.field == 'computational_closure' for blocker in metadata.blockers))


def _receive_local_md_production_pause(job, context_path):
    """The launcher must not translate a joined production pause into failure."""
    if (job.model_id, job.mode) != ('molecular_dynamics', 'simulate') or not context_path:
        return False
    from scripts.lib.component_adapter import runtime_from_environment
    runtime = runtime_from_environment(context_path)
    state = runtime.root_state() if runtime is not None else None
    if (not state or state['state'] != 'paused' or not state.get('md_pause')
            or not state.get('quiescent') or runtime.root_job_id != str(job.id)):
        return False
    job.status = job.queue_status = 'paused'
    job.paused = True
    job.assigned_gpu = None
    job.params = release_scheduler_gpu_assignment(job.params)
    job.error_message = None
    return True


def _local_checkpoint_resume(job):
    """Load a retained local owner; never initialize a replacement ledger."""
    import sys
    from component_runtime import SourceIdentity
    from dataclasses import asdict
    provenance = dict(job.provenance or {})
    pending = provenance.get('component_md_resume') or provenance.get('component_checkpoint_resume') or provenance.get('component_retry')
    if not pending:
        return None
    if provenance.get('component_checkpoint_resume') and provenance.get('component_retry'):
        raise ValueError('Review continuation and component retry cannot share one launch')
    path = Path(provenance['component_context_path'])
    context = json.loads(path.read_text())
    if (not path.is_absolute() or not Path(context['ledger_path']).is_file()
            or context['target_id'] != 'local' or context['root_job_id'] != str(job.id)
            or context['attempt_id'] != pending['attempt_id']
            or context['source_identity'] != asdict(SourceIdentity.from_checkout(PROJECT_ROOT))):
        raise ValueError('Retained local checkpoint attempt/source authority conflicts')
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from scripts.lib.component_adapter import runtime_from_environment
    runtime = runtime_from_environment(str(path))
    runtime.check_active()
    if provenance.get('component_retry') or provenance.get('component_md_resume'):
        return path, runtime.context, runtime, None, pending
    checkpoint = runtime.checkpoint_status(pending['checkpoint_id'])
    if checkpoint['checkpoint_sha256'] != pending['checkpoint_sha256']:
        raise ValueError('Retained local checkpoint digest conflicts')
    runtime.check_active()
    return path, runtime.context, runtime, checkpoint, pending


def _compile_local_component_retry(job, retained):
    """Reuse the scheduler-acquired local owner and the shared retry adapter."""
    from types import SimpleNamespace
    from scripts.lib.component_adapter import retry_component_workflow, resume_md_workflow
    path, context, runtime, _, pending = retained
    if pending.get('kind') == 'md_production':
        if (job.status != 'running' or job.assigned_gpu != context['resources'].get('gpu_id')
                or not pending.get('continuation_lease_id')):
            raise ValueError('MD continuation requires scheduler/GPU reacquisition')
        prior = (runtime.root_state() or {}).get('continuation_edge', {})
        resources = (dict(prior['resources']) if prior.get('operation_id') == pending['operation_id'] else
            component_checkpoint_resources(SimpleNamespace(
                execution_plan=context['execution_plan'], generated_inputs=()), context))
        invocations = []
        resume_md_workflow(path, operation_id=pending['operation_id'],
            pause_operation_id=pending['pause_operation_id'],
            boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            continuation_lease_id=pending['continuation_lease_id'], resources=resources,
            checkpoints=pending['checkpoints'], native_invocations=invocations)
        return invocations[0]
    if (job.execution_target_id is not None or job.status != 'running'
            or not pending.get('continuation_lease_id')
            or context['resources'].get('gpu_id') != job.assigned_gpu):
        raise ValueError('Component retry requires renewed same-target scheduler/GPU ownership')
    from types import SimpleNamespace
    prior = runtime.retry_status(pending['operation_id'])
    # Ambiguous replay consumes the authorized operation snapshot, even when a
    # later generation has changed runtime.context. No second admission/lease.
    resources = (dict(prior['resources']) if prior is not None else
        component_checkpoint_resources(SimpleNamespace(
            execution_plan=context['execution_plan'], generated_inputs=()), context))
    invocations = []
    edge = retry_component_workflow(path, component_id=pending['component_id'],
        operation_id=pending['operation_id'], failure_code=pending['failure_code'],
        actor=pending['actor'], boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        continuation_lease_id=pending['continuation_lease_id'],
        resources=resources, native_invocations=invocations)
    if len(invocations) != 1 or edge['attempt_id'] != context['attempt_id']:
        raise ValueError('Shared component retry did not return its bound native invocation')
    job.provenance = {**dict(job.provenance or {}), 'component_retry_execution': {
        'operation_id': edge['operation_id'], 'attempt_id': edge['attempt_id'],
        'target_id': edge['target_id'], 'generation': edge['generation'],
        'child_job_id': edge['child_job_id'], 'plan_sha256': edge['plan_sha256'],
        'output_dir': edge['parent_snapshot']['output_dir']}}
    return invocations[0]


def component_checkpoint_resources(invocation, context, resource_admission=None):
    """Bind the compiled continuation, not its predecessor, to same-target capacity."""
    from types import SimpleNamespace
    from services.remote_execution.targets import selected_plan_target_resources
    previous = context['resources']
    admission = resource_admission or {}
    # Only new native input bytes need space; retained runtime/images are installed.
    scratch = sum(len(item.payload) for item in invocation.generated_inputs
                  if not (Path(context['artifact_root']) / item.relative_path).exists())
    plan = invocation.execution_plan
    metadata = plan['metadata'] if isinstance(plan, dict) else plan.metadata
    static, dynamic = ((metadata['static_components'], metadata['dynamic_templates']) if isinstance(metadata, dict)
                       else (metadata.static_components, metadata.dynamic_templates))
    if not (static or dynamic):
        # The workflow has nothing left to compute (the final review gate only publishes the chosen designs).
        # There is no new native requirement to project, so the continuation keeps the budget the attempt was
        # already admitted with; the launch-time projection still refuses a plan with no declarations.
        from copy import deepcopy
        resources = deepcopy(previous)
        resources.pop('admission', None)
        resources.update(components=[], required=dict(previous['required'], scratch_bytes=scratch))
    else:
        resources = selected_plan_target_resources(SimpleNamespace(id=context['target_id']),
            invocation.execution_plan, gpu_ids=previous['gpu_ids'], scratch_bytes=scratch)
    if context['target_id'] == 'local':
        from biomodstack_local_resources import applied_local_policy, detect_local_capacity
        import shutil
        policy, physical = applied_local_policy(), detect_local_capacity()
        available = dict(cpus=min(policy.cpu_threads, physical.cpu_threads),
            memory_bytes=min(policy.memory_bytes, physical.memory_bytes),
            scratch_bytes=shutil.disk_usage(context['artifact_root']).free)
        resources['gpu_id'] = previous.get('gpu_id')
    else:
        old_admission = previous.get('admission') or {}
        devices = admission.get('devices')
        if (admission.get('schema') != 'bms.target-resource-admission.v1'
                or admission.get('execution_target_id') != context['target_id']
                or not isinstance(devices, list)
                or devices != old_admission.get('devices')
                or [item.get('gpu_index') for item in devices] != previous['gpu_ids']
                or any(not item.get('gpu_uuid') for item in devices)):
            raise ValueError('Checkpoint resource admission target/physical devices conflict')
        available = admission.get('available') or {}
    for key, required in resources['required'].items():
        capacity = available.get(key)
        if not isinstance(capacity, (int, float)) or not capacity >= required:
            raise ValueError(f'Checkpoint {key} capacity {capacity} cannot satisfy {required}')
    if context['target_id'] != 'local':
        resources['admission'] = dict(admission, required=dict(resources['required']))
    resources['admission_required'] = False
    return resources


def _component_launch_command(invocation, job, command, environment, *, attempt, output_dir):
    """Use the same coordinator on local and worker placement, only when selected."""
    import sys
    from paths import get_work_dir
    retained = _local_checkpoint_resume(job)
    if retained:
        path, context, runtime, checkpoint, pending = retained
        if not pending.get('continuation_lease_id') or job.status != 'running':
            raise ValueError('Checkpoint continuation requires scheduler resource reacquisition')
        resources = context.get('resources') or {}
        if resources.get('gpu_id') != job.assigned_gpu:
            raise ValueError('Checkpoint continuation conflicts with retained local GPU binding')
        if checkpoint is not None:
            runtime.resume_checkpoint(pending['checkpoint_id'],
                checkpoint_sha256=pending['checkpoint_sha256'], decision=pending['decision'],
                actor='jobs.resume', boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                invocation=invocation, continuation_lease_id=pending['continuation_lease_id'],
                parent_snapshot=component_checkpoint_parent_snapshot(invocation, context),
                resources=component_checkpoint_resources(invocation, context))
        else:
            edge = ((runtime.root_state() or {}).get('continuation_edge')
                    if pending.get('kind') == 'md_production' else runtime.retry_status(pending['operation_id']))
            if edge is None or edge['plan_sha256'] != invocation.execution_plan.plan_sha256:
                raise ValueError('Component retry launch does not match its authorized continuation')
        environment['BMS_COMPONENT_CONTEXT'] = str(path)
        environment['APPTAINERENV_BMS_COMPONENT_CONTEXT'] = str(path)
        return [sys.executable, str(PROJECT_ROOT / 'scripts/lib/component_adapter.py'), '--context', str(path)]
    if not needs_component_runtime(invocation):
        return command
    context_path = Path(environment.get('BMS_WORK') or get_work_dir()) / f'component-{job.id}-{attempt}' / 'context.json'
    context_path.parent.mkdir(parents=True, exist_ok=True)
    receipt = (job.provenance or {}).get('runtime_image_references', {}).get(
        invocation.execution_plan.plan_sha256, {})
    from services.remote_execution.targets import selected_plan_target_resources
    from types import SimpleNamespace
    gpu_ids = ([] if job.assigned_gpu is None else [job.assigned_gpu]) if (
        job.model_id == 'molecular_dynamics' and job.mode == 'simulate'
    ) else ((job.params or {}).get('pinned_gpus') or ([] if job.assigned_gpu is None else [job.assigned_gpu]))
    resources = selected_plan_target_resources(SimpleNamespace(id='local'), invocation.execution_plan,
        gpu_ids=gpu_ids, scratch_bytes=0)
    resources['gpu_id'] = job.assigned_gpu
    import uuid
    local_attempt_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'bms-local-component:{job.id}:{attempt}'))
    context = component_launch_context(invocation, job, command=command,
        context_path=context_path, artifact_root=output_dir,
        working_directory=PROJECT_ROOT, attempt_id=local_attempt_id, target_id='local',
        lease_id=receipt.get('lease_token') or f'local:{job.id}',
        resources=resources)
    context['root_log_path'] = str(Path(output_dir) / 'component-root.log')
    context_path.write_text(json.dumps(context, sort_keys=True))
    environment['BMS_COMPONENT_CONTEXT'] = str(context_path)
    environment['APPTAINERENV_BMS_COMPONENT_CONTEXT'] = str(context_path)
    job.provenance = {**dict(job.provenance or {}), 'component_context_path': str(context_path)}
    return [sys.executable, str(PROJECT_ROOT / 'scripts/lib/component_adapter.py'),
            '--context', str(context_path)]


def _local_component_checkpoints(context_path):
    if not context_path:
        return []
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from scripts.lib.component_adapter import runtime_from_environment
    from scripts.open_stage_gate import component_checkpoint_projection
    runtime = runtime_from_environment(context_path)
    state = runtime.root_state()
    if state is None or state['state'] != 'paused' or not state.get('quiescent'):
        return []
    return component_checkpoint_projection(runtime)


async def _publish_local_review_rows(session, job_id):
    """Publish optional local review rows through the fenced projection owner."""
    from services.stage_review import publish_local_checkpoint_review_rows

    return await publish_local_checkpoint_review_rows(session, job_id)


async def _project_local_components(job, session, context_path):
    """Project stopped local ledger executions before native terminal handling."""
    if not context_path:
        return
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from scripts.lib.component_adapter import runtime_from_environment
    from services.result_ingester import ingest_component_projection
    from component_runtime import canonical_bytes
    runtime = runtime_from_environment(context_path)
    if runtime is None or runtime.target_id != 'local' or runtime.root_job_id != str(job.id):
        raise ValueError('Local component projection requires the retained root owner')
    state = runtime.root_state()
    observing = (job.model_id == 'molecular_dynamics' and job.mode == 'simulate'
                 and state is not None and state.get('state') == 'running')
    if state is None or (not observing and not state.get('quiescent')):
        raise ValueError('Local component projection requires stopped execution writers')
    # Transport bindings stay relative to the original attempt root. Each native
    # collector publishes its own immutable sidecar inside its output generation.
    native_output = Path(((state.get('continuation_edge') or {}).get('parent_snapshot')
                          or runtime.context['parent'])['output_dir']).resolve()
    projection_relative = (native_output.relative_to(runtime.artifact_root) / '.bms-components.json').as_posix()
    expected = dict(root_job_id=runtime.root_job_id, attempt_id=runtime.attempt_id,
        target_id=runtime.target_id, lease_id=runtime.lease_id,
        source_identity=runtime.source_identity, plan_sha256=runtime.plan_sha256,
        current_plan_sha256=(state.get('continuation_edge') or {}).get('plan_sha256', runtime.plan_sha256),
        generation=state.get('generation', 0), artifact_root=str(runtime.artifact_root),
        projection_relative_path=projection_relative,
        projection_sha256=hashlib.sha256(canonical_bytes(runtime.export_projection(control_observation=observing))).hexdigest())
    await ingest_component_projection(job, str(runtime.artifact_root), session,
                                      expected_context=expected)


async def _observe_local_terminal_binder_results(session, job_id, output_dir):
    """Observe partial output only while the caller owns terminal publication.

    A savepoint keeps a parser failure from undoing the existing terminal CAS.
    This is not successful finalization and cannot launch follow-up science.
    """
    from database import Job

    job = await session.get(Job, job_id, populate_existing=True)
    if job is None or job.status not in {'failed', 'cancelled'} or job.execution_target_id:
        return
    from paths import resolve_runtime_data_path
    output = resolve_runtime_data_path(job.child_output_dir or output_dir)
    if not output.is_dir():
        return
    try:
        async with session.begin_nested():
            from services.binder_result_observation import observe_retained_binder_results

            await observe_retained_binder_results(session, job, output, commit=False)
    except Exception:
        logger.exception('Retained binder observation failed for terminal job %s', job_id)


async def _finalize_local_md_job(job, session, output_dir, *, projection_ingested=False, expected_attempt=None):
    """One native completion transaction for launch and process-loss recovery."""
    from services.md.completion import validate_and_finalize_md_job
    from services.result_ingester import ingest_component_projection
    from services.result_state_integrity import finalize_component_projection

    if expected_attempt is None:
        expected_attempt = (job.nextflow_run_id, job.remote_attempt_id)
    if not projection_ingested:
        context_path = (job.provenance or {}).get('component_context_path')
        if context_path:
            await _project_local_components(job, session, context_path)
        else:
            await ingest_component_projection(job, output_dir, session)
    previous_child_output = job.child_output_dir
    retry = (job.provenance or {}).get('component_retry_execution')
    if retry:
        job.child_output_dir = retry['output_dir']
    try:
        await validate_and_finalize_md_job(job, session, expected_attempt=expected_attempt)
        await finalize_component_projection(job, session)
    except Exception:
        job.child_output_dir = previous_child_output
        raise



def _map_nextflow_process_to_stage(raw_stage: str) -> str:
    """Map raw Nextflow process name to frontend stage ID."""
    stage_clean = raw_stage.split(':')[-1].lower()

    # Map to frontend stage IDs
    stage = stage_clean
    if 'fampnn' in stage_clean:
        stage = 'fampnn'
    elif 'rfantibody' in stage_clean:
        stage = 'rfantibody'
    elif 'boltz' in stage_clean:
        stage = 'boltz2' # Frontend uses boltz2
    # ──────────────────────────────────────────────────────────────
    # MPNN VARIANTS - Check specific variants BEFORE generic 'mpnn'
    # Order matters: most specific first, generic last
    # ──────────────────────────────────────────────────────────────
    elif 'frustra' in stage_clean:
        stage = 'pytorch_frustratometer'  # PyTorch Frustratometer (frustration analysis)
    elif 'ligandmpnn' in stage_clean or 'ligand_mpnn' in stage_clean:
        stage = 'ligandmpnn'   # LigandMPNN (ligand-aware design)
    elif 'proteinmpnn' in stage_clean or ('mpnn' in stage_clean and 'fa' not in stage_clean):
        stage = 'proteinmpnn'  # ProteinMPNN (vanilla)
    elif 'protenix' in stage_clean:
        stage = 'protenix'  # Protenix structure prediction
    elif 'opendde' in stage_clean:
        stage = 'opendde'  # OpenDDE v2 structure prediction
    elif 'doradobasecall' in stage_clean:
        stage = 'dorado_basecall'
    elif 'doradoalign' in stage_clean:
        stage = 'dorado_align'
    elif (
        'bamprepare' in stage_clean
        or 'bam_prepare' in stage_clean
        or 'preparebamforanalysis' in stage_clean
        or 'bammappedcheck' in stage_clean
        or 'bam_mapped_check' in stage_clean
        or 'referenceprepareforigv' in stage_clean
        or 'reference_prepare' in stage_clean
    ):
        stage = 'bam_prepare'
    elif 'fastqalign' in stage_clean or 'fastq_align' in stage_clean:
        stage = 'fastq_align'
    elif (
        'fastqplasmidqc' in stage_clean
        or 'fastq_qc' in stage_clean
        or 'fastqqc' in stage_clean
    ):
        stage = 'fastq_qc'
    elif 'modkit' in stage_clean:
        stage = 'modkit'
    elif 'multimer' in stage_clean:
        stage = 'multimer_qc'
    elif 'fastqdimeranalysis' in stage_clean or 'dimeranalysis' in stage_clean:
        stage = 'dimer_analysis'
    elif (
        'runclonevalidation' in stage_clean
        or 'clonevalidation' in stage_clean
        or 'clone-validation' in stage_clean
        or 'wf_clone' in stage_clean
        or 'wf-clone' in stage_clean
    ):
        stage = 'wf_clone_validation'
    elif 'runepi2meworkflow' in stage_clean or 'epi2me' in stage_clean:
        stage = 'epi2me_workflow'
    return stage


async def _publish_nextflow_terminal_outcome(
    *,
    session,
    job_id: str,
    md_attempt,
    exit_code,
    full_log: str,
    last_oom_line: Optional[str],
    last_resume_lock_line: Optional[str],
    output_dir: str,
    env: Dict[str, str],
    terminal_resource_receipt_factory,
) -> None:
    """Persist final Nextflow attempt status, ingest outputs, and publish terminal state."""
    from sqlalchemy import inspect, select
    from database import Job
    from schemas import JobStatus

    result = await session.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()

    if job:
        # Refresh status to see if it was cancelled by API while we waited
        await session.refresh(job)
        if (job.model_id == "molecular_dynamics" and job.mode == "simulate"
                and (job.nextflow_run_id, job.remote_attempt_id) != md_attempt):
            return
        terminal_snapshot = capture_terminal_job_publication_snapshot(job)
        # Failed/cancelled executions also need real child control facts
        # before MD retry reconciliation; never infer science from exit.
        await _project_local_components(job, session, env.get('BMS_COMPONENT_CONTEXT'))

        if job.status == JobStatus.CANCELLED.value:
            logger.info(f"Job {job_id} was cancelled, keeping CANCELLED status")
            job.queue_status = 'cancelled'

        else:
            checkpoints = await asyncio.to_thread(_local_component_checkpoints,
                env.get('BMS_COMPONENT_CONTEXT'))
            if _receive_local_md_production_pause(job, env.get('BMS_COMPONENT_CONTEXT')):
                pass  # API checkpoint owner commits native segments and pause event.
            elif checkpoints:
                job.awaiting_payload = {**dict(job.awaiting_payload or {}),
                    'component_checkpoint': checkpoints[0], 'component_checkpoints': checkpoints}
                job.awaiting_stage = checkpoints[0]['stage']
                job.awaiting_input = True
                job.status = JobStatus.AWAITING_INPUT.value
                job.queue_status = 'completed'
                job.paused = False
                job.assigned_gpu = None
                job.current_stage = job.awaiting_stage
                job.error_message = None
            elif exit_code == 0:
                if job.awaiting_input:
                    job.status = JobStatus.AWAITING_INPUT.value
                    job.queue_status = 'completed'
                    job.paused = False
                    job.assigned_gpu = None
                    job.current_stage = job.awaiting_stage or job.current_stage or "Awaiting Input"
                    job.error_message = None
                else:
                    # Keep the job non-terminal until output ingestion, validation,
                    # and their database commit have succeeded.
                    # Extract epitope residues from job params for contact calculation
                    epitope_residues = None
                    if job.params:
                        # hotspot_residues format: "A111,A112,..." or already list
                        hotspots = job.params.get('hotspot_residues') or job.params.get('epitope_residues')
                        if hotspots:
                            if isinstance(hotspots, str):
                                epitope_residues = [r.strip() for r in hotspots.split(',')]
                            elif isinstance(hotspots, list):
                                epitope_residues = hotspots

                    result_output_dir = job.child_output_dir or output_dir
                    is_md_parent = (
                        job.model_id == "molecular_dynamics" and job.mode == "simulate"
                    )
                    from services.ont_ngs_completion import (
                        is_ont_fastq_qc_job,
                        is_ont_signal_alignment_job,
                        ont_fastq_qc_stage_selected,
                        validate_and_prepare_ont_signal_alignment_completion,
                    )

                    if is_md_parent:
                        await _finalize_local_md_job(
                            job, session, result_output_dir, projection_ingested=True, expected_attempt=md_attempt)
                        logger.info("Validated the immutable MD completion generation for job %s", job_id)
                    elif is_ont_fastq_qc_job(job) and ont_fastq_qc_stage_selected(job.params):
                        integrity = await _validate_ont_fastq_qc_terminal_completion(
                            job,
                            terminal_resource_receipt_factory,
                        )
                        logger.info(
                            "Validated ONT FASTQ-QC result package for job %s (%s declared artifacts)",
                            job_id,
                            integrity["declared_artifact_count"],
                        )
                    elif is_ont_signal_alignment_job(job):
                        integrity = await validate_and_prepare_ont_signal_alignment_completion(
                            job,
                            resource_usage_receipt=_optional_terminal_resource_receipt(
                                terminal_resource_receipt_factory
                            ),
                        )
                        logger.info(
                            "Validated external ONT signal-alignment result package for job %s "
                            "(%s declared artifacts)",
                            job_id,
                            integrity["declared_artifact_count"],
                        )
                    else:
                        from services.result_state_integrity import finalize_successful_job

                        finalization = await finalize_successful_job(
                            job,
                            result_output_dir,
                            session,
                            epitope_residues=epitope_residues,
                        )
                        if finalization.completed:
                            logger.info(
                                f"Ingested and validated {finalization.design_count} designs for job {job_id}"
                            )
                            from services.analysis_autorun import schedule_viewer_minimum_analyses_for_job

                            schedule_viewer_minimum_analyses_for_job(str(job.id))
                            await maybe_trigger_mutation_seed_refinement(job, session)
                        else:
                            logger.warning(
                                f"Result ingestion failed integrity validation for job {job_id}; "
                                f"preserving explicit {finalization.integrity_state} state"
                            )


            # Exit codes never grant cancellation authority. The
            # operator cancellation path must first publish CANCELLED
            # after systemd proves an inactive, empty cgroup.
            elif exit_code in (-15, -9, 143, 137):
                job.status = JobStatus.FAILED.value
                job.queue_status = 'failed'
                job.error_message = (
                    "TERMINATED_WITHOUT_CANCELLATION_RECEIPT: "
                    f"owned unit exited with code {exit_code}"
                )
                logger.error(
                    "Job %s terminated with exit code %s without an authoritative cancellation receipt",
                    job_id,
                    exit_code,
                )

            else:
                if job.status == JobStatus.COMPLETED.value or (job.current_stage or "").lower() == "complete":
                    logger.warning(
                        f"Nextflow process for job {job_id} exited with code {exit_code} after job was already finalized; preserving completed status"
                    )
                else:
                    job.status = JobStatus.FAILED.value
                    job.queue_status = 'failed'
                resume_lock_line = last_resume_lock_line
                oom_line = last_oom_line
                # Check for zero-yield (HQ filter culled all designs)
                zero_yield_report = Path(output_dir) / "zero_yield_report.json"
                if zero_yield_report.exists():
                    import json as _json
                    try:
                        report_data = _json.loads(zero_yield_report.read_text())
                        reason = report_data.get("reason", "unknown")
                        recommendation = report_data.get("recommendation", "")
                        # FAIL LOUD: zero-yield is a real failure, not a silent completion
                        job.error_message = (
                            f"ZERO YIELD: {reason}. "
                            f"{recommendation}"
                        )
                        logger.warning(
                            f"Job {job_id} FAILED zero-yield: {reason}"
                        )
                    except Exception:
                        job.error_message = "ZERO YIELD: 0 validated designs (see zero_yield_report.json)"
                elif resume_lock_line:
                    job.error_message = (
                        f"Nextflow resume lock contention after retries: {resume_lock_line}"
                    )
                elif oom_line:
                    stage = job.current_stage or "unknown-stage"
                    job.error_message = (
                        f"Nextflow {stage} failed with CUDA OOM: {oom_line[:400]}"
                    )
                else:
                    failure_summary = _nextflow_failure_summary(full_log)
                    job.error_message = (
                        f"Nextflow exited with code {exit_code}: {failure_summary}"
                        if failure_summary else f"Nextflow exited with code {exit_code}"
                    )
                if job.status == JobStatus.FAILED.value:
                    logger.error(f"Nextflow failed for job {job_id} with code {exit_code}")
                else:
                    job.error_message = None
                    logger.warning(
                        f"Nextflow exited with code {exit_code} for already-completed job {job_id}; status preserved"
                    )

                # Log last few lines
                if job.status == JobStatus.FAILED.value:
                    logger.error(f"Tail of log:\n{''.join(full_log.tail(20))}")
        md_analysis_parent_id = (
            str(job.parent_job_id)
            if job.model_id == "molecular_dynamics" and job.mode == "analyze" and job.parent_job_id
            else None
        )
        terminalizing_cm_failure = job.status == JobStatus.FAILED.value
        if str(getattr(job, "status", "") or "").lower() in {
            JobStatus.COMPLETED.value,
            JobStatus.FAILED.value,
            JobStatus.CANCELLED.value,
            JobStatus.AWAITING_INPUT.value,
        } or str(getattr(job, "queue_status", "") or "").lower() in {
            "completed",
            "failed",
            "cancelled",
        }:
            job.params = release_scheduler_gpu_assignment(job.params)
            job.assigned_gpu = None
        job.completed_at = datetime.utcnow()
        changes = {
            attribute.key: attribute.value
            for attribute in inspect(job).attrs
            if attribute.history.has_changes()
        }
        if changes:
            # A detached worker may hold a stale ORM snapshot while an
            # operator cancels or gates the job.  Expunge it before any
            # SQL, then conditionally publish only to an active row so
            # autoflush/direct commit cannot resurrect operator state.
            session.expunge(job)
            published_rowcount = await publish_terminal_job_changes(
                session,
                job_id=job_id,
                snapshot=terminal_snapshot,
                changes=changes,
            )
            if published_rowcount and terminalizing_cm_failure:
                from services.conformational_mapping.persistence import (
                    terminalize_failed_request_for_job,
                )

                await terminalize_failed_request_for_job(session, job_id=job_id)
            if published_rowcount:
                await _observe_local_terminal_binder_results(session, job_id, output_dir)
            await session.commit()
            if not published_rowcount:
                logger.info("Skipped stale Nextflow terminal publication for job %s", job_id)
            if md_analysis_parent_id:
                # Reconcile only after the guarded child publication.  The
                # worker ORM snapshot has been expunged, so an operator's
                # concurrent cancellation remains authoritative even when
                # the terminal CAS loses its race.
                session.expire_all()
                await reconcile_md_analysis_parent_if_current(md_analysis_parent_id, session, child=job)
                await session.commit()
        try:
            await _publish_local_review_rows(session, job_id)
        except Exception:
            logger.exception("Job %s: review rows for its local gate were not published; the gate stays open", job_id)
            await session.rollback()
        _running_units.pop(job_id, None)


async def _handle_launch_nextflow_exception(
    *,
    session,
    job_id: str,
    e: Exception,
    md_attempt,
    remote_launch_authority,
    publish_guarded_job_failure,
) -> None:
    """Handle an unhandled exception raised during Nextflow job launch."""
    from sqlalchemy import inspect, select
    from database import Job
    from schemas import JobStatus

    if isinstance(e, DuplicateUnitError):
        # The existing deterministic unit remains the sole owner. Do
        # not let a losing launcher publish a failure over its state.
        await session.rollback()
        logger.error(
            "Rejected duplicate deterministic workflow unit for job %s: %s",
            job_id,
            e,
        )
        return
    logger.exception(f"Error running job {job_id}")
    _running_units.pop(job_id, None)
    await session.rollback()

    result = await session.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if job and remote_launch_authority is not None:
        current_authority = (
            job.execution_target_id, job.remote_attempt_id, job.nextflow_run_id,
            dict((job.provenance or {}).get("remote_execution_assignment") or {}),
        )
        if current_authority == remote_launch_authority:
            from services.remote_execution.executor import fail_remote_prestart

            await fail_remote_prestart(session, job, str(e))
        return
    if job:
        # Don't overwrite if already cancelled
        await session.refresh(job)
        if (job.model_id == "molecular_dynamics" and job.mode == "simulate" and md_attempt is not None
                and (job.nextflow_run_id, job.remote_attempt_id) != md_attempt):
            return
        if job.status == JobStatus.COMPLETED.value or (job.current_stage or "").lower() == "complete":
            logger.warning(
                f"Detached runner caught exception for already-completed job {job_id}; preserving completed status"
            )
        elif job.status != JobStatus.CANCELLED.value:
            job.status = JobStatus.FAILED.value
            job.queue_status = 'failed'  # Update queue_status so job leaves the queue UI
            job.error_message = str(e)
            if (
                job.model_id == "molecular_dynamics"
                and job.mode == "replica"
                and not job.nextflow_run_id
            ):
                provenance = dict(job.provenance or {})
                provenance["failure_receipt"] = {
                    "code": "spawn_rejected",
                    "message": str(e)[:2000],
                    "source": "scheduler_launch",
                }
                job.provenance = provenance
            job.completed_at = datetime.utcnow()
            changes = {
                attribute.key: attribute.value
                for attribute in inspect(job).attrs
                if attribute.history.has_changes()
            }
            if changes:
                is_md_analysis = (
                    job.model_id == "molecular_dynamics"
                    and job.mode == "analyze"
                    and job.parent_job_id
                )
                published = await publish_guarded_job_failure(
                    session,
                    job,
                    stale_log_message="Skipped stale Nextflow exception publication for job %s",
                )
                if published and is_md_analysis:
                    await reconcile_md_analysis_parent_if_current(str(job.parent_job_id), session, child=job)
                    await session.commit()


async def launch_nextflow_job(
    job_id: str,
    model_id: str,
    mode: str,
    params: Dict[str, Any],
    output_dir: str,
    allow_running_job: bool = False,
    terminal_resource_receipt_factory: Optional[Callable[[], Dict[str, Any]]] = None,
) -> None:
    """
    Launch a Nextflow pipeline job.
    
    This runs in a background task and updates the database with status.
    """
    assert_workflow_launch_allowed("launch workflow jobs")
    transient_runner = transient_workflow_runner_mode()
    # Adapter-routed callers prove their lane at the adapter boundary. A local
    # launch must prove it here before it can construct a new unit.
    launch_lane = configured_lane(required=False)
    if transient_runner:
        if launch_lane is None:
            raise ExecutionOwnershipError("Transient workflow runner requires an explicit lane")
        transient_unit = str(os.getenv(TRANSIENT_WORKFLOW_UNIT_NAME_ENV) or "").strip()
        if not transient_unit:
            raise ExecutionOwnershipError(
                f"{TRANSIENT_WORKFLOW_UNIT_NAME_ENV} is required inside the transient runner"
            )
        transient_identity = assert_unit_lane(transient_unit, launch_lane)
        if transient_identity.job_id != str(job_id):
            raise ExecutionOwnershipError(
                f"Transient unit {transient_unit!r} does not own job {job_id!r}"
            )
        if not str(os.getenv(TRANSIENT_WORKFLOW_OWNER_NONCE_ENV) or "").strip():
            raise ExecutionOwnershipError(
                f"{TRANSIENT_WORKFLOW_OWNER_NONCE_ENV} is required inside the transient runner"
            )
    from database import async_session, Job
    from sqlalchemy import select, inspect, update
    from schemas import JobStatus
    
    logger.info(f"Launching job {job_id} (model={model_id}, mode={mode})")

    async def publish_guarded_job_failure(
        failure_session,
        failed_job,
        *,
        stale_log_message: str,
        exit_code: int | None = None,
    ) -> bool:
        """Publish an active Job failure and typed receipts in one transaction."""

        mapper = inspect(failed_job)
        expected_snapshot: dict[str, Any] = {}
        changes = {}
        for column in Job.__table__.columns:
            attribute = mapper.attrs[column.name]
            history = attribute.history
            current_value = getattr(failed_job, column.name)
            expected_snapshot[column.name] = (
                history.deleted[0]
                if history.has_changes() and history.deleted
                else current_value
            )
            if history.has_changes():
                changes[column.name] = current_value
        if "params" in changes:
            changes["params"] = release_scheduler_gpu_assignment(changes["params"])
        else:
            changes["params"] = release_scheduler_gpu_assignment(getattr(failed_job, "params", {}))
        changes["assigned_gpu"] = None
        failure_session.expunge(failed_job)
        rowcount = await publish_terminal_job_changes(
            failure_session,
            job_id=str(job_id),
            snapshot=expected_snapshot,
            changes=changes,
        )
        if rowcount:
            from services.conformational_mapping.persistence import (
                terminalize_failed_request_for_job,
            )

            await terminalize_failed_request_for_job(failure_session, job_id=job_id)
        await failure_session.commit()
        if not rowcount:
            logger.info(stale_log_message, job_id)
        return bool(rowcount)

    if model_id in {'family_msa_protein', 'family_msa_nucleic'} and transient_runner:
        from services.family_msa.execution import run_owned_job
        await run_owned_job(job_id, params, output_dir, async_session)
        return

    # Use a mutable launch-params copy so retries can downshift Protenix safely.
    from services.msa_policy import apply_msa_policy
    launch_params: Dict[str, Any] = (dict(params) if model_id in {'family_msa_protein', 'family_msa_nucleic'}
                                     else apply_msa_policy(model_id, params))

    structure_validator = str(launch_params.get("structure_validator", "")).strip().lower()
    uses_protenix_validation = _is_protenix_job(model_id, launch_params) or structure_validator == "protenix"
    use_protenix_msa = _coerce_bool(launch_params.get("protenix_use_msa", True), default=True)
    normalized_protenix_backend = _normalize_protenix_msa_backend(launch_params.get("protenix_msa_backend"))
    if uses_protenix_validation:
        if normalized_protenix_backend:
            launch_params["protenix_msa_backend"] = normalized_protenix_backend
        elif use_protenix_msa:
            launch_params["protenix_msa_backend"] = (
                "colabfold_api"
                if _normalize_msa_preset(launch_params.get("msa_preset", "fast")) == "maximum"
                else "auto"
            )
    if _is_opendde_job(model_id, launch_params):
        _co_nested = launch_params.get("pcad_opendde_co_settings_json")
        if isinstance(_co_nested, str) and _co_nested.strip():
            try:
                _co_nested = json.loads(_co_nested)
            except Exception:
                _co_nested = {}
        if not isinstance(_co_nested, dict):
            _co_nested = {}
        _is_co_design = (
            (model_id == "opendde" and str(mode or "").strip().lower() == "design_backbone")
            or str(launch_params.get("pcad_backend") or launch_params.get("generator") or "").strip().lower() == "opendde_co"
        )
        _default_use_msa = not _is_co_design
        _raw_use_msa = launch_params.get("opendde_use_msa", _co_nested.get("opendde_use_msa", _default_use_msa))
        use_opendde_msa = _coerce_bool(_raw_use_msa, default=_default_use_msa)
        if _is_co_design and "opendde_use_msa" not in launch_params and "opendde_use_msa" in _co_nested:
            launch_params["opendde_use_msa"] = use_opendde_msa
        _raw_backend = launch_params.get("opendde_msa_backend") or _co_nested.get("opendde_msa_backend")
        normalized_opendde_backend = _normalize_opendde_msa_backend(_raw_backend)
        if normalized_opendde_backend:
            launch_params["opendde_msa_backend"] = normalized_opendde_backend
        elif use_opendde_msa:
            launch_params["opendde_msa_backend"] = "auto"

    async with async_session() as session:
        # Update job to running
        result = await session.execute(select(Job).where(Job.id == job_id))
        job = result.scalar_one_or_none()
        
        if not job:
            logger.error(f"Job {job_id} not found in database")
            return

        try:
            # Persisted provenance, never a parameter/file self-marker, owns revision.
            from services.core_protein_scientific_contract import workflow_params
            launch_params = workflow_params(job, launch_params)
            component_retry = (job.provenance or {}).get('component_retry')
            checkpoint_resume = ((job.provenance or {}).get('component_md_resume')
                or (job.provenance or {}).get('component_checkpoint_resume') or component_retry)
            if checkpoint_resume or (
                    model_id == 'boltzgen' and job.mode in {'protein_binder', 'peptide_binder', 'nanobody_binder', 'antibody_binder', 'ligand_binder', 'ntp_binder', 'scaffold_around_ligand', 'backbone_docking'}
                    and launch_params.get('boltzgen_yaml_config')):
                # Public generation was already resolved and snapshotted by
                # admission. Do not redownload/reannotate the original scaffold.
                boltzgen_notes = []
            else:
                launch_params, boltzgen_notes = await prepare_boltzgen_params_for_launch(launch_params)
            preflight_notes: List[str] = list(boltzgen_notes)
            is_protenix = _is_protenix_job(model_id, launch_params)
            is_opendde = _is_opendde_job(model_id, launch_params)
            if is_protenix:
                launch_params, preflight_notes = _apply_protenix_preflight(launch_params)
                if preflight_notes:
                    logger.warning(
                        f"[PROTENIX-PREFLIGHT] Advisory only for job {job_id}: "
                        + " | ".join(preflight_notes)
                    )
        except Exception as exc:
            if not job.execution_target_id:
                raise
            from services.remote_execution.executor import fail_remote_prestart

            await fail_remote_prestart(session, job, str(exc))
            return

        if job.status == JobStatus.RUNNING.value and job.started_at is not None and not allow_running_job:
            logger.warning(f"Job {job_id} is already marked running; skipping duplicate launcher entry")
            return
        if job.status == JobStatus.RUNNING.value and job.started_at is not None and allow_running_job:
            logger.info(
                "Job %s is already marked running in the shared state store; continuing because this launch was explicitly handed off.",
                job_id,
            )
        
        # Check if job was cancelled while queued
        if job.status == JobStatus.CANCELLED.value:
            logger.info(f"Job {job_id} was cancelled before starting, aborting launch")
            return
        
        md_attempt = None
        remote_launch_authority = (
            job.execution_target_id, job.remote_attempt_id, job.nextflow_run_id,
            dict((job.provenance or {}).get("remote_execution_assignment") or {}),
        ) if job.execution_target_id else None
        needs_running_transition = not job.execution_target_id and (
            job.status != JobStatus.RUNNING.value or job.started_at is None
        )
        if needs_running_transition:
            job.status = JobStatus.RUNNING.value
            job.started_at = datetime.utcnow()
        if needs_running_transition:
            await session.commit()
        
        # Re-check cancellation status right before spawning (minimize race window)
        await session.refresh(job)
        if job.status == JobStatus.CANCELLED.value:
            logger.info(f"Job {job_id} was cancelled just before spawn, aborting")
            return

        # Canonical conformational-mapping launch parameters
        # are intentionally closed. Their request/manifest is authority and
        # gpu_id is the only scheduler-owned addition. Generic CPU-share hints
        # must not weaken those boundaries or make valid requests fail closed;
        # both workflows consume deployment-owned CPU defaults from Nextflow
        # configuration instead.
        dynamic_gpu_cpus = None
        launch_workflow_id = str(
            launch_params.get("ont_workflow_id")
            or launch_params.get("ont_request_workflow_id")
            or launch_params.get("workflow_id")
            or ""
        ).strip()
        launch_input_mode = str(launch_params.get("ont_input_mode") or launch_params.get("input_mode") or "").strip()
        is_fastq_only_ont_launch = (
            model_id == "nanopore"
            and launch_workflow_id == "ont_fastq_qc"
            and launch_input_mode == "fastq"
        )
        if model_id not in {"conformational_mapping", "family_msa_protein", "family_msa_nucleic"} and not is_fastq_only_ont_launch:
            dynamic_gpu_cpus = await _resolve_dynamic_gpu_cpu_share(session, job, launch_params)
        if dynamic_gpu_cpus is not None:
            launch_params["cpus_per_gpu"] = dynamic_gpu_cpus
            logger.info(
                f"[CPU] Job {job_id} dynamic GPU CPU share set to {dynamic_gpu_cpus} "
                f"threads from pool {_dynamic_gpu_cpu_pool_threads()} "
                f"(batch={job.batch_id or 'none'})"
            )

        try:
            from paths import get_container_dir, get_weights_root
            from services.colabfold_cuda_policy import (
                compute_policy_input_fingerprint,
                resolve_workflow_colabfold_cuda_flags,
                scoped_workflow_policy_decision,
            )
            _cf_target_id = str(getattr(job, 'execution_target_id', None) or '').strip() or None
            _cf_target_kind = 'remote' if _cf_target_id else 'local'
            _cf_res = resolve_workflow_colabfold_cuda_flags(
                model_id,
                launch_params,
                mode=mode,
                container_root=None if _cf_target_id else get_container_dir(),
                weights_root=None if _cf_target_id else get_weights_root(),
                require_installed=not bool(_cf_target_id),
                target_kind=_cf_target_kind,
                target_id=_cf_target_id,
            )
            if _cf_res['params_updates']:
                launch_params = {**launch_params, **_cf_res['params_updates']}
            from services.core_protein_scientific_contract import workflow_params as _cf_workflow_params
            _cf_fp_params = _cf_workflow_params(job, launch_params)
            _cf_cache_key = f"{getattr(job, 'id', '')}:{compute_policy_input_fingerprint(model_id, _cf_fp_params, mode=mode, target_kind=_cf_target_kind, target_id=_cf_target_id)}"
            _cf_frozen = {**_cf_res, '_policy_cache_key': _cf_cache_key}
            if _cf_res['active_models']:
                logger.info(
                    '[COLABFOLD-CUDA] Job %s (%s) routed models [%s] to untouched colabfold_cuda.sif fast path',
                    job_id,
                    model_id,
                    ', '.join(_cf_res['active_models']),
                )
            if _cf_res['fallback_reasons_by_model']:
                _cf_fb_summary = '; '.join(
                    f"{_m}: {', '.join(_rs)}"
                    for _m, _rs in _cf_res['fallback_reasons_by_model'].items()
                )
                logger.info(
                    '[COLABFOLD-CUDA] Job %s (%s) PyTorch fallback(s): %s',
                    job_id,
                    model_id,
                    _cf_fb_summary,
                )
            # Native input construction precedes MSA preparation. Reuse this
            # exact invocation afterwards; complex/batch science is not rebuilt
            # by a separate controller parser or compiled twice.
            prepared_invocation = None
            msa_params = launch_params
            _is_opendde_co_launch = (
                model_id == 'protein_modification_experimental'
                and str(launch_params.get('pcad_backend') or launch_params.get('generator') or '').strip().lower() == 'opendde_co'
            )
            if not checkpoint_resume and (model_id in {'protenix', 'opendde', 'boltz2', 'boltz_cp_experimental'} or _is_opendde_co_launch):
                gpu_id = _resolve_launch_gpu_id(job, launch_params, model_id)
                if gpu_id is not None:
                    launch_params['gpu_id'] = gpu_id
                with scoped_workflow_policy_decision(_cf_cache_key, _cf_res):
                    prepared_invocation = compile_job_nextflow_invocation(
                        job, launch_params, output_dir, cf_policy_decision=_cf_frozen
                    )
                prepared_invocation.materialize_inputs(Path(output_dir))
                msa_params = {**launch_params, **prepared_invocation.native_parameters}
            # Provider work is controller-owned; transfer is independent of
            # result-return policy. Only prepared artifact fields bind science.
            prepared_params = launch_params if checkpoint_resume or model_id in {'family_msa_protein', 'family_msa_nucleic'} else await _prepare_launch_msa_on_controller(
                session, job, model_id, msa_params, Path(output_dir) / 'prepared-msa', remote_launch_authority,
                native_invocation=prepared_invocation)
            if model_id == 'esmfold2' and 'esmf_msa_preparation' in prepared_params:
                # Persist controller-generated source authority, never rewrite requested science.
                prepared_authority = prepared_params.pop('esmf_msa_preparation')
                provenance = {**dict(job.provenance or {}), 'esmf_msa_preparation': prepared_authority}
                if remote_launch_authority is not None:
                    from services.remote_execution.executor import _publish_remote_transition
                    if not await _publish_remote_transition(session, job, {'provenance': provenance}):
                        raise asyncio.CancelledError()
                else:
                    job.provenance = provenance
                    await session.commit()
            if prepared_invocation is None:
                launch_params = prepared_params
            else:
                launch_params = {**launch_params, **{key: prepared_params[key]
                    for key in ('protenix_prepared_msa_dir', 'protenix_prepared_msa_sha256',
                                'opendde_prepared_msa_dir', 'opendde_prepared_msa_sha256',
                                'boltz_prepared_msa_dir', 'boltz_prepared_msa_sha256', 'bcp_input_path')
                    if key in prepared_params}}
            if job.execution_target_id:
                if transient_runner:
                    raise ExecutionOwnershipError(
                        "A remote Job cannot enter the host transient-runner lane"
                    )
                ont_submission_trust.verify_launch_input_snapshots(launch_params)
                gpu_id = _resolve_launch_gpu_id(job, launch_params, model_id)
                if gpu_id is not None:
                    launch_params["gpu_id"] = gpu_id
                remote_invocation = await _compile_launch_nextflow_invocation(
                    session, job, launch_params, output_dir,
                    cf_policy_decision=_cf_frozen,
                    **({'prepared_invocation': prepared_invocation} if prepared_invocation is not None else {}))
                remote_command = list(remote_invocation.command)
                remote_environment = {"NXF_ANSI_LOG": "false"}
                if is_protenix or is_opendde:
                    remote_environment["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
                stage_report_token, stage_report_digest = stage_reporting.issue_stage_report_token()
                provenance = dict(job.provenance or {})
                provenance[stage_reporting.PROVENANCE_DIGEST_KEY] = stage_report_digest
                from services.remote_execution.executor import launch_remote_job, _publish_remote_transition

                if not await _publish_remote_transition(session, job, {"provenance": provenance}):
                    return

                remote_run_id = await launch_remote_job(
                    session,
                    job,
                    command=remote_command,
                    native_invocation=remote_invocation,
                    environment=remote_environment,
                    secret_environment={stage_reporting.ENV_TOKEN_KEY: stage_report_token},
                )
                logger.info(
                    "[REMOTE-EXECUTION] Job %s delegated to %s as %s",
                    job_id,
                    job.execution_target_id,
                    remote_run_id,
                )
                return

            if workflow_adapter_enabled() and not transient_runner:
                # Native local/remote launch seals in _compile_launch_nextflow_invocation.
                # Only the adapter bypasses that handoff and needs a separate seal.
                if job.model_id == 'boltz2' and job.mode in ('predict', 'complex'):
                    from services.core_protein_scientific_contract import revision_for_job
                    if revision_for_job(job) is not None:
                        await _persist_boltz_launch_authority(session, job, list(prepared_invocation.command))
                prior_run_id = str(job.nextflow_run_id or "").strip()
                # Revalidate every immutable input at the literal adapter call
                # boundary. A later retry re-enters this same launch path.
                ont_submission_trust.verify_launch_input_snapshots(launch_params)
                adapter_response = await asyncio.to_thread(
                    launch_via_workflow_adapter,
                    job_id=job_id,
                    model_id=model_id,
                    mode=mode,
                    params=launch_params,
                    output_dir=output_dir,
                )
                if adapter_response.get("accepted") is False:
                    raise RuntimeError(
                        f"Workflow adapter rejected launch for job {job_id}: {adapter_response!r}"
                    )
                adapter_run_id = (
                    adapter_response.get("nextflow_run_id")
                    or adapter_response.get("run_id")
                )
                if not adapter_run_id:
                    raise RuntimeError(
                        f"Workflow adapter returned no execution unit for job {job_id}"
                    )
                job.nextflow_run_id = str(adapter_run_id)
                if launch_lane is not None:
                    if is_legacy_numeric_run_id(adapter_run_id):
                        if not is_legacy_numeric_run_id(prior_run_id):
                            raise ExecutionOwnershipError(
                                "A new workflow launch cannot create a numeric run id"
                            )
                    else:
                        assert_unit_lane(str(adapter_run_id), launch_lane)
                await session.commit()
                logger.info(
                    "[WORKFLOW-ADAPTER] Job %s delegated to host adapter with run id %s",
                    job_id,
                    job.nextflow_run_id,
                )
                return

            if launch_lane is None:
                # Do not permit a raw/native process path without an explicit
                # lane. This is the fail-closed boundary for new jobs.
                launch_lane = configured_lane(required=True)
            adapter_identity_from_environment()

            # ═══════════════════════════════════════════════════════════════
            # GPU ASSIGNMENT: Set CUDA_VISIBLE_DEVICES from orchestrator
            # ═══════════════════════════════════════════════════════════════
            # The transient runner reloads the Job after adapter handoff. Resolve
            # the physical GPU from the persisted assignment when the scheduler
            # parameter is absent, and fail closed for GPU-required workflows.
            gpu_id = _resolve_launch_gpu_id(job, launch_params, model_id)
            if gpu_id is not None:
                launch_params["gpu_id"] = gpu_id

            # Build environment with GPU pinning
            env = {**os.environ, "NXF_ANSI_LOG": "false"}
            stage_report_token, stage_report_digest = stage_reporting.issue_stage_report_token()
            provenance = dict(job.provenance or {})
            provenance[stage_reporting.PROVENANCE_DIGEST_KEY] = stage_report_digest
            job.provenance = provenance
            await session.commit()
            env[stage_reporting.ENV_TOKEN_KEY] = stage_report_token
            env, java_notes = resolve_nextflow_java_env(env)
            java_ok, java_message = preflight_nextflow_java(env)
            for note in java_notes:
                logger.info("[NEXTFLOW-JAVA] %s", note)
            if java_ok:
                logger.info("[NEXTFLOW-JAVA] %s", java_message)
            else:
                logger.error("[NEXTFLOW-JAVA] %s", java_message)
                async with async_session() as fail_session:
                    result = await fail_session.execute(select(Job).where(Job.id == job_id))
                    failed_job = result.scalar_one_or_none()
                    if (
                        failed_job
                        and failed_job.status != JobStatus.CANCELLED.value
                        and failed_job.status != JobStatus.COMPLETED.value
                    ):
                        failed_job.status = JobStatus.FAILED.value
                        failed_job.queue_status = "failed"
                        failed_job.error_message = f"Nextflow Java preflight failed: {java_message}"
                        failed_job.completed_at = datetime.utcnow()
                        failed_job.assigned_gpu = None
                        await publish_guarded_job_failure(
                            fail_session,
                            failed_job,
                            stale_log_message="Skipped stale Nextflow Java preflight failure publication for job %s",
                        )
                return
            from services.sharded_gpu_policy import normalize_gpu_id_list, resolve_assigned_gpu_ids
            assigned_gpu_ids = normalize_gpu_id_list(launch_params.get("gpu_ids")) or resolve_assigned_gpu_ids(job)
            if not assigned_gpu_ids and gpu_id is not None:
                try:
                    assigned_gpu_ids = [int(gpu_id)]
                except (TypeError, ValueError):
                    assigned_gpu_ids = []
            gpu_id_str = ",".join(str(g) for g in assigned_gpu_ids) if assigned_gpu_ids else None
            if gpu_id_str is not None:
                env["CUDA_VISIBLE_DEVICES"] = gpu_id_str
                if len(assigned_gpu_ids) > 1:
                    env["BMS_ASSIGNED_GPU_IDS"] = gpu_id_str
                    env.setdefault("NCCL_ASYNC_ERROR_HANDLING", "1")
                    env.setdefault("TORCH_NCCL_ASYNC_ERROR_HANDLING", "1")
                logger.info(f"[GPU] Job {job_id} pinned to GPU(s) {gpu_id_str} via CUDA_VISIBLE_DEVICES")
            else:
                env.pop("CUDA_VISIBLE_DEVICES", None)
                logger.info(f"[GPU] Job {job_id} has no scheduler GPU assignment; CUDA visibility cleared")
            if is_protenix or is_opendde:
                # Reduces allocator fragmentation spikes on large pair/MSA tensors.
                env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
            
            # ═══════════════════════════════════════════════════════════════
            # PER-JOB SESSION ISOLATION (NXF_CACHE_DIR)
            # ═══════════════════════════════════════════════════════════════
            # Each job gets its own .nextflow cache directory so concurrent
            # runs and resumes never collide on LevelDB locks.
            # Ref: https://www.nextflow.io/docs/latest/reference/env-vars.html
            resume_source_dir = launch_params.get("resume_source_dir")
            if resume_source_dir:
                # Resume: use the ORIGINAL job's cache to find its session
                job_cache_dir = str(Path(resume_source_dir) / ".nextflow")
                logger.info(f"[JOB {job_id}] NXF_CACHE_DIR → original job cache: {job_cache_dir}")
            else:
                # Fresh run: create cache in this job's output dir
                job_cache_dir = str(Path(output_dir) / ".nextflow")
                logger.info(f"[JOB {job_id}] NXF_CACHE_DIR → {job_cache_dir}")
            env["NXF_CACHE_DIR"] = job_cache_dir
            
            # ═══════════════════════════════════════════════════════════════════
            # RUN NEXTFLOW + STREAM OUTPUT (with resume-lock retry hardening)
            # ═══════════════════════════════════════════════════════════════════
            log_path = Path(output_dir) / "nextflow.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            retained_log_max_bytes = _bounded_env_int(
                "BMS_NEXTFLOW_RETAINED_LOG_MAX_BYTES",
                DEFAULT_NEXTFLOW_RETAINED_LOG_MAX_BYTES,
                1024,
            )
            retained_log_max_lines = _bounded_env_int(
                "BMS_NEXTFLOW_RETAINED_LOG_MAX_LINES",
                DEFAULT_NEXTFLOW_RETAINED_LOG_MAX_LINES,
                10,
            )
            log_read_max_bytes = _bounded_env_int(
                "BMS_NEXTFLOW_LOG_READ_BYTES", DEFAULT_NEXTFLOW_LOG_READ_BYTES, 1024
            )
            full_log = _BoundedLogTail(
                max_lines=retained_log_max_lines,
                max_line_chars=NEXTFLOW_LOG_MAX_LINE_CHARS,
                max_bytes=retained_log_max_bytes,
            )
            last_resume_lock_line: Optional[str] = None
            last_oom_line: Optional[str] = None

            def append_control_log(message: str) -> None:
                """Persist launcher-owned diagnostics without retaining the full log in RAM."""
                with open(log_path, "a", encoding="utf-8") as durable_log:
                    durable_log.write(message)

            if preflight_notes:
                preflight_message = (
                    "[PROTENIX-GUARDRAIL] Preflight downshift: " + " | ".join(preflight_notes) + "\n"
                )
                full_log.append(preflight_message)
                append_control_log(preflight_message)
            import re
            # Regex to capture process name: "[... ] process > PROCESS_NAME (tag) [ 10%]"
            # We want "PROCESS_NAME"
            process_regex = re.compile(r"process >\s+([^(\[]+)")
            resume_lock_pattern = "Unable to acquire lock on session with ID"

            # Respect global retry policy: if retries are disabled, fail fast to
            # surface chokepoints instead of auto-healing them.
            allow_retries_raw = launch_params.get("allow_retries", False)
            if isinstance(allow_retries_raw, str):
                allow_retries = allow_retries_raw.strip().lower() in {"1", "true", "yes", "on"}
            else:
                allow_retries = bool(allow_retries_raw)

            max_resume_lock_retries = 0
            if not checkpoint_resume and launch_params.get("resume_work_dir") and allow_retries:
                try:
                    max_resume_lock_retries = int(launch_params.get("resume_lock_retry_attempts", 2))
                except (TypeError, ValueError):
                    max_resume_lock_retries = 2
                max_resume_lock_retries = max(0, min(5, max_resume_lock_retries))

            max_protenix_oom_retries = 0
            if not checkpoint_resume and is_protenix and _coerce_bool(launch_params.get("protenix_auto_oom_retry", False), default=False):
                max_protenix_oom_retries = max(
                    0,
                    min(3, _coerce_int(launch_params.get("protenix_oom_retry_attempts", 2), 2)),
                )

            last_stage = None
            exit_code = 1
            resume_lock_retries_used = 0
            protenix_oom_retries_used = 0
            attempt = 1

            while True:
                if checkpoint_resume:
                    retained = _local_checkpoint_resume(job)
                    if retained is None:
                        raise ValueError('Retained component continuation context is missing')
                    _, context, runtime, checkpoint, pending = retained
                    invocation = (_compile_local_component_retry(job, retained) if component_retry or pending.get('kind') == 'md_production' else
                        compile_component_checkpoint_continuation(context, checkpoint, pending['decision']))
                else:
                    invocation = await _compile_launch_nextflow_invocation(
                        session, job, launch_params, output_dir,
                        cf_policy_decision=(_cf_frozen if attempt == 1 else None),
                        **({'prepared_invocation': prepared_invocation} if prepared_invocation is not None else {}))
                prepared_invocation = None  # A subsequent authorized retry gets its own native compilation.
                image_environment = await _pin_local_invocation_images(session, job, invocation)
                # Rebuild only the selected-image portion on each retry; never
                # inherit a prior request's generic image selection.
                for key in tuple(env):
                    if key.startswith('BMS_SELECTED_IMAGE_'):
                        env.pop(key)
                env.update(image_environment)
                cmd = list(invocation.command)
                launch_source_root = _local_nextflow_source_root(invocation, launch_params, env)
                cmd = _component_launch_command(invocation, job, cmd, env,
                    attempt=attempt, output_dir=output_dir)
                if env.get('BMS_COMPONENT_CONTEXT'):
                    await session.commit()  # Retain the trusted context before starting its owner.
                logger.info(
                    f"[JOB {job_id}] Launch attempt {attempt} "
                    f"(resume_retries={resume_lock_retries_used}/{max_resume_lock_retries}, "
                    f"protenix_oom_retries={protenix_oom_retries_used}/{max_protenix_oom_retries})"
                )

                log_offset = log_path.stat().st_size if log_path.exists() else 0
                log_reader = _IncrementalLogReader(
                    log_path,
                    offset=log_offset,
                    max_read_bytes=log_read_max_bytes,
                    max_line_chars=NEXTFLOW_LOG_MAX_LINE_CHARS,
                )
                attempt_log = _BoundedLogTail(
                    max_lines=min(retained_log_max_lines, NEXTFLOW_ATTEMPT_LOG_MAX_LINES),
                    max_line_chars=NEXTFLOW_LOG_MAX_LINE_CHARS,
                    max_bytes=retained_log_max_bytes,
                )
                attempt_resume_lock_seen = False
                attempt_cuda_oom_seen = False

                async def handle_log_line(line_str: str) -> None:
                    nonlocal attempt_cuda_oom_seen, attempt_resume_lock_seen
                    nonlocal last_oom_line, last_resume_lock_line, last_stage
                    attempt_log.append(line_str)
                    full_log.append(line_str)
                    if resume_lock_pattern in line_str:
                        attempt_resume_lock_seen = True
                        last_resume_lock_line = line_str.strip()
                    if _attempt_has_cuda_oom((line_str,)):
                        attempt_cuda_oom_seen = True
                        last_oom_line = line_str.strip()

                    # Check for stage update
                    # Example: "[4b/123456] process > NF_CORE:FAMPNN (1) [ 0%]"
                    match = process_regex.search(line_str)
                    task_match = re.search(r'^\[([0-9a-f]{2})/([0-9a-f]+)\]\s+Submitted process >', line_str, re.IGNORECASE)
                    if match:
                        # Extract stage name (e.g. "NF_CORE:FAMPNN" or "FAMPNN")
                        raw_stage = match.group(1).strip()
                        # Clean up: Remove workflow prefix if present
                        stage = _map_nextflow_process_to_stage(raw_stage)

                        if stage != last_stage:
                            logger.info(f"[JOB {job_id}] Entering stage: {stage} (raw: {raw_stage})")
                            last_stage = stage

                            # Update DB (separate session to avoid long-held locks)
                            try:
                                async with async_session() as update_session:
                                    j_stats = await update_session.execute(select(Job).where(Job.id == job_id))
                                    j = j_stats.scalar_one_or_none()
                                    if j:
                                        j.current_stage = stage
                                        j.stage_progress = None  # Reset progress on new stage
                                        await update_session.commit()
                            except Exception as db_err:
                                logger.warning(f"Failed to update stage for {job_id}: {db_err}")

                        if task_match:
                            inferred_work_dir = infer_task_work_dir(task_match.group(1), task_match.group(2))
                            if inferred_work_dir:
                                try:
                                    async with async_session() as update_session:
                                        j_stats = await update_session.execute(select(Job).where(Job.id == job_id))
                                        j = j_stats.scalar_one_or_none()
                                        if j:
                                            j.stage_work_dir = inferred_work_dir
                                            progress = parse_stage_progress(
                                                inferred_work_dir,
                                                j.current_stage,
                                                launch_params.get('rfantibody_num_designs') or launch_params.get('num_designs')
                                            )
                                            if progress:
                                                j.stage_progress = progress
                                            await update_session.commit()
                                except Exception as db_err:
                                    logger.warning(f"Failed to infer work dir for {job_id}: {db_err}")

                    # Check for work directory in TaskHandler output
                    # Example: "workDir: /home/.../work/91/0cd0da..."
                    workdir_match = re.search(r'workDir:\s*(/[^\s\]]+)', line_str)
                    if workdir_match:
                        current_work_dir = workdir_match.group(1)

                        # Update work dir and parse progress
                        try:
                            async with async_session() as update_session:
                                j_stats = await update_session.execute(select(Job).where(Job.id == job_id))
                                j = j_stats.scalar_one_or_none()
                                if j:
                                    j.stage_work_dir = current_work_dir
                                    # Parse progress from the work dir log
                                    progress = parse_stage_progress(
                                        current_work_dir,
                                        j.current_stage,
                                        j.params.get('rfantibody_num_designs') if j.params else None
                                    )
                                    if progress:
                                        j.stage_progress = progress
                                    await update_session.commit()
                        except Exception as db_err:
                            logger.debug(f"Failed to update work dir for {job_id}: {db_err}")

                async def consume_new_log(final: bool = False) -> None:
                    if not log_path.exists():
                        return
                    for line_str in log_reader.read_available(final=final):
                        await handle_log_line(line_str)

                # Keep this inside the retry loop and adjacent to the two literal
                # native spawn paths so every retry revalidates immutable inputs.
                ont_submission_trust.verify_launch_input_snapshots(launch_params)
                if transient_runner:
                    # The adapter has already claimed the outer systemd unit.
                    # Directly starting the workflow here keeps Nextflow and
                    # msa_batch descendants in that same transient cgroup and
                    # makes nested systemd ownership impossible.
                    if not str(job.nextflow_run_id or "").strip():
                        raise ExecutionOwnershipError(
                            "Transient workflow runner requires the adapter-persisted unit identity"
                        )
                    md_attempt = (job.nextflow_run_id, job.remote_attempt_id)
                    with open(log_path, "ab", buffering=0) as log_sink:
                        process = await asyncio.create_subprocess_exec(
                            *cmd,
                            cwd=str(launch_source_root),
                            stdout=log_sink,
                            stderr=asyncio.subprocess.STDOUT,
                            env=env,
                            close_fds=True,
                            start_new_session=True,
                        )
                    _running_processes[job_id] = process
                    await session.commit()
                    try:
                        while True:
                            try:
                                exit_code = await asyncio.wait_for(process.wait(), timeout=1.0)
                                await consume_new_log(final=True)
                                break
                            except asyncio.TimeoutError:
                                await consume_new_log()
                    finally:
                        _running_processes.pop(job_id, None)
                elif os.getenv("BMS_REQUIRE_TRANSIENT_WORKFLOW_UNITS", "").strip() == "1":
                    raise ExecutionOwnershipError(
                        "lane-owned workflow launch requires the adapter-started transient runner"
                    )
                else:
                    systemd_command = build_systemd_run_command(
                        lane=launch_lane,
                        job_id=job_id,
                        attempt=attempt,
                        command=cmd,
                        environment=env,
                        working_directory=launch_source_root,
                        log_path=log_path,
                    )
                    # systemd-run is the atomic claim. There is intentionally no
                    # check-then-spawn probe: a duplicate deterministic unit is a
                    # hard ownership conflict.
                    unit_name = await asyncio.to_thread(
                        create_systemd_workflow_unit,
                        systemd_command,
                    )
                    _running_units[job_id] = unit_name
                    job.nextflow_run_id = unit_name
                    md_attempt = (unit_name, job.remote_attempt_id)
                    provenance = dict(job.provenance or {})
                    provenance["execution_owner_receipt"] = owner_receipt(
                        lane=launch_lane,
                        job_id=job_id,
                        attempt=attempt,
                        unit_name=unit_name,
                        command=cmd,
                    )
                    job.provenance = provenance
                    await session.commit()

                    try:
                        inactive_cgroup_deadline: float | None = None
                        while True:
                            try:
                                properties = await asyncio.to_thread(
                                    show_unit_properties,
                                    unit_name,
                                    launch_lane,
                                )
                            except UnitNotFoundError as exc:
                                raise ExecutionOwnershipError(
                                    f"Owned workflow unit disappeared before terminal proof: {unit_name}"
                                ) from exc
                            if properties.active_state in {"active", "activating", "reloading"}:
                                inactive_cgroup_deadline = None
                                await consume_new_log()
                                await asyncio.sleep(1.0)
                                continue
                            if not unit_has_empty_cgroup(properties):
                                if inactive_cgroup_deadline is None:
                                    inactive_cgroup_deadline = asyncio.get_running_loop().time() + 30.0
                                if asyncio.get_running_loop().time() >= inactive_cgroup_deadline:
                                    raise ExecutionOwnershipError(
                                        f"Owned workflow unit reached {properties.active_state!r} with a non-empty cgroup: {unit_name}"
                                    )
                                await consume_new_log()
                                await asyncio.sleep(0.25)
                                continue
                            await consume_new_log(final=True)
                            try:
                                exit_code = int(properties.exec_main_status or "1")
                            except ValueError:
                                exit_code = 1
                            break
                    finally:
                        _running_units.pop(job_id, None)

                lock_failed = exit_code != 0 and attempt_resume_lock_seen
                if lock_failed and resume_lock_retries_used < max_resume_lock_retries:
                    resume_lock_retries_used += 1
                    sleep_s = min(20, 5 * resume_lock_retries_used)
                    msg = (
                        f"[BMS] Resume lock retry {resume_lock_retries_used}/{max_resume_lock_retries}; "
                        f"sleeping {sleep_s}s before relaunch."
                    )
                    logger.warning(msg)
                    full_log.append(msg + "\n")
                    append_control_log(msg + "\n")
                    await asyncio.sleep(sleep_s)
                    attempt += 1
                    continue

                protenix_oom_failed = is_protenix and exit_code != 0 and attempt_cuda_oom_seen
                if protenix_oom_failed and protenix_oom_retries_used < max_protenix_oom_retries:
                    selected_changes: List[str] = []
                    while protenix_oom_retries_used < max_protenix_oom_retries:
                        next_rung = protenix_oom_retries_used + 1
                        tuned_params, downshift_changes = _apply_protenix_oom_retry_downshift(
                            launch_params, next_rung
                        )
                        protenix_oom_retries_used = next_rung
                        if downshift_changes:
                            launch_params = tuned_params
                            selected_changes = downshift_changes
                            break

                    if selected_changes:
                        msg = (
                            f"[PROTENIX-GUARDRAIL] OOM retry {protenix_oom_retries_used}/{max_protenix_oom_retries}: "
                            + " | ".join(selected_changes)
                        )
                        logger.warning(msg)
                        full_log.append(msg + "\n")
                        append_control_log(msg + "\n")
                        await asyncio.sleep(min(20, 3 * protenix_oom_retries_used))
                        attempt += 1
                        continue

                break
            
            # The subprocess and launcher-owned control messages were appended to
            # nextflow.log as they occurred.  Keep only the bounded diagnostic tail
            # above; never rewrite/truncate the durable log from in-memory state.
            
            # Update final status
            await _publish_nextflow_terminal_outcome(
                session=session,
                job_id=job_id,
                md_attempt=md_attempt,
                exit_code=exit_code,
                full_log=full_log,
                last_oom_line=last_oom_line,
                last_resume_lock_line=last_resume_lock_line,
                output_dir=output_dir,
                env=env,
                terminal_resource_receipt_factory=terminal_resource_receipt_factory,
            )
                
        except Exception as e:
            await _handle_launch_nextflow_exception(
                session=session,
                job_id=job_id,
                e=e,
                md_attempt=md_attempt,
                remote_launch_authority=remote_launch_authority,
                publish_guarded_job_failure=publish_guarded_job_failure,
            )


async def reconcile_md_analysis_parent_if_current(parent_job_id, session, *, child=None):
    """Hand off a fresh parent, never a cancelled/review-owned ORM snapshot.

    The lifecycle finalizer still owns the publication fence and transaction.
    This read also covers a late callback whose child terminal CAS lost.
    """
    from database import Job, MdRun
    from services.md.lifecycle import reconcile_md_analysis_parent
    with session.no_autoflush:
        parent = await session.get(Job, str(parent_job_id), populate_existing=True)
        run = await session.get(MdRun, str(parent_job_id), populate_existing=True)
    if parent is not None and (
        parent.status in {'cancelled', 'awaiting_input'}
        or parent.queue_status == 'cancelled' or parent.awaiting_input
        or (run is not None and run.phase in {'cancelling', 'cancelled'})
    ):
        return {'status': 'preserved'}
    if child is not None:
        # Only child-driven writes require an admission-time association. Never
        # grant an unbound callback authority by reading the current parent.
        origin = (child.provenance or {}).get('md_parent_attempt')
        if not isinstance(origin, list) or len(origin) != 2:
            return {'status': 'preserved'}
        return await reconcile_md_analysis_parent(str(parent_job_id), session, expected_attempt=tuple(origin))
    return await reconcile_md_analysis_parent(str(parent_job_id), session)


def launch_nextflow_job_detached(
    *,
    job_id: str,
    model_id: str,
    mode: str,
    params: Dict[str, Any],
    output_dir: str,
    allow_running_job: bool = False,
) -> asyncio.Task:
    """
    Schedule a Nextflow launch in the background while marking the job as
    actively launching immediately.

    This closes the race where the orchestrator marks a job running before the
    launcher has created the subprocess or registered it in _running_processes.
    """
    assert_workflow_launch_allowed("launch workflow jobs from the scheduler")
    if job_id in _launching_jobs:
        # Keep both launch attempts visible to the atomic systemd unit claim.
        # This set is diagnostic only and must never grant execution authority.
        logger.warning(
            "Job %s has another detached launcher; allowing systemd to reject any duplicate unit claim",
            job_id,
        )

    _launching_job_counts[job_id] = _launching_job_counts.get(job_id, 0) + 1
    _launching_jobs.add(job_id)

    async def _runner() -> None:
        try:
            await launch_nextflow_job(
                job_id=job_id,
                model_id=model_id,
                mode=mode,
                params=params,
                output_dir=output_dir,
                allow_running_job=allow_running_job,
            )
        finally:
            remaining = _launching_job_counts.get(job_id, 1) - 1
            if remaining > 0:
                _launching_job_counts[job_id] = remaining
            else:
                _launching_job_counts.pop(job_id, None)
                _launching_jobs.discard(job_id)

    task = asyncio.create_task(_runner())
    _detached_launch_tasks.add(task)
    task.add_done_callback(_detached_launch_tasks.discard)
    return task


def resolve_nextflow_version() -> str:
    return str(os.getenv("BMS_NEXTFLOW_VERSION") or "25.10.1").strip()


def resolve_nextflow_executable() -> str:
    """Resolve the exact host Nextflow binary used for API-launched jobs.

    BioModStack keeps versioned official Nextflow launchers under
    ``~/.local/lib/nextflow/<version>/nextflow``.  Prefer an explicitly pinned
    binary (BMS_NEXTFLOW_BIN), then the launch owner's bound worker executable
    (BMS_NEXTFLOW_EXECUTABLE), then the managed 25.10.1 launcher and PATH.
    An invalid explicit pin is an operator error and must fail loudly instead of
    silently selecting a different wrapper.
    """
    for key in ('BMS_NEXTFLOW_BIN', 'BMS_NEXTFLOW_EXECUTABLE'):
        explicit = str(os.getenv(key) or '').strip()
        if explicit:
            candidate = Path(explicit).expanduser()
            if not candidate.is_file() or not os.access(candidate, os.X_OK):
                raise RuntimeError(f"{key} is not an executable file: {candidate}")
            return str(candidate.resolve())

    version = resolve_nextflow_version()
    managed = Path.home() / ".local" / "lib" / "nextflow" / version / "nextflow"
    if managed.is_file() and os.access(managed, os.X_OK):
        return str(managed.resolve())

    discovered = shutil.which("nextflow")
    if discovered:
        return str(Path(discovered).resolve())

    raise RuntimeError(
        "No executable Nextflow runtime found. Set BMS_NEXTFLOW_BIN to the verified launcher."
    )


PLR_STRUCTURE_VALIDATORS = ("boltz2", "esmfold2", "protenix_v2", "opendde_v2")


def normalize_plr_structure_validators(params: Dict[str, Any]) -> Dict[str, Any]:
    """Validate one closed Protein Local Redesign validator suite."""
    normalized = dict(params or {})
    selected = normalized.get("structure_validators")
    if selected is None:
        legacy = normalized.pop("run_boltz_validation", None)
        if legacy is True:
            selected = ["boltz2"]
        elif legacy is False:
            raise ValueError("structure_validators must select between one and four validators")
        else:
            selected = ["protenix_v2"]
    else:
        normalized.pop("run_boltz_validation", None)

    if not isinstance(selected, list):
        raise ValueError("structure_validators must be a list")
    if not 1 <= len(selected) <= len(PLR_STRUCTURE_VALIDATORS):
        raise ValueError("structure_validators must select between one and four validators")
    if any(not isinstance(value, str) or value not in PLR_STRUCTURE_VALIDATORS for value in selected):
        raise ValueError("structure_validators contains an unsupported validator")
    if len(set(selected)) != len(selected):
        raise ValueError("structure_validators contains duplicates")

    normalized["structure_validators"] = list(selected)
    return normalized


def normalize_plr_input_pdb_path(
    params: Dict[str, Any],
    resolve_relative=None,
) -> Dict[str, Any]:
    """Absolutize a provisioned relative PLR input_pdb path.

    UI uploads land under the state inputs root and return a relative path
    like ``inputs/protein_local_redesign/<name>``. Nextflow resolves relative
    paths against the repo root where the workflow launches, so the adapter
    must absolutize the value against the same allowed root the upload
    endpoint wrote to. Absolute paths pass through unchanged.
    """
    normalized = dict(params or {})
    value = normalized.get("input_pdb")
    if not isinstance(value, str) or not value.strip():
        return normalized
    candidate = value.strip()
    if os.path.isabs(candidate) or resolve_relative is None:
        return normalized
    normalized["input_pdb"] = str(resolve_relative(candidate))
    return normalized


def compile_controller_protenix_input(params: Dict[str, Any]) -> list:
    """Use the same native adapter as ProtenixPredict/PrepProtenixComplex.

    Complex/batch inputs must be the existing compiler's materialized products,
    not a second interpretation of raw scientific requests.
    """
    from services.msa_preparation import ROOT
    import sys
    if str(ROOT / 'scripts') not in sys.path:
        sys.path.insert(0, str(ROOT / 'scripts'))
    from prepare_protenix_msa import load_native_protenix_input
    return load_native_protenix_input(params)


def compile_controller_opendde_input(params: Dict[str, Any]) -> list:
    """Use the same native adapter as OpenDDEPredict/PrepOpenDDEComplex."""
    from scripts.prepare_opendde_msa import load_native_opendde_input
    return load_native_opendde_input(params)


def build_job_nextflow_command(job, params, output_dir, *, compiled_parameters=None,
                               materialize_inputs=True, native_invocations=None):
    """Compatibility rendering of the same persisted-Job native invocation."""
    from services.storage_paths import resolve_storage_path
    resolved_output_dir = str(resolve_storage_path(output_dir)) if output_dir else output_dir
    invocation = compile_job_nextflow_invocation(job, params, resolved_output_dir)
    if native_invocations is not None:
        native_invocations[:] = [invocation]
    if materialize_inputs:
        invocation.materialize_inputs(Path(resolved_output_dir))
    if compiled_parameters is not None:
        compiled_parameters.clear()
        compiled_parameters.update(invocation.native_parameters)
    return list(invocation.command)


def _bind_ont_runtime(invocation, params):
    """Keep the system-owned image selector even when old FASTQ normalization
    discarded dormant dorado_* scientific settings. This is runtime transport,
    not a different historical compiler or a new scientific selection.
    """
    from dataclasses import replace
    from component_runtime import canonical_bytes, NativeInvocation
    selected = params.get('dorado_runtime_sif')
    if (not selected or invocation.native_parameters.get('dorado_runtime_sif')
            or not any(row.kind == 'image' and row.selector == 'dorado_runtime_sif'
                       for row in invocation.execution_plan.dependencies)):
        return invocation
    native = canonical_bytes(dict(invocation.native_parameters, dorado_runtime_sif=selected))
    effective = canonical_bytes(dict(json.loads(invocation.effective_json), dorado_runtime_sif=selected))
    plan = replace(invocation.execution_plan, native_parameters_json=native, effective_json=effective)
    fields = dict(native_parameters_json=native, effective_json=effective, execution_plan=plan)
    if isinstance(invocation, NativeInvocation):
        fields['command'] = (*invocation.command, '--dorado_runtime_sif', str(selected))
    return replace(invocation, **fields)


def _compile_retained_ont_invocation(job, params, output_dir, source, *, preview_only):
    """Run the recorded compiler, not today's compiler with an old source label.

    The existing bundle archive owner recovers and verifies committed bytes.
    A separate interpreter keeps historical imports out of the controller and
    gives its metadata/config readers the same source root as its compiler.
    """
    import pickle
    import subprocess
    import sys
    from paths import get_code_root
    from services.remote_execution.bundle import stage_retained_ont_source
    from component_runtime import NativeInvocation, NativeInvocationPreview

    repo = get_code_root().resolve()
    root = stage_retained_ont_source(source)
    # stdout is a private pipe from verified, executable Git source, never a
    # deserialization boundary for a request, worker or retained output file.
    bootstrap = '''
import contextlib, json, pickle, sys
from types import SimpleNamespace
with contextlib.redirect_stdout(sys.stderr):
    from component_runtime import SourceIdentity, canonical_bytes
    from services.core_protein_scientific_contract import workflow_params
    from services.ont_ngs_contract import replay_expected_plasmid_size
    from services.nextflow import compile_nextflow_invocation
    value = json.load(sys.stdin)
    job = SimpleNamespace(**value['job'])
    prepared = workflow_params(job, value['params'])
    prepared = replay_expected_plasmid_size(prepared, job.provenance, mode=job.mode)
    invocation = compile_nextflow_invocation(job.model_id, job.mode, prepared,
        value['output_dir'], job_id=job.id,
        source_identity=SourceIdentity(**value['source']),
        requested_identity_json=canonical_bytes(job.params),
        _preview_only=value['preview_only'])
pickle.dump(invocation, sys.stdout.buffer)
'''
    prepared = dict(params, code_root=str(root))
    # Legacy cached Jobs store "work" relative to the controller checkout.
    # Moving the launch cwd to the archived source must not move their cache.
    for key in ('resume_work_dir', 'resume_source_dir'):
        if prepared.get(key) and not Path(str(prepared[key])).is_absolute():
            prepared[key] = str((repo / str(prepared[key])).resolve())
    payload = dict(job=dict(id=job.id, model_id=job.model_id, mode=job.mode,
                           params=dict(job.params or {}), provenance=dict(job.provenance or {})),
                   params=prepared, output_dir=str(output_dir),
                   source=dict(revision=source.revision, tree=source.tree), preview_only=preview_only)
    result = subprocess.run([sys.executable, '-c', bootstrap], cwd=root,
        env={**os.environ, 'BMS_HOME': str(root),
             'PYTHONPATH': os.pathsep.join((str(root / 'platform/api'), str(root))),
             'PYTHONDONTWRITEBYTECODE': '1'},
        input=json.dumps(payload).encode(), capture_output=True, timeout=180)
    if result.returncode:
        raise ValueError('Retained ONT compiler failed: ' + result.stderr.decode(errors='replace'))
    invocation = pickle.loads(result.stdout)
    expected_type = NativeInvocationPreview if preview_only else NativeInvocation
    if type(invocation) is not expected_type or invocation.source_identity != source:
        raise ValueError('Retained ONT compiler source identity changed')
    return _bind_ont_runtime(invocation, params)


@overload
def compile_job_nextflow_invocation(job, params, output_dir, *, _preview_only: Literal[True], cf_policy_decision: Optional[Dict[str, Any]] = None) -> 'NativeInvocationPreview': ...


@overload
def compile_job_nextflow_invocation(job, params, output_dir, *, _preview_only: Literal[False] = False, cf_policy_decision: Optional[Dict[str, Any]] = None) -> 'NativeInvocation': ...


def compile_job_nextflow_invocation(job, params, output_dir, *, _preview_only: bool = False, cf_policy_decision: Optional[Dict[str, Any]] = None):
    """Bind persisted request origin and trusted MSA transport without writes."""
    from dataclasses import replace
    from component_runtime import SourceIdentity, canonical_bytes
    if type(_preview_only) is not bool:
        raise ValueError('native preview phase must be a boolean')
    from paths import get_code_root
    from services.core_protein_scientific_contract import workflow_params

    from services.storage_blobs import hydrate_if_blob_ref
    from services.storage_paths import resolve_storage_path
    if output_dir:
        output_dir = str(resolve_storage_path(output_dir))
    source = SourceIdentity.from_checkout(get_code_root())
    pinned_revision = getattr(job, 'execution_source_revision', None)
    pinned_tree = getattr(job, 'execution_source_tree', None)
    if pinned_revision is not None or pinned_tree is not None:
        if SourceIdentity(pinned_revision, pinned_tree) != source:
            if job.model_id == 'nanopore' and params.get('resume_work_dir'):
                return _compile_retained_ont_invocation(job, params, output_dir,
                    SourceIdentity(pinned_revision, pinned_tree), preview_only=_preview_only)
            raise ValueError('Job source identity changed; explicit re-preview is required')
    requested = hydrate_if_blob_ref((job.provenance or {}).get('core_protein_requested_params'))
    # Preserve request identity separately from the existing native provenance
    # input. Supplying a new requested_params fallback to the native compiler
    # would change its legacy scientific transport flags.
    requested_json = canonical_bytes(dict(job.params or {}) if requested is None else requested)
    prepared = workflow_params(job, params)
    from paths import get_container_dir, get_weights_root
    from services.colabfold_cuda_policy import (
        compute_policy_input_fingerprint,
        get_scoped_workflow_policy_decision,
        resolve_workflow_colabfold_cuda_flags,
        scoped_stage_decisions,
    )
    _cf_target_id = str(getattr(job, 'execution_target_id', None) or '').strip() or None
    _cf_target_kind = 'remote' if _cf_target_id else ('preview' if _preview_only else 'local')
    _cf_cache_key = f"{getattr(job, 'id', '')}:{compute_policy_input_fingerprint(job.model_id, prepared, mode=job.mode, target_kind=_cf_target_kind, target_id=_cf_target_id)}"
    _cf_res = None
    if isinstance(cf_policy_decision, dict):
        _cf_dec_placement = cf_policy_decision.get('placement')
        _cf_dec_key = cf_policy_decision.get('_policy_cache_key')
        _cf_placement_ok = (
            isinstance(_cf_dec_placement, dict)
            and _cf_dec_placement.get('target_kind') == _cf_target_kind
            and _cf_dec_placement.get('target_id') == _cf_target_id
        )
        if _cf_placement_ok and (_cf_dec_key is None or _cf_dec_key == _cf_cache_key):
            _cf_res = cf_policy_decision
    if _cf_res is None:
        _cf_res = get_scoped_workflow_policy_decision(_cf_cache_key)
    if _cf_res is None:
        _cf_res = resolve_workflow_colabfold_cuda_flags(
            job.model_id,
            prepared,
            mode=job.mode,
            container_root=get_container_dir() if _cf_target_kind == 'local' else None,
            weights_root=get_weights_root() if _cf_target_kind == 'local' else None,
            require_installed=(_cf_target_kind == 'local'),
            target_kind=_cf_target_kind,
            target_id=_cf_target_id,
        )
    if _cf_res['params_updates']:
        prepared = {**prepared, **_cf_res['params_updates']}
    if job.model_id == 'nanopore':
        from services.ont_ngs_contract import replay_expected_plasmid_size
        prepared = replay_expected_plasmid_size(prepared, job.provenance, mode=job.mode)
    msa_authority = (job.provenance or {}).get('esmf_msa_preparation')
    if job.model_id == 'esmfold2' and msa_authority is not None:
        prepared['esmf_msa_preparation_json'] = json.dumps(msa_authority, allow_nan=False, sort_keys=True)
    fields: dict[str, Any] = dict(job_id=job.id, requested_params=requested,
                                 source_identity=source, requested_identity_json=requested_json)
    with scoped_stage_decisions(_cf_res.get('stage_decisions')):
        if _preview_only:
            invocation = compile_nextflow_invocation(job.model_id, job.mode, prepared,
                output_dir, _preview_only=True, **fields)
        else:
            invocation = compile_nextflow_invocation(job.model_id, job.mode, prepared, output_dir, **fields)
    if SourceIdentity.from_checkout(get_code_root()) != source:
        raise ValueError('Source identity changed during native compilation')
    invocation = replace(invocation, source_identity=source, requested_json=requested_json)
    if job.model_id == 'nanopore':
        invocation = _bind_ont_runtime(invocation, params)
    # Prepared package transport is an executable launch binding, not preview
    # authority. Its paired identity is validated by the real launch below.
    return invocation if _preview_only else _bind_protenix_msa_transport(invocation, params)


def _native_plan_metadata_settings(model_id, params):
    """Expose the already-normalized native document to its shared descriptors.

    Config contents are metadata only: never add unknown scientific argv flags.
    Prefer the existing normalized MD spec; canonical CM stores its immutable
    request in a bounded managed file before native command construction.
    """
    from copy import deepcopy
    from paths import get_results_dir, get_inputs_dir, get_data_root
    settings = deepcopy(params)
    key = ('cm_request' if model_id == 'conformational_mapping'
           else 'md_config' if model_id == 'molecular_dynamics'
           else None)
    if key is None:
        return settings
    if key in settings:
        return settings
    if model_id == 'molecular_dynamics' and isinstance(params.get('md_job_spec'), dict):
        settings[key] = deepcopy(params['md_job_spec'])
        return settings
    name = params.get({'cm_request': 'cm_request_path', 'md_config': 'md_job_config'}[key])
    if not name:
        return settings
    path = Path(str(name)).expanduser()
    roots = (get_results_dir().resolve(), get_inputs_dir().resolve(), get_data_root().resolve())
    if key == 'md_config':
        # MD preparation publishes normalized configs in the installation-owned
        # Nextflow work root, which need not be inside BMS_DATA on a worker.
        # Never trust params.work_dir or a config's parent as input authority.
        roots += (get_work_dir().resolve(),)
    if (not path.is_absolute() or any(part.is_symlink() for part in (path, *path.parents))
            or not any(path.resolve().is_relative_to(root) for root in roots)
            or not path.is_file() or path.stat().st_size > 16 * 1024 * 1024):
        raise ValueError('Selected native configuration is not a bounded managed input')
    document = json.loads(path.read_bytes())
    if not isinstance(document, dict):
        raise ValueError('Selected native configuration must be an object')
    settings[key] = document
    if key == 'cm_request' and document.get('backend') in {'protenix_v2_ensemble', 'opendde_v2_ensemble', 'bioemu2_ensemble'}:
        registry_path = path.parent / 'cm_runtime_registry_v1.json'
        if registry_path.is_file():
            from scripts.lib.portable_inputs import _contained
            registry_path = _contained(registry_path, roots)
            if registry_path.stat().st_size > 16 * 1024 * 1024:
                raise ValueError('CM runtime registry is not a bounded managed input')
            settings['cm_runtime_registry'] = json.loads(registry_path.read_bytes())
    return settings


def build_selected_execution_plan(*, model_id, mode, entrypoint, requested, effective,
                                  native_parameters, source_identity, metadata_settings=None, profiles=()):
    """One shared logical-plan constructor for native commands and typed requests.

    A dependency-only preview does not need a fabricated Job, GPU assignment or
    rendered command. Both surfaces use the same native metadata producer and
    immutable plan type; placement and input materialization remain separate.
    """
    from component_runtime import SelectedExecutionPlan, canonical_bytes
    from model_registry import selected_execution_metadata

    def snapshot(value):
        return value if isinstance(value, bytes) else canonical_bytes(value)

    effective_json = snapshot(effective)
    from paths import get_weights_root
    metadata_params = dict(json.loads(effective_json) if metadata_settings is None else metadata_settings)
    # Placement authority is server-owned and never changes requested science.
    # Native runtime metadata may inspect only bounded declared weight members.
    metadata_params['weights_root'] = str(get_weights_root())
    metadata_params.pop('_boltzgen_protocol_metadata', None)
    metadata = selected_execution_metadata(model_id, mode, metadata_params, entrypoint)
    # Resolve native preparation only if the registry selected that process.
    # Both metadata passes use the same registry; no parallel model selector.
    if any(row.authority.endswith(':RunBoltzGen') for row in
           (*metadata.static_components, *metadata.dynamic_templates)):
        from scripts.lib.boltzgen_native import preview_protocol_metadata
        from paths import get_inputs_dir, get_results_dir, get_data_root, get_code_root
        from dataclasses import replace
        derived = preview_protocol_metadata(metadata_params, allowed_input_roots=(
            get_inputs_dir(), get_results_dir(), get_data_root(), get_code_root()))
        metadata_params['_boltzgen_protocol_metadata'] = derived
        metadata = selected_execution_metadata(model_id, mode, metadata_params, entrypoint)
        def bind_preparation(row):
            if not row.authority.endswith(':RunBoltzGen'):
                return row
            selection = json.loads(row.selection_json)
            selection['native_preparation_metadata'] = dict(derived)
            return replace(row, selection_json=canonical_bytes(selection))
        metadata = replace(metadata,
            static_components=tuple(bind_preparation(row) for row in metadata.static_components),
            dynamic_templates=tuple(bind_preparation(row) for row in metadata.dynamic_templates))
    from native_profile_resources import bind_selected_profile_resources
    from paths import get_code_root
    metadata = bind_selected_profile_resources(metadata, profiles=tuple(profiles),
        config_path=get_code_root() / 'nextflow.config')
    return SelectedExecutionPlan(source_identity, Path(entrypoint).stem, model_id, mode,
        entrypoint, snapshot(requested), effective_json, snapshot(native_parameters), metadata)


async def compile_native_workflow_provision_request(workflow_request, http_request, session):
    """Authorize native controls, then compile metadata without command or biology.

    Request/session are used only here, never retained by the immutable plan.
    Declared input identities participate in the plan digest, not launch bindings.
    """
    from component_runtime import SourceIdentity
    from services.remote_execution.bundle import current_source_identity
    from services.remote_execution.contracts import (
        ConformationalMappingProvisionWorkflow, MolecularDynamicsProvisionWorkflow,
    )
    if http_request is None or session is None:
        raise ValueError('Native provisioning requires an authenticated request and session')
    source = SourceIdentity(*await asyncio.to_thread(current_source_identity))
    if isinstance(workflow_request, ConformationalMappingProvisionWorkflow):
        from services.conformational_mapping.submission import normalize_cm_provision_request
        normalized = await normalize_cm_provision_request(workflow_request.request, http_request, session)
    elif isinstance(workflow_request, MolecularDynamicsProvisionWorkflow):
        from services.md.native_launch import normalize_md_provision_request
        normalized = await normalize_md_provision_request(workflow_request.request.intent, session)
    else:
        raise ValueError('Expected a closed native workflow provisioning request')
    native_parameters: dict[str, Any] = {'input_bindings': normalized.input_bindings}
    if normalized.model_id == 'molecular_dynamics':
        from paths import get_md_preparation_runtime_lock
        from services.md.chemistry_catalog import (
            effective_preparation_owner,
            md_preparation_needs_container,
            resolve_md_engine_image,
            runtime_image_name_for_config,
        )
        cfg = normalized.effective_params.get('md_config', {})
        owner = effective_preparation_owner(cfg)
        needs_prep = md_preparation_needs_container(cfg)
        native_parameters['md_preparation_owner'] = owner or 'prepared'
        native_parameters['md_preparation_needs_container'] = needs_prep
        if needs_prep:
            native_parameters['md_preparation_runtime_lock'] = str(get_md_preparation_runtime_lock())
        image_name = runtime_image_name_for_config(cfg)
        resolved_engine_image = resolve_md_engine_image(image_name)
        if resolved_engine_image is not None:
            native_parameters['md_gromacs_container'] = str(resolved_engine_image)
    plan = build_selected_execution_plan(
        model_id=normalized.model_id, mode=normalized.mode, entrypoint=normalized.entrypoint,
        requested=normalized.requested_params, effective=normalized.effective_params,
        metadata_settings=normalized.effective_params,
        native_parameters=native_parameters, source_identity=source,
    )
    if await asyncio.to_thread(current_source_identity) != (source.revision, source.tree):
        raise ValueError('Workflow provision source identity changed')
    return plan


def cm_runtime_references(params):
    """Concrete selected CM inventory for preview, discovery and local placement."""
    if not params.get('cm_request_path'):
        return None
    document = _native_plan_metadata_settings('conformational_mapping', params)['cm_request']
    if document.get('backend') != 'confornets':
        return None
    from paths import get_weights_root
    from scripts.lib.portable_inputs import cm_checkpoint_inventory, _contained, _identity
    try:
        return cm_checkpoint_inventory(document, weights_root=get_weights_root())
    except (OSError, ValueError) as installed_error:
        # Old requests can own a retained private snapshot of an uninstalled
        # version. Preserve that exact supported source, never the current
        # default. Retry custody still treats this legacy body as private.
        from paths import get_inputs_dir, get_results_dir, get_data_root
        checkpoint = document['confornets']['checkpoint']
        try:
            source = _contained(Path(params['cm_request_path']).parent / checkpoint['path'],
                [root.resolve() for root in (get_inputs_dir(), get_results_dir(), get_data_root())])
            digest, size = _identity(source)
        except (OSError, ValueError):
            raise installed_error
        if digest != checkpoint['sha256']:
            raise ValueError('Retained CM checkpoint digest mismatch') from installed_error
        return {str(source): dict(sha256=digest, size_bytes=size, format='pt', path=str(source))}


def cm_portable_bindings(params):
    inventory = cm_runtime_references(params)
    if inventory is None:
        return None
    from paths import get_weights_root, get_inputs_dir, get_results_dir, get_data_root, get_work_dir
    from scripts.lib.portable_inputs import bind_cm_checkpoint, SCHEMA
    document = _native_plan_metadata_settings('conformational_mapping', params)['cm_request']
    binding = bind_cm_checkpoint(document, owner=params['cm_request_path'], runtime_references=inventory)
    return dict(schema=SCHEMA, results_root=str(get_results_dir().resolve()),
        roots=[str(root.resolve()) for root in (
        get_weights_root(), get_inputs_dir(), get_results_dir(), get_data_root(), get_work_dir())],
        bindings=[binding])


def compile_workflow_provision_request(request):
    """Compile an unsaved typed request without staging inputs or creating a Job.

    Reuse the ordinary Job normalization and native compiler. The deterministic
    output binding is only a name for captured GeneratedInput bytes; it is never
    created here. Target admission and immutable runtime binding remain with the
    existing provisioning owner. No provider, scheduler or resource probe runs.
    """
    from copy import deepcopy
    from types import SimpleNamespace
    from component_runtime import canonical_bytes, digest
    from model_registry import get_registry
    from paths import get_results_dir
    from services.job_requests import normalize_job_request
    from schemas import JobCreate
    from services import core_protein_scientific_contract as scientific_contract
    from services.msa_policy import apply_msa_policy
    from services.fampnn_policy_admission import compile_declaration

    payload = request.model_dump() if isinstance(request, JobCreate) else request
    typed = JobCreate.model_validate(payload)
    original = deepcopy(typed.params)
    registry = get_registry()
    model = registry.get_model(typed.model_id)
    native_entrypoint = None
    if (typed.model_id == 'template_antibody_denovo'
            and typed.mode in {ANTIBODY_DENOVO_PIPELINE, ANTIBODY_REFINEMENT_PIPELINE}):
        native_entrypoint = MODEL_MODE_WORKFLOW_ENTRYPOINTS.get((typed.model_id, typed.mode))
        if native_entrypoint != MODEL_MODE_WORKFLOW_ENTRYPOINTS.get(('antibody_denovo', typed.mode)):
            raise ValueError('Native model/mode does not match canonical compiler routing')
        model = registry.get_model('antibody_denovo')
    if (typed.model_id, typed.mode) == ('conformational_mapping', 'map'):
        native_entrypoint = MODEL_MODE_WORKFLOW_ENTRYPOINTS.get((typed.model_id, typed.mode))
        model = registry.get_internal_model_definition(typed.model_id)
    if model is None or typed.mode not in {mode.id for mode in model.modes}:
        raise ValueError('Workflow provision requires a supported typed model and mode')
    typed.params = apply_msa_policy(typed.model_id, typed.params)
    typed = normalize_job_request(typed, registry=registry, native_entrypoint=native_entrypoint)
    revision = scientific_contract.admission_revision(typed.model_id, typed.mode, params=typed.params)
    if revision is None and typed.fampnn_analysis_overrides is not None:
        raise ValueError('FA-MPNN analysis overrides require a supported core-protein caller')
    provenance = {}
    declaration = None
    if revision is not None:
        declaration = compile_declaration(
            typed.model_id, typed.mode, typed.params,
            typed.fampnn_analysis_overrides.model_dump()
            if typed.fampnn_analysis_overrides is not None else None,
            parent=None,
        )
    params, provenance = scientific_contract.admitted_payload(typed.params, provenance, revision)
    if declaration is not None:
        provenance['fampnn_analysis_declaration'] = declaration
    # Requested identity is the user's original parameter set, not our normalized
    # copy or an invented saved-Job receipt. Policy remains host-owned transport.
    provenance['core_protein_requested_params'] = original
    params['remote_result_policy'] = typed.execution_policy.remote_result_policy
    request_id = digest(typed.model_dump(mode='json'))
    output = get_results_dir() / '.provision-preview' / request_id
    if typed.model_id == 'bindcraft2' and typed.mode != 'campaign' and params.get('bc2_compilation'):
        from services.bindcraft2_launch import _bc2_prepared_action_output
        _, output = _bc2_prepared_action_output(params, typed.mode)
    snapshot = SimpleNamespace(
        id='provision-' + request_id[:32], model_id=typed.model_id, mode=typed.mode,
        params=params, provenance=provenance, pinned_gpu=typed.pinned_gpu,
        execution_source_revision=None, execution_source_tree=None,
        output_dir=str(output), child_output_dir=None,
    )
    invocation = compile_job_nextflow_invocation(snapshot, params, str(output), _preview_only=True)
    if invocation.requested_json != canonical_bytes(original):
        raise ValueError('Workflow provision changed requested scientific identity')
    return invocation


def _bind_prepared_protenix_plan(invocation, supplied):
    """Resolve the selected MSA role from the verified native task package.

    This is input admission, not search or scientific recompilation. Requested
    and effective settings remain byte-identical; the plan now binds the actual
    prepared task/chain artifacts before local or remote placement admission.
    """
    from dataclasses import replace
    from biomodstack_msa_handoff import digest, hydrate_prepared_protenix_task
    from biomodstack_msa_policy import apply_msa_policy
    from scripts.prepare_protenix_msa import load_native_protenix_input

    plan = invocation.execution_plan
    if plan is None:
        raise ValueError('Prepared Protenix MSA requires its selected execution plan')
    native = invocation.native_parameters
    source = Path(str(supplied['protenix_prepared_msa_dir']))
    output = Path(str(native['out_dir']))
    if (not source.is_absolute() or not output.is_absolute()
            or any(path.is_symlink() for path in (source, *source.parents))
            or not source.resolve().is_relative_to(output.resolve())):
        raise ValueError('Prepared MSA transport unavailable outside compiled job output')
    manifest_path = source / 'msa-inputs.json'
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError('Prepared MSA manifest must be a regular native input')
    raw = manifest_path.read_bytes()
    manifest_sha256 = supplied['protenix_prepared_msa_sha256']
    if digest(raw) != manifest_sha256:
        raise ValueError('Prepared MSA manifest digest mismatch')
    manifest = json.loads(raw)
    system_keys = {'msa_cache_dir', 'msa_local_db', 'protenix_container_path',
        'protenix_model_dir', 'protenix_download_cache_dir',
        'protenix_prepared_msa_dir', 'protenix_prepared_msa_sha256',
        'protenix_gpu_count', 'colabfold_cuda_container_path', 'colabfold_cuda_weights'}
    settings = apply_msa_policy('protenix', {key: value for key, value in native.items()
        if key.startswith(('msa_', 'protenix_', 'colabfold_')) and not key.startswith('colabfold_cuda_') and key not in system_keys})
    if manifest.get('settings') != settings:
        raise ValueError('Prepared MSA manifest scientific settings mismatch')
    tasks = load_native_protenix_input(native)
    prepared = manifest.get('model_input')
    if (not isinstance(prepared, list) or len(prepared) != len(tasks)
            or any({k: v for k, v in a.items() if k != 'sequences'} !=
                   {k: v for k, v in b.items() if k != 'sequences'}
                   for a, b in zip(tasks, prepared))):
        raise ValueError('Prepared MSA native task order/name/seed identity mismatch')
    hydrate_prepared_protenix_task(tasks, source, manifest_sha256)
    metadata = plan.metadata
    services = tuple(row for row in metadata.external_services if row.logical_id == 'protenix:msa')
    roles = tuple(row for row in metadata.artifact_roles if row.role_id == 'protenix:msa_artifacts')
    if len(services) != 1 or len(roles) != 1 or services[0].state == 'disabled':
        raise ValueError('Prepared Protenix MSA has no selected service/artifact role')
    authority = 'biomodstack_msa_handoff.py:hydrate_prepared_protenix_task'
    # Rebinding is idempotent, never a different prepared operation under one
    # invocation. Existing service settings/provider and every other blocker stay.
    identity = 'sha256:' + manifest_sha256
    if services[0].operation_identity not in (None, identity):
        raise ValueError('Prepared MSA plan operation identity changed')
    return replace(plan, metadata=replace(metadata,
        external_services=tuple(replace(row, state='prepared', operation_identity=identity)
            if row.logical_id == 'protenix:msa' else row for row in metadata.external_services),
        artifact_roles=tuple(replace(row, identity_authority=authority,
            format='bms.msa-inputs.v1', cardinality_authority=authority,
            native_declaration='msa-inputs.json@' + identity)
            if row.role_id == 'protenix:msa_artifacts' else row for row in metadata.artifact_roles),
        blockers=tuple(row for row in metadata.blockers if not (
            row.component_or_dependency_id == 'protenix:msa' and row.field == 'external_service_roles'))))


def _bind_prepared_opendde_plan(invocation, supplied):
    """Resolve the selected OpenDDE v2 MSA role from the verified native task package."""
    from dataclasses import replace
    from biomodstack_msa_handoff import digest, hydrate_prepared_protenix_task
    from services.model_msa_handoff import load_opendde_msa_tasks, opendde_msa_settings

    plan = invocation.execution_plan
    if plan is None:
        raise ValueError('Prepared OpenDDE MSA requires its selected execution plan')
    native = invocation.native_parameters
    source = Path(str(supplied['opendde_prepared_msa_dir']))
    output = Path(str(native['out_dir']))
    if (not source.is_absolute() or not output.is_absolute()
            or any(path.is_symlink() for path in (source, *source.parents))
            or not source.resolve().is_relative_to(output.resolve())):
        raise ValueError('Prepared MSA transport unavailable outside compiled job output')
    manifest_path = source / 'msa-inputs.json'
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError('Prepared MSA manifest must be a regular native input')
    raw = manifest_path.read_bytes()
    manifest_sha256 = supplied['opendde_prepared_msa_sha256']
    if digest(raw) != manifest_sha256:
        raise ValueError('Prepared OpenDDE MSA manifest digest mismatch')
    manifest = json.loads(raw)
    settings = opendde_msa_settings(native)
    if manifest.get('settings') != settings:
        raise ValueError('Prepared OpenDDE MSA manifest scientific settings mismatch')
    tasks = load_opendde_msa_tasks(native)
    prepared = manifest.get('model_input')
    if (not isinstance(prepared, list) or len(prepared) != len(tasks)
            or any({k: v for k, v in a.items() if k != 'sequences'} !=
                   {k: v for k, v in b.items() if k != 'sequences'}
                   for a, b in zip(tasks, prepared))):
        raise ValueError('Prepared OpenDDE MSA native task order/name/seed/constraint identity mismatch')
    hydrate_prepared_protenix_task(tasks, source, manifest_sha256)
    metadata = plan.metadata
    svc_id = 'opendde:msa'
    role_id = 'opendde:msa_artifacts'
    services = tuple(row for row in metadata.external_services if row.logical_id == svc_id)
    roles = tuple(row for row in metadata.artifact_roles if row.role_id == role_id)
    if not services or not roles:
        svc_id = 'opendde:generated_msa'
        role_id = 'opendde:generated_msa'
        services = tuple(row for row in metadata.external_services if row.logical_id == svc_id)
        roles = tuple(row for row in metadata.artifact_roles if row.role_id == role_id)
    if len(services) != 1 or len(roles) != 1 or services[0].state == 'disabled':
        raise ValueError('Prepared OpenDDE MSA has no selected service/artifact role')
    authority = 'biomodstack_msa_handoff.py:hydrate_prepared_protenix_task'
    identity = 'sha256:' + manifest_sha256
    if services[0].operation_identity not in (None, identity):
        raise ValueError('Prepared OpenDDE MSA plan operation identity changed')
    from component_runtime import canonical_bytes
    return replace(plan,
        native_parameters_json=canonical_bytes({**native, **supplied}),
        metadata=replace(metadata,
        external_services=tuple(replace(row, state='prepared', operation_identity=identity)
            if row.logical_id == svc_id else row for row in metadata.external_services),
        artifact_roles=tuple(replace(row, identity_authority=authority,
            format='bms.msa-inputs.v1', cardinality_authority=authority,
            native_declaration='msa-inputs.json@' + identity)
            if row.role_id == role_id else row for row in metadata.artifact_roles),
        blockers=tuple(row for row in metadata.blockers if not (
            row.component_or_dependency_id == svc_id and row.field == 'external_service_roles'))))


def _bind_prepared_boltz_plan(invocation, supplied):
    """Discharge only direct Boltz MSA roles against the compiled task roster."""
    from dataclasses import replace
    from biomodstack_msa_handoff import digest
    from biomodstack_boltz_msa import hydrate_prepared_boltz_task
    from services.model_msa_handoff import _boltz_roster, _boltz_task_proteins, boltz_msa_settings

    plan = invocation.execution_plan
    if plan is None:
        raise ValueError('Prepared Boltz MSA requires its selected execution plan')
    native = invocation.native_parameters
    source = Path(str(supplied['boltz_prepared_msa_dir']))
    output = Path(str(native['out_dir']))
    if (not source.is_absolute() or not output.is_absolute()
            or any(path.is_symlink() for path in (source, *source.parents))
            or not source.resolve().is_relative_to(output.resolve())):
        raise ValueError('Prepared MSA transport unavailable outside compiled job output')
    manifest_path = source / 'msa-inputs.json'
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError('Prepared MSA manifest must be a regular native input')
    raw = manifest_path.read_bytes()
    sha256 = supplied['boltz_prepared_msa_sha256']
    if digest(raw) != sha256:
        raise ValueError('Prepared Boltz MSA manifest digest mismatch')
    manifest = json.loads(raw)
    settings = boltz_msa_settings(native)
    if manifest.get('schema') != 'bms.boltz-msa-inputs.v1' or manifest.get('settings') != settings:
        raise ValueError('Prepared Boltz MSA schema/scientific settings mismatch')
    tasks = _boltz_roster(native)
    prepared = manifest.get('tasks')
    if not isinstance(prepared, list) or len(tasks) != len(prepared):
        raise ValueError('Prepared Boltz native task roster mismatch')
    for task_index, (task, sealed) in enumerate(zip(tasks, prepared)):
        if (type(sealed.get('task_index')) is not int or sealed['task_index'] != task_index
                or sealed.get('name') != task['name']
                or sealed.get('native_task') != task):
            raise ValueError('Prepared Boltz native task order/identity mismatch')
        proteins = _boltz_task_proteins(task, native)
        chains = sealed.get('chains')
        if not isinstance(chains, list) or len(chains) != len(proteins):
            raise ValueError('Prepared Boltz native chain roster mismatch')
        for index, (protein, chain) in enumerate(zip(proteins, chains)):
            expected = {k: v for k, v in protein.items() if k != 'msa'}
            expected.update(chain_index=index, logical_id=f'{task_index}:{index}')
            if (type(chain.get('chain_index')) is not int
                    or {k: v for k, v in chain.items() if k != 'alignment'} != expected
                    or (chain['alignment'].get('mode') == 'empty') != (protein.get('msa') == 'empty')):
                raise ValueError('Prepared Boltz native chain identity/no-MSA mismatch')
            if protein.get('msa') not in (None, 'empty'):
                base = Path(task['source_path']).parent if task.get('source_path') else Path.cwd()
                protein['msa'] = str(base / protein['msa'])
        hydrate_prepared_boltz_task({'sequences': [{'protein': p} for p in proteins]},
            source, sha256, task_name=task['name'])
    metadata = plan.metadata
    services = tuple(row for row in metadata.external_services if row.logical_id == 'boltz2:msa')
    roles = tuple(row for row in metadata.artifact_roles if row.role_id == 'boltz2:msa_artifacts')
    if len(services) != 1 or len(roles) != 1 or services[0].state == 'disabled':
        raise ValueError('Prepared Boltz MSA has no selected service/artifact role')
    identity = 'sha256:' + sha256
    if services[0].operation_identity not in (None, identity):
        raise ValueError('Prepared MSA plan operation identity changed')
    authority = 'biomodstack_boltz_msa.py:hydrate_prepared_boltz_task'
    return replace(plan, metadata=replace(metadata,
        external_services=tuple(replace(row, state='prepared', operation_identity=identity)
            if row.logical_id == 'boltz2:msa' else row for row in metadata.external_services),
        artifact_roles=tuple(replace(row, identity_authority=authority,
            format='bms.boltz-msa-inputs.v1', cardinality_authority=authority,
            native_declaration='msa-inputs.json@' + identity)
            if row.role_id == 'boltz2:msa_artifacts' else row for row in metadata.artifact_roles),
        blockers=tuple(row for row in metadata.blockers if not (
            row.component_or_dependency_id in {'boltz2:msa', 'GenerateLocalMSA'}
            and row.field == 'external_service_roles'))))


def _bind_protenix_msa_transport(invocation, params):
    """Bind prepared MSA artifacts to the once-compiled native roster.

    The legacy function name remains for in-process callers. Boltz and Fold-CP
    use the same transport-only handoff; scientific inputs are never recompiled.
    """
    from dataclasses import replace
    from component_runtime import canonical_bytes
    if invocation.model_id == 'boltz_cp_experimental':
        if not params.get('boltz_prepared_msa_sha256'):
            return invocation
        keys = ('bcp_input_path', 'boltz_prepared_msa_sha256')
    elif invocation.model_id == 'boltz2':
        keys = ('boltz_prepared_msa_dir', 'boltz_prepared_msa_sha256')
    elif invocation.model_id == 'opendde' or (
        invocation.model_id == 'protein_modification_experimental' and params.get('opendde_prepared_msa_dir')
    ):
        keys = ('opendde_prepared_msa_dir', 'opendde_prepared_msa_sha256')
    else:
        keys = ('protenix_prepared_msa_dir', 'protenix_prepared_msa_sha256')
    supplied = {key: params[key] for key in keys if params.get(key)}
    if not supplied:
        return invocation
    if set(supplied) != set(keys):
        raise ValueError('Prepared Protenix MSA requires both directory and digest')
    command = list(invocation.command)
    native = invocation.native_parameters
    for key, value in supplied.items():
        flag = '--' + key
        if flag in command:
            index = command.index(flag) + 1
            if index == len(command):
                raise ValueError('Prepared MSA binding has no native argument value')
            if key == 'bcp_input_path':
                # A sealed prepared package retains the originals and names;
                # native hydration verifies each original/config/alignment digest.
                command[index] = str(value)
            elif command[index] != str(value):
                raise ValueError('Prepared Protenix MSA binding changed within invocation')
        else:
            command.extend([flag, str(value)])
        native[key] = value
    from services.model_msa_handoff import bind_prepared_fold_cp_plan
    plan = (bind_prepared_fold_cp_plan(invocation, supplied)
            if invocation.model_id == 'boltz_cp_experimental' else
            _bind_prepared_protenix_plan(invocation, supplied)
            if invocation.model_id == 'protenix' else
            _bind_prepared_opendde_plan(invocation, supplied)
            if (invocation.model_id == 'opendde' or (invocation.model_id == 'protein_modification_experimental' and 'opendde_prepared_msa_dir' in supplied)) else
            _bind_prepared_boltz_plan(invocation, supplied)
            if invocation.model_id == 'boltz2' else invocation.execution_plan)
    return replace(invocation, command=tuple(command), native_parameters_json=canonical_bytes(native),
                   execution_plan=plan)


def build_nextflow_command(
    model_id: str,
    mode: str,
    params: Dict[str, Any],
    output_dir: str,
    job_id: Optional[str] = None,
    *,
    requested_params: Optional[Dict[str, Any]] = None,
    compiled_parameters: Optional[Dict[str, Any]] = None,
    materialize_inputs: bool = True,
    native_invocations=None,
) -> list:
    """Compatibility argv projection of the shared scientific compilation."""
    invocation = compile_nextflow_invocation(model_id, mode, params, output_dir,
        job_id=job_id, requested_params=requested_params)
    if native_invocations is not None:
        native_invocations[:] = [invocation]
    if materialize_inputs:
        invocation.materialize_inputs(Path(output_dir))
    if compiled_parameters is not None:
        compiled_parameters.clear()
        compiled_parameters.update(invocation.native_parameters)
    return list(invocation.command)


from dataclasses import dataclass


@dataclass(frozen=True)
class NativeCompilerExecutionContext:
    """Launch-owned physical reservation and already qualified ANARCII runtime."""
    gpu_id: int | None
    gpu_ids: tuple[int, ...]
    anarcii_execution_mode: str
    anarcii_gpu_id: int | None = None

    def __post_init__(self):
        if any(type(gpu) is not int or gpu < 0 for gpu in self.gpu_ids):
            raise ValueError('native execution requires physical GPU identities')
        if self.gpu_id is not None and self.gpu_id not in self.gpu_ids:
            raise ValueError('native execution GPU is outside reservation')
        if self.anarcii_execution_mode not in {'cpu', 'gpu'}:
            raise ValueError('native execution requires resolved ANARCII runtime from launch owner')
        if self.anarcii_execution_mode == 'gpu' and self.anarcii_gpu_id not in self.gpu_ids:
            raise ValueError('ANARCII GPU is outside native reservation')
        if self.anarcii_execution_mode == 'cpu' and self.anarcii_gpu_id is not None:
            raise ValueError('CPU ANARCII runtime cannot reserve a GPU')


def _component_native_settings(invocation, requested, prior_provenance=None):
    from copy import deepcopy
    from types import SimpleNamespace
    from services import core_protein_scientific_contract as science
    from services.storage_blobs import compact_large_value, hydrate_if_blob_ref
    params = json.loads(invocation.effective_json)
    provenance = dict(prior_provenance or {})
    for key in (science.REVISION_KEY, 'fampnn_analysis_declaration'):
        provenance.pop(key, None)
    sel_manifest = provenance.get('selection_manifest')
    if isinstance(sel_manifest, dict) and 'designs' in sel_manifest:
        compact_sel = {k: v for k, v in sel_manifest.items() if k != 'designs'}
        if isinstance(sel_manifest.get('designs'), list):
            compact_sel['design_count'] = len(sel_manifest['designs'])
        provenance['selection_manifest'] = compact_sel
    hydrated_requested = hydrate_if_blob_ref(requested)
    provenance['core_protein_requested_params'] = compact_large_value(
        deepcopy(hydrated_requested), threshold_bytes=8192
    )
    revision = params.pop(science.REVISION_KEY, None)
    declaration = params.pop('fampnn_analysis_declaration', None)
    if revision is not None:
        provenance[science.REVISION_KEY] = revision
        science.revision_for_job(SimpleNamespace(provenance=provenance))
        if declaration is not None:
            provenance['fampnn_analysis_declaration'] = declaration
    return params, provenance


def component_native_parent_snapshot(invocation, request, context):
    """Pure projection of an admitted child for the existing runtime journal.

    No ancestor provenance is copied: only the child's actual scientific
    admission marker/declaration, effective settings and requested identity.
    """
    if (invocation.model_id, invocation.mode) != (request.payload['model_id'], request.payload['mode']):
        raise ValueError('native parent snapshot invocation identity conflicts')
    output = Path(context['artifact_root']).resolve() / 'components' / request.component_id.replace(':', '-')
    if invocation.native_parameters.get('out_dir') != str(output):
        raise ValueError('native parent snapshot output identity conflicts')
    params, provenance = _component_native_settings(invocation, request.payload['params'])
    return dict(id=request.component_id, model_id=invocation.model_id, mode=invocation.mode,
        params=params, provenance=provenance, output_dir=str(output),
        execution_target_id=context['parent'].get('execution_target_id'),
        execution_policy=context['parent'].get('execution_policy', {'remote_result_policy': 'manual'}),
        parent_job_id=request.parent_job_id, child_stage=request.stage)


def component_checkpoint_parent_snapshot(invocation, context):
    """Native current-generation view, stored opaquely by the shared runtime."""
    params, provenance = _component_native_settings(invocation,
        json.loads(invocation.requested_json), context['parent'].get('provenance'))
    return dict(context['parent'], model_id=invocation.model_id, mode=invocation.mode,
                params=params, output_dir=invocation.native_parameters['out_dir'], provenance=provenance)


def _materialize_component_frustratometer_inputs(
    mode: str,
    params: Dict[str, Any],
    prep_dir: Path,
    *,
    allowed_roots: tuple[Path, ...],
) -> dict[str, str]:
    import hashlib
    from scripts.lib.portable_inputs import _contained
    from services.frustratometer.jobs import (
        ALLOWED_STRUCTURE_EXTENSIONS,
        INPUT_FIELD,
        REQUEST_FIELD,
        _SAFE_NAME_RE,
        prepare_for_job,
        science_params,
    )
    from services.ligandmpnn_interface_publication import regular_bytes

    if prep_dir.is_symlink() or prep_dir.parent.is_symlink():
        raise ValueError('PyTorch Frustratometer prepared directory must not be a symlink')
    prep_params = params
    req_file = prep_dir / 'request.json'
    if (
        not params.get(REQUEST_FIELD)
        and not params.get(INPUT_FIELD)
        and prep_dir.is_dir()
        and not req_file.is_symlink()
        and req_file.is_file()
    ):
        roots = [Path(root).resolve() for root in allowed_roots]
        science = science_params(mode, params)
        source = _contained(Path(science['target_pdb']), roots)
        source_sha = hashlib.sha256(regular_bytes(source)).hexdigest()
        ext = source.suffix.lower()
        if ext not in ALLOWED_STRUCTURE_EXTENSIONS:
            raise ValueError('PyTorch Frustratometer requires a PDB or mmCIF structure')
        stem = _SAFE_NAME_RE.sub('_', source.stem).strip('._') or 'source'
        owned = prep_dir / f'{stem}{ext}'
        if owned.is_symlink() or not owned.is_file():
            raise ValueError('Existing PyTorch Frustratometer prepared source is missing or unsafe')
        prep_resolved = prep_dir.resolve()
        if owned.resolve().parent != prep_resolved or req_file.resolve().parent != prep_resolved:
            raise ValueError('Existing PyTorch Frustratometer prepared inputs escape component directory')
        if hashlib.sha256(regular_bytes(owned)).hexdigest() != source_sha:
            raise ValueError('PyTorch Frustratometer source bytes changed since preparation')
        prep_params = {
            **params,
            REQUEST_FIELD: str(req_file.resolve()),
            INPUT_FIELD: str(owned.resolve()),
        }
    return prepare_for_job(
        mode,
        prep_params,
        prep_dir,
        allowed_roots=allowed_roots,
        retain_prepared=True,
    )


def compile_component_nextflow_invocation(request, context: dict):
    """Admit a native child of the selected plan through the ordinary compiler.

    Context is the launch owner's attempt snapshot, never a browser request.
    The pump retains materialization, process and resource lifecycle ownership.
    """
    from copy import deepcopy
    from dataclasses import replace
    from types import SimpleNamespace
    from component_runtime import ComponentRequest, SourceIdentity, canonical_bytes
    from services import core_protein_scientific_contract as science
    from services.fampnn_policy_admission import compile_declaration

    if not isinstance(request, ComponentRequest):
        raise ValueError('native component requires a typed request')
    payload = request.payload
    model_id, mode = payload['model_id'], payload['mode']
    if payload.get('child_stage') != request.stage:
        raise ValueError('native component stage conflicts with request lineage')
    parent = SimpleNamespace(**deepcopy(context['parent']))
    if parent.id != request.parent_job_id:
        raise ValueError('native component requires its trusted parent snapshot')
    source = SourceIdentity(**context['source_identity'])
    root_plan = context['execution_plan']
    if (root_plan['source_identity'] != context['source_identity'] or
            root_plan['plan_sha256'] != context['plan_sha256']):
        raise ValueError('native component source/plan binding conflicts')
    templates = root_plan['metadata']['dynamic_templates']
    if not any(isinstance(row.get('expansion_json'), dict) and
               (row['expansion_json'].get('child_model'),
                row['expansion_json'].get('child_mode'),
                row['expansion_json'].get('child_stage')) == (model_id, mode, request.stage)
               for row in templates):
        raise ValueError('native child model/mode/stage is not bound by selected root expansion')

    artifact_root = Path(context['artifact_root']).resolve()
    output_dir = artifact_root / 'components' / request.component_id.replace(':', '-')
    if not output_dir.resolve().is_relative_to(artifact_root):
        raise ValueError('native child output escapes attempt artifacts')
    if context.get('child_output_dir') and Path(context['child_output_dir']).resolve() != output_dir.resolve():
        raise ValueError('native child output does not match stable component identity')
    if context.get('child_id', request.component_id) != request.component_id:
        raise ValueError('native component identity conflicts')
    requested = deepcopy(payload['params'])
    if model_id == 'boltzgen_child':
        # Parent science is immutable; only native roster cardinality is partitioned.
        # Keep original request identity distinct from the inherited effective view.
        inherited = {key: deepcopy(value) for key, value in parent.params.items()
                     if key.startswith('boltzgen_') and key not in
                     {'boltzgen_num_designs', 'boltzgen_yaml_config', 'boltzgen_extra_params',
                      'boltzgen_child_settings_json'}}
        for key, value in inherited.items():
            if key in requested and requested[key] != value:
                raise ValueError('BoltzGen child setting conflicts with parent: ' + key)
        from scripts.lib.boltzgen_inputs import input_identity, identity_digest
        if not requested.get('boltzgen_prepared_identity') or input_identity(
                requested['boltzgen_yaml_config']) != requested['boltzgen_prepared_identity']:
            raise ValueError('BoltzGen prepared input identity changed')
        if identity_digest(requested['boltzgen_prepared_identity']) != requested.get('boltzgen_prepared_sha256'):
            raise ValueError('BoltzGen prepared identity digest conflicts')
        total = parent.params.get('boltzgen_num_designs', 10)
        per_child = parent.params.get('boltzgen_designs_per_job', 100)
        index = requested.get('job_index')
        count = (total + per_child - 1) // per_child
        if (type(index) is not int or not 0 <= index < count or request.child_key != str(index) or
                requested.get('total_jobs') != count or
                requested.get('boltzgen_num_designs') != min(per_child, total - index * per_child) or
                requested.get('num_designs') != requested.get('boltzgen_num_designs')):
            raise ValueError('BoltzGen child roster conflicts with parent partition')
        payload = deepcopy(payload)
        payload['params'] = {**inherited, **requested}
    from schemas import JobCreate
    from services.job_requests import normalize_job_request
    normalized = normalize_job_request(JobCreate.model_validate(payload),
        native_entrypoint=MODEL_MODE_WORKFLOW_ENTRYPOINTS.get((model_id, mode)))
    revision = science.admission_revision(model_id, mode, parent=parent, scientific_child=True)
    declaration = (compile_declaration(model_id, mode, normalized.params,
        normalized.fampnn_analysis_overrides.model_dump() if normalized.fampnn_analysis_overrides else None,
        parent=parent) if revision is not None else None)
    if model_id == 'fampnn_child' and declaration and 'materialization' in declaration:
        settings = declaration['materialization']['settings']
        for key, value in settings.items():
            if key in normalized.params and normalized.params[key] != value:
                raise ValueError(f'child {key} conflicts with parent declaration')
        normalized.params.update(settings)
        normalized.params['fampnn_constraint_mode'] = 'antibody'
    params, provenance = science.admitted_payload(normalized.params, {}, revision)
    if declaration is not None:
        provenance['fampnn_analysis_declaration'] = declaration
    params = science.workflow_params(SimpleNamespace(model_id=model_id, provenance=provenance), params)

    if (model_id, mode) == ('molecular_dynamics', 'replica'):
        # Retain production bytes outside Nextflow task staging, including a
        # nonzero checkpoint exit for which publishDir never runs.
        params['md_resume_output_dir'] = str(output_dir / 'native')
        continuation = context.get('md_resume', {}).get(request.component_id)
        if continuation:
            params.update({key: value for key, value in continuation.items() if key.startswith('md_resume_')})

    if (model_id, mode) == ('molecular_dynamics', 'analyze'):
        from services.md.results import expected_analysis_implementation_sha256
        params.setdefault(
            'md_analysis_implementation_sha256',
            os.environ.get('BMS_MD_ANALYSIS_IMPLEMENTATION_SHA256') or expected_analysis_implementation_sha256(),
        )

    if (model_id, mode) == ('pytorch_frustratometer', 'analyze'):
        from paths import get_inputs_dir, get_results_dir
        prep_dir = output_dir / 'inputs' / 'frustratometer-analysis'
        params.update(_materialize_component_frustratometer_inputs(
            mode,
            params,
            prep_dir,
            allowed_roots=(get_data_root(), get_inputs_dir(), get_results_dir(), artifact_root),
        ))

    resources = context['resources']
    # MD analysis is natively CPU-only even when its root reserves a GPU.
    cpu_only = (model_id, mode) == ('molecular_dynamics', 'analyze')
    assigned = resources.get('gpu_id')
    permitted = resources.get('gpu_ids') or ([] if assigned is None else [assigned])
    pinned = payload.get('pinned_gpu')
    if pinned is not None and (cpu_only or pinned not in permitted):
        raise ValueError('native child GPU is outside the parent reservation')
    requested_gpus = _parse_boltz_cp_gpu_ids(params.get('pinned_gpus'))
    if any(gpu not in permitted for gpu in requested_gpus) or (cpu_only and requested_gpus):
        raise ValueError('native child GPU set is outside the parent reservation')
    if params.get('gpu_id') is not None and params['gpu_id'] not in permitted:
        raise ValueError('native child GPU is outside the parent reservation')
    if not cpu_only and assigned is not None:
        gpu_id = pinned if pinned is not None else assigned
        if params.get('gpu_id') not in (None, gpu_id):
            raise ValueError('native child GPU conflicts with scheduler assignment')
        params['gpu_id'] = gpu_id
    native_runtime = context.get('native_runtime', parent.params)
    execution_context = NativeCompilerExecutionContext(
        gpu_id=None if cpu_only else params.get('gpu_id'),
        gpu_ids=tuple(permitted),
        anarcii_execution_mode=native_runtime.get('anarcii_execution_mode'),
        anarcii_gpu_id=native_runtime.get('anarcii_gpu_id'))
    invocation = compile_nextflow_invocation(model_id, mode, params, str(output_dir),
        job_id=request.component_id, requested_params=requested, source_identity=source,
        requested_identity_json=canonical_bytes(requested), execution_context=execution_context)

    if invocation.execution_plan is None:
        raise ValueError('native component compiler did not produce a selected plan')
    metadata = invocation.execution_plan.metadata
    if not metadata.dependency_closure_complete:
        raise ValueError('native child dependency closure is unresolved: ' + '; '.join(
            row.reason for row in metadata.blockers if row.field == 'dependency_closure'))
    provisioned = {row['logical_id']: row for row in root_plan['metadata']['dependencies']}
    for dependency in metadata.dependencies:
        # Helpers are members of the same approved complete BMS source release,
        # not individually acquired runtime assets (model_registry.py).
        if dependency.kind == 'support_tool' and 'bms-source' in provisioned:
            continue
        bound = provisioned.get(dependency.logical_id)
        if bound is None or (bound['kind'], bound['relative_path']) != (dependency.kind, dependency.relative_path):
            raise ValueError('native child dependency not provisioned by root plan: ' + dependency.logical_id)
    if context.get('child_working_directory'):
        command = list(invocation.command)
        command[command.index('-w') + 1] = str(Path(context['child_working_directory']) / 'work')
        invocation = replace(invocation, command=tuple(command))
    return invocation


def compile_component_retry_invocation(context, *, component_id, operation_id,
                                       generation, output_dir, working_directory,
                                       spawn_receipt):
    """Compile the native exact-set MD collector edge, never rerun preparation.

    The shared control caller obtains spawn_receipt and replacement from the
    native prepare_replica_retry adapter. Runtime owns replacement admission,
    quiescence, lease renewal and immutable input materialization.
    """
    from copy import deepcopy
    from dataclasses import replace
    from component_runtime import GeneratedInput, SourceIdentity, canonical_bytes, digest

    parent = deepcopy(context['parent'])
    if (parent.get('model_id'), parent.get('mode')) != ('molecular_dynamics', 'simulate'):
        raise ValueError('Component retry requires the supported MD orchestrator parent')
    if parent.get('id') != context['root_job_id'] or not component_id or not operation_id:
        raise ValueError('Component retry requires explicit root/component/operation identity')
    if type(generation) is not int or generation < 1:
        raise ValueError('Component retry requires a positive continuation generation')
    plan = context['execution_plan']
    if (plan['source_identity'] != context['source_identity'] or
            plan['plan_sha256'] != context['plan_sha256']):
        raise ValueError('Component retry source/plan binding conflicts')
    root = Path(context['artifact_root']).resolve()
    output = Path(output_dir)
    work = Path(working_directory)
    if (not output.is_absolute() or output.resolve() == root or
            not output.resolve().is_relative_to(root) or not work.is_absolute() or
            any(path.is_symlink() for path in (output, *output.parents, work, *work.parents))):
        raise ValueError('Component retry requires fresh contained output and owned absolute work paths')
    receipt = deepcopy(spawn_receipt)
    if (not isinstance(receipt, dict) or receipt.get('schema') not in {'bms.md.replica-spawn.v1', 'bms.md.analysis-spawn.v1'}
            or receipt.get('parent_job_id') != context['root_job_id']):
        raise ValueError('Component retry requires the native parent-bound replica spawn receipt')
    # Native adapter owns seed/roster validation; bind its complete bytes to this
    # operation instead of reconstructing a second scientific request here.
    edge_id = digest(dict(component_id=component_id, operation_id=operation_id,
                          generation=generation, receipt=receipt))
    prefix = output.resolve().relative_to(root)
    receipt_relative = prefix / 'inputs' / ('md_retry_spawn_' + edge_id + '.json')
    params = deepcopy(context.get('native_runtime', {}))
    params.update(deepcopy(parent['params']))
    for key in ('out_dir', 'job_id', 'resume_job_id', 'resume_source_dir',
                'resume_requested_stage', 'resume_work_dir'):
        params.pop(key, None)
    params.pop('md_retry_spawn_receipt', None)
    params.pop('md_analysis_retry_spawn_receipt', None)
    receipt_key = ('md_analysis_retry_spawn_receipt' if receipt['schema'] == 'bms.md.analysis-spawn.v1'
                   else 'md_retry_spawn_receipt')
    params[receipt_key] = str(root / receipt_relative)
    # Preserve bound metadata when the compiler relocates generated config inputs.
    params['md_config'] = _native_plan_metadata_settings('molecular_dynamics', params)['md_config']
    params['work_dir'] = str(work / 'work')
    from services.storage_blobs import hydrate_if_blob_ref
    requested = deepcopy(hydrate_if_blob_ref(parent.get('provenance', {}).get(
        'core_protein_requested_params', parent['params'])))
    resources = context['resources']
    gpu_id = resources.get('gpu_id')
    gpu_ids = resources.get('gpu_ids') or ([] if gpu_id is None else [gpu_id])
    native_runtime = context.get('native_runtime', parent['params'])
    execution_context = NativeCompilerExecutionContext(gpu_id=gpu_id,
        gpu_ids=tuple(gpu_ids),
        anarcii_execution_mode=native_runtime.get('anarcii_execution_mode'),
        anarcii_gpu_id=native_runtime.get('anarcii_gpu_id'))
    invocation = compile_nextflow_invocation('molecular_dynamics', 'simulate', params,
        str(output), job_id=context['root_job_id'], requested_params=requested,
        requested_identity_json=canonical_bytes(requested),
        source_identity=SourceIdentity(**context['source_identity']),
        execution_context=execution_context)
    generated = tuple(GeneratedInput((prefix / item.relative_path).as_posix(), item.payload)
                      for item in invocation.generated_inputs)
    return replace(invocation, generated_inputs=(
        GeneratedInput(receipt_relative.as_posix(), canonical_bytes(receipt)), *generated))


def compile_component_checkpoint_continuation(context, checkpoint, decision):
    """Compile a selected native review edge without mutating retained authority."""
    from copy import deepcopy
    from dataclasses import replace
    from types import SimpleNamespace
    from component_runtime import GeneratedInput, ResultReference, SourceIdentity, canonical_bytes
    from services.binder_continuation import _native_gate_resume_params

    if set(decision) != {"selected_artifacts"}:
        raise ValueError("Checkpoint decision requires only explicit selected_artifacts; scientific overrides use native admission")
    selected = decision["selected_artifacts"]
    if (not isinstance(selected, list) or not selected or any(not isinstance(item, str) for item in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError("Explicit nonempty unique review selection required")
    body = checkpoint["checkpoint"]
    if any(body.get(k) != context.get(k) for k in ("attempt_id", "target_id", "lease_id")):
        raise ValueError("Checkpoint continuation attempt authority conflicts")
    root = Path(context["artifact_root"])
    refs = {r["relative_path"]: ResultReference(**r) for r in body["artifacts"]}
    controls = [r for r in refs.values() if r.schema == "bms.stage-review.control.v1"]
    if len(controls) != 1:
        raise ValueError("Native gate control artifact required")
    control = json.loads(controls[0].resolve(root).read_text())
    stage = control["stage"]
    if stage not in {"post_rfantibody", "post_fampnn", "post_caliby", "post_structure_validation",
                     "post_boltzgen", "post_ppiflow_generator"}:
        raise ValueError("This native gate has no supported checkpoint continuation policy")
    selection_id = hashlib.sha256(canonical_bytes(dict(checkpoint=checkpoint["checkpoint_sha256"], decision=decision))).hexdigest()
    directory = Path(".bms-review") / "selections" / selection_id
    inputs = []
    names = set()
    for relative in selected:
        reference = refs.get(relative)
        if (reference is None or reference.schema not in {"bms.stage-review.candidate.v1", "bms.stage-review.raw.v1", "bms.stage-review.filtered.v1"}
                or Path(relative).suffix.lower() not in {".pdb", ".cif"}):
            raise ValueError("Selection contains a foreign or nonstructure review artifact")
        name = Path(relative).name
        if name in names:
            raise ValueError("Selected native candidate filenames collide")
        names.add(name)
        inputs.append(GeneratedInput((directory / name).as_posix(), reference.resolve(root).read_bytes()))
    parent = deepcopy(context["parent"])
    if control.get('generation') and not control.get('continuation'):
        raise ValueError('Retained generation is missing its native continuation authority')
    if control.get('continuation'):
        previous = control['continuation']
        if not all(key in previous for key in ('model_id', 'mode', 'native_parameters')):
            raise ValueError('Retained continuation requires native model/mode identity in the runtime edge')
        parent.update(model_id=previous['model_id'], mode=previous['mode'], params=previous['native_parameters'])
    params = deepcopy(parent["params"])
    # The compiler binds out_dir from the generation's own directory. A saved parent out_dir would be passed
    # through a second time, win on the command line and send the continuation into the original results,
    # where the previous generation's projection already exists.
    params.pop("out_dir", None)
    job = SimpleNamespace(**{**parent, "params": params, "awaiting_input": True,
        "awaiting_stage": stage, "awaiting_payload": {"candidate_dir": str(root / directory)},
        "output_dir": str(root)})
    if stage in {'post_boltzgen', 'post_ppiflow_generator'}:
        from services.binder_continuation import _native_checkpoint_domain_follow_on
        request, manifest_path, manifest = _native_checkpoint_domain_follow_on(
            parent, stage, root / directory, [refs[relative] for relative in selected])
        inputs.append(GeneratedInput(manifest_path.relative_to(root).as_posix(), canonical_bytes(manifest)))
        invocation = compile_nextflow_invocation(request.model_id, request.mode, request.params, str(root / directory / 'continuation'),
            job_id=context['root_job_id'], requested_params=request.params,
            source_identity=SourceIdentity(**context['source_identity']))
        # Native generated files belong to this immutable edge, never the original inputs.
        prefix = directory / 'continuation'
        generated = tuple(GeneratedInput((prefix / item.relative_path).as_posix(), item.payload)
                          for item in invocation.generated_inputs)
        return replace(invocation, generated_inputs=tuple(inputs) + generated)
    overrides, hint = _native_gate_resume_params(job, {})
    params.update(overrides)
    params.update(resume_job_id=context["root_job_id"], resume_source_dir=str(root),
                  resume_requested_stage=hint, resume_work_dir=parent["params"].get("work_dir", "work"))
    prefix = directory / 'continuation'
    invocation = compile_nextflow_invocation(parent["model_id"], parent["mode"], params, str(root / prefix),
        job_id=context["root_job_id"], requested_params=parent["params"],
        source_identity=SourceIdentity(**context["source_identity"]))
    generated = tuple(GeneratedInput((prefix / item.relative_path).as_posix(), item.payload)
                      for item in invocation.generated_inputs)
    return replace(invocation, generated_inputs=tuple(inputs) + generated)



def _compile_conformational_mapping_invocation(
    *,
    model_id: str,
    mode: str,
    params: Dict[str, Any],
    output_dir: str,
    job_id: Optional[str],
    native_parameters: Dict[str, Any],
    plan_input,
    finish_command,
    _preview_only: bool,
):
    """Compile Nextflow invocation for Conformational Mapping jobs."""
    if str(mode or "").strip() != "map":
        raise ValueError("conformational_mapping supports only mode=map")
    from services.conformational_mapping.request_builder import canonical_msa_params
    cm_request = _native_plan_metadata_settings(model_id, params).get('cm_request')
    if not cm_request:
        raise ValueError("cm_request_path is required")
    msa_params = canonical_msa_params(cm_request)
    unknown = sorted(set(params) - {
        "cm_request_path", "gpu_id", "gpu_ids", "protenix_gpu_count",
        "resume_work_dir", "run_frustratometer",
        "pytorch_frustratometer_container_path",
        "bioemu2_container_path", "bioemu2_weights",
        "runtime_backend",
        "use_colabfold_cuda", "colabfold_cuda_container_path", "colabfold_cuda_weights",
        "use_colabfold_cuda_protenix", "use_colabfold_cuda_boltz2",
        "use_colabfold_cuda_opendde", "use_colabfold_cuda_esmfold2",
        "use_colabfold_cuda_bioemu2", "use_colabfold_cuda_rfd4_proteina",
        *msa_params,
    })
    if unknown:
        raise ValueError(
            "canonical conformational-mapping launch parameters fail closed: "
            + ", ".join(unknown)
        )
    for key, value in msa_params.items():
        if key in params and params[key] != value:
            raise ValueError("CM hosted MSA launch conflicts with immutable feature_policy: " + key)
    params.update(msa_params)
    native_parameters.update(msa_params)
    request_path = str(params.get("cm_request_path") or "").strip()
    if not request_path:
        raise ValueError("cm_request_path is required")
    canonical_work_dir = Path(get_work_dir()).resolve()
    resume_work_dir = params.get("resume_work_dir")
    if resume_work_dir not in (None, ""):
        requested_resume_work_dir = Path(str(resume_work_dir)).expanduser().resolve()
        if requested_resume_work_dir != canonical_work_dir:
            raise ValueError(
                "conformational_mapping resume_work_dir must equal the authoritative work directory"
            )
    gpu_id = params.get("gpu_id")
    if _preview_only and gpu_id is None:
        normalized_gpu_id = None
    elif isinstance(gpu_id, int) and not isinstance(gpu_id, bool):
        normalized_gpu_id = gpu_id
    elif isinstance(gpu_id, str) and gpu_id.isascii() and gpu_id.isdecimal():
        normalized_gpu_id = int(gpu_id)
    else:
        raise ValueError("conformational_mapping gpu_id must be a non-negative integer")
    if normalized_gpu_id is not None and normalized_gpu_id < 0:
        raise ValueError("conformational_mapping gpu_id must be a non-negative integer")
    workflow_entrypoint = resolve_nextflow_entrypoint(
        effective_profile="conformational_mapping",
        model_id="conformational_mapping",
        mode="map",
        params=params,
    )
    command = [
        resolve_nextflow_executable(),
        "run",
        workflow_entrypoint,
        "-profile",
        "conformational_mapping,workstation_ryzen7960x",
        "-w",
        str(canonical_work_dir),
    ]
    if resume_work_dir not in (None, ""):
        command.append("-resume")
    command.extend([
        "--out_dir",
        str(output_dir),
    ])
    if job_id:
        command.extend(["--job_id", str(job_id)])
    command.extend(["--cm_request_path", request_path])
    for key, value in msa_params.items():
        command.extend(['--' + key, str(value).lower() if isinstance(value, bool) else str(value)])
    native_parameters.update(out_dir=str(output_dir), cm_request_path=request_path)
    req_disabled = cm_request.get('frustratometer_requiredness') == 'disabled'
    if 'run_frustratometer' in params:
        run_fm = bool(params.get('run_frustratometer'))
        if req_disabled and run_fm:
            raise ValueError('run_frustratometer=True conflicts with frustratometer_requiredness=disabled')
        command.extend(['--run_frustratometer', str(run_fm).lower()])
        native_parameters['run_frustratometer'] = run_fm
    elif req_disabled:
        run_fm = False
        command.extend(['--run_frustratometer', 'false'])
        native_parameters['run_frustratometer'] = False
    else:
        run_fm = True
    if run_fm:
        fm_sif = str(params.get('pytorch_frustratometer_container_path') or os.environ.get('BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF', '')).strip()
        if fm_sif:
            command.extend(['--pytorch_frustratometer_container_path', fm_sif])
            native_parameters['pytorch_frustratometer_container_path'] = fm_sif
    if not _preview_only:
        command.extend(["--gpu_id", str(normalized_gpu_id)])
        native_parameters.update(gpu_id=normalized_gpu_id)
    from services.colabfold_cuda_policy import COLABFOLD_CUDA_MODEL_FLAG_KEYS, is_colabfold_cuda_enabled_for
    _cm_backend_name = str(cm_request.get('backend') or '').strip().lower()
    _cm_cf_model = (
        'bioemu2' if 'bioemu' in _cm_backend_name else (
            'opendde' if 'opendde' in _cm_backend_name else (
                'protenix' if 'protenix' in _cm_backend_name else None
            )
        )
    )
    _cm_use_cf = bool(_cm_cf_model and is_colabfold_cuda_enabled_for(_cm_cf_model, params))
    for _cf_flag_key in COLABFOLD_CUDA_MODEL_FLAG_KEYS.values():
        if _cf_flag_key in params and params[_cf_flag_key] is not None:
            _raw_cf_val = params[_cf_flag_key]
            _bool_cf_val = (
                _raw_cf_val
                if isinstance(_raw_cf_val, bool)
                else str(_raw_cf_val).strip().lower() in ('1', 'true', 'yes', 'on')
            )
            native_parameters[_cf_flag_key] = _bool_cf_val
            command.extend([f'--{_cf_flag_key}', 'true' if _bool_cf_val else 'false'])
    if _cm_use_cf:
        native_parameters['use_colabfold_cuda'] = True
        command.extend(['--use_colabfold_cuda', 'true'])
        _cf_sif = str(params.get('colabfold_cuda_container_path') or os.environ.get('BMS_COLABFOLD_CUDA_CONTAINER_PATH', '')).strip()
        if _cf_sif:
            native_parameters['colabfold_cuda_container_path'] = _cf_sif
            command.extend(['--colabfold_cuda_container_path', _cf_sif])
        _cf_weights = str(params.get('colabfold_cuda_weights') or os.environ.get('BMS_COLABFOLD_CUDA_WEIGHTS_DIR', '') or (get_weights_root() / 'colabfold_cuda')).strip()
        if _cf_weights and Path(_cf_weights).is_dir():
            native_parameters['colabfold_cuda_weights'] = str(Path(_cf_weights).resolve(strict=True))
            command.extend(['--colabfold_cuda_weights', native_parameters['colabfold_cuda_weights']])
    if cm_request.get('backend') == 'protenix_v2_ensemble':
        weights = Path(os.environ.get('BMS_PROTENIX_WEIGHTS') or get_weights_root() / 'protenix')
        if weights.is_dir():
            native_parameters['protenix_weights'] = str(weights.resolve(strict=True))
            command.extend(['--protenix_weights', native_parameters['protenix_weights']])
    elif cm_request.get('backend') == 'opendde_v2_ensemble':
        if not _cm_use_cf:
            opendde_sif = str(
                params.get('opendde_container_path')
                or os.environ.get('BMS_OPENDDE_CONTAINER_PATH', '')
            ).strip()
            if opendde_sif:
                native_parameters['opendde_container_path'] = opendde_sif
                command.extend(['--opendde_container_path', opendde_sif])
        weights = Path(os.environ.get('BMS_OPENDDE_WEIGHTS') or get_weights_root() / 'opendde')
        if weights.is_dir():
            native_parameters['opendde_weights'] = str(weights.resolve(strict=True))
            command.extend(['--opendde_weights', native_parameters['opendde_weights']])
    elif cm_request.get('backend') == 'bioemu2_ensemble':
        if not _cm_use_cf:
            bioemu2_sif = str(
                params.get('bioemu2_container_path')
                or os.environ.get('BMS_BIOEMU2_CONTAINER_PATH', '')
            ).strip()
            if bioemu2_sif:
                native_parameters['bioemu2_container_path'] = bioemu2_sif
                command.extend(['--bioemu2_container_path', bioemu2_sif])
            bioemu2_weights_raw = str(
                params.get('bioemu2_weights')
                or os.environ.get('BMS_BIOEMU2_WEIGHTS', '')
            ).strip()
            weights = Path(bioemu2_weights_raw) if bioemu2_weights_raw else (get_weights_root() / 'bioemu2')
            if weights.is_dir():
                native_parameters['bioemu2_weights'] = str(weights.resolve(strict=True))
                command.extend(['--bioemu2_weights', native_parameters['bioemu2_weights']])
    envelope = cm_portable_bindings(params)
    if envelope is not None:
        binding_path = Path(output_dir) / '.cm-portable-input-bindings.json'
        plan_input(binding_path, json.dumps(envelope, sort_keys=True, separators=(',', ':')).encode())
        selected_checkpoint = envelope['bindings'][0]['path']
        native_parameters.update(cm_portable_input_bindings=str(binding_path),
                                 cn_checkpoint_path=selected_checkpoint)
        command.extend(['--cm_portable_input_bindings', str(binding_path),
                        '--cn_checkpoint_path', selected_checkpoint])
    if job_id:
        native_parameters['job_id'] = str(job_id)
    return finish_command(command, entrypoint=workflow_entrypoint)


def _compile_native_model_overrides(
    *,
    model_id: str,
    mode: str,
    params: Dict[str, Any],
    output_dir: str,
    cmd: List[str],
    native_parameters: Dict[str, Any],
    plan_input,
    finish_command,
    bind_fampnn_declaration,
    explicit_container_dir: Optional[str],
    explicit_weights_root: Optional[str],
    explicit_path_defaults: Dict[str, Any],
    is_generic_sequence_command: bool,
    definition: Any,
    _preview_only: bool,
):
    """Compile native-transport model overrides; returns invocation if handled, else None."""
    if model_id == 'protonpottsmpnn' and mode == 'redesign':
        from services.protonpottsmpnn_design import science_params, prepare_design_request, read_prepared_request, execution_device
        science = science_params(mode, params)
        params.update(science)
        native_parameters.update(science)
        native_parameters['protonpottsmpnn_device'] = execution_device(params)
        cmd.extend(['--protonpottsmpnn_device', str(native_parameters['protonpottsmpnn_device'])])
        from services.remote_execution.images import image_reference
        image_path, _ = image_reference('protonpottsmpnn.sif', Path(explicit_container_dir), params)
        native_parameters['protonpottsmpnn_container_path'] = str(image_path)
        cmd.extend(['--protonpottsmpnn_container_path', str(image_path)])
        request_path = params.get('protonpottsmpnn_design_request')
        source_path = params.get('protonpottsmpnn_design_input')
        if request_path:
            from paths import get_inputs_dir, get_results_dir
            read_prepared_request(mode, params,
                allowed_roots=(get_data_root(), get_inputs_dir(), get_results_dir()))
            native_parameters.update(protonpottsmpnn_design_request=str(request_path),
                                     protonpottsmpnn_design_input=str(source_path))
        elif _preview_only:
            request_path = Path(output_dir) / '.protonpottsmpnn-design-request.json'
            plan_input(request_path, json.dumps(prepare_design_request(mode, science),
                       sort_keys=True, allow_nan=False).encode('utf-8'))
            source_path = science['target_pdb']
        else:
            raise ValueError('ProtonPottsMPNN requires its materialized native request')
        cmd.extend(['--protonpottsmpnn_design_request', str(request_path),
                    '--protonpottsmpnn_design_input', str(source_path)])
        for key in (*explicit_path_defaults, 'cpus',):
            if key in params and params[key] is not None:
                cmd.extend(['--' + key, str(params[key])])
                native_parameters[key] = params[key]
        return finish_command(cmd)

    if model_id == 'pytorch_frustratometer' and mode == 'analyze':
        from services.frustratometer.jobs import (
            INPUT_FIELD,
            REQUEST_FIELD,
            prepare_frustratometer_request,
            read_prepared_request,
            science_params,
        )
        science = science_params(mode, params)
        params.update(science)
        native_parameters.update(science)
        from services.remote_execution.images import image_reference
        image_path, _ = image_reference('pytorch_frustratometer.sif', Path(explicit_container_dir), params)
        native_parameters['pytorch_frustratometer_container_path'] = str(image_path)
        cmd.extend(['--pytorch_frustratometer_container_path', str(image_path)])
        request_path = params.get(REQUEST_FIELD)
        source_path = params.get(INPUT_FIELD)
        if request_path:
            from paths import get_inputs_dir, get_results_dir
            read_prepared_request(
                mode,
                params,
                allowed_roots=(
                    get_data_root(),
                    get_inputs_dir(),
                    get_results_dir(),
                    Path(output_dir).resolve(),
                ),
            )
            native_parameters.update({REQUEST_FIELD: str(request_path), INPUT_FIELD: str(source_path)})
        elif _preview_only:
            request_path = Path(output_dir) / '.frustratometer-request.json'
            plan_input(request_path, json.dumps(prepare_frustratometer_request(mode, science),
                       sort_keys=True, allow_nan=False).encode('utf-8'))
            source_path = science['target_pdb']
        else:
            raise ValueError('PyTorch Frustratometer requires its materialized native request')
        cmd.extend(['--frustratometer_request', str(request_path),
                    '--frustratometer_input', str(source_path)])
        for key in (*explicit_path_defaults, 'cpus', 'gpu_id'):
            if key in params and params[key] is not None:
                cmd.extend(['--' + key, str(params[key])])
                native_parameters[key] = params[key]
        return finish_command(cmd)

    if model_id == 'ligandmpnn' and mode in LIGANDMPNN_DESIGN_MODES:
        from services.ligandmpnn_design import science_params, prepare_design_request, read_prepared_request
        science = science_params(mode, params)
        params.update(science)
        native_parameters.update(science)
        request_path = params.get('ligandmpnn_design_request')
        source_path = params.get('ligandmpnn_design_input')
        if request_path:
            from paths import get_inputs_dir, get_results_dir
            read_prepared_request(mode, params,
                allowed_roots=(get_data_root(), get_inputs_dir(), get_results_dir()))
            native_parameters.update(ligandmpnn_design_request=str(request_path),
                                     ligandmpnn_design_input=str(source_path))
        elif _preview_only:
            request_path = Path(output_dir) / '.ligandmpnn-design-request.json'
            plan_input(request_path, json.dumps(prepare_design_request(mode, science),
                       sort_keys=True, allow_nan=False).encode('utf-8'))
            source_path = science['target_pdb']
        else:
            raise ValueError('LigandMPNN requires its materialized native request')
        cmd.extend(['--ligandmpnn_design_request', str(request_path),
                    '--ligandmpnn_design_input', str(source_path)])
        for key in (*explicit_path_defaults, 'gpu_id', 'cpus'):
            if key in params and params[key] is not None:
                cmd.extend(['--' + key, str(params[key])])
                native_parameters[key] = params[key]
        return finish_command(cmd)

    if model_id == 'caliby_experimental' and mode in CALIBY_NATIVE_MODES:
        from services.caliby_native import science_params
        science = science_params(mode, params)
        params.update(science)
        native_parameters.update(science)
        request_dir = params.get('caliby_request_dir')
        if request_dir:
            from paths import get_inputs_dir, get_results_dir
            from services.caliby_native import read_prepared_request
            read_prepared_request(mode, params, request_dir,
                                  allowed_roots=(get_data_root(), get_inputs_dir(), get_results_dir()))
            native_parameters['caliby_request_dir'] = str(request_dir)
        elif _preview_only:
            # Preview observes source inputs; this not-yet-created destination
            # is command metadata, never an input directory to rediscover.
            request_dir = str(Path(output_dir) / 'inputs' / 'caliby-native')
        else:
            raise ValueError('Caliby requires its materialized native request')
        cmd.extend(['--caliby_request_dir', str(request_dir)])
        for key in (*explicit_path_defaults, 'gpu_id', 'cpus'):
            if key in params and params[key] is not None:
                cmd.extend(['--' + key, str(params[key])])
                native_parameters[key] = params[key]
        return finish_command(cmd)

    if model_id == 'ppiflow':
        from services.ppiflow_generation import (
            normalize_ppiflow_generation_params, parameter_contract,
            read_prepared_ppiflow_generation_request,
        )
        science_names = {field['name'] for field in parameter_contract(mode)}
        params.update(normalize_ppiflow_generation_params(mode, {
            key: value for key, value in params.items() if key in science_names
        }))
        request_dir = params.get('ppiflow_generation_request')
        if request_dir:
            from paths import get_inputs_dir, get_results_dir
            read_prepared_ppiflow_generation_request(mode, params, request_dir,
                allowed_roots=(get_data_root(), get_inputs_dir(), get_results_dir()))
        elif _preview_only:
            # Logical transport destination only; pure preview writes no files.
            request_dir = str(Path(output_dir) / 'inputs' / 'ppiflow-generation')
        else:
            raise ValueError('PPIFlow generation requires its materialized native request')
        transport = {'ppiflow_generation_request': str(request_dir),
                     'ppiflow_weights_dir': str(Path(explicit_weights_root) / 'ppiflow')}
        params['ppiflow_generation_request'] = str(request_dir)
        # Scientific settings live losslessly in request.json, not flattened
        # argv where empty/null fields can be lost or turn into boolean flags.
        for key in (*explicit_path_defaults, 'gpu_id', 'cpus'):
            if key in params and params[key] is not None:
                transport[key] = params[key]
        for key, value in transport.items():
            cmd.extend(['--' + key, str(value)])
            native_parameters[key] = value
        return finish_command(cmd)

    if model_id == 'boltzgen' and mode in {'protein_binder', 'peptide_binder', 'nanobody_binder', 'antibody_binder', 'ligand_binder', 'ntp_binder', 'scaffold_around_ligand', 'backbone_docking'}:
        from services.boltzgen_request_compatibility import parameter_contract, normalize_boltzgen_generation_request
        fields = parameter_contract(mode)
        accepted = {field['name'] for field in fields}
        accepted.update(alias for field in fields for alias in field.get('aliases', ()))
        settings = normalize_boltzgen_generation_request(mode, {
            key: value for key, value in params.items() if key in accepted
        })
        prepared = params.get('boltzgen_yaml_config')
        if not prepared:
            if not _preview_only:
                raise ValueError('BoltzGen generation requires its materialized native input tree')
            prepared = str(Path(output_dir) / 'inputs' / 'boltzgen-generation')
        # Source files are already represented by the owned YAML tree. Retain
        # their original names in the Job readback, not as new launch inputs.
        science = {field['name']: settings[field['name']] for field in fields
                   if field['type'] not in {'file', 'object'}}
        science['boltzgen_mode'] = mode
        science['boltzgen_generation_mode'] = mode
        # Carry the existing producer contract and prepared-byte binding through
        # this early return just as the historical BoltzGen compiler does.
        for key in ('core_protein_scientific_contract', 'boltzgen_prepared_sha256'):
            if key in params:
                science[key] = params[key]
        settings_path = str(Path(output_dir) / '.boltzgen-generation-settings.json')
        plan_input(Path(settings_path), json.dumps(science, sort_keys=True, indent=2, allow_nan=False).encode('utf-8'))
        cmd.extend(['-params-file', settings_path, '--boltzgen_yaml_config', str(prepared)])
        native_parameters.update(science)
        native_parameters['boltzgen_yaml_config'] = str(prepared)
        native_parameters['boltzgen_generation_settings_path'] = settings_path
        params.update(settings)
        params['boltzgen_yaml_config'] = str(prepared)
        for key in (*explicit_path_defaults, 'gpu_id', 'cpus'):
            if key in params and params[key] is not None:
                cmd.extend([f'--{key}', str(params[key])])
                native_parameters[key] = params[key]
        return finish_command(cmd)

    if model_id == 'bindcraft2':
        from services.bindcraft2_launch import read_campaign_receipt
        from services.bindcraft2_runtime import validate_action_options
        from services.bindcraft2_typed import validate_request
        settings = params.get('bindcraft2_settings')
        if mode == 'campaign':
            validate_request(settings)
            preview_digest = params.get('bc2_preview_digest')
            if (not isinstance(preview_digest, str) or
                    len(preview_digest) != 64 or
                    any(char not in '0123456789abcdef' for char in preview_digest)):
                raise ValueError('BC2 campaign requires its native preview digest')
        else:
            validate_action_options(mode, params.get('bc2_action_options', {}))
        campaign = Path(output_dir).resolve() / 'bindcraft2'
        expected = {'bc2_compilation': str(campaign / 'compilation.json'),
                    'bc2_campaign_dir': str(campaign)}
        if not _preview_only:
            if any(params.get(key) != value for key, value in expected.items()):
                raise ValueError('BC2 job-owned compilation paths changed')
            receipt = read_campaign_receipt(Path(output_dir))
            if (receipt['requested_settings'] != settings or
                    receipt['effective_sha256'] != params.get('bc2_effective_sha256') or
                    receipt['effective_settings'] != params.get('bc2_effective_settings')):
                raise ValueError('BC2 compiled effective settings differ from saved Job')
            if mode != 'campaign' and receipt.get('native_action') != {
                'operation': mode, 'options': params.get('bc2_action_options', {}),
                'source_job_id': params.get('bc2_source_job_id'),
            }:
                raise ValueError('BC2 native action differs from saved Job')
        for key, value in expected.items():
            cmd.extend([f'--{key}', value])
            native_parameters[key] = value
        # Carry scheduler placement through this early return. Container visibility
        # is explicit, so host CUDA_VISIBLE_DEVICES alone cannot select the card.
        for key in ('gpu_id', 'bc2_gpu_ids'):
            if params.get(key) is not None:
                cmd.extend([f'--{key}', str(params[key])])
                native_parameters[key] = params[key]
        return finish_command(cmd)

    if (model_id, mode) == ('ligandmpnn', 'interface_context'):
        from services.ligandmpnn_interface_publication import KEY, verify_binding
        binding = params.get(KEY)
        if not isinstance(binding, dict):
            raise ValueError('Selected LigandMPNN request binding is absent')
        verify_binding(binding)
        manifest = params.get('interface_context_manifest')
        if not isinstance(manifest, str) or manifest != binding['manifest']:
            raise ValueError('Selected LigandMPNN manifest changed')
        cmd.extend(['--interface_context_manifest', manifest])
        native_parameters['interface_context_manifest'] = manifest
        if params.get('gpu_id') is not None:
            cmd.extend(['--gpu_id', str(params['gpu_id'])])
            native_parameters['gpu_id'] = params['gpu_id']
        return finish_command(cmd)

    if is_generic_sequence_command:
        assert definition is not None  # Resolved and checked above.
        # Use Nextflow's native params document for typed science, including
        # false/zero/empty strings. CLI empty values otherwise become flags.
        # Paths stay outside this immutable document so shared placement can
        # bind them without rewriting scientific settings or archived inputs.
        science_keys = {field.name for field in definition.params
                        if field.type not in {'file', 'directory'}} | {
            'sequence_design_engine', 'sequence_design_mode', 'seqs_per_design',
            'enable_fampnn_filter', 'fampnn_max_psce', 'fampnn_max_residue_psce',
            'mpnn_max_score',
            # Selected-source identity is an ordered list, not scalar argv.
            'iteration_source_design_ids',
        }
        # Selected-source identity uses the same typed params document rather
        # than falling through to the scalar-only runtime argv transport.
        settings_keys = science_keys | {'iteration_source_design_ids', 'native_sources'}
        settings = {key: value for key, value in params.items() if key in settings_keys}
        settings_path = Path(output_dir) / '.sequence-design-settings.json'
        plan_input(settings_path, json.dumps(settings, allow_nan=False, sort_keys=True).encode('utf-8'))
        cmd.extend(['-params-file', str(settings_path),
                    '--sequence_design_settings_path', str(settings_path)])
        native_parameters.update(settings)
        native_parameters['sequence_design_settings_path'] = str(settings_path)
        for key, value in params.items():
            if key in settings_keys or value is None or value == '':
                continue
            if key == 'fampnn_analysis_declaration' and isinstance(value, dict):
                bind_fampnn_declaration(cmd, value)
                continue
            if isinstance(value, (dict, list)):
                raise ValueError('Unsupported nested sequence-design runtime parameter: ' + key)
            cmd.extend(['--' + key, str(value).lower() if isinstance(value, bool) else str(value)])
            native_parameters[key] = value
        return finish_command(cmd)
    return None


def _apply_model_specific_nextflow_params(
    *,
    model_id: str,
    mode: str,
    params: Dict[str, Any],
    output_dir: str,
    complex_components,
    sequence_batch_json_path,
    task_chemistry: Dict[str, Any],
    explicit_container_dir: Optional[str],
    generated_inputs,
    plan_input,
):
    """Apply model-specific parameter normalization and generated input wiring."""
    if model_id in {'boltzgen', 'boltzgen_child'} or (model_id == 'antibody_denovo' and mode == 'nanobody_binder'):
        params.setdefault('diffusion_method', 'boltzgen')
        if model_id == 'antibody_denovo':
            from services.boltzgen_request_compatibility import compile_boltzgen_settings
            params = compile_boltzgen_settings(params, mode=mode)
        # For BoltzGen: Apply all BoltzGen-specific parameter mappings
        # These were previously in global param_mapping and broke other workflows!
        if 'boltzgen_binding_site_residues' not in params:
            site_alias = (
                params.get('binding_site_residues')
                or params.get('epitope_residues')
                or params.get('selected_residues')
            )
            if site_alias:
                params['boltzgen_binding_site_residues'] = site_alias
        boltzgen_mappings = {
            # Schema-native keys
            'target_pdb': 'boltzgen_target_pdb_path',
            'input_pdb': 'boltzgen_input_pdb',
            'ligand_pdb': 'boltzgen_ligand_pdb',
            'ligand_smiles': 'boltzgen_ligand_smiles',
            'ligand_description': 'boltzgen_ligand_smiles',
            'protein_sequence': 'boltzgen_protein_sequence',
            'dna_template_seq': 'boltzgen_dna_template_seq',
            'dna_primer_seq': 'boltzgen_dna_primer_seq',
            'dna_structure': 'boltzgen_dna_structure',
            'scaffold_length': 'boltzgen_scaffold_length',
            'num_designs': 'boltzgen_num_designs',
            'batch_size': 'boltzgen_batch_size',
            'ntp_type': 'boltzgen_ntp_type',
            'binding_site_residues': 'boltzgen_binding_site_residues',
            'catalytic_site': 'boltzgen_catalytic_site',
            # Filtering and protocol aliases
            'budget': 'boltzgen_budget',
            'alpha': 'boltzgen_alpha',
            'max_rmsd': 'boltzgen_max_rmsd',
            'min_plddt': 'boltzgen_min_plddt',
            'secondary_structure': 'boltzgen_secondary_structure',
            'protocol': 'boltzgen_protocol',
        }
        for src_key, dest_key in boltzgen_mappings.items():
            if src_key in params:
                params[dest_key] = params.pop(src_key)
    elif model_id == 'antibody_denovo' and mode == 'generator_backbone_refine':
        if not params.get('rfd_mode'):
            params['rfd_mode'] = 'ppiflow_generator'
        params.setdefault('stage_family', 'ppiflow')
        params.setdefault('stage_mode', 'generator_backbone_refine')
    elif model_id == 'protein_modification_experimental' and mode == 'region_redesign':
        # Controller-owned source custody is retained on the Job, not passed as
        # scientific CLI arguments or exposed to the native loop processes.
        for custody_key in ('resequence_sources', 'resequence_preparation'):
            params.pop(custody_key, None)
        protein_local_mappings = {
            'input_structure': 'plr_input_pdb',
            'input_pdb': 'plr_input_pdb',
            'input_cif': 'plr_input_pdb',
            'model_number': 'plr_model_number',
            'design_chains': 'plr_design_chains',
            'context_chains': 'plr_context_chains',
            'region_mode': 'plr_region_mode',
            'redesign_ranges': 'plr_redesign_ranges',
            'sequence_redesign_ranges': 'plr_sequence_redesign_ranges',
            'interface_cutoff': 'plr_interface_cutoff',
            'region_padding': 'plr_region_padding',
            'num_designs': 'plr_num_designs',
            'seq_method': 'plr_seq_method',
            'fix_fixed_sidechains': 'plr_fix_fixed_sidechains',
            'structure_validators': 'plr_structure_validators',
            'redesign_mode': 'plr_redesign_mode',
            'select_fixed_atoms': 'plr_select_fixed_atoms',
            'contig': 'plr_contig',
            'select_unfixed_sequence': 'plr_select_unfixed_sequence',
            'partial_t': 'plr_partial_t',
            'ligand': 'plr_ligand',
            'select_buried': 'plr_select_buried',
            'select_exposed': 'plr_select_exposed',
            'select_partially_buried': 'plr_select_partially_buried',
            'select_hbond_donor': 'plr_select_hbond_donor',
            'select_hbond_acceptor': 'plr_select_hbond_acceptor',
            'select_hotspots': 'plr_select_hotspots',
            'ori_token': 'plr_ori_token',
            'unindex': 'plr_unindex',
            'length': 'plr_length',
            'seed': 'plr_seed',
            'dump_trajectories': 'plr_dump_trajectories',
            'write_full_json': 'plr_write_full_json',
            'evaluation_states': 'plr_evaluation_states',
            'profile_id': 'plr_profile_id',
            'interactive_gating': 'interactive_gating',
            'interactive_gate_stage': 'interactive_gate_stage',
            'interactive_gate_continue': 'interactive_gate_continue',
            'backbone_input_pdbs': 'plr_backbone_input_pdbs',
            'sequence_input_pdbs': 'plr_sequence_input_pdbs',
            'validation_input_pdbs': 'plr_validation_input_pdbs',
            'region_manifest': 'plr_region_manifest',
            'fixed_positions': 'plr_fixed_positions',
            'designer_template': 'plr_designer_template',
            'designable_positions': 'plr_designable_positions',
            'final_candidate_dir': 'plr_final_candidate_dir',
        }
        for src_key, dest_key in protein_local_mappings.items():
            if src_key == dest_key:
                continue
            if src_key in params:
                if dest_key not in params:
                    params[dest_key] = params[src_key]
                params.pop(src_key, None)

        if params.get('plr_structure_validators'):
            params['plr_validator_suite_active'] = True
            raw_validators = params['plr_structure_validators']
            validator_tokens = raw_validators if isinstance(raw_validators, list) else str(raw_validators).split(',')
            selected_validators = {
                str(token).strip().lower()
                for token in validator_tokens
                if str(token).strip()
            }
            if 'protenix_v2' in selected_validators and not params.get('protenix_msa_backend'):
                requested_msa_provider = str(params.get('msa_provider', '')).strip().lower()
                if requested_msa_provider in {'local', 'colabfold_api'}:
                    params['protenix_msa_backend'] = requested_msa_provider
            if 'opendde_v2' in selected_validators and not params.get('opendde_msa_backend'):
                requested_msa_provider = str(params.get('msa_provider', '')).strip().lower()
                if requested_msa_provider in {'auto', 'colabfold_api', 'neurosnap_api'}:
                    params['opendde_msa_backend'] = requested_msa_provider

        if 'plr_num_designs' in params and 'rfd_num_designs' not in params:
            params['rfd_num_designs'] = params['plr_num_designs']
        if 'plr_seq_method' in params and 'seq_method' not in params:
            params['seq_method'] = params['plr_seq_method']
        if not params.get('rfd_mode'):
            params['rfd_mode'] = 'protein_local_redesign'
        if model_id == 'protein_modification_experimental':
            params['modification_mode'] = 'region_redesign'
    elif (
        model_id == 'protein_modification_experimental'
        and mode == 'de_novo_design'
        and str(params.get('generator') or '').strip().lower() == 'opendde_co'
    ):
        params.setdefault('pcad_backend', 'opendde_co')
        params.setdefault('opendde_checkpoint', 'opendde_v2_co')
        for src_key, dest_key in (
            ('design_task', 'pcad_task'),
            ('num_designs', 'pcad_num_designs'),
            ('target_lengths', 'pcad_target_lengths'),
        ):
            if src_key in params:
                if dest_key not in params:
                    params[dest_key] = params[src_key]
                params.pop(src_key, None)
        params.pop('backend', None)
        params['modification_mode'] = 'de_novo_design'
    elif (
        model_id == 'protein_modification_experimental'
        and mode == 'de_novo_design'
        and str(params.get('generator') or '').strip().lower()
        in {'disco', 'laproteina'}
    ):
        from scripts.lib.protein_cad_settings import settings_projection
        params.update(settings_projection(params))
        params.pop('laproteina_settings', None)
        params.pop('disco_settings', None)
        params.pop('disco_jobs', None)
        protein_cad_mappings = {
            'backend': 'pcad_backend',
            'design_task': 'pcad_task',
            'num_designs': 'pcad_num_designs',
            'target_lengths': 'pcad_target_lengths',
            'laproteina_preset': 'pcad_laproteina_preset',
            'laproteina_samples_per_length': 'pcad_laproteina_samples_per_length',
            'laproteina_num_steps': 'pcad_laproteina_num_steps',
            'laproteina_motif_task_name': 'pcad_laproteina_motif_task_name',
            'laproteina_motif_pdb': 'pcad_laproteina_motif_pdb',
            'laproteina_contig_string': 'pcad_laproteina_contig_string',
            'laproteina_segment_order': 'pcad_laproteina_segment_order',
            'laproteina_atom_selection_mode': 'pcad_laproteina_atom_selection_mode',
            'laproteina_motif_min_length': 'pcad_laproteina_motif_min_length',
            'laproteina_motif_max_length': 'pcad_laproteina_motif_max_length',
            'laproteina_checkpoint_dir': 'pcad_laproteina_checkpoint_dir',
            'laproteina_data_path': 'pcad_laproteina_data_path',
            'disco_experiment': 'pcad_disco_experiment',
            'disco_effort': 'pcad_disco_effort',
            'disco_num_inference_seeds': 'pcad_disco_num_inference_seeds',
            'disco_seeds': 'pcad_disco_seeds',
            'disco_input_json_path': 'pcad_disco_input_json_path',
            'disco_ligand_sdf': 'pcad_disco_ligand_sdf',
            'disco_ligand_name': 'pcad_disco_ligand_name',
            'disco_na_sequence': 'pcad_disco_na_sequence',
            'disco_checkpoint_path': 'pcad_disco_checkpoint_path',
            'disco_use_deepspeed_evo_attention': 'pcad_disco_use_deepspeed_evo_attention',
            'disco_cutlass_path': 'pcad_disco_cutlass_path',
        }
        for src_key, dest_key in protein_cad_mappings.items():
            if src_key == dest_key:
                continue
            if src_key in params:
                if dest_key not in params:
                    params[dest_key] = params[src_key]
                params.pop(src_key, None)

        # Managed browser aliases are controller names, not task-relative files.
        # Preserve historical absolute/path-only inputs and native FILE_ literals.
        from paths import get_allowed_roots, resolve_allowed_path
        disco_jobs = params.get('pcad_disco_jobs_json')
        if params.get('pcad_backend') == 'disco' and isinstance(disco_jobs, str):
            disco_jobs = json.loads(disco_jobs)
        active_disco_paths = (('pcad_disco_jobs_source_path',) if disco_jobs is not None
                              else ('pcad_disco_input_json_path',) if params.get('pcad_disco_input_json_path')
                              else ('pcad_disco_ligand_sdf',) if params.get('pcad_task') == 'ligand_conditioned'
                              else ())
        for key in active_disco_paths if params.get('pcad_backend') == 'disco' else ():
            value = params.get(key)
            if isinstance(value, str) and value.lstrip('/').split('/')[0] in get_allowed_roots():
                params[key] = str(resolve_allowed_path(value))

        if params.get('pcad_backend') == 'laproteina':
            from paths import default_weight_location
            default = default_weight_location('laproteina', params.get('weights_root'))
            if default != Path(str(params.get('weights_root') or get_weights_root())) / 'laproteina':
                for key in ('pcad_laproteina_checkpoint_dir', 'pcad_laproteina_data_path'):
                    params.setdefault(key, str(default))

        if 'pcad_num_designs' in params and 'rfd_num_designs' not in params:
            params['rfd_num_designs'] = params['pcad_num_designs']
        if not params.get('rfd_mode'):
            params['rfd_mode'] = 'protein_cad_experimental'
        if model_id == 'protein_modification_experimental':
            params['modification_mode'] = 'de_novo_design'
    elif model_id == 'boltz_cp_experimental':
        boltz_cp_mappings = {
            'input_path': 'bcp_input_path',
            'gpu_ids': 'bcp_gpu_ids',
            'size_cp': 'bcp_size_cp',
            'cp_topology': 'bcp_cp_topology',
            'input_format': 'bcp_input_format',
            'output_format': 'bcp_output_format',
            'write_full_pae': 'bcp_write_full_pae',
            'recycling_steps': 'bcp_recycling_steps',
            'sampling_steps': 'bcp_sampling_steps',
            'diffusion_samples': 'bcp_diffusion_samples',
            'seed': 'bcp_seed',
            'repo_path': 'bcp_repo_path',
        }
        for src_key, dest_key in boltz_cp_mappings.items():
            if src_key == dest_key:
                continue
            if src_key in params:
                if src_key == 'cp_topology' or dest_key not in params:
                    params[dest_key] = params[src_key]
                params.pop(src_key, None)

        if 'bcp_recycling_steps' not in params and params.get('boltz_recycling_steps') not in (None, ''):
            params['bcp_recycling_steps'] = params['boltz_recycling_steps']
        if 'bcp_sampling_steps' not in params and params.get('boltz_sampling_steps') not in (None, ''):
            params['bcp_sampling_steps'] = params['boltz_sampling_steps']
        if 'bcp_diffusion_samples' not in params:
            if params.get('boltz_num_samples') not in (None, ''):
                params['bcp_diffusion_samples'] = params['boltz_num_samples']
            elif params.get('boltz_diffusion_samples') not in (None, ''):
                params['bcp_diffusion_samples'] = params['boltz_diffusion_samples']

        params.setdefault('bcp_cp_topology', '2d')
        derived_gpu_ids, derived_size_cp = _derive_boltz_cp_gpu_launch_settings(
            pinned_gpus=params.get('pinned_gpus'),
            requested_size_cp=params.get('bcp_size_cp'),
            fallback_gpu_ids=params.get('bcp_gpu_ids'),
            scheduler_gpu_id=params.get('gpu_id'),
            cp_topology=params['bcp_cp_topology'],
        )
        if derived_gpu_ids:
            params['bcp_gpu_ids'] = derived_gpu_ids
        params['bcp_size_cp'] = derived_size_cp

        params.setdefault('bcp_input_format', 'config_files')
        if params['bcp_input_format'] == 'config_files' and params.get('bcp_input_path'):
            from services.model_msa_handoff import fold_cp_config_proteins
            fold_cp_config_proteins(Path(params['bcp_input_path']))
        params.setdefault('bcp_output_format', 'mmcif')
        params.setdefault('bcp_write_full_pae', False)
        for retired_key in tuple(params):
            if retired_key in {
                'backend',
                'shard_plan_id',
                'confidence_prediction',
                'max_msa_seqs',
                'max_parallel_samples',
                'precision',
                'triattn_backend',
                'context_store_mode',
                'context_store_root',
                'context_query_tile_tokens',
                'context_store_logical_size_cp',
                'context_store_pair_tile_tokens',
                'context_store_key_tile_tokens',
                'context_store_projection_cache_byte_budget',
                'projection_cache_byte_budget',
            } or retired_key.startswith('bcp_context_') or retired_key in {
                'bcp_backend',
                'bcp_shard_plan_id',
                'bcp_confidence_prediction',
                'bcp_max_msa_seqs',
                'bcp_max_parallel_samples',
                'bcp_precision',
                'bcp_triattn_backend',
            }:
                params.pop(retired_key, None)
        from services.remote_execution.images import resolve_image
        params['bcp_container_path'] = str(resolve_image(
            DEFAULT_BOLTZ_CP_COMPAT_CONTAINER, Path(explicit_container_dir), params,
        ))

        if sequence_batch_json_path:
            if params.get('bcp_input_path') or params['bcp_input_format'] != 'config_files':
                raise ValueError('Named Fold-CP variants require generated config_files inputs')
            # Use the batch writer's actual replacement and invalidation decisions,
            # including during side-effect-free preview (nothing is on disk yet).
            planned = {Path(output_dir) / item.relative_path: item.payload for item in generated_inputs}
            batch_root = Path(output_dir) / 'boltz_cp_variants'
            for row in json.loads(planned[sequence_batch_json_path]):
                components = (json.loads(planned[Path(row['complex_json'])])['components']
                              if row.get('complex_json') else None)
                variant = {**params, 'sequence': row['sequence']}
                if row['sequence'] != _normalize_boltz_cp_sequence(params.get('sequence') or params.get('sequence_input')):
                    variant.pop('msa_path', None)
                _write_boltz_cp_input_yaml(output_dir=str(batch_root), params=variant,
                    complex_components=components, write_input=plan_input, filename=row['name'] + '.yaml')
            params['bcp_input_path'] = str(batch_root)
            complex_components = None
            for key in ('sequence', 'sequence_input', 'primary_chain_id', 'target_chains', 'binder_chains'):
                params.pop(key, None)
        elif not params.get('bcp_input_path'):
            staged_bcp_input = _write_boltz_cp_input_yaml(
                output_dir=output_dir,
                params=params,
                complex_components=complex_components,
                write_input=plan_input,
            )
            if staged_bcp_input is not None:
                params['bcp_input_path'] = str(staged_bcp_input)
                complex_components = None
                params.pop('sequence', None)
                params.pop('sequence_input', None)
                params.pop('primary_chain_id', None)
                params.pop('target_chains', None)
                params.pop('binder_chains', None)

        if not params.get('rfd_mode'):
            params['rfd_mode'] = 'boltz_cp_experimental'
    elif model_id == 'esmfold2' and mode == 'blind_pose':
        from types import SimpleNamespace
        from services.binder_blind_pose_selected import KEY, _verify_request_snapshots, BlindPoseError
        binding = params.get(KEY)
        if not isinstance(binding, dict):
            raise ValueError('Selected blind pose requires its persisted request binding')
        try:
            _verify_request_snapshots(SimpleNamespace(params=params), binding)
        except (BlindPoseError, KeyError, OSError) as exc:
            raise ValueError('Selected blind pose request changed') from exc
        # The leaf consumes only sealed staged inputs and explicitly typed sampling
        # controls. Never compile these as a generic structure-prediction launch.
        allowed = ('blind_pose_selection_manifest', 'blind_pose_candidate_pdbs', 'target_pdb',
                   'esmfold2_validation_variant', 'esmf_model_id_or_path',
                   'esmfold2_validation_num_loops', 'esmfold2_validation_num_sampling_steps',
                   'esmfold2_validation_num_diffusion_samples', 'esmf_seed')
        optional_runtime = (
            'runtime_backend',
            'use_colabfold_cuda',
            'use_colabfold_cuda_esmfold2',
            'colabfold_cuda_container_path',
            'colabfold_cuda_weights',
            'esmfold2_gpu_count',
            'gpu_ids',
        )
        missing = [key for key in allowed[:-1] if key not in params]
        if missing:
            raise ValueError('Selected blind pose missing ' + ', '.join(missing))
        params = {key: params[key] for key in (*allowed, *optional_runtime) if key in params}
    elif model_id == 'esmfold2' and mode != 'blind_pose':
        if 'core_protein_scientific_contract' in params:
            # Validate typed values before stringifying them into Nextflow flags.
            # This import is route-free and never imports the scientific runtime.
            import importlib.util
            runner_path = Path(__file__).resolve().parents[3] / 'scripts' / 'run_esmfold2_inference.py'
            runner_spec = importlib.util.spec_from_file_location('bms_esmfold2_parameter_compiler', runner_path)
            runner_module = importlib.util.module_from_spec(runner_spec)
            runner_spec.loader.exec_module(runner_module)
            requested = dict(params)
            requested.update(task_chemistry)
            requested.pop('esmf_requested_settings_json', None)
            if complex_components:
                if requested.get('msa_path') or requested.get('esmf_msa_path'):
                    raise ValueError('conflicting primary MSA and component-owned launch; specify each component MSA explicitly')
                requested['complex_components'] = complex_components
            paths = {}
            for key in ('msa_path', 'esmf_msa_path', 'pdb_sequence_path', 'esmf_pdb_sequence_path'):
                if requested.get(key):
                    paths[requested[key]] = requested[key]
            components_for_validation = requested.get('complex_components', [])
            raw_components = requested.get('complex_components_json') or requested.get('esmf_complex_components_json')
            if raw_components:
                components_for_validation = json.loads(raw_components)
            if isinstance(components_for_validation, dict):
                components_for_validation = components_for_validation.get('components', components_for_validation.get('sequences', []))
            for component in components_for_validation:
                if isinstance(component, dict) and component.get('msa_path'):
                    paths[component['msa_path']] = component['msa_path']
            runner_module.compile_workflow_request(requested, paths)
            # Request origin is installed only from the separately supplied Job provenance.
        esmfold2_quality_presets = {
            'smoke': {'num_loops': 1, 'num_sampling_steps': 25, 'num_diffusion_samples': 1},
            'standard': {'num_loops': 3, 'num_sampling_steps': 50, 'num_diffusion_samples': 1},
            'thorough': {'num_loops': 5, 'num_sampling_steps': 100, 'num_diffusion_samples': 2},
        }
        quality_preset = str(params.pop('quality_preset', '') or '').strip().lower()
        if quality_preset in esmfold2_quality_presets:
            for preset_key, preset_value in esmfold2_quality_presets[quality_preset].items():
                params.setdefault(preset_key, preset_value)
        if not params.get('pdb_chain_ids') and params.get('target_chain'):
            # Generic StructureInput writes target_chain; ESMFold2's PDB source
            # expects pdb_chain_ids.
            params['pdb_chain_ids'] = params.get('target_chain')
        params.pop('target_chain', None)
        esmfold2_mappings = {
            'sequence': 'esmf_sequence',
            'sequence_name': 'esmf_sequence_name',
            'chain_id': 'esmf_chain_id',
            'pdb_sequence_path': 'esmf_pdb_sequence_path',
            'pdb_chain_ids': 'esmf_pdb_chain_ids',
            'pdb_include_dna_rna': 'esmf_pdb_include_dna_rna',
            'msa_path': 'esmf_msa_path',
            'msa_format': 'esmf_msa_format',
            'msa_max_sequences': 'esmf_msa_max_sequences',
            'msa_remove_insertions': 'esmf_msa_remove_insertions',
            'dna_sequence': 'esmf_dna_sequence',
            'dna_chain_id': 'esmf_dna_chain_id',
            'rna_sequence': 'esmf_rna_sequence',
            'rna_chain_id': 'esmf_rna_chain_id',
            'ligand_smiles': 'esmf_ligand_smiles',
            'ligand_ccd': 'esmf_ligand_ccd',
            'ligand_chain_id': 'esmf_ligand_chain_id',
            'complex_components_json': 'esmf_complex_components_json',
            'complex_components_file': 'esmf_complex_components_file',
            'model_variant': 'esmf_model_variant',
            'model_id_or_path': 'esmf_model_id_or_path',
            'local_files_only': 'esmf_local_files_only',
            'num_loops': 'esmf_num_loops',
            'num_sampling_steps': 'esmf_num_sampling_steps',
            'num_diffusion_samples': 'esmf_num_diffusion_samples',
            'seed': 'esmf_seed',
            'device': 'esmf_device',
        }
        ui_model_variant_present = 'model_variant' in params
        ui_model_path_present = 'model_id_or_path' in params
        for src_key, dest_key in esmfold2_mappings.items():
            if src_key in params:
                if params.get('core_protein_scientific_contract') is not None and dest_key in params:
                    if type(params[src_key]) is not type(params[dest_key]) or params[src_key] != params[dest_key]:
                        raise ValueError(f'conflicting ESMFold2 aliases: {src_key}/{dest_key}')
                # Visible UI keys must win over stale prefixed defaults that may still
                # exist on old templates or cloned launch payloads.
                params[dest_key] = params[src_key]
                params.pop(src_key, None)

        # The active structure_prediction.nf wrapper consumes these canonical
        # values while ESMFold2Predict consumes the prefixed runtime values.
        if params.get('esmf_sequence'):
            params['sequence_input'] = params['esmf_sequence']
        if params.get('esmf_sequence_name'):
            params['sequence_name'] = params['esmf_sequence_name']

        variant = str(params.get('esmf_model_variant') or 'fast').strip().lower()
        if variant not in {'fast', 'full'}:
            variant = 'fast'
        params['esmf_model_variant'] = variant
        default_model_id = 'biohub/ESMFold2.1' if variant == 'full' else 'biohub/ESMFold2.1-Fast'
        current_model_id = str(params.get('esmf_model_id_or_path') or '').strip()
        if (
            not current_model_id
            or (
                ui_model_variant_present
                and not ui_model_path_present
                and current_model_id in {'biohub/ESMFold2-Fast', 'biohub/ESMFold2', 'biohub/ESMFold2.1-Fast', 'biohub/ESMFold2.1'}
                and current_model_id != default_model_id
            )
        ):
            params['esmf_model_id_or_path'] = default_model_id
        if complex_components:
            esmfold2_complex_path = Path(output_dir) / "esmfold2_complex_components.json"
            plan_input(esmfold2_complex_path,
                json.dumps({"components": complex_components, **task_chemistry}, indent=2).encode('utf-8'))
            params['esmf_complex_components_file'] = str(esmfold2_complex_path)
            # The canonical structure launcher includes the primary protein in complex_components.
            # Passing both --esmf_sequence and a components file would duplicate chain IDs in the
            # ESMFold2 runner, so component-file launches own the full input system.
            params.pop('esmf_sequence', None)
            params.pop('sequence', None)
            complex_components = None
        for stale_key in ('primary_chain_id', 'target_chains', 'binder_chains'):
            params.pop(stale_key, None)
        params['pred_method'] = 'esmfold2'
        params.setdefault('esmf_local_files_only', True)
        params.setdefault('esmf_chain_id', 'A')
        params.setdefault('esmf_pdb_chain_ids', '')
        params.setdefault('esmf_pdb_include_dna_rna', True)
        params.setdefault('esmf_msa_format', 'auto')
        params.setdefault('esmf_msa_remove_insertions', True)
        params.setdefault('esmf_dna_chain_id', 'C')
        params.setdefault('esmf_rna_chain_id', 'D')
        params.setdefault('esmf_ligand_chain_id', 'L')
        params.setdefault('esmf_num_loops', 3)
        params.setdefault('esmf_num_sampling_steps', 50)
        params.setdefault('esmf_num_diffusion_samples', 1)
        params.setdefault('esmf_device', 'auto')
        params.pop('rfd_mode', None)
    elif model_id in {'antibody_denovo', 'template_antibody_denovo'}:
        if is_antibody_pipeline_mode(mode) and not params.get('rfd_mode'):
            params['rfd_mode'] = mode
    return params, complex_components


def _append_nextflow_cli_parameters(
    *,
    model_id: str,
    mode: str,
    params: Dict[str, Any],
    param_mapping: Dict[str, str],
    cmd: List[str],
    native_parameters: Dict[str, Any],
    bind_fampnn_declaration,
) -> None:
    """Append normalized parameters to the Nextflow CLI argv and native projection."""
    from copy import deepcopy

    for key, value in params.items():
        if key in {'laproteina_evaluation_request', 'rfd4_request', 'complexa_request', 'md_source_provenance', 'md_job_spec', 'native_sources'}:
            # Scientific objects remain typed in the native projection. The MD
            # collector additionally consumes one JSON wire, never flattened keys.
            native_parameters[key] = deepcopy(value)
            if key == 'md_source_provenance' and model_id == 'molecular_dynamics' and value is not None:
                cmd.extend(['--md_source_provenance_json',
                    json.dumps(value, allow_nan=False, separators=(',', ':'))])
            continue
        if key in {'pcad_laproteina_settings_json', 'pcad_disco_settings_json', 'pcad_disco_jobs_json', 'pcad_opendde_co_settings_json'}:
            wire = value if isinstance(value, str) else json.dumps(value, allow_nan=False, separators=(',', ':'))
            cmd.extend([f'--{key}', wire])
            native_parameters[key] = deepcopy(value)
            continue
        if (
            (
                (model_id == 'opendde' and mode == 'design_backbone')
                or str(params.get('pcad_backend') or '').strip().lower() == 'opendde_co'
            )
            and key in {'complex_components', 'covalent_bonds', 'distance_constraint', 'constraint', 'opendde_motif_ranges', 'opendde_masked_chains'}
            and value is not None
        ):
            wire = value if isinstance(value, str) else json.dumps(value, allow_nan=False, separators=(',', ':'))
            cmd.extend([f'--{key}', wire])
            native_parameters[key] = deepcopy(value)
            continue
        if value is not None:
            # Skip empty strings - they would become valueless flags interpreted as boolean true
            if value == '':
                continue

            # Use mapped param name if available
            nf_key = param_mapping.get(key, key)

            # Sanitize filename-sensitive parameters
            if key in ('sequence_name', 'job_name', 'name'):
                value = sanitize_filename(str(value))

            if ((model_id, mode) == ('binder_refinement', 'refine')
                    and key in {'cdr_positions_by_loop', 'manual_cdr_definitions'}):
                # The selected wrapper decodes these existing native mask
                # settings; comma-joining objects or dropping maps loses science.
                cmd.extend([f"--{nf_key}", json.dumps(value, separators=(',', ':'))])
                native_parameters[nf_key] = value
            elif isinstance(value, bool):
                cmd.extend([f"--{nf_key}", str(value).lower()])
                native_parameters[nf_key] = value
            elif isinstance(value, list):
                if key == 'opendde_tfg_rigid' and not value:
                    continue
                # Convert list to comma-separated string for Nextflow
                cmd.extend([f"--{nf_key}", ",".join(str(v) for v in value)])
                native_parameters[nf_key] = list(value)
            elif isinstance(value, dict):
                if key == 'fampnn_analysis_declaration':
                    bind_fampnn_declaration(cmd, value)
                elif key == "frustratometer_settings":
                    try:
                        serialized = canonical_json_bytes(value).decode("utf-8")
                    except ValueError as exc:
                        raise ValueError(f"frustratometer_settings contains invalid canonical JSON: {exc}") from exc
                    cmd.extend(["--frustratometer_settings", serialized])
                    native_parameters["frustratometer_settings"] = deepcopy(value)
                else:
                    # Unsupported nested values are not broadened into generic
                    # JSON transport or included in the native projection.
                    logger.warning(f"Skipping dict parameter {key} - not supported in command line")
            else:
                cmd.extend([f"--{nf_key}", str(value)])
                native_parameters[nf_key] = value


@overload
def compile_nextflow_invocation(
    model_id: str, mode: str, params: Dict[str, Any], output_dir: str,
    job_id: Optional[str] = None, *, requested_params: dict[str, Any] | None = None,
    source_identity=None, requested_identity_json: bytes | None = None,
    execution_context: None = None, _preview_only: Literal[True],
) -> 'NativeInvocationPreview': ...


@overload
def compile_nextflow_invocation(
    model_id: str, mode: str, params: Dict[str, Any], output_dir: str,
    job_id: Optional[str] = None, *, requested_params: dict[str, Any] | None = None,
    source_identity=None, requested_identity_json: bytes | None = None,
    execution_context: NativeCompilerExecutionContext | None = None, _preview_only: Literal[False] = False,
) -> 'NativeInvocation': ...


def compile_nextflow_invocation(
    model_id: str,
    mode: str,
    params: Dict[str, Any],
    output_dir: str,
    job_id: Optional[str] = None,
    *,
    requested_params: Optional[Dict[str, Any]] = None,
    source_identity=None,
    requested_identity_json: bytes | None = None,
    execution_context: NativeCompilerExecutionContext | None = None,
    _preview_only: bool = False,
):
    """The existing native compiler, returning immutable values and argv together.

    This is shared by preview, local/remote launch and saved-job prewarming;
    transport adapters must not reconstruct its settings from rendered argv.
    """
    from component_runtime import NativeInvocation, NativeInvocationPreview, GeneratedInput
    from copy import deepcopy
    if type(_preview_only) is not bool or (_preview_only and execution_context is not None):
        raise ValueError('native preview cannot carry an execution reservation')
    if _preview_only:
        if params.get('gpu_id') not in (None, [], ()):
            raise ValueError('native preview cannot carry physical GPU bindings')
        raw_gpu_ids = params.get('gpu_ids')
        if raw_gpu_ids not in (None, [], ()) and not (
            model_id == 'boltz_cp_experimental' and isinstance(raw_gpu_ids, str)
        ):
            raise ValueError('native preview cannot carry physical GPU bindings')
    requested_snapshot = deepcopy(params if requested_params is None else requested_params)
    params = deepcopy(params)
    if (model_id, mode) == ('template_structure_prediction', 'structure_prediction'):
        from services.job_requests import structure_template_target
        model_id, mode, params = structure_template_target(params)
    if execution_context is not None:
        if not isinstance(execution_context, NativeCompilerExecutionContext):
            raise ValueError('native compiler requires typed execution context')
        if params.get('gpu_id') not in (None, execution_context.gpu_id):
            raise ValueError('native compiler GPU conflicts with reservation')
        if execution_context.gpu_id is not None:
            params['gpu_id'] = execution_context.gpu_id
        params['anarcii_execution_mode'] = execution_context.anarcii_execution_mode
        params.pop('anarcii_gpu_id', None)
        if execution_context.anarcii_gpu_id is not None:
            params['anarcii_gpu_id'] = execution_context.anarcii_gpu_id
    native_parameters: Dict[str, Any] = {}
    generated_inputs = []

    def plan_input(path: Path, payload: bytes) -> None:
        relative = path.absolute().relative_to(Path(output_dir).absolute()).as_posix()
        generated_inputs.append(GeneratedInput(relative, payload))

    selected_generator = ((params.get('generator') or 'rfd4_proteina')
        if model_id == 'protein_modification_experimental' and mode == 'de_novo_design' else model_id)
    if selected_generator in {'rfd4_proteina', 'complexa'}:
        native_mode = mode if selected_generator == model_id else 'generate'
        if selected_generator == 'rfd4_proteina':
            from services.rfd4_proteina import bind_for_job
        else:
            from services.complexa import bind_for_job
        params, native_inputs = bind_for_job(native_mode, params, output_dir)
        generated_inputs.extend(native_inputs)
        request_key = 'rfd4_request' if selected_generator == 'rfd4_proteina' else 'complexa_request'
        native_parameters[request_key] = deepcopy(params[request_key])

    if model_id == 'laproteina' and mode == 'evaluate':
        from services.laproteina_evaluation import bind_for_job, REQUEST_FIELD
        params, native_inputs = bind_for_job(mode, params, output_dir)
        generated_inputs.extend(native_inputs)
        native_parameters[REQUEST_FIELD] = deepcopy(params[REQUEST_FIELD])

    def bind_fampnn_declaration(command, value) -> None:
        # The same existing producer-owned biological declaration transport is
        # used by public and selected-parent callers; never inline large JSON.
        declaration_bytes = json.dumps(value, allow_nan=False, sort_keys=True).encode('utf-8')
        declaration_path = Path(output_dir) / '.fampnn-analysis-declaration.json'
        plan_input(declaration_path, declaration_bytes)
        declaration_sha = hashlib.sha256(declaration_bytes).hexdigest()
        command.extend(['--fampnn_analysis_declaration_path', str(declaration_path),
                        '--fampnn_analysis_declaration_sha256', declaration_sha])
        native_parameters['fampnn_analysis_declaration_path'] = str(declaration_path)
        native_parameters['fampnn_analysis_declaration_sha256'] = declaration_sha

    def finish_command(command, entrypoint: Optional[str] = None):
        from dataclasses import replace
        from component_runtime import SelectedExecutionPlan, SourceIdentity
        from model_registry import selected_execution_metadata
        from paths import get_code_root

        resolved_entrypoint = entrypoint if entrypoint is not None else workflow_entrypoint
        fields: dict[str, Any] = dict(model_id=model_id, mode=mode, requested=requested_snapshot,
                      effective=params, native_parameters=native_parameters,
                      entrypoint=resolved_entrypoint, generated_inputs=generated_inputs)
        if _preview_only:
            # Do not expose partially bound argv as an executable invocation.
            invocation = NativeInvocationPreview.capture(**fields)
        else:
            invocation = NativeInvocation.capture(**fields,
                command=[os.fspath(value) if isinstance(value, os.PathLike) else value for value in command])
        # The Job owner already captures and subsequently rechecks its source.
        # Reuse that immutable origin; never add a third Git probe or feed the
        # metadata-only request identity into scientific legacy flags.
        source = source_identity or SourceIdentity.from_checkout(get_code_root())
        if requested_identity_json is not None:
            invocation = replace(invocation, requested_json=requested_identity_json)
        metadata_settings = _native_plan_metadata_settings(model_id, params)
        plan = build_selected_execution_plan(model_id=model_id, mode=mode,
            entrypoint=resolved_entrypoint, requested=invocation.requested_json,
            effective=invocation.effective_json, native_parameters=invocation.native_parameters_json,
            source_identity=source, metadata_settings=metadata_settings,
            profiles=tuple(command[command.index('-profile') + 1].split(','))
                if '-profile' in command else ())
        return replace(invocation, source_identity=source, execution_plan=plan)

    from services.msa_policy import apply_msa_policy
    params = apply_msa_policy(model_id, params)
    # Controller execution metadata is not a scientific Nextflow parameter.
    from services.execution_ownership import strip_execution_metadata
    from services.resource_usage_evidence import strip_resource_execution_metadata
    params = strip_resource_execution_metadata(strip_execution_metadata(params))
    params.pop("remote_result_policy", None)
    params.pop("execution_policy", None)
    # Only the persisted launch owner may add this transport after compilation.
    params.pop('protenix_prepared_msa_dir', None)
    params.pop('protenix_prepared_msa_sha256', None)
    params.pop('opendde_prepared_msa_dir', None)
    params.pop('opendde_prepared_msa_sha256', None)
    params.pop('boltz_launch_authority_base64', None)
    params.pop('boltz_launch_authority_path', None)
    params.pop('boltz_launch_authority_sha256', None)
    if model_id == 'boltz2':
        params.pop('protein_science_contract_revision', None)
    # Internal transport, never an operator parameter. The pending trusted Job
    # provenance join must supply the original pre-registry request separately;
    # normalized launch params cannot establish which values were requested.
    params.pop('esmf_requested_settings_json', None)
    if 'core_protein_scientific_contract' in params and requested_params is not None:
        if not isinstance(requested_params, dict):
            raise ValueError('request provenance must be an object')
        params['esmf_requested_settings_json'] = json.dumps(requested_params, allow_nan=False, sort_keys=True)

    if (
        str(model_id or "").strip().lower() == "protein_modification_experimental"
        and str(mode or "").strip().lower() == "region_redesign"
    ):
        params = normalize_plr_structure_validators(params)

    if str(model_id or "").strip() == "conformational_mapping":
        return _compile_conformational_mapping_invocation(
            model_id=model_id,
            mode=mode,
            params=params,
            output_dir=output_dir,
            job_id=job_id,
            native_parameters=native_parameters,
            plan_input=plan_input,
            finish_command=finish_command,
            _preview_only=_preview_only,
        )

    if str(model_id or "").strip() in {"family_msa_protein", "family_msa_nucleic"}:
        from services.family_msa.remote import REQUEST_SUBDIR, build_remote_family_msa_inputs

        if str(mode or "").strip() != "family_msa":
            raise ValueError(f"{model_id} supports only mode=family_msa")
        staged_files, _ = build_remote_family_msa_inputs(params)
        request_dir = Path(os.path.abspath(str(output_dir))) / REQUEST_SUBDIR
        for relative_name, payload_bytes in sorted(staged_files.items()):
            plan_input(request_dir / relative_name, payload_bytes)
        family_entrypoint = MODEL_MODE_WORKFLOW_ENTRYPOINTS[(str(model_id).strip(), "family_msa")]
        family_cmd = [
            resolve_nextflow_executable(),
            "run",
            family_entrypoint,
            "-profile",
            "workstation_ryzen7960x",
            "-w",
            str(get_work_dir()),
            "--out_dir",
            str(output_dir),
            "--family_msa_request_dir",
            str(request_dir),
        ]
        if job_id:
            family_cmd.extend(["--job_id", str(job_id)])
        native_parameters.update(
            out_dir=str(output_dir),
            family_msa_request_dir=str(request_dir),
            **({"job_id": str(job_id)} if job_id else {}),
        )
        return finish_command(family_cmd, entrypoint=family_entrypoint)

    normalized_model_id = str(model_id or "").strip().lower()
    normalized_mode = str(mode or "").strip().lower()
    if normalized_model_id == "molecular_dynamics" and normalized_mode == "analyze":
        if params.get("gpu_id") not in (None, "") or params.get("pinned_gpus") not in (None, "", []):
            raise ValueError("Molecular-dynamics analysis is CPU-only and rejects GPU assignment")
    if normalized_model_id == "bind" + "craft":
        raise ValueError("This retired workflow has been permanently removed")
    if normalized_model_id == "caliby_experimental" and normalized_mode not in CALIBY_NATIVE_MODES:
        raise ValueError("Historical Caliby design mode remains retired")
    if normalized_model_id == "protein_modification_experimental" and normalized_mode == "iterative_binder_design":
        raise ValueError("Unsupported protein modification mode: iterative_binder_design")

    is_generic_sequence_command = (model_id, mode) in PUBLIC_SEQUENCE_MODES
    definition = None
    if model_id in {'binder_refinement', 'caliby_binder'}:
        from model_registry import get_registry
        definition = get_registry().get_internal_model_definition(model_id)
        if definition is not None:
            # Selected wrappers must not inherit the legacy parent profile's
            # active stages or defaults. Use their one model-owned definition.
            for field in definition.params:
                if field.default is not None:
                    protein = params.get('ppiflow_task') == 'protein_binder_partial'
                    if field.name.startswith('ppiflow_protein_') and not protein:
                        continue
                    if protein and (field.name in {'framework_type', 'cdr_positions_by_loop', 'manual_cdr_definitions'} or field.name.startswith(('ppiflow_region', 'ppiflow_selected', 'ppiflow_retry'))):
                        continue
                    params.setdefault(field.name, deepcopy(field.default))
            if model_id == 'binder_refinement':
                from services.ppiflow_partial import apply_partial_defaults
                apply_partial_defaults(params)
    if model_id in {'fampnn', 'proteinmpnn'} and not is_generic_sequence_command:
        raise ValueError('Unsupported public sequence-design model/mode')
    if is_generic_sequence_command:
        from model_registry import get_registry
        # A replay may contain the preceding materialized settings path. This
        # is compiler-owned transport, rebound below, never operator science.
        params.pop('sequence_design_settings_path', None)
        definition = get_registry().get_model(model_id)
        if definition is None or not definition.enabled:
            raise ValueError('Public sequence-design model is unavailable')
        for key, value in (('sequence_design_engine', model_id), ('sequence_design_mode', mode)):
            if key in params and params[key] != value:
                raise ValueError('Sequence-design selection conflicts with its model/mode')
            params[key] = value
        for field in definition.params:
            if field.default is not None:
                params.setdefault(field.name, deepcopy(field.default))
        if not params.get('input_pdb'):
            raise ValueError('Public sequence design requires input_pdb')

    # DEBUG: Log all params to trace complex_components
    logger.info(f"build_nextflow_command received params keys: {list(params.keys())}")
    if 'complex_components' in params:
        logger.info(f"complex_components found with {len(params['complex_components'])} items")
    else:
        logger.debug("complex_components not present; treating launch as sequence-only unless model-specific preprocessing adds complex inputs")

    def resolve_structure_prediction_profile(pred_method: object) -> str:
        normalized = str(pred_method or 'boltz').strip().lower()
        if normalized == 'protenix':
            return 'protenix'
        if normalized == 'opendde':
            return 'opendde'
        if normalized == 'esmfold2':
            return 'esmfold2'
        return 'boltz'

    structure_prediction_profile = resolve_structure_prediction_profile(params.get('pred_method'))

    # Mode to profile mapping for modes that need translation
    mode_to_profile = {
        # structure_validation and structure_prediction use pred_method
        'structure_validation': structure_prediction_profile,
        'structure_prediction': structure_prediction_profile,
        # DNA polymerase template
        'dna_polymerase': 'fampnn_predict',
    }

    # Model + mode to profile mapping (for API-driven jobs)
    model_mode_to_profile = {
        ('protonpottsmpnn', 'redesign'): 'protonpottsmpnn_design',
        ('pytorch_frustratometer', 'analyze'): 'frustratometer_analysis',
        **{pair: 'protein_sequence_design' for pair in PUBLIC_SEQUENCE_MODES},
        ('boltz2', 'predict'): 'boltz',
        ('boltz2', 'complex'): 'boltz',
        ('opendde', 'predict'): 'opendde',
        ('opendde', 'complex'): 'opendde',
        ('opendde', 'design_backbone'): 'opendde',

        # Mutagenesis batch workflow - routes to boltz for structure prediction
        ('mutagenesis', 'batch_predict'): 'boltz',
        # De Novo Binder Design workflow uses Boltz-2 as its structure predictor.
        ('antibody_denovo', ANTIBODY_DENOVO_PIPELINE): 'boltz',
        ('antibody_denovo', ANTIBODY_REFINEMENT_PIPELINE): 'boltz',
        ('antibody_denovo', 'default'): 'boltz',
        ('template_antibody_denovo', ANTIBODY_DENOVO_PIPELINE): 'boltz',
        ('template_antibody_denovo', ANTIBODY_REFINEMENT_PIPELINE): 'boltz',
        ('template_antibody_denovo', 'default'): 'boltz',
        # Batch antibody validation jobs.
        ('antibody_child', 'validation_batch'): 'boltz',
        # FAMPNN child jobs (sequence design - spawned by orchestrator)
        ('fampnn_child', 'sequence_design'): 'fampnn_predict',
        ('protein_modification_experimental', 'de_novo_design'): 'workstation_ryzen7960x',
        ('protein_modification_experimental', 'region_redesign'): 'workstation_ryzen7960x',

        ('boltz_cp_experimental', 'design'): 'boltz_cp_experimental',
        ('molecular_dynamics', 'simulate'): 'molecular_dynamics_coordinator',
        ('molecular_dynamics', 'replica'): 'molecular_dynamics',
        ('molecular_dynamics', 'analyze'): 'molecular_dynamics_analysis',
        **{('bindcraft2', native_mode): 'bindcraft2'
           for native_mode in ('campaign', *BC2_NATIVE_ACTIONS)},
        ('binder_refinement', 'refine'): 'maturation_child',
        ('caliby_binder', 'design'): 'protein_sequence_design',
        **{('caliby_experimental', native_mode): 'protein_sequence_design'
           for native_mode in CALIBY_NATIVE_MODES},
        **{('boltzgen', generation_mode): 'boltzgen'
           for generation_mode in ('protein_binder', 'peptide_binder', 'nanobody_binder', 'antibody_binder', 'ligand_binder', 'ntp_binder', 'scaffold_around_ligand', 'backbone_docking')},
        **{('ppiflow', generation_mode): 'workstation_ryzen7960x'
           for generation_mode in ('protein_binder', 'antibody_binder', 'nanobody_binder')},
        ('ligandmpnn', 'interface_context'): 'ligandmpnn_interface_context',
        **{('ligandmpnn', native_mode): 'protein_sequence_design'
           for native_mode in LIGANDMPNN_DESIGN_MODES},
        ('laproteina', 'evaluate'): 'workstation_ryzen7960x',
        ('esmfold2', 'blind_pose'): 'esmfold2',
        ('esmfold2', 'predict'): 'esmfold2',
        ('esmfold2', 'complex'): 'esmfold2',
        # Nanopore/ONT product workflows: live device control is outside Nextflow;
        # these modes analyze existing POD5/FAST5/FASTQ/BAM outputs.
        ('nanopore', 'basecall_dna'): 'ont_basecall_dna',
        ('nanopore', 'basecall_rna'): 'ont_basecall_rna',
        ('nanopore', 'plasmid_qc'): 'ont_plasmid_qc',
        ('nanopore', 'construct_screening'): 'ont_construct_screening',
        ('nanopore', 'methylation_analysis'): 'ont_methylation_analysis',
        ('nanopore', 'fastq_qc'): 'ont_fastq_qc',
        ('nanopore', 'pooled_reference_assignment'): 'ont_pooled_reference_assignment',
        ('nanopore', 'wf_clone_validation'): 'wf_clone_validation',
        ('nanopore', 'clone_validation'): 'wf_clone_validation',
        ('nanopore', 'wf_bacterial_genomes'): 'wf_bacterial_genomes',
        ('nanopore', 'bacterial_genomes'): 'wf_bacterial_genomes',
        ('nanopore', 'wf_amplicon'): 'wf_amplicon',
        ('nanopore', 'amplicon'): 'wf_amplicon',
        ('nanopore', 'wf_aav_qc'): 'wf_aav_qc',
        ('nanopore', 'aav_qc'): 'wf_aav_qc',
        ('nanopore', 'wf_metagenomics'): 'wf_metagenomics',
        ('nanopore', 'metagenomics'): 'wf_metagenomics',
        ('nanopore', 'wf_16s'): 'wf_16s',
        ('nanopore', '16s'): 'wf_16s',
        ('nanopore', 'wf_transcriptomes'): 'wf_transcriptomes',
        ('nanopore', 'transcriptomes'): 'wf_transcriptomes',
        ('nanopore', 'wf_single_cell'): 'wf_single_cell',
        ('nanopore', 'single_cell'): 'wf_single_cell',
        ('nanopore', 'wf_human_variation'): 'wf_human_variation',
        ('nanopore', 'human_variation'): 'wf_human_variation',
        ('nanopore', 'wf_somatic_variation'): 'wf_somatic_variation',
        ('nanopore', 'somatic_variation'): 'wf_somatic_variation',
        # Protenix structure prediction
        ('protenix', 'predict'): 'protenix',
        ('protenix', 'complex'): 'protenix',
        # Existing native generators, admitted through the antibody parent.
        ('antibody_denovo', 'nanobody_binder'): 'boltzgen',
        ('antibody_denovo', 'generator_backbone_refine'): 'boltz',
    }

    def resolve_antibody_validation_profile(default_profile: str) -> str:
        antibody_modes = {
            ('antibody_denovo', ANTIBODY_DENOVO_PIPELINE),
            ('antibody_denovo', ANTIBODY_REFINEMENT_PIPELINE),
            ('antibody_denovo', 'default'),
            ('template_antibody_denovo', ANTIBODY_DENOVO_PIPELINE),
            ('template_antibody_denovo', ANTIBODY_REFINEMENT_PIPELINE),
            ('template_antibody_denovo', 'default'),
            ('antibody_child', 'validation_batch'),
        }
        if (model_id, mode) not in antibody_modes:
            return default_profile

        validator = str(
            params.get('structure_validator')
            or params.get('validation_predictor')
            or params.get('pred_method')
            or 'boltz2'
        ).strip().lower()
        if validator == 'boltz':
            validator = 'boltz2'
        if validator == 'protenix':
            return 'protenix'
        if validator == 'esmfold2':
            return 'esmfold2'
        if validator in {'opendde', 'opendde_v2', 'opendde_v2_co'}:
            return 'opendde'
        return 'boltz'
    
    # Determine profile based on model and mode
    if (model_id, mode) in model_mode_to_profile:
        effective_profile = model_mode_to_profile[(model_id, mode)]
    elif mode in mode_to_profile:
        effective_profile = mode_to_profile[mode]
    else:
        effective_profile = mode

    if (
        model_id == 'protein_modification_experimental'
        and mode == 'de_novo_design'
        and str(params.get('generator') or 'rfd4_proteina').strip().lower()
        in {'disco', 'laproteina', 'opendde_co'}
    ):
        effective_profile = 'workstation_ryzen7960x'

    selected_generator = ((params.get('generator') or 'rfd4_proteina')
        if model_id == 'protein_modification_experimental' and mode == 'de_novo_design' else model_id)
    if selected_generator in {'rfd4_proteina', 'complexa'}:
        effective_profile = 'workstation_ryzen7960x'
        from paths import default_weight_location
        if selected_generator == 'rfd4_proteina':
            from services.colabfold_cuda_policy import is_colabfold_cuda_enabled_for
            if not is_colabfold_cuda_enabled_for('rfd4_proteina', params):
                params.setdefault('rfd4_proteina_bundle', str(default_weight_location('rfd4-proteina', params.get('weights_root'))))
        else:
            params.setdefault('complexa_weights_dir', str(default_weight_location('complexa', params.get('weights_root'))))

    effective_profile = resolve_antibody_validation_profile(effective_profile)

    uses_protenix = (
        model_id == 'protenix'
        or effective_profile == 'protenix'
        or str(params.get('pred_method') or '').strip().lower() in {'protenix', 'boltz_protenix'}
        or str(params.get('structure_validator') or '').strip().lower() == 'protenix'
        or str(params.get('predictor') or '').strip().lower() == 'protenix'
    )
    if uses_protenix:
        selected_protenix_model = str(params.get('protenix_model_weights') or 'protenix-v2').strip()
        if selected_protenix_model != 'protenix-v2':
            raise ValueError(
                'Protenix is pinned to V2 weights; protenix_model_weights must be protenix-v2'
            )
        params['protenix_model_weights'] = 'protenix-v2'
        if model_id in {'boltz2', 'protenix'} and mode in {'predict', 'complex'}:
            params.setdefault('pred_method', 'protenix')
        elif params.get('pred_method') != 'boltz_protenix':
            params['pred_method'] = 'protenix'

    is_opendde_co_generator = (
        model_id == 'protein_modification_experimental'
        and mode == 'de_novo_design'
        and str(params.get('generator') or '').strip().lower() == 'opendde_co'
    )
    uses_opendde = (
        model_id == 'opendde'
        or effective_profile == 'opendde'
        or str(params.get('pred_method') or '').strip().lower() in {'opendde', 'opendde_v2', 'opendde_v2_co'}
        or str(params.get('structure_validator') or '').strip().lower() in {'opendde', 'opendde_v2', 'opendde_v2_co'}
        or str(params.get('pcad_backend') or '').strip().lower() == 'opendde_co'
        or is_opendde_co_generator
        or 'opendde_v2' in (params.get('structure_validators') or [])
    )
    is_opendde_backbone_design = (
        (model_id == 'opendde' and mode == 'design_backbone')
        or is_opendde_co_generator
        or str(params.get('pcad_backend') or '').strip().lower() == 'opendde_co'
    )
    if uses_opendde:
        from scripts.opendde_chemistry import validate_checkpoint_name
        _co_nested: dict[str, Any] = {}
        if is_opendde_backbone_design:
            _raw_co_settings = params.get('pcad_opendde_co_settings_json')
            if isinstance(_raw_co_settings, str) and _raw_co_settings.strip():
                try:
                    _parsed_co = json.loads(_raw_co_settings)
                    if isinstance(_parsed_co, dict):
                        _co_nested = _parsed_co
                except ValueError as exc:
                    raise ValueError(f'Invalid pcad_opendde_co_settings_json: {exc}') from exc
            elif isinstance(_raw_co_settings, dict):
                _co_nested = _raw_co_settings

        if is_opendde_backbone_design:
            from scripts.opendde_backbone_design import validate_design_checkpoint
            if params.get('opendde_checkpoint') is not None and str(params.get('opendde_checkpoint')).strip():
                validate_design_checkpoint(params.get('opendde_checkpoint'))
            if _co_nested.get('opendde_checkpoint') is not None and str(_co_nested.get('opendde_checkpoint')).strip():
                validate_design_checkpoint(_co_nested.get('opendde_checkpoint'))
            selected_opendde_ckpt = 'opendde_v2_co'
            params['opendde_checkpoint'] = selected_opendde_ckpt
            params.setdefault('pcad_backend', 'opendde_co')
        else:
            selected_opendde_ckpt = validate_checkpoint_name(params.get('opendde_checkpoint') or 'opendde_v2')
            params['opendde_checkpoint'] = selected_opendde_ckpt

        if params.get('opendde_msa_backend') is not None:
            params['opendde_msa_backend'] = _normalize_opendde_msa_backend(params.get('opendde_msa_backend')) or (
                'none' if is_opendde_backbone_design else 'auto'
            )
        nested_msa_backend = _co_nested.get('opendde_msa_backend') if is_opendde_backbone_design else None
        if nested_msa_backend is not None:
            nested_msa_backend = _normalize_opendde_msa_backend(nested_msa_backend)
        effective_msa_backend = (
            nested_msa_backend
            if nested_msa_backend
            else (
                str(params.get('opendde_msa_backend') or '').strip().lower()
                or ('' if is_opendde_backbone_design else 'auto')
            )
        )
        if params.get('opendde_layernorm_type') is not None:
            top_layernorm = str(params.get('opendde_layernorm_type') or 'torch').strip().lower()
            if top_layernorm not in {'torch', 'fast_layernorm'}:
                raise ValueError(
                    f'Unsupported opendde_layernorm_type: {top_layernorm!r}; expected torch or fast_layernorm'
                )
        raw_layernorm = (
            _co_nested.get('opendde_layernorm_type')
            if is_opendde_backbone_design and _co_nested.get('opendde_layernorm_type') is not None
            else params.get('opendde_layernorm_type')
        )
        opendde_layernorm = str(raw_layernorm or 'torch').strip().lower()
        if opendde_layernorm not in {'torch', 'fast_layernorm'}:
            raise ValueError(
                f'Unsupported opendde_layernorm_type: {opendde_layernorm!r}; expected torch or fast_layernorm'
            )
        if params.get('opendde_layernorm_type') is not None:
            params['opendde_layernorm_type'] = opendde_layernorm

        default_use_msa = not is_opendde_backbone_design
        raw_use_msa = (
            _co_nested['opendde_use_msa']
            if is_opendde_backbone_design and _co_nested.get('opendde_use_msa') is not None
            else params.get('opendde_use_msa', default_use_msa)
        )
        effective_use_msa = _coerce_bool(raw_use_msa, default=default_use_msa) and effective_msa_backend != 'none'
        raw_use_rna_msa = (
            _co_nested['opendde_use_rna_msa']
            if is_opendde_backbone_design and _co_nested.get('opendde_use_rna_msa') is not None
            else params.get('opendde_use_rna_msa', False)
        )
        if _coerce_bool(raw_use_rna_msa, default=False) and not effective_use_msa:
            raise ValueError(
                'OpenDDE v2 RNA MSA (opendde_use_rna_msa=true) requires opendde_use_msa=true and opendde_msa_backend != none'
            )
        opendde_dtype = str(params.get('opendde_dtype') or 'bf16').strip().lower()
        if opendde_dtype not in {'bf16', 'fp32'}:
            raise ValueError(f'Unsupported opendde_dtype: {opendde_dtype!r}; expected bf16 or fp32')
        opendde_kernel_mode = str(params.get('opendde_kernel_mode') or 'auto').strip()
        if opendde_kernel_mode not in {'auto', '1', '0', 'torch', 'triton', 'cuEquivariance', 'layernorm', 'all'}:
            raise ValueError(f'Unsupported opendde_kernel_mode: {opendde_kernel_mode!r}')
        opendde_numeric_mode = str(params.get('opendde_numeric_mode') or 'default').strip().lower()
        if opendde_numeric_mode not in {'default', 'compat'}:
            raise ValueError(f'Unsupported opendde_numeric_mode: {opendde_numeric_mode!r}')
        opendde_triatt = str(params.get('opendde_triatt_kernel') or 'auto').strip().lower()
        if opendde_triatt not in {'auto', 'torch', 'triattention', 'cuequivariance', 'deepspeed'}:
            raise ValueError(f'Unsupported opendde_triatt_kernel: {opendde_triatt!r}')
        opendde_trimul = str(params.get('opendde_trimul_kernel') or 'auto').strip().lower()
        if opendde_trimul not in {'auto', 'torch', 'cuequivariance'}:
            raise ValueError(f'Unsupported opendde_trimul_kernel: {opendde_trimul!r}')
        raw_cp = params.get('opendde_cp_size', 1)
        if isinstance(raw_cp, bool) or not isinstance(raw_cp, int) or not 1 <= raw_cp <= 8:
            raise ValueError(f'opendde_cp_size must be an integer between 1 and 8, got {raw_cp!r}')
        raw_rigid = params.get('opendde_tfg_rigid')
        if raw_rigid is not None:
            items = raw_rigid if isinstance(raw_rigid, list) else str(raw_rigid).split(',')
            for entry in items:
                tok = str(entry).strip()
                if tok and '=' not in tok:
                    raise ValueError(f'Invalid opendde_tfg_rigid entry {tok!r}; expected KEY=VALUE')
        if (model_id == 'opendde' and mode in {'predict', 'complex'}) or str(params.get('pred_method') or '').strip().lower() in {'opendde', 'opendde_v2', 'opendde_v2_co'}:
            params['pred_method'] = 'opendde'

    from services.ont_ngs_contract import EPI2ME_LABS_WORKFLOW_IDS, EPI2ME_LOCK_PATHS
    if model_id == 'nanopore' or str(effective_profile).startswith('ont_') or effective_profile == 'nanopore_methylation' or effective_profile in EPI2ME_LABS_WORKFLOW_IDS:
        effective_profile = resolve_ont_workflow_alias(effective_profile)
        _already_normalized = (
            params.get('ont_workflow_id') == effective_profile
            and params.get('manifest_contract') == 'sequence_qc.manifest.v1'
            and (effective_profile == 'ont_fastq_qc' or bool(params.get('dorado_resolved_model_id')))
        )
        params = dict(params) if _already_normalized else normalize_ont_launch_params(effective_profile, params)
        params['workflow_id'] = effective_profile
        # Server-generated from the selected publication/owned POD5 version.
        params.pop('dorado_input_binding_json', None)
        if (params.get('pod5_dir') and
                (params.get('ont_input_mode') or params.get('input_mode') or 'pod5') == 'pod5'):
            from services.ont_submission_trust import dorado_preflight_parameters
            params.update(dorado_preflight_parameters(params))
        if (effective_profile == 'wf_clone_validation' or
                (effective_profile == 'ont_construct_screening' and params.get('run_assembly') is True)):
            from scripts.validate_wf_clone_runtime import resolve_nextflow_home
            # Carry the installed engine selection into the plan and argv. The
            # task must not invent a different cache after inventory selected it.
            params['wf_clone_nxf_home'] = str(resolve_nextflow_home(params.get('wf_clone_nxf_home')))
        if effective_profile in EPI2ME_LABS_WORKFLOW_IDS:
            from scripts.validate_epi2me_runtime import resolve_nextflow_home as resolve_epi2me_nxf_home
            params['epi2me_workflow_id'] = effective_profile
            params['epi2me_runtime_lock'] = str(EPI2ME_LOCK_PATHS[effective_profile])
            params['epi2me_nxf_home'] = str(resolve_epi2me_nxf_home(params.get('epi2me_nxf_home')))
    is_fastq_only_ont_command = (
        effective_profile == 'ont_fastq_qc'
        and str(params.get('ont_input_mode') or params.get('input_mode') or '').strip() == 'fastq'
    )

    if model_id == 'molecular_dynamics' and mode in {'simulate', 'replica'}:
        from paths import get_container_dir, get_md_preparation_runtime_lock
        from services.md.chemistry_catalog import (
            DEFAULT_GROMACS_IMAGE,
            effective_preparation_owner,
            md_preparation_needs_container,
            resolve_md_engine_image,
            runtime_image_name_for_config,
        )
        cfg = _native_plan_metadata_settings(model_id, params).get('md_config')
        if isinstance(cfg, dict):
            if mode == 'simulate':
                owner = effective_preparation_owner(cfg)
                needs_prep = md_preparation_needs_container(cfg)
                params['md_preparation_owner'] = owner or 'prepared'
                params['md_preparation_needs_container'] = needs_prep
                if needs_prep:
                    params['md_preparation_runtime_lock'] = str(get_md_preparation_runtime_lock())
            if not params.get('md_gromacs_container'):
                image_name = runtime_image_name_for_config(cfg)
                resolved_engine_image = resolve_md_engine_image(image_name)
                if resolved_engine_image is not None:
                    params['md_gromacs_container'] = str(resolved_engine_image)
                elif image_name != DEFAULT_GROMACS_IMAGE:
                    params['md_gromacs_container'] = str(get_container_dir() / image_name)

    if model_id == 'molecular_dynamics' and params.get('md_job_config'):
        params = dict(params)
        params.setdefault(
            'md_input_root',
            str(Path(str(params['md_job_config'])).expanduser().resolve().parent),
        )
        if mode == 'simulate' and params.get('gpu_id') is not None:
            # Bind execution, not the saved requested science. The preparation
            # task passes this physical identity into shared replica expansion;
            # each engine's existing singleton namespace still runs logical 0.
            bound = _native_plan_metadata_settings(model_id, params)['md_config']
            bound['execution'] = {**bound.get('execution', {}),
                                  'gpu_id': str(params['gpu_id'])}
            execution_path = Path(output_dir) / 'inputs' / 'md_execution_config.json'
            plan_input(execution_path, (json.dumps(bound, sort_keys=True) + '\n').encode('utf-8'))
            params['md_job_config'] = str(execution_path)
            # Metadata consumes the compiler-owned bytes before materialization,
            # including fresh production continuation collector generations.
            params['md_config'] = bound
    
    # Handle GPU priority forcing
    gpu_priority = params.get('gpu_priority', 'auto')
    
    if effective_profile in EPI2ME_LABS_WORKFLOW_IDS:
        profile = 'wf_clone_validation,workstation_ryzen7960x'
    else:
        profile = (effective_profile if effective_profile == 'workstation_ryzen7960x'
                   else f"{effective_profile},workstation_ryzen7960x")

    if model_id == 'molecular_dynamics':
        profile = {
            "simulate": "molecular_dynamics_coordinator,workstation_ryzen7960x",
            "analyze": "molecular_dynamics_analysis,workstation_ryzen7960x",
        }.get(mode, "molecular_dynamics_experimental,workstation_ryzen7960x")
    

    workflow_entrypoint = resolve_nextflow_entrypoint(
        effective_profile=effective_profile,
        model_id=model_id,
        mode=mode,
        params=params,
    )

    explicit_data_root = params.get("data_root")
    if not explicit_data_root:
        env_data_root = os.getenv("BMS_DATA")
        if env_data_root:
            explicit_data_root = env_data_root
        else:
            out_path = Path(output_dir).expanduser()
            for candidate in [out_path] + list(out_path.parents):
                if candidate.name == "bms_results":
                    explicit_data_root = str(candidate.parent)
                    break
    if not explicit_data_root:
        explicit_data_root = str(get_data_root())

    explicit_code_root = params.get("code_root") or os.getenv("BMS_HOME") or str(get_code_root())

    explicit_weights_root = params.get("weights_root") or os.getenv("BMS_WEIGHTS") or str(get_weights_root())
    explicit_msa_db = None if is_fastq_only_ont_command else (params.get("msa_local_db") or os.getenv("BMS_COLABFOLD_DB") or str(get_colabfold_db()))
    explicit_msa_cache = None if is_fastq_only_ont_command else (params.get("msa_cache_dir") or os.getenv("BMS_MSA_CACHE") or str(get_msa_cache_dir()))
    explicit_work_dir = params.get("work_dir") or os.getenv("BMS_WORK") or str(get_work_dir())
    explicit_container_dir = (
        params.get("container_dir")
        or os.getenv("BMS_CONTAINER_DIR")
        or str(Path(explicit_data_root) / "apptainer")
    )
    explicit_rfd_models = params.get("rfd_models") or os.getenv("BMS_RFD_MODELS") or str(get_rfd_models_dir())
    explicit_boltz_models = params.get("boltz_models") or os.getenv("BMS_BOLTZ_MODELS") or str(Path(explicit_weights_root) / "boltz")
    explicit_alphafold_params = params.get("alphafold_params") or str(Path(explicit_weights_root) / "alphafold" / "params")

    
    # Base command
    # Base command logic with Resumption support
    nextflow_executable = resolve_nextflow_executable()
    resume_work_dir = params.get('resume_work_dir')
    if resume_work_dir:
        logger.info(f"Resuming job using work dir: {resume_work_dir}")
        cmd = [
            nextflow_executable, "run", workflow_entrypoint,
            "-profile", profile,
            "-w", resume_work_dir,
            "-resume",
            "--out_dir", output_dir,
        ]
        # Log the resume_source_dir if set (for NXF_CACHE_DIR tracing)
        if params.get('resume_source_dir'):
            logger.info(f"Resume cache source: {params['resume_source_dir']}")
    else:
        cmd = [
            nextflow_executable, "run", workflow_entrypoint,
            "-profile", profile,
            "-w", str(explicit_work_dir),
            "--out_dir", output_dir,
        ]
    
    # Native workflows under workflows/ use the common source-root Groovy
    # library, not workflows/lib. Carry it in the real shared invocation.
    cmd.extend(['-lib', str(Path(explicit_code_root) / 'lib')])

    # Add job_id for spawn-wait-collect tracking
    if job_id:
        cmd.extend(["--job_id", job_id])
        native_parameters['job_id'] = job_id
    native_parameters['out_dir'] = output_dir

    # Force core path params so moved data/model drives are always honored.
    # Only apply defaults when caller didn't explicitly provide a value.
    explicit_path_defaults = {
        "code_root": explicit_code_root,
        "data_root": explicit_data_root,
        "weights_root": explicit_weights_root,
        "container_dir": explicit_container_dir,
        "runtime_image_store": os.getenv("BMS_RUNTIME_IMAGE_STORE") or str(Path(explicit_container_dir) / ".image-store"),
        "rfd_models": explicit_rfd_models,
        "boltz_models": explicit_boltz_models,
        "alphafold_params": explicit_alphafold_params,
    }
    if (is_generic_sequence_command or model_id in {'binder_refinement', 'caliby_binder', 'caliby_experimental', 'ppiflow', 'boltzgen', 'protonpottsmpnn'}
            or model_id == 'ligandmpnn' and mode in LIGANDMPNN_DESIGN_MODES):
        # No diffusion, prediction or hosted/local MSA stage is selected by the
        # sequence-only wrapper. Do not demand their unselected input stores.
        for key in ('rfd_models', 'boltz_models', 'alphafold_params'):
            explicit_path_defaults.pop(key, None)
    if (not is_fastq_only_ont_command and not is_generic_sequence_command
            and model_id not in {'bindcraft2', 'binder_refinement', 'caliby_binder', 'caliby_experimental', 'ppiflow', 'boltzgen', 'protonpottsmpnn'}
            and not (model_id == 'ligandmpnn' and mode in LIGANDMPNN_DESIGN_MODES)
            and (model_id, mode) not in {('ligandmpnn', 'interface_context'),
                                         ('esmfold2', 'blind_pose')}):
        explicit_path_defaults.update({
            "msa_local_db": explicit_msa_db,
            "msa_cache_dir": explicit_msa_cache,
        })
    for key, value in explicit_path_defaults.items():
        if params.get(key) in (None, ""):
            cmd.extend([f"--{key}", str(value)])
            native_parameters[key] = str(value)

    native_override_result = _compile_native_model_overrides(
        model_id=model_id,
        mode=mode,
        params=params,
        output_dir=output_dir,
        cmd=cmd,
        native_parameters=native_parameters,
        plan_input=plan_input,
        finish_command=finish_command,
        bind_fampnn_declaration=bind_fampnn_declaration,
        explicit_container_dir=explicit_container_dir,
        explicit_weights_root=explicit_weights_root,
        explicit_path_defaults=explicit_path_defaults,
        is_generic_sequence_command=is_generic_sequence_command,
        definition=definition,
        _preview_only=_preview_only,
    )
    if native_override_result is not None:
        return native_override_result

    # Inject MSA GPU policy defaults when caller did not explicitly specify them.
    # Precedence:
    # 1) job params
    # 2) scheduler global MSA preference list
    try:
        if execution_context is not None:
            scheduler_cfg, global_cfg, overrides_cfg = {}, {}, {}
        elif is_fastq_only_ont_command:
            scheduler_cfg = {}
            global_cfg = {}
            overrides_cfg = {}
            params.pop("msa_preferred_gpus", None)
            params.pop("msa_excluded_gpus", None)
        else:
            from services.gpu_config import read_scheduler_config
            scheduler_cfg = read_scheduler_config() or {}
            global_cfg = scheduler_cfg.get("global", {}) if isinstance(scheduler_cfg, dict) else {}
            overrides_cfg = scheduler_cfg.get("overrides", {}) if isinstance(scheduler_cfg, dict) else {}

        if params.get("msa_preferred_gpus") in (None, ""):
            preferred_ids = []
            preferred_source = None
            if not preferred_ids:
                raw_preferred = global_cfg.get("msa_preferred_gpu_ids")
                seen_preferred = set()
                if isinstance(raw_preferred, list):
                    for gpu_id in raw_preferred:
                        try:
                            normalized_id = int(gpu_id)
                        except (TypeError, ValueError):
                            continue
                        if normalized_id in seen_preferred:
                            continue
                        seen_preferred.add(normalized_id)
                        preferred_ids.append(normalized_id)
                if preferred_ids:
                    preferred_source = "scheduler config"
            if preferred_ids:
                params["msa_preferred_gpus"] = preferred_ids
                logger.info(f"[MSA] Injected preferred GPUs from {preferred_source}: {params['msa_preferred_gpus']}")

        if params.get("msa_excluded_gpus") in (None, ""):
            excluded_ids = []
            if isinstance(overrides_cfg, dict):
                for gpu_key, override in overrides_cfg.items():
                    if not isinstance(override, dict) or not override.get("disabled", False):
                        continue
                    try:
                        excluded_ids.append(int(gpu_key))
                    except (TypeError, ValueError):
                        continue
            if excluded_ids:
                params["msa_excluded_gpus"] = sorted(set(excluded_ids))
                logger.info(f"[MSA] Injected excluded GPUs from scheduler config: {params['msa_excluded_gpus']}")

        preferred_ids = params.get("msa_preferred_gpus")
        excluded_ids = params.get("msa_excluded_gpus")
        if preferred_ids not in (None, "") and excluded_ids not in (None, ""):
            preferred_set = {
                int(gpu_id)
                for gpu_id in (preferred_ids if isinstance(preferred_ids, list) else str(preferred_ids).split(","))
                if str(gpu_id).strip()
            }
            excluded_set = {
                int(gpu_id)
                for gpu_id in (excluded_ids if isinstance(excluded_ids, list) else str(excluded_ids).split(","))
                if str(gpu_id).strip()
            }
            overlap = preferred_set & excluded_set
            if overlap:
                preferred_set -= overlap
                if preferred_set:
                    params["msa_preferred_gpus"] = sorted(preferred_set)
                else:
                    params.pop("msa_preferred_gpus", None)
                logger.info(
                    f"[MSA] Removed overlapping preferred/excluded GPU IDs {sorted(overlap)}; "
                    f"preferred now {params.get('msa_preferred_gpus')}"
                )
    except Exception as exc:
        logger.warning(f"[MSA] Could not load scheduler GPU policy defaults: {exc}")

    if is_fastq_only_ont_command:
        params.pop("anarcii_execution_mode", None)
        params.pop("anarcii_gpu_id", None)
    elif execution_context is None:
        try:
            from services.anarcii_runtime import (
                get_default_anarcii_mode,
                resolve_anarcii_runtime,
            )

            requested_anarcii_mode = params.get("anarcii_execution_mode") or get_default_anarcii_mode()
            anarcii_runtime = resolve_anarcii_runtime(
                requested_mode=requested_anarcii_mode,
                preferred_gpu=params.get("anarcii_gpu_id"),
                excluded_gpu_ids=params.get("msa_excluded_gpus"),
            )
            params["anarcii_execution_mode"] = anarcii_runtime.mode
            if anarcii_runtime.gpu_id is None:
                params.pop("anarcii_gpu_id", None)
            else:
                params["anarcii_gpu_id"] = anarcii_runtime.gpu_id
            logger.info(
                "[ANARCII] Launch runtime=%s gpu=%s (%s)",
                anarcii_runtime.mode,
                anarcii_runtime.gpu_id,
                anarcii_runtime.reason,
            )
        except Exception as exc:
            logger.warning(f"[ANARCII] Could not resolve runtime defaults: {exc}")
    
    # Map model-specific params to Nextflow params
    param_mapping = {
        # NOTE: BoltzGen-specific mappings (target_pdb, ligand_description, etc.)
        # are applied conditionally below for model_id == 'boltzgen' only.
        # They were previously here and broke other workflows!
        # Boltz-2 structure prediction params
        'boltz_recycling_steps': 'boltz_recycling_steps',
        'boltz_sampling_steps': 'boltz_sampling_steps',
        'boltz_num_samples': 'boltz_num_samples',
        'boltz_diffusion_samples': 'boltz_diffusion_samples',  # Alias for boltz_num_samples
        'boltz_max_parallel_samples': 'boltz_max_parallel_samples',
        'boltz_use_msa': 'boltz_use_msa',
        'boltz_method': 'boltz_method',
        'boltz_use_potentials': 'boltz_use_potentials',
        'boltz_step_scale': 'boltz_step_scale',
        'boltz_anchor_target': 'boltz_anchor_target',
        'boltz_anchor_strict': 'boltz_anchor_strict',
        'boltz_target_geometry_mode': 'boltz_target_geometry_mode',
        # Boltz-2 affinity prediction (quality feature)
        'boltz_predict_affinity': 'boltz_predict_affinity',
        'boltz_sampling_steps_affinity': 'boltz_sampling_steps_affinity',
        'boltz_diffusion_samples_affinity': 'boltz_diffusion_samples_affinity',
        'boltz_affinity_mw_correction': 'boltz_affinity_mw_correction',
        # Protenix structure prediction params
        'protenix_model_weights': 'protenix_model_weights',
        'protenix_seeds': 'protenix_seeds',
        'protenix_n_sample': 'protenix_n_sample',
        'protenix_n_step': 'protenix_n_step',
        'protenix_n_cycle': 'protenix_n_cycle',
        'protenix_use_msa': 'protenix_use_msa',
        'protenix_msa_backend': 'protenix_msa_backend',
        'protenix_use_template': 'protenix_use_template',
        'protenix_anchor_target': 'protenix_anchor_target',
        'protenix_anchor_strict': 'protenix_anchor_strict',
        'protenix_target_geometry_mode': 'protenix_target_geometry_mode',
        'protenix_enable_cache': 'protenix_enable_cache',
        'protenix_enable_fusion': 'protenix_enable_fusion',
        'protenix_auto_oom_retry': 'protenix_auto_oom_retry',
        'protenix_oom_retry_attempts': 'protenix_oom_retry_attempts',
        # OpenDDE v2 structure prediction params (strictly v2-only)
        'opendde_checkpoint': 'opendde_checkpoint',
        'opendde_seeds': 'opendde_seeds',
        'opendde_n_sample': 'opendde_n_sample',
        'opendde_n_step': 'opendde_n_step',
        'opendde_n_cycle': 'opendde_n_cycle',
        'opendde_dtype': 'opendde_dtype',
        'opendde_enable_cache': 'opendde_enable_cache',
        'opendde_enable_fusion': 'opendde_enable_fusion',
        'opendde_enable_tf32': 'opendde_enable_tf32',
        'opendde_deterministic': 'opendde_deterministic',
        'opendde_kernel_mode': 'opendde_kernel_mode',
        'opendde_low_memory': 'opendde_low_memory',
        'opendde_numeric_mode': 'opendde_numeric_mode',
        'opendde_triatt_kernel': 'opendde_triatt_kernel',
        'opendde_trimul_kernel': 'opendde_trimul_kernel',
        'opendde_use_msa': 'opendde_use_msa',
        'opendde_msa_backend': 'opendde_msa_backend',
        'opendde_use_template': 'opendde_use_template',
        'opendde_use_rna_msa': 'opendde_use_rna_msa',
        'opendde_layernorm_type': 'opendde_layernorm_type',
        'opendde_use_tfg_guidance': 'opendde_use_tfg_guidance',
        'opendde_tfg_rigid': 'opendde_tfg_rigid',
        'opendde_need_atom_confidence': 'opendde_need_atom_confidence',
        'opendde_cp_size': 'opendde_cp_size',
        'protenix_gpu_count': 'protenix_gpu_count',
        'boltz_gpu_count': 'boltz_gpu_count',
        'esmfold2_gpu_count': 'esmfold2_gpu_count',
        'gpu_ids': 'gpu_ids',
        'runtime_backend': 'runtime_backend',
        'use_colabfold_cuda': 'use_colabfold_cuda',
        'use_colabfold_cuda_protenix': 'use_colabfold_cuda_protenix',
        'use_colabfold_cuda_boltz2': 'use_colabfold_cuda_boltz2',
        'use_colabfold_cuda_opendde': 'use_colabfold_cuda_opendde',
        'use_colabfold_cuda_esmfold2': 'use_colabfold_cuda_esmfold2',
        'use_colabfold_cuda_bioemu2': 'use_colabfold_cuda_bioemu2',
        'use_colabfold_cuda_rfd4_proteina': 'use_colabfold_cuda_rfd4_proteina',
        'colabfold_cuda_container_path': 'colabfold_cuda_container_path',
        'colabfold_cuda_weights': 'colabfold_cuda_weights',
        'opendde_weights': 'opendde_weights',
        'opendde_container_path': 'opendde_container_path',
        'opendde_complex_components_file': 'opendde_complex_components_file',
        'opendde_distance_constraint_file': 'opendde_distance_constraint_file',
        'opendde_tfg_constraint_file': 'opendde_tfg_constraint_file',
        'opendde_gpu_ids': 'opendde_gpu_ids',
        'opendde_enable_epitope_constraint': 'opendde_enable_epitope_constraint',
        'opendde_epitope_max_distance': 'opendde_epitope_max_distance',
        'opendde_binder_source_chains': 'opendde_binder_source_chains',
        'opendde_design_task': 'opendde_design_task',
        'opendde_target_lengths': 'opendde_target_lengths',
        'opendde_masked_sequence': 'opendde_masked_sequence',
        'opendde_masked_chains': 'opendde_masked_chains',
        'opendde_binder_polymer_type': 'opendde_binder_polymer_type',
        'opendde_binder_count': 'opendde_binder_count',
        'opendde_motif_structure_path': 'opendde_motif_structure_path',
        'opendde_motif_model_number': 'opendde_motif_model_number',
        'opendde_motif_contig': 'opendde_motif_contig',
        'opendde_motif_ranges': 'opendde_motif_ranges',
        'opendde_target_structure_path': 'opendde_target_structure_path',
        'opendde_target_model_number': 'opendde_target_model_number',
        'opendde_target_chains': 'opendde_target_chains',
        'opendde_target_sequence': 'opendde_target_sequence',
        'opendde_target_dna_sequence': 'opendde_target_dna_sequence',
        'opendde_target_rna_sequence': 'opendde_target_rna_sequence',
        'opendde_target_ligand_smiles': 'opendde_target_ligand_smiles',
        'opendde_target_ligand_ccd': 'opendde_target_ligand_ccd',
        'opendde_target_ligand_sdf': 'opendde_target_ligand_sdf',
        'opendde_target_ion': 'opendde_target_ion',
        'opendde_emit_poly_gly_pdb': 'opendde_emit_poly_gly_pdb',
        'opendde_preserve_original_unk_cif': 'opendde_preserve_original_unk_cif',
        'pcad_opendde_co_settings_json': 'pcad_opendde_co_settings_json',
        # Sequence input
        'sequence': 'sequence_input',
        'sequence_name': 'sequence_name',
        # Parallelization
        'num_parallel_jobs': 'num_parallel_jobs',
        # Target complex prediction (optional upstream for antibody design)
        'target_protein_seq': 'target_protein_seq',
        'target_dna_seq': 'target_dna_seq',
        # MSA Quality Parameters (passed through to BoltzFromComplex/GenerateLocalMSA)
        'msa_preset': 'msa_preset',
        'msa_taxon_list': 'msa_taxon_list',
        'msa_evalue': 'msa_evalue',
        'msa_min_seq_id': 'msa_min_seq_id',
        'msa_min_coverage': 'msa_min_coverage',
        'msa_min_depth_warning': 'msa_min_depth_warning',
        'msa_min_depth_fail': 'msa_min_depth_fail',
        'msa_allow_empty_fallback': 'msa_allow_empty_fallback',
        'msa_force_refresh': 'msa_force_refresh',
        'msa_cache_only': 'msa_cache_only',
        'msa_provider': 'msa_provider',
        'msa_use_gpu': 'msa_use_gpu',
        'msa_local_db': 'msa_local_db',
        'msa_cache_dir': 'msa_cache_dir',
        'msa_threads': 'msa_threads',
        'colabfold_api_host': 'colabfold_api_host',
        'colabfold_api_min_interval': 'colabfold_api_min_interval',
        'colabfold_api_poll_interval': 'colabfold_api_poll_interval',
        'msa_gpu_mode': 'msa_gpu_mode',
        'msa_gpu_threshold': 'msa_gpu_threshold',
        'msa_preferred_gpus': 'msa_preferred_gpus',
        'msa_excluded_gpus': 'msa_excluded_gpus',
        'msa_gpu_server_mode': 'msa_gpu_server_mode',
        'msa_gpu_server_wait_timeout': 'msa_gpu_server_wait_timeout',
        'msa_gpu_server_db_load_mode': 'msa_gpu_server_db_load_mode',
        'msa_gpu_server_startup_wait': 'msa_gpu_server_startup_wait',
        'lock_target_chains': 'lock_target_chains',
        'lock_antibody_framework': 'lock_antibody_framework',
        'target_geometry_mode': 'target_geometry_mode',
        'target_template_threshold_angstrom': 'target_template_threshold_angstrom',
        'strict_target_rmsd': 'strict_target_rmsd',
    }
    
    # Validation remains native-model-owned; ensemble transport must not apply
    # Protenix's PTM dialect to Boltz records. Preserve the shared document and
    # stage managed FILE selections when Protenix is an actual consumer.
    if model_id == 'protenix':
        from scripts.protenix_chemistry import validate_chemistry
        validate_chemistry(params)
    if model_id == 'protenix' or params.get('pred_method') == 'boltz_protenix':
        from services.protenix_chemistry import stage_component_files
        params = stage_component_files(params, output_dir=output_dir, write_input=plan_input)
    if uses_opendde:
        if isinstance(params.get('complex_components'), dict):
            doc = params['complex_components']
            params['complex_components'] = doc.get('components', doc.get('sequences', []))
            for key in ('covalent_bonds', 'distance_constraint', 'constraint'):
                if key in doc:
                    params.setdefault(key, doc[key])
        from scripts.opendde_chemistry import (
            stage_component_files as stage_opendde_component_files,
            validate_chemistry as validate_opendde_chemistry,
        )
        if is_opendde_backbone_design:
            from paths import resolve_allowed_path as _resolve_opendde_managed
            _design_path_keys = ('opendde_motif_structure_path', 'opendde_target_structure_path', 'opendde_target_ligand_sdf')
            for _pk in _design_path_keys:
                _raw_p = str(params.get(_pk) or '').strip()
                if _raw_p and not Path(_raw_p).is_absolute():
                    try:
                        params[_pk] = str(_resolve_opendde_managed(_raw_p))
                    except ValueError:
                        pass
            _raw_co = params.get('pcad_opendde_co_settings_json')
            _co_was_str = isinstance(_raw_co, str)
            _co_obj = None
            if _co_was_str and _raw_co.strip():
                try:
                    _co_obj = json.loads(_raw_co)
                except Exception:
                    _co_obj = None
            elif isinstance(_raw_co, dict):
                _co_obj = dict(_raw_co)
            if isinstance(_co_obj, dict):
                _co_changed = False
                for _pk in _design_path_keys:
                    _raw_p = str(_co_obj.get(_pk) or '').strip()
                    if _raw_p and not Path(_raw_p).is_absolute():
                        try:
                            _resolved_p = str(_resolve_opendde_managed(_raw_p))
                            _co_obj[_pk] = _resolved_p
                            params.setdefault(_pk, _resolved_p)
                            _co_changed = True
                        except ValueError:
                            pass
                    elif _raw_p:
                        params.setdefault(_pk, _raw_p)
                if _co_changed:
                    params['pcad_opendde_co_settings_json'] = json.dumps(_co_obj, separators=(',', ':')) if _co_was_str else _co_obj
            if params.get('complex_components') is not None:
                validate_opendde_chemistry({
                    'complex_components': params['complex_components'],
                    'opendde_checkpoint': params.get('opendde_checkpoint'),
                })
            params = stage_opendde_component_files(params, output_dir=output_dir, write_input=plan_input)
        else:
            # Normalize batch-validation prefixed constraint aliases onto canonical keys
            for _alias, _canon in (
                ('opendde_distance_constraint', 'distance_constraint'),
                ('opendde_tfg_constraint', 'constraint'),
            ):
                _alias_val = params.pop(_alias, None)
                if _alias_val is not None:
                    if params.get(_canon) is not None and params[_canon] != _alias_val:
                        raise ValueError(f'Conflicting {_alias} and {_canon} payloads supplied')
                    params[_canon] = _alias_val
            if model_id in {'antibody_denovo', 'template_antibody_denovo'}:
                # BatchOpenDDEValidation assembles per-design complexes inside prep_opendde_batch.py,
                # so validate opt-in constraint shapes here (allowing role/chain selectors & auto movable_chains).
                from services.binder_round_inputs import validate_opendde_round_conditioning_shape
                validate_opendde_round_conditioning_shape(params)
            else:
                validate_opendde_chemistry(params)
                params = stage_opendde_component_files(params, output_dir=output_dir, write_input=plan_input)
    task_chemistry = {}
    if model_id == 'esmfold2' and isinstance(params.get('complex_components'), dict):
        document = params['complex_components']
        params['complex_components'] = document.get('components', document.get('sequences', []))
        for key in ('covalent_bonds', 'distogram_conditioning'):
            if key in document:
                params.setdefault(key, document[key])
    if uses_opendde and not is_opendde_backbone_design:
        task_chemistry = {key: params.pop(key) for key in ('covalent_bonds', 'distance_constraint', 'constraint') if key in params}
        if task_chemistry.get('distance_constraint') is not None:
            dist_path = Path(output_dir) / 'opendde_distance_constraint.json'
            plan_input(dist_path, json.dumps(task_chemistry['distance_constraint'], indent=2).encode('utf-8'))
            params['opendde_distance_constraint_file'] = str(dist_path)
        if task_chemistry.get('constraint') is not None:
            tfg_path = Path(output_dir) / 'opendde_tfg_constraint.json'
            plan_input(tfg_path, json.dumps(task_chemistry['constraint'], indent=2).encode('utf-8'))
            params['opendde_tfg_constraint_file'] = str(tfg_path)
    elif not is_opendde_backbone_design and (model_id == 'protenix' or params.get('complex_components')):
        task_chemistry = {key: params.pop(key) for key in ('covalent_bonds', 'constraint', 'constraints') if key in params}
    if model_id == 'boltz2' or params.get('pred_method') in {'boltz', 'boltz_protenix'}:
        task_chemistry.update({key: params.pop(key) for key in ('constraints', 'templates', 'properties') if key in params})
    if model_id == 'esmfold2':
        # Keep the ESM-native numeric atom/index dialect at its own compiler.
        for key in ('covalent_bonds', 'distogram_conditioning'):
            if key in params or 'esmf_' + key in params:
                task_chemistry[key] = params.pop(key, params.pop('esmf_' + key, None))
    # Handle complex_components specially - write JSON file for BoltzFromComplex process
    complex_components = None if is_opendde_backbone_design else params.pop('complex_components', None)
    sequence_batch_json_path, complex_batch_dir, complex_components = _write_sequence_batch_payloads(
        output_dir=output_dir,
        params=params,
        complex_components=complex_components,
        write_input=plan_input,
        task_chemistry=task_chemistry,
    )
    
    params, complex_components = _apply_model_specific_nextflow_params(
        model_id=model_id,
        mode=mode,
        params=params,
        output_dir=output_dir,
        complex_components=complex_components,
        sequence_batch_json_path=sequence_batch_json_path,
        task_chemistry=task_chemistry,
        explicit_container_dir=explicit_container_dir,
        generated_inputs=generated_inputs,
        plan_input=plan_input,
    )
    if complex_components:
        complex_json_path = Path(output_dir) / "complex_definition.json"
        plan_input(complex_json_path,
            json.dumps({"components": complex_components, **task_chemistry}, indent=2).encode('utf-8'))
        logger.info(f"Compiled complex definition for {complex_json_path}")
        cmd.extend(["--complex_json_path", str(complex_json_path)])
        native_parameters['complex_json_path'] = str(complex_json_path)

    if sequence_batch_json_path:
        cmd.extend(["--sequence_batch_json_path", str(sequence_batch_json_path)])
        native_parameters['sequence_batch_json_path'] = str(sequence_batch_json_path)
    if complex_batch_dir:
        cmd.extend(["--complex_batch_dir", str(complex_batch_dir)])
        native_parameters['complex_batch_dir'] = str(complex_batch_dir)
    
    # Dynamic parameter passing
    if params.get('diffusion_method') == 'boltzgen' and model_id != 'boltzgen_child':
        # Complete parent settings, including empty/null values that legacy argv
        # cannot encode. Spawn consumes this compiler-owned native projection.
        params['boltzgen_child_settings_json'] = json.dumps({key: value for key, value in params.items()
            if key.startswith('boltzgen_') and not key.endswith(('_path', '_dir')) and key not in
            {'boltzgen_child_settings_json', 'boltzgen_extra_params', 'boltzgen_yaml_config',
             'boltzgen_input_pdb', 'boltzgen_ligand_pdb', 'boltzgen_dna_structure'}},
            sort_keys=True, separators=(',', ':'))
    _append_nextflow_cli_parameters(
        model_id=model_id,
        mode=mode,
        params=params,
        param_mapping=param_mapping,
        cmd=cmd,
        native_parameters=native_parameters,
        bind_fampnn_declaration=bind_fampnn_declaration,
    )

    if params.get("run_frustratometer") is True:
        if "pytorch_frustratometer_container_path" not in params:
            env_sif = os.environ.get("BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF", "").strip()
            if env_sif:
                cmd.extend(["--pytorch_frustratometer_container_path", env_sif])
                native_parameters["pytorch_frustratometer_container_path"] = env_sif

    return finish_command(cmd)


def _pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _managed_nextflow_identity(
    *,
    argv: list[str],
    cwd: Path,
    project_root: Path,
    results_root: Path,
    nextflow_bin: Path,
) -> str | None:
    """Return the job UUID only for an exact, root-contained native Nextflow process."""
    try:
        if cwd.resolve() != project_root.resolve():
            return None
        jar_index = argv.index("-jar")
        if Path(argv[jar_index + 1]).expanduser().resolve() != nextflow_bin.resolve():
            return None
        if argv[jar_index + 2] != "run":
            return None
        job_index = argv.index("--job_id")
        out_index = argv.index("--out_dir")
        job_id = str(uuid.UUID(argv[job_index + 1]))
        if job_id != argv[job_index + 1].lower():
            return None
        out_dir = Path(argv[out_index + 1]).expanduser().resolve()
        root = results_root.expanduser().resolve()
        if out_dir == root or root not in out_dir.parents:
            return None
        return job_id
    except (ValueError, IndexError, OSError):
        return None


def _discover_managed_nextflow_processes() -> Dict[str, int]:
    """Discover surviving adapter-owned Nextflow groups after an adapter restart."""
    try:
        nextflow_bin = Path(resolve_nextflow_executable())
    except RuntimeError:
        return {}
    discovered: Dict[str, int] = {}
    ambiguous: Set[str] = set()
    for proc_dir in Path("/proc").iterdir():
        if not proc_dir.name.isdigit():
            continue
        try:
            pid = int(proc_dir.name)
            argv = [
                item.decode("utf-8", errors="strict")
                for item in (proc_dir / "cmdline").read_bytes().split(b"\0")
                if item
            ]
            cwd = (proc_dir / "cwd").resolve(strict=True)
        except (OSError, UnicodeDecodeError):
            continue
        job_id = _managed_nextflow_identity(
            argv=argv,
            cwd=cwd,
            project_root=PROJECT_ROOT,
            results_root=get_results_dir(),
            nextflow_bin=nextflow_bin,
        )
        if job_id is None:
            continue
        existing = discovered.get(job_id)
        if existing is not None and existing != pid:
            ambiguous.add(job_id)
            continue
        discovered[job_id] = pid
    for job_id in ambiguous:
        discovered.pop(job_id, None)
    return discovered


async def cancel_nextflow_job(nextflow_run_id: str, graceful_timeout_seconds: float = 5.0) -> bool:
    """Cancel a running Nextflow job, escalating to SIGKILL if it ignores SIGTERM."""
    from services.remote_execution.executor import is_remote_run_id

    if is_remote_run_id(nextflow_run_id):
        from services.remote_execution.executor import cancel_remote_run_id

        return await cancel_remote_run_id(
            str(nextflow_run_id),
            graceful_timeout_seconds=max(30.0, graceful_timeout_seconds),
        )
    if workflow_adapter_enabled():
        try:
            return cancel_via_workflow_adapter(
                str(nextflow_run_id),
                graceful_timeout_seconds=graceful_timeout_seconds,
            )
        except Exception as exc:
            logger.warning("Workflow adapter cancellation failed for %r: %s", nextflow_run_id, exc)
            return False

    # New native jobs are owned by their exact transient systemd unit. A
    # numeric run id is retained only for already-running legacy processes;
    # no new launch path creates one.
    if not is_legacy_numeric_run_id(nextflow_run_id):
        try:
            lane = configured_lane(required=True)
            return await asyncio.to_thread(
                cancel_systemd_workflow_unit,
                str(nextflow_run_id),
                lane,
                graceful_timeout_seconds=graceful_timeout_seconds,
            )
        except ExecutionOwnershipError as exc:
            logger.warning("Could not cancel owned workflow unit %r: %s", nextflow_run_id, exc)
            return False

    try:
        pid = int(nextflow_run_id)
    except (TypeError, ValueError) as exc:
        logger.warning(f"Could not parse Nextflow PID {nextflow_run_id!r}: {exc}")
        return False

    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError as exc:
        logger.warning(f"Could not find Nextflow process {pid}: {exc}")
        return False

    terminated = False
    try:
        os.killpg(pgid, signal.SIGTERM)
        logger.info(f"Sent SIGTERM to Nextflow process group led by {pid}")
        terminated = True
    except Exception as group_exc:
        try:
            os.kill(pid, signal.SIGTERM)
            logger.info(f"Sent SIGTERM to Nextflow process {pid}")
            terminated = True
        except Exception as pid_exc:
            logger.warning(
                "Could not cancel Nextflow process %s (group error: %s, pid error: %s)",
                pid,
                group_exc,
                pid_exc,
            )
            return False

    if not terminated:
        return False

    deadline = asyncio.get_running_loop().time() + max(graceful_timeout_seconds, 0.0)
    while asyncio.get_running_loop().time() < deadline:
        if not _pid_is_alive(pid):
            return True
        await asyncio.sleep(0.25)

    try:
        os.killpg(pgid, signal.SIGKILL)
        logger.warning(f"Escalated to SIGKILL for Nextflow process group led by {pid}")
    except Exception as group_exc:
        try:
            os.kill(pid, signal.SIGKILL)
            logger.warning(f"Escalated to SIGKILL for Nextflow process {pid}")
        except Exception as pid_exc:
            logger.warning(
                "Failed to SIGKILL Nextflow process %s (group error: %s, pid error: %s)",
                pid,
                group_exc,
                pid_exc,
            )
            return False

    for _ in range(20):
        if not _pid_is_alive(pid):
            return True
        await asyncio.sleep(0.25)

    logger.warning("Nextflow process %s still appears alive after SIGKILL", pid)
    return False


def get_running_jobs() -> Dict[str, int | str]:
    """Get running jobs from the lane owner, with a legacy PID fallback only."""
    if workflow_adapter_enabled():
        # Adapter status is already required to come from the lane-local
        # systemd owner. Diagnostic launcher state cannot create a running-job
        # claim while the owner is absent.
        return dict(get_adapter_running_jobs())

    try:
        lane = configured_lane(required=True)
    except LaneIdentityError:
        # Compatibility for adapters started before lane ownership existed.
        # New jobs fail closed before launch when no explicit lane is present.
        running: Dict[str, int | str] = {
            job_id: proc.pid
            for job_id, proc in _running_processes.items()
            if proc.returncode is None
        }
        running.update(_discover_managed_nextflow_processes())
        for job_id in _launching_jobs:
            running.setdefault(job_id, 0)
        return running

    # Explicitly lane-owned jobs are discovered only through exact systemd
    # unit names and properties. In particular, do not supplement this result
    # with /proc or PID liveness checks.
    return discover_active_workflow_units(lane)


# Public service-layer exports (R32) for helpers consumed by other services.
derive_boltz_cp_gpu_launch_settings = _derive_boltz_cp_gpu_launch_settings
local_checkpoint_resume = _local_checkpoint_resume
project_local_components = _project_local_components
observe_local_terminal_binder_results = _observe_local_terminal_binder_results
finalize_local_md_job = _finalize_local_md_job
native_plan_metadata_settings = _native_plan_metadata_settings
