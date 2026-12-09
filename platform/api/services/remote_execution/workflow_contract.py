"""Declarative workflow execution contracts and lifecycle adapter registry.

Replaces scattered ``if job.model_id == ...`` switchboards across bundle.py,
executor.py, and remote_stage_receipts.py with a typed ``WorkflowExecutionPlan``
and a registry-dispatched ``WorkflowLifecycleAdapter``. Any new standard
Nextflow workflow automatically inherits ``GenericNextflowAdapter`` without
editing remote-execution internals.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
from collections.abc import Mapping
from typing import Any, Literal


@dataclass(frozen=True)
class StagedInputDecl:
    """Declarative description of one workflow input staged into a remote attempt."""
    param_key: str
    role: str = "input"
    kind: Literal["path", "dir", "comma_list", "nested_json", "manifest_dir"] = "path"
    required: bool = False


@dataclass(frozen=True)
class DerivedBinding:
    """Declarative binding derived at remote bundle materialization time."""
    target: Literal["argv", "env", "context"]
    key: str
    source_key: str | None = None


@dataclass(frozen=True)
class RuntimeAssetDecl:
    """Declarative runtime asset required by a workflow execution plan."""
    kind: str
    logical_id: str
    selector: str | None = None


@dataclass(frozen=True)
class WorkflowExecutionPlan:
    """Typed, inspectable remote execution plan for a specific BMS job."""
    model_id: str
    mode: str
    adapter_name: str
    result_contract: dict[str, Any]
    staged_inputs: tuple[StagedInputDecl, ...] = ()
    derived_bindings: tuple[DerivedBinding, ...] = ()
    runtime_assets: tuple[RuntimeAssetDecl, ...] = ()
    ignored_destination_keys: frozenset[str] = frozenset()
    uses_generic_stage_receipts: bool = True
    owns_domain_finalization: bool = False


class WorkflowLifecycleAdapter:
    """Base lifecycle adapter for workflow-agnostic remote execution.

    Standard Nextflow workflows inherit ``GenericNextflowAdapter`` cleanly and
    never need per-model code inside ``bundle.py`` or ``executor.py``. Only
    domains with custom native receipt/completion contracts override specific
    hooks and register an adapter here.
    """

    name: str = "generic_nextflow"
    uses_generic_stage_receipts: bool = True
    owns_domain_finalization: bool = False
    finalize_component_projection_after_complete: bool = False
    staged_inputs: tuple[StagedInputDecl, ...] = ()
    derived_bindings: tuple[DerivedBinding, ...] = ()

    def matches(self, model_id: str, mode: str, params: Mapping[str, Any] | None = None) -> bool:
        return True

    def resolve_result_contract(self, job: Any) -> dict[str, Any]:
        from services.result_contracts import resolve_result_contract

        persisted = (
            (job.provenance or {}).get("execution_plan_result_contract")
            if isinstance(getattr(job, "provenance", None), dict)
            else None
        )
        if isinstance(persisted, dict) and persisted:
            return dict(persisted)
        return resolve_result_contract(
            model_type=job.model_id,
            stage_family=getattr(job, "stage_family", None),
            stage_mode=getattr(job, "stage_mode", None) or job.mode,
            artifact_class=getattr(job, "selected_input_artifact_class", None),
            provenance=dict(getattr(job, "provenance", None) or {}),
        ).model_dump(mode="json")

    def extra_destination_keys(self, model_id: str, mode: str, params: dict[str, Any]) -> set[str]:
        return set()

    def verify_bundle_inputs(self, job: Any) -> None:
        return None

    def prepare_input_discovery_params(self, job: Any, effective_params: dict[str, Any]) -> dict[str, Any]:
        return effective_params

    def selected_portable_inputs(self, job: Any, discovery_params: dict[str, Any]) -> dict[str, Any] | None:
        return None

    def rewrite_remote_command(
        self,
        job: Any,
        command: list[str],
        translated_command: list[str],
        path_map: dict[str, str],
    ) -> list[str]:
        return translated_command

    def prepare_remote_environment(
        self,
        job: Any,
        effective_params: dict[str, Any],
        runtime_assets: list[tuple[Path, str]],
        runtime_path_map: dict[str, str],
        remote_root: str,
        effective_environment: dict[str, str],
    ) -> None:
        return None

    def rewrite_component_context(
        self,
        job: Any,
        context: dict[str, Any],
        path_map: dict[str, str],
    ) -> None:
        return None

    async def validate_pulled_outputs(
        self,
        job: Any,
        *,
        attempt_id: str,
        output_root: Path,
        manifest: Any,
        status: Any,
        record_resource_usage: bool = False,
    ) -> dict[str, Any]:
        from services.remote_stage_receipts import validate_remote_stage_receipts

        validate_remote_stage_receipts(
            output_root=output_root,
            job_id=str(job.id),
            attempt_id=attempt_id,
            manifest=manifest,
        )
        return {}

    def post_publish_adjustments(self, job: Any, *, relative: Path, local_output: Path) -> None:
        return None

    async def finalize_pulled_results(
        self,
        session: Any,
        job: Any,
        *,
        local_output: Path,
        status: Any,
        manifest: Any,
        validation_context: dict[str, Any],
        expected_run_id: str,
        expected_attempt_id: str,
    ) -> Literal["continue_standard", "delegate_generic"]:
        return "delegate_generic"

    async def on_remote_failure(self, session: Any, job: Any, status: Any) -> None:
        return None


class GenericNextflowAdapter(WorkflowLifecycleAdapter):
    name = "generic_nextflow"


class NanoporeWorkflowAdapter(WorkflowLifecycleAdapter):
    name = "nanopore"
    uses_generic_stage_receipts = False
    owns_domain_finalization = True
    finalize_component_projection_after_complete = True
    staged_inputs = (
        StagedInputDecl("pod5_dir", kind="dir"),
        StagedInputDecl("fastq_path", kind="path"),
        StagedInputDecl("bam_path", kind="path"),
        StagedInputDecl("reference_fasta", kind="path"),
        StagedInputDecl("reference_set_manifest", kind="manifest_dir"),
        StagedInputDecl("comparison_panel_snapshot", kind="manifest_dir"),
    )

    def matches(self, model_id: str, mode: str) -> bool:
        return model_id == "nanopore"

    def resolve_result_contract(self, job: Any) -> dict[str, Any]:
        persisted = (
            (job.provenance or {}).get("execution_plan_result_contract")
            if isinstance(getattr(job, "provenance", None), dict)
            else None
        )
        if isinstance(persisted, dict) and persisted:
            return dict(persisted)
        from services.ont_ngs_completion import ont_native_result_contract

        params = job.params if isinstance(job.params, dict) else json.loads(job.params or "{}")
        return ont_native_result_contract(job.model_id, job.mode, params)

    def verify_bundle_inputs(self, job: Any) -> None:
        from services.ont_submission_trust import verify_launch_input_snapshots

        verify_launch_input_snapshots(dict(job.params or {}))

    def prepare_input_discovery_params(self, job: Any, effective_params: dict[str, Any]) -> dict[str, Any]:
        custody = effective_params.get("ont_input_provenance") or {}
        if custody.get("source") == "managed_fastq_launch_snapshot":
            return dict(
                effective_params,
                ont_input_provenance={key: value for key, value in custody.items() if key != "submitted_path"},
            )
        return effective_params

    def selected_portable_inputs(self, job: Any, discovery_params: dict[str, Any]) -> dict[str, Any] | None:
        from scripts.lib.portable_inputs import selected_ngs_input_fields

        return selected_ngs_input_fields(job.mode, discovery_params)

    async def validate_pulled_outputs(
        self,
        job: Any,
        *,
        attempt_id: str,
        output_root: Path,
        manifest: Any,
        status: Any,
        record_resource_usage: bool = False,
    ) -> dict[str, Any]:
        from services.ont_ngs_completion import validate_and_prepare_remote_ont_completion

        resource_receipt = None
        if record_resource_usage:
            resource_path = output_root / ".bms-resource-usage.json"
            try:
                if (
                    not resource_path.is_symlink()
                    and resource_path.is_file()
                    and resource_path.stat().st_size <= 256 * 1024
                ):
                    resource_receipt = json.loads(resource_path.read_bytes())
            except (OSError, ValueError):
                resource_receipt = None
        completion = await validate_and_prepare_remote_ont_completion(
            job,
            attempt_id=attempt_id,
            output_root=output_root,
            manifest=manifest,
            resource_usage_receipt=resource_receipt,
        )
        return {"ngs_completion_path": completion["completion_path"]}

    async def finalize_pulled_results(
        self,
        session: Any,
        job: Any,
        *,
        local_output: Path,
        status: Any,
        manifest: Any,
        validation_context: dict[str, Any],
        expected_run_id: str,
        expected_attempt_id: str,
    ) -> Literal["continue_standard", "delegate_generic"]:
        if validation_context.get("ngs_completion_path") not in {"shared_native_import", "pooled_review"}:
            job.completed_at = job.completed_at or datetime.utcnow()
            return "continue_standard"
        return "delegate_generic"


class MolecularDynamicsWorkflowAdapter(WorkflowLifecycleAdapter):
    name = "molecular_dynamics"
    uses_generic_stage_receipts = False
    owns_domain_finalization = True
    finalize_component_projection_after_complete = True
    staged_inputs = (
        StagedInputDecl("md_job_config", kind="path"),
        StagedInputDecl("md_job_spec", role="native-snapshot", kind="nested_json"),
    )
    derived_bindings = (
        DerivedBinding("argv", "--md_source_provenance_json", "md_source_provenance"),
        DerivedBinding("context", "parent.params.md_source_provenance", "md_source_provenance"),
    )

    def matches(self, model_id: str, mode: str) -> bool:
        return model_id == "molecular_dynamics"

    def rewrite_remote_command(
        self,
        job: Any,
        command: list[str],
        translated_command: list[str],
        path_map: dict[str, str],
    ) -> list[str]:
        from .bundle import _rewrite_md_source_provenance

        updated = list(translated_command)
        for flag in ("--md_source_provenance_json",):
            if flag in command:
                position = command.index(flag) + 1
                updated[position] = _rewrite_md_source_provenance(str(command[position]), path_map)
        return updated

    def rewrite_component_context(
        self,
        job: Any,
        context: dict[str, Any],
        path_map: dict[str, str],
    ) -> None:
        from scripts.bms_md.native_config import INPUT_FILE_FIELDS
        from .bundle import _rewrite, _rewrite_md_source_provenance

        placed = deepcopy(context["parent"]["params"])
        if isinstance(placed.get("md_source_provenance"), dict):
            placed["md_source_provenance"] = json.loads(
                _rewrite_md_source_provenance(json.dumps(placed["md_source_provenance"]), path_map)
            )
        for top_key in ("md_job_config", "md_input_root"):
            if isinstance(placed.get(top_key), str) and placed[top_key]:
                placed[top_key] = _rewrite(placed[top_key], path_map)
        spec = placed.get("md_job_spec")
        if isinstance(spec, dict):
            spec_input = spec.get("input")
            if isinstance(spec_input, dict):
                for field in INPUT_FILE_FIELDS:
                    if isinstance(spec_input.get(field), str) and spec_input[field]:
                        spec_input[field] = _rewrite(spec_input[field], path_map)
                closure = spec_input.get("topology_closure")
                if isinstance(closure, dict) and isinstance(closure.get("root"), str) and closure["root"]:
                    closure["root"] = _rewrite(closure["root"], path_map)
            if isinstance(spec.get("windows"), list):
                for window in spec["windows"]:
                    if isinstance(window, dict) and isinstance(window.get("coordinates"), str) and window["coordinates"]:
                        window["coordinates"] = _rewrite(window["coordinates"], path_map)
        context["parent"]["params"] = placed

    async def validate_pulled_outputs(
        self,
        job: Any,
        *,
        attempt_id: str,
        output_root: Path,
        manifest: Any,
        status: Any,
        record_resource_usage: bool = False,
    ) -> dict[str, Any]:
        from .executor import RemoteExecutionError

        if job.mode != "simulate":
            raise RemoteExecutionError("Remote MD root lacks its native orchestration contract")
        return await super().validate_pulled_outputs(
            job,
            attempt_id=attempt_id,
            output_root=output_root,
            manifest=manifest,
            status=status,
            record_resource_usage=record_resource_usage,
        )

    async def finalize_pulled_results(
        self,
        session: Any,
        job: Any,
        *,
        local_output: Path,
        status: Any,
        manifest: Any,
        validation_context: dict[str, Any],
        expected_run_id: str,
        expected_attempt_id: str,
    ) -> Literal["continue_standard", "delegate_generic"]:
        if job.mode == "simulate":
            from services.md.completion import validate_and_finalize_md_job

            await validate_and_finalize_md_job(
                job,
                session,
                expected_attempt=(expected_run_id, expected_attempt_id),
            )
            return "continue_standard"
        return "delegate_generic"


class FamilyMsaWorkflowAdapter(WorkflowLifecycleAdapter):
    name = "family_msa"
    uses_generic_stage_receipts = False
    owns_domain_finalization = True
    staged_inputs = (StagedInputDecl("family_msa_request_dir", role="native-snapshot", kind="dir"),)

    def matches(self, model_id: str, mode: str) -> bool:
        return model_id in {"family_msa_protein", "family_msa_nucleic"}

    def resolve_result_contract(self, job: Any) -> dict[str, Any]:
        persisted = (
            (job.provenance or {}).get("execution_plan_result_contract")
            if isinstance(getattr(job, "provenance", None), dict)
            else None
        )
        if isinstance(persisted, dict) and persisted:
            return dict(persisted)
        from services.family_msa.remote import family_msa_result_contract

        return family_msa_result_contract(job.model_id)

    async def finalize_pulled_results(
        self,
        session: Any,
        job: Any,
        *,
        local_output: Path,
        status: Any,
        manifest: Any,
        validation_context: dict[str, Any],
        expected_run_id: str,
        expected_attempt_id: str,
    ) -> Literal["continue_standard", "delegate_generic"]:
        from schemas import JobStatus
        from services.family_msa.remote import ingest_remote_family_msa_results

        ingestion = await ingest_remote_family_msa_results(session, job, local_output)
        if ingestion.get("returncode"):
            job.status = JobStatus.FAILED.value
            job.queue_status = "failed"
            job.error_message = str(ingestion.get("error") or "Family alignment engine failed")[:1500]
        else:
            job.status = JobStatus.COMPLETED.value
            job.queue_status = "completed"
            job.error_message = None
        job.completed_at = job.completed_at or datetime.utcnow()
        return "continue_standard"


class ConformationalMappingWorkflowAdapter(WorkflowLifecycleAdapter):
    name = "conformational_mapping"
    staged_inputs = (
        StagedInputDecl("cm_request_path", kind="manifest_dir"),
        StagedInputDecl("cm_coordinate_plan_path", kind="path"),
    )

    def matches(self, model_id: str, mode: str) -> bool:
        return model_id == "conformational_mapping"

    async def on_remote_failure(self, session: Any, job: Any, status: Any) -> None:
        from services.conformational_mapping.persistence import terminalize_failed_request_for_job

        await terminalize_failed_request_for_job(session, job_id=str(job.id))


class NativeSequenceWorkflowAdapter(WorkflowLifecycleAdapter):
    name = "native_sequence_design"

    def matches(self, model_id: str, mode: str) -> bool:
        return model_id in {"caliby_experimental", "protonpottsmpnn", "ligandmpnn", "pytorch_frustratometer"}

    def resolve_result_contract(self, job: Any) -> dict[str, Any]:
        persisted = (
            (job.provenance or {}).get("execution_plan_result_contract")
            if isinstance(getattr(job, "provenance", None), dict)
            else None
        )
        if isinstance(persisted, dict) and persisted:
            return dict(persisted)
        if job.model_id == "caliby_experimental":
            from services.caliby_native import SUPPORTED_MODES, result_contract

            if job.mode in SUPPORTED_MODES:
                return result_contract(job.mode)
        elif (job.model_id, job.mode) == ("protonpottsmpnn", "redesign"):
            from services.protonpottsmpnn_design import result_contract

            return result_contract(job.mode)
        elif (job.model_id, job.mode) == ("pytorch_frustratometer", "analyze"):
            from services.frustratometer.jobs import result_contract

            return result_contract(job.mode)
        elif job.model_id == "ligandmpnn":
            from services.ligandmpnn_design import MODES, result_contract

            if job.mode in MODES:
                return result_contract(job.mode)
        return super().resolve_result_contract(job)


class BinderWorkflowAdapter(WorkflowLifecycleAdapter):
    name = "binder_workflows"

    def matches(self, model_id: str, mode: str) -> bool:
        return (
            model_id in {"ppiflow", "bindcraft2", "antibody_denovo", "template_antibody_denovo", "binder_refinement", "caliby_binder"}
            or mode == "maturation_child"
        )

    def resolve_result_contract(self, job: Any) -> dict[str, Any]:
        persisted = (
            (job.provenance or {}).get("execution_plan_result_contract")
            if isinstance(getattr(job, "provenance", None), dict)
            else None
        )
        if isinstance(persisted, dict) and persisted:
            return dict(persisted)
        if job.model_id == "ppiflow":
            from services.ppiflow_generation import generation_result_contract

            native = generation_result_contract(job.mode)
            if native is not None:
                return native
        if (
            job.model_id in {"antibody_denovo", "template_antibody_denovo"}
            and job.mode in {"antibody_denovo_pipeline", "antibody_refinement_pipeline"}
        ):
            from services.result_contracts import resolve_result_contract

            return resolve_result_contract(model_type=job.model_id, stage_mode=job.mode).model_dump(mode="json")
        return super().resolve_result_contract(job)

    def extra_destination_keys(self, model_id: str, mode: str, params: dict[str, Any]) -> set[str]:
        if model_id == "bindcraft2":
            return {"bc2_campaign_dir"}
        return set()

    def rewrite_remote_command(
        self,
        job: Any,
        command: list[str],
        translated_command: list[str],
        path_map: dict[str, str],
    ) -> list[str]:
        from .bundle import _rewrite_maturation_pdb_paths

        updated = list(translated_command)
        if job.model_id == "bindcraft2" and "--bc2_campaign_dir" in command:
            remote_results = next(
                (dest for dest in path_map.values() if dest.endswith("/results")),
                None,
            )
            if remote_results:
                position = command.index("--bc2_campaign_dir") + 1
                updated[position] = f"{remote_results}/bindcraft2"
        if (
            job.mode == "maturation_child"
            or job.model_id in {"binder_refinement", "caliby_binder"}
        ) and "--pdb_paths" in command:
            position = command.index("--pdb_paths") + 1
            updated[position] = _rewrite_maturation_pdb_paths(str(command[position]), path_map)
        return updated


class ResequenceWorkflowAdapter(WorkflowLifecycleAdapter):
    name = "protein_region_redesign"

    def matches(self, model_id: str, mode: str) -> bool:
        return model_id == "protein_modification_experimental" and mode == "region_redesign"

    def post_publish_adjustments(self, job: Any, *, relative: Path, local_output: Path) -> None:
        from .executor import _resequence_final_candidate_dir

        final_candidates = _resequence_final_candidate_dir(job, relative, local_output)
        if final_candidates is not None:
            job.params = {**dict(job.params or {}), "plr_final_candidate_dir": str(final_candidates)}


def _is_opendde_co_params(params: Mapping[str, Any] | None) -> bool:
    if not isinstance(params, Mapping):
        return False
    return (
        str(params.get("generator") or "").strip().lower() == "opendde_co"
        or str(params.get("pcad_backend") or "").strip().lower() == "opendde_co"
    )


class Rfd4WorkflowAdapter(WorkflowLifecycleAdapter):
    name = "rfd4_proteina"
    derived_bindings = (
        DerivedBinding("env", "XDG_CACHE_HOME"),
        DerivedBinding("env", "BMS_RFD4_ORACLE_RUNTIME"),
    )

    def matches(self, model_id: str, mode: str, params: Mapping[str, Any] | None = None) -> bool:
        if model_id == "rfd4_proteina":
            return True
        if model_id == "protein_modification_experimental" and mode == "de_novo_design":
            return not _is_opendde_co_params(params)
        return False

    def prepare_remote_environment(
        self,
        job: Any,
        effective_params: dict[str, Any],
        runtime_assets: list[tuple[Path, str]],
        runtime_path_map: dict[str, str],
        remote_root: str,
        effective_environment: dict[str, str],
    ) -> None:
        from services.native_generation_sources import selected_model
        from services.rfd4_proteina import resolve_oracle_runtime

        if selected_model(job) != "rfd4_proteina":
            return
        effective_environment.setdefault("XDG_CACHE_HOME", f"{remote_root}/cache")
        oracle_assets = {
            relative: runtime_path_map[str(path)]
            for path, relative in runtime_assets
            if str(path) in runtime_path_map
        }
        native_mode = job.mode if job.model_id == "rfd4_proteina" else "generate"
        effective_environment["BMS_RFD4_ORACLE_RUNTIME"] = json.dumps(
            resolve_oracle_runtime(native_mode, effective_params, resolved_assets=oracle_assets),
            sort_keys=True,
        )


class OpenDDEWorkflowAdapter(WorkflowLifecycleAdapter):
    name = "opendde"
    staged_inputs = (
        StagedInputDecl("opendde_prepared_msa_dir", role="msa", kind="dir"),
        StagedInputDecl("complex_json_path", kind="path"),
        StagedInputDecl("opendde_complex_components_file", kind="path"),
        StagedInputDecl("opendde_distance_constraint_file", kind="path"),
        StagedInputDecl("opendde_tfg_constraint_file", kind="path"),
        StagedInputDecl("opendde_motif_structure_path", kind="path"),
        StagedInputDecl("opendde_target_structure_path", kind="path"),
        StagedInputDecl("opendde_target_ligand_sdf", kind="path"),
    )
    derived_bindings = (
        DerivedBinding("env", "BMS_OPENDDE_CONTAINER_PATH"),
        DerivedBinding("env", "BMS_OPENDDE_GPU_IDS"),
        DerivedBinding("env", "BMS_ASSIGNED_GPU_IDS"),
        DerivedBinding("env", "BMS_COLABFOLD_CUDA_CONTAINER_PATH"),
        DerivedBinding("env", "BMS_COLABFOLD_CUDA_WEIGHTS_DIR"),
    )

    def matches(self, model_id: str, mode: str, params: Mapping[str, Any] | None = None) -> bool:
        return model_id == "opendde" or (
            model_id == "protein_modification_experimental"
            and mode == "de_novo_design"
            and _is_opendde_co_params(params)
        )

    def rewrite_remote_command(
        self,
        job: Any,
        command: list[str],
        translated_command: list[str],
        path_map: dict[str, str],
    ) -> list[str]:
        from .bundle import (
            _rewrite_opendde_co_settings_json,
            _rewrite_opendde_complex_components_json,
        )

        updated = list(translated_command)
        if "--pcad_opendde_co_settings_json" in command:
            position = command.index("--pcad_opendde_co_settings_json") + 1
            if position < len(updated):
                updated[position] = _rewrite_opendde_co_settings_json(str(command[position]), path_map)
        if "--complex_components" in command:
            position = command.index("--complex_components") + 1
            if position < len(updated):
                updated[position] = _rewrite_opendde_complex_components_json(str(command[position]), path_map)
        return updated


_DEFAULT_ADAPTER = GenericNextflowAdapter()
_WORKFLOW_ADAPTERS: list[WorkflowLifecycleAdapter] = [
    NanoporeWorkflowAdapter(),
    MolecularDynamicsWorkflowAdapter(),
    FamilyMsaWorkflowAdapter(),
    ConformationalMappingWorkflowAdapter(),
    NativeSequenceWorkflowAdapter(),
    BinderWorkflowAdapter(),
    ResequenceWorkflowAdapter(),
    Rfd4WorkflowAdapter(),
    OpenDDEWorkflowAdapter(),
]


def register_workflow_adapter(adapter: WorkflowLifecycleAdapter, *, prepend: bool = False) -> None:
    """Register a domain workflow lifecycle adapter without editing core bridge modules."""
    if prepend:
        _WORKFLOW_ADAPTERS.insert(0, adapter)
    else:
        _WORKFLOW_ADAPTERS.append(adapter)


def list_workflow_adapters() -> tuple[WorkflowLifecycleAdapter, ...]:
    return tuple(_WORKFLOW_ADAPTERS) + (_DEFAULT_ADAPTER,)


def get_workflow_adapter(
    model_id: str | None,
    mode: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> WorkflowLifecycleAdapter:
    normalized_model = str(model_id or "").strip().lower()
    normalized_mode = str(mode or "").strip().lower()
    for adapter in _WORKFLOW_ADAPTERS:
        try:
            matched = adapter.matches(normalized_model, normalized_mode, params)
        except TypeError:
            matched = adapter.matches(normalized_model, normalized_mode)
        if matched:
            return adapter
    return _DEFAULT_ADAPTER


def build_workflow_execution_plan(
    job: Any,
    *,
    execution_plan: Any | None = None,
    params: dict[str, Any] | None = None,
) -> WorkflowExecutionPlan:
    """Project a job + optional compiled SelectedExecutionPlan into a typed plan."""
    effective_params = dict(params if params is not None else (getattr(job, "params", None) or {}))
    adapter = get_workflow_adapter(
        getattr(job, "model_id", None),
        getattr(job, "mode", None),
        effective_params,
    )
    runtime_assets: list[RuntimeAssetDecl] = []
    if execution_plan is not None:
        metadata = getattr(execution_plan, "metadata", None)
        for dep in getattr(metadata, "dependencies", ()) or ():
            runtime_assets.append(
                RuntimeAssetDecl(
                    kind=str(getattr(dep, "kind", "")),
                    logical_id=str(getattr(dep, "logical_id", "")),
                    selector=getattr(dep, "selector", None),
                )
            )
    return WorkflowExecutionPlan(
        model_id=str(getattr(job, "model_id", "") or ""),
        mode=str(getattr(job, "mode", "") or ""),
        adapter_name=adapter.name,
        result_contract=adapter.resolve_result_contract(job),
        staged_inputs=adapter.staged_inputs,
        derived_bindings=adapter.derived_bindings,
        runtime_assets=tuple(runtime_assets),
        ignored_destination_keys=frozenset(
            adapter.extra_destination_keys(
                str(getattr(job, "model_id", "") or ""),
                str(getattr(job, "mode", "") or ""),
                effective_params,
            )
        ),
        uses_generic_stage_receipts=adapter.uses_generic_stage_receipts,
        owns_domain_finalization=adapter.owns_domain_finalization,
    )
