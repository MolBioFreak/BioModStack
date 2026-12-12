"""Native script bridge to the shared local/worker attempt journal.

The launch owner supplies this context. A configured but invalid context never
falls back to host HTTP. Scientific argv comes only from the shared native compiler.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

# Native scripts and the API import the exact same dependency-free authority.
_ROOT = Path(__file__).resolve().parents[2]
_API = _ROOT / "platform" / "api"
for _path in (_ROOT, _API):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
from component_runtime import ComponentRequest, ComponentRuntime  # noqa: E402


def runtime_from_environment(context_path: str | Path | None = None) -> ComponentRuntime | None:
    if context_path is None:
        context_path = os.environ.get("BMS_COMPONENT_CONTEXT")
    if context_path is None:
        return None
    path = Path(context_path)
    if not context_path or not path.is_absolute():
        raise ValueError("BMS_COMPONENT_CONTEXT must be an absolute trusted context path")
    return runtime_from_context(json.loads(path.read_text()))


def runtime_from_context(context: dict) -> ComponentRuntime:
    required = {"ledger_path", "artifact_root", "attempt_id", "root_job_id", "target_id", "lease_id"}
    if not isinstance(context, dict) or not required <= context.keys():
        raise ValueError("incomplete component execution context")
    if any(not Path(context[key]).is_absolute() for key in ("ledger_path", "artifact_root")):
        raise ValueError("component context storage paths must be absolute")
    runtime = ComponentRuntime(Path(context["ledger_path"]),
        attempt_id=context["attempt_id"], root_job_id=context["root_job_id"],
        target_id=context["target_id"], lease_id=context["lease_id"],
        artifact_root=Path(context["artifact_root"]),
        source_identity=context.get("source_identity"), plan_sha256=context.get("plan_sha256"),
        execution_plan=context.get("execution_plan"))
    runtime.context = current_generation_context(context, runtime.root_state())
    return runtime


def current_generation_context(context, state):
    """View the durable authorized edge without rewriting the attempt input."""
    state = state or {}
    edge = state.get('continuation_edge')
    if edge is None:
        return dict(context, generation=state.get('generation', 0))
    return dict(context, generation=state['generation'], parent=dict(edge['parent_snapshot']),
                execution_plan=edge['execution_plan'], plan_sha256=edge['plan_sha256'],
                native_runtime=dict(edge['native_parameters']),
                resources=dict(edge['resources']) if edge.get('resources') is not None else context.get('resources', {}))


def _runtime() -> ComponentRuntime:
    runtime = runtime_from_environment()
    if runtime is None:
        raise RuntimeError("component launch context is not configured")
    return runtime


def await_external_service(service_id: str, native_input: Any) -> tuple[Path, str]:
    """Wait for declared controller data through the existing attempt journal.

    No provider import, credentials, HTTP callback or worker search lives here.
    The attempt supervisor continues to own cancellation of this native waiter.
    """
    import time
    from component_runtime import ResultReference
    runtime = _runtime()
    request_id = runtime.submit_external_service(service_id, native_input)
    while True:
        state = runtime.external_service(request_id)  # includes cancellation fence
        if state['result'] is not None:
            if state['result'].get('error'):
                raise RuntimeError(state['result']['error'])
            reference = ResultReference(**state['result'])
            return reference.resolve(runtime.artifact_root).parent, reference.sha256
        time.sleep(0.2)


def submit_child(payload: Mapping[str, Any], *, parent_job_id: str, stage: str,
                 child_key: str, required: bool = True) -> str:
    return _runtime().submit(ComponentRequest.capture(parent_job_id=parent_job_id,
        stage=stage, child_key=child_key, payload=payload, required=required))


def child_status(child_id: str) -> dict[str, Any]:
    return _runtime().child_status(child_id)


def join_children(child_ids: Sequence[str]) -> tuple[dict[str, Any], ...]:
    return _runtime().join_children(child_ids)


def complete_validated_child(child_id: str, *, result: Mapping[str, Any], references) -> None:
    _runtime().complete_validated_child(child_id, result=result, references=references)


def _process_identity(pid: int) -> dict[str, Any]:
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return dict(pid=pid, start_ticks=int(fields[19]), process_group=int(fields[2]))


def _owned_group_writers(process) -> list[int]:
    from tools.bms_remote_worker import attempt_writers
    identity = getattr(process, "_bms_writer_identity", None)
    if identity is None:
        raise RuntimeError("Native process has no trusted writer identity")
    return attempt_writers(identity)


def _stop_processes(processes: Sequence[Any], timeout: float = 10) -> bool:
    """Use the worker's fenced stop authority, including escaped native writers."""
    from tools.bms_remote_worker import quiesce_writers
    quiet = True
    for process in processes:
        identity = getattr(process, "_bms_writer_identity", None)
        if identity is None:
            raise RuntimeError("Native process has no trusted writer identity")
        quiet = quiesce_writers(identity, timeout_seconds=timeout) and quiet
        process.poll()
    return quiet

# Kept as the shared public interface for root, child and nested consumers.
try:
    from scripts.lib.container_runtime import nextflow_container_config as task_container_config
except ImportError:  # inside a task container another `scripts` package can shadow the repo's
    from container_runtime import nextflow_container_config as task_container_config


def wf_clone_container_config(
    lock_path: str | Path,
    assembly_tool: str = "flye",
    *,
    max_cpus: int | None = None,
    max_memory: str | None = None,
) -> str:
    """Bind the selected native labels to their actual locked local images.

    In particular the current Medaka pack is a reproducible BMS build, not the
    older image named by upstream base.config. Both backends use these paths.
    When max_cpus / max_memory are given (e.g. a 2-CPU Colab T4 task slot),
    emit Nextflow process.resourceLimits so nested processes requesting more
    CPUs or RAM (such as ingress fastcat's cpus 4) clamp cleanly to the outer
    allocation instead of failing admission.
    """
    lock_path = Path(lock_path).resolve()
    lock = json.loads(lock_path.read_text())
    from scripts.validate_wf_clone_runtime import resolve_lock_path, selected_images
    cache = resolve_lock_path(lock_path, lock['containers']['cache_dir'])
    def groovy(value):
        return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"
    lines = [task_container_config(shell_options=('-euo', 'pipefail')), 'process {']
    limits = []
    if max_cpus is not None and int(max_cpus) > 0:
        limits.append(f"cpus: {int(max_cpus)}")
    if max_memory is not None and str(max_memory).strip():
        limits.append(f"memory: {groovy(str(max_memory).strip())}")
    if limits:
        lines.append(f"    resourceLimits = [ {', '.join(limits)} ]")
    for image in selected_images(lock, assembly_tool):
        lines.append(f"    withLabel: {groovy(image['label'])} {{ container = {groovy(cache / image['cache_file'])} }}")
    return '\n'.join([*lines, '}', ''])


def _parse_memory_bytes(raw: Any) -> int | None:
    import re
    from decimal import Decimal
    match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)\s*(B|KB|MB|GB|TB)', str(raw).strip(), re.IGNORECASE)
    if match is None:
        return None
    gib = 1024 ** 3
    scale = {'B': 1, 'KB': 1024, 'MB': 1024 ** 2, 'GB': gib, 'TB': gib * 1024}[match[2].upper()]
    size = Decimal(match[1]) * scale
    if size <= 0 or size != int(size):
        return None
    return int(size)


def _admitted_budget_ceiling(resources: Mapping[str, Any], budget: str) -> Mapping[str, Any]:
    """Return the pre-adaptation root ceiling when clamped to a smaller remote VM."""
    adapted = resources.get('target_adapted')
    if isinstance(adapted, Mapping):
        unclamped = adapted.get(f'unclamped_{budget}')
        if (isinstance(unclamped, Mapping)
                and all(type(unclamped.get(k)) is int and unclamped[k] >= 0 for k in ('cpus', 'memory_bytes'))):
            return {
                'cpus': max(int(resources[budget]['cpus']), unclamped['cpus']),
                'memory_bytes': max(int(resources[budget]['memory_bytes']), unclamped['memory_bytes']),
            }
    return resources[budget]


def native_resource_config(plan: dict, resources: dict, lock_path: str, source_root: Path,
                           container_runtime: Mapping[str, str] | None = None,
                           bind_paths: Sequence[str | Path] = ()) -> str:
    """Bind compiled static tasks to one inherited process-lifetime compute slot.

    Native setup expressions are retained, including task-input closures. Dynamic
    templates are deliberately excluded: a waiter cannot own its child's slot.
    """
    import re
    import shlex
    required = resources['required']
    if any(type(required.get(k)) is not int or required[k] <= 0 for k in ('cpus', 'memory_bytes')):
        raise ValueError('explicit admitted CPU/RAM budget required')
    if not Path(lock_path).is_absolute():
        raise ValueError('shared compute lock must be absolute')
    compute_budget = resources.get('compute') or {}
    compute_cpus = (compute_budget['cpus']
                    if type(compute_budget.get('cpus')) is int and compute_budget['cpus'] > 0
                    else required['cpus'])
    compute_mem = (compute_budget['memory_bytes']
                   if type(compute_budget.get('memory_bytes')) is int and compute_budget['memory_bytes'] > 0
                   else required['memory_bytes'])
    overlap_budget = resources.get('coordinator_overlap') or {}
    overlap_cpus = (overlap_budget['cpus']
                    if type(overlap_budget.get('cpus')) is int and overlap_budget['cpus'] > 0
                    else required['cpus'])
    overlap_mem = (overlap_budget['memory_bytes']
                   if type(overlap_budget.get('memory_bytes')) is int and overlap_budget['memory_bytes'] > 0
                   else required['memory_bytes'])
    target_adapted = isinstance(resources.get('target_adapted'), Mapping)
    def groovy(value):
        return "'" + value.replace('\\', '\\\\').replace("'", "\\'").replace('\n', '\\n') + "'"
    # The descriptor stays open in .command.run and its descendants until exit;
    # no explicit unlock, timer or lock-file unlink can free a live writer's slot.
    acquire = f'exec 198>{shlex.quote(lock_path)}\nflock -x 198 || exit 1\n'
    lines = [f'executor.cpus = {required["cpus"]}',
             f'executor.memory = {groovy(str(required["memory_bytes"]) + " B")}', 'process {']
    seen = set()
    for component in plan['metadata']['static_components']:
        from native_components import NATIVE_COORDINATORS, PROCESS_CONTRACTS
        # Waiters must not own the compute slot needed by their descendants.
        # Role and overlap budget come from the shared selected resource policy,
        # not process-name heuristics or a workflow-specific scheduler.
        role = component['resources_json'].get('execution_role', 'compute')
        if role not in {'compute', 'coordinator'}:
            raise ValueError('unknown selected component execution resource role')
        selection = component['selection_json']
        comp_labels = set(selection.get('labels') or ())
        name = component['authority'].rsplit(':', 1)[1]
        if selection.get('native_process', name) != name or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name):
            raise ValueError('invalid compiled native process authority')
        if name in seen:
            continue
        seen.add(name)
        if role == 'coordinator':
            policy = component['resources_json']
            if (component['authority'] not in NATIVE_COORDINATORS or policy.get('gpu')
                    or policy.get('max_forks') != 1):
                raise ValueError('compute slot exemption requires a bounded native waiter')
            coord_lines = [f'  withName: {groovy(name)} {{', '    maxForks = 1']
            if target_adapted:
                coord_cpu = (policy.get('cpus') or {}).get('value')
                if type(coord_cpu) is int and coord_cpu > overlap_cpus:
                    coord_lines.append(f'    cpus = {overlap_cpus}')
                coord_mem = _parse_memory_bytes((policy.get('memory') or {}).get('value', ''))
                if coord_mem is not None and coord_mem > overlap_mem:
                    coord_lines.append(f'    memory = {groovy(str(overlap_mem) + " B")}')
            coord_lines.append('  }')
            lines += coord_lines
            continue
        directives = PROCESS_CONTRACTS[component['authority']][-1]
        setup = [directive[len('beforeScript '):] for directive in directives
                 if directive.startswith('beforeScript ')]
        if len(setup) > 1:
            raise ValueError('ambiguous compiled native setup authority')
        expression = setup[0] if setup else "''"
        # Publish the existing selected-component closure beside .command.sh,
        # before the container starts. Broad label binds otherwise make PRoot
        # clone unrelated weights from the job union for every task. This is
        # placement metadata, never an installer or an admission condition.
        import json
        dependency_map = {row['logical_id']: row for row in plan['metadata'].get('dependencies', [])}
        weights = [dependency_map[key] for sibling in plan['metadata']['static_components']
                   if sibling['authority'] == component['authority']
                   for key in sibling.get('dependency_ids', [])
                   if key in dependency_map and dependency_map[key]['kind'] == 'weights']
        selection = (sorted({row['relative_path'] for row in weights})
                     if 'dependencies' in plan['metadata'] and all(row.get('relative_path') for row in weights) else None)
        placement = ("printf '%s\\n' " + shlex.quote(json.dumps(selection)) + " > .bms-task-weights\n"
                     if 'dependencies' in plan['metadata'] else '')
        cpu = component['resources_json'].get('cpus', {})
        mem_val = _parse_memory_bytes((component['resources_json'].get('memory') or {}).get('value', ''))
        comp_gpu = component['resources_json'].get('gpu')
        assigned_gpu_ids = resources.get('gpu_ids') or []
        is_opendde = 'OpenDDE' in comp_labels or 'opendde' in component['authority'].lower()
        declared_gpu_count = (
            int(comp_gpu['count'])
            if isinstance(comp_gpu, Mapping) and type(comp_gpu.get('count')) is int
            else 0
        )
        projected_gpu_count = max(
            (
                int(row['gpu_count'])
                for row in (resources.get('components') or ())
                if isinstance(row, Mapping)
                and row.get('component_key') == component.get('component_key')
                and type(row.get('gpu_count')) is int
            ),
            default=0,
        )
        effective_gpu_count = max(declared_gpu_count, projected_gpu_count)
        lines += [f'  withName: {groovy(name)} {{']
        if name == 'MD_GROMACS_REPLICA' and cpu.get('parameter') == 'md_config.execution.ntmpi * md_config.execution.ntomp':
            replica_cpus = min(int(cpu["value"]), compute_cpus) if target_adapted else int(cpu["value"])
            lines += [f'    cpus = {replica_cpus}']
        elif target_adapted and type(cpu.get('value')) is int and cpu['value'] > compute_cpus:
            lines += [f'    cpus = {compute_cpus}']
        if target_adapted and mem_val is not None and mem_val > compute_mem:
            lines += [f'    memory = {groovy(str(compute_mem) + " B")}']
        if comp_gpu is not None and (effective_gpu_count > 1 or len(assigned_gpu_ids) > 1):
            if any(type(g) is not int or g < 0 for g in assigned_gpu_ids):
                raise ValueError('multi-GPU resource binding requires nonnegative integer gpu_ids')
            if effective_gpu_count > 1 and assigned_gpu_ids and len(assigned_gpu_ids) < effective_gpu_count:
                raise ValueError('multi-GPU resource binding has fewer gpu_ids than required gpu_count')
            lines += ['    maxForks = 1']
            if assigned_gpu_ids:
                selected_ids = assigned_gpu_ids[:effective_gpu_count] if effective_gpu_count > 1 else assigned_gpu_ids
                gpu_csv = ','.join(str(g) for g in selected_ids)
                lines += [f'    ext.gpu_ids = {groovy(gpu_csv)}']
        lines += ['    beforeScript = {',
                  f'      def nativeSetup = {expression}',
                  f'      return {groovy(acquire + placement)} + (nativeSetup instanceof Closure ? nativeSetup.call() : nativeSetup)',
                  '    }', '  }']
    # Nextflow launches apptainer tasks with `env -`; without an explicit
    # whitelist the attempt context never reaches native scripts, so they cannot
    # reach the attempt journal (generated-MSA requests, stage reports).
    whitelist = "apptainer.envWhitelist = 'BMS_COMPONENT_CONTEXT,BMS_COMPONENT_JOB_ID,BMS_COMPONENT_OUTPUT_DIR,BMS_ASSIGNED_GPU_IDS,NCCL_ASYNC_ERROR_HANDLING,TORCH_NCCL_ASYNC_ERROR_HANDLING,NCCL_SHM_DISABLE'"
    # Tasks also need the attempt's artifact root at the same path (the journal
    # resolves it). The env-based bind list is wiped by the same `env -`, so bind
    # through the generated config; the value is shell-quoted for Nextflow's script.
    binds = ','.join(f'{path}:{path}' for path in dict.fromkeys(str(Path(p)) for p in bind_paths))
    # The udocker/bms-container backend (remote workers) enables Nextflow's `singularity` scope and
    # disables `apptainer`, so the bind must be written to both scopes; only the enabled one applies.
    run_options = '\n'.join(f"{scope}.runOptions = {groovy('--bind ' + shlex.quote(binds))}"
                            for scope in ('apptainer', 'singularity')) if binds else ''
    return '\n'.join([*lines, '}', whitelist, run_options, task_container_config(container_runtime), ''])


def resource_bound_command(command, invocation, context, run_dir) -> list[str]:
    """Place child source operands and append typed execution config.

    The immutable compiler argv stays logical. Children own their launch/cache
    directories, so source-relative workflow/config paths are placed here, not
    by moving their cwd back into the shared checkout. Root argv is already
    placed by its launch owner (including retained-source/resume launches).
    """
    resources = context.get('resources', {})
    if not resources.get('required'):
        raise ValueError('component execution requires selected-plan resource reservation')
    if invocation is not None:
        from types import SimpleNamespace
        from services.remote_execution.targets import selected_plan_target_resources
        child = selected_plan_target_resources(SimpleNamespace(id=context['target_id']),
            invocation.execution_plan, gpu_ids=resources['gpu_ids'], scratch_bytes=0)
        required_ceiling = _admitted_budget_ceiling(resources, 'required')
        if any(child['required'][key] > required_ceiling[key] for key in ('cpus', 'memory_bytes')):
            raise ValueError('compiled child exceeds the shared root resource reservation')
        for budget in ('compute', 'coordinator_overlap'):
            if budget not in resources:
                raise ValueError('compiled child exceeds the admitted compute/coordinator subdivision')
            budget_ceiling = _admitted_budget_ceiling(resources, budget)
            if any(child[budget][key] > budget_ceiling[key] for key in ('cpus', 'memory_bytes')):
                raise ValueError('compiled child exceeds the admitted compute/coordinator subdivision')
    plan = invocation.execution_plan.to_dict() if invocation is not None else context['execution_plan']
    config = Path(run_dir) / 'component-resources.config'
    config.write_text(native_resource_config(plan, resources, context['resource_lock_path'],
                                           Path(context['working_directory']),
                                           bind_paths=[context['artifact_root'],
                                                       Path(context['ledger_path']).parent]))
    placed = list(command)
    if invocation is not None:
        source = Path(context['working_directory'])
        def source_path(value):
            return value if Path(value).is_absolute() else str(source / value)
        run = command.index('run') + 1
        placed[run] = source_path(command[run])
        for index, value in enumerate(command[:-1]):
            if value in ('-c', '-C'):
                placed[index + 1] = ','.join(source_path(path) for path in command[index + 1].split(','))
        # Nextflow discovers config from project/launch directories, neither of
        # which is the checkout root for a nested workflow in a child cwd.
        # An explicit -C retains its native replacement-config semantics.
        if '-C' not in command:
            placed[1:1] = ['-c', str(source / 'nextflow.config')]
    return [*placed, '-c', str(config)]


def retry_component_workflow(context_path: Path, *, component_id: str,
                             operation_id: str, failure_code: str, actor: str,
                             boot_id: str, continuation_lease_id: str,
                             resources: Mapping[str, Any],
                             native_invocations: list | None = None) -> dict[str, Any]:
    """Shared local/worker retry authorization; caller owns lease and launch.

    Native adapters supply only typed requests/receipts. The same compiler and
    run_component_workflow pump execute replacements and required collectors.
    """
    from component_runtime import digest, file_identity
    from services.nextflow import (compile_component_retry_invocation,
                                   component_checkpoint_parent_snapshot)
    from scripts.bms_md.spawn_replicas import prepare_replica_retry
    from scripts.bms_md.spawn_analysis import prepare_analysis_retry

    runtime = runtime_from_environment(context_path)
    if runtime is None:
        raise ValueError('retry requires its original component execution context')
    # Detach the admitted generation snapshot before any native compilation.
    # The original context file and runtime attempt/source/lease remain immutable.
    renewed_resources = json.loads(json.dumps(dict(resources)))
    required = renewed_resources.get('required', {})
    if (renewed_resources.get('execution_target_id') != runtime.target_id
            or any(type(required.get(key)) is not int or required[key] <= 0
                   for key in ('cpus', 'memory_bytes'))
            or not isinstance(renewed_resources.get('gpu_ids'), list)):
        raise ValueError('retry requires explicit same-target admitted resources')
    prior = runtime.retry_status(operation_id)
    if prior is not None:
        if (prior['component_id'] != component_id or prior['actor'] != actor
                or prior['continuation_lease_id'] != continuation_lease_id
                or runtime.root_state()['boot_id'] != boot_id
                or prior['resources'] != renewed_resources
                or prior['retry_context'].get('resources') != prior['resources']):
            raise ValueError('retry replay ownership/resources conflict')
        if native_invocations is not None:
            for reference in prior['generated_inputs']:
                path = runtime.artifact_root / reference['relative_path']
                if (not path.resolve().is_relative_to(runtime.artifact_root)
                        or file_identity(path) != (reference['sha256'], reference['size_bytes'])):
                    raise ValueError('retained retry compiler input changed')
            context = dict(runtime.context, **prior['retry_context'])
            context['native_runtime'] = prior['retry_context'].get('native_runtime',
                prior['retry_context']['parent']['params'])
            key = digest([component_id, operation_id])
            invocation = compile_component_retry_invocation(context, component_id=component_id,
                operation_id=operation_id, generation=prior['generation'],
                output_dir=prior['parent_snapshot']['output_dir'],
                working_directory=str(Path(context['working_directory']) / 'component-retries' / key),
                spawn_receipt=json.loads(Path(prior['native_parameters'].get('md_analysis_retry_spawn_receipt')
                    or prior['native_parameters']['md_retry_spawn_receipt']).read_bytes()))
            if (list(invocation.command) != prior['command']
                    or invocation.execution_plan.plan_sha256 != prior['plan_sha256']
                    or [item.reference for item in invocation.generated_inputs] != prior['generated_inputs']):
                raise ValueError('retry compiler replay changed the authorized generation')
            native_invocations.append(invocation)
        return prior
    context = dict(runtime.context, resources=renewed_resources)
    prepare_retry = (prepare_analysis_retry if runtime.request(component_id).stage == 'md_analysis'
                     else prepare_replica_retry)
    replacement, receipt = prepare_retry(runtime, component_id=component_id,
        operation_id=operation_id, failure_code=failure_code)
    generation = int((runtime.root_state() or {}).get('generation', 0)) + 1
    key = digest([component_id, operation_id])
    output = runtime.artifact_root / 'generations' / ('retry-' + key)
    work = Path(context['working_directory']) / 'component-retries' / key
    invocation = compile_component_retry_invocation(context, component_id=component_id,
        operation_id=operation_id, generation=generation, output_dir=str(output),
        working_directory=str(work), spawn_receipt=receipt)
    from types import SimpleNamespace
    from services.remote_execution.targets import selected_plan_target_resources
    selected = selected_plan_target_resources(SimpleNamespace(id=runtime.target_id),
        invocation.execution_plan, gpu_ids=renewed_resources['gpu_ids'], scratch_bytes=0)
    for budget in ('required', 'compute', 'coordinator_overlap'):
        if budget not in renewed_resources:
            raise ValueError('retry compilation exceeds the renewed admitted resource subdivision')
        budget_ceiling = _admitted_budget_ceiling(renewed_resources, budget)
        if any(selected[budget][key] > budget_ceiling[key] for key in ('cpus', 'memory_bytes')):
            raise ValueError('retry compilation exceeds the renewed admitted resource subdivision')
    if selected['minimum_gpu_memory_mb'] > renewed_resources.get('minimum_gpu_memory_mb', 0):
        raise ValueError('retry compilation exceeds the admitted physical GPU floor')
    parent = component_checkpoint_parent_snapshot(invocation, context)
    if native_invocations is not None:
        native_invocations.append(invocation)
    return runtime.retry_component(component_id, replacement=replacement,
        operation_id=operation_id, actor=actor, boot_id=boot_id, invocation=invocation,
        continuation_lease_id=continuation_lease_id, parent_snapshot=parent, resources=renewed_resources,
        retry_context={**{key: context[key] for key in
            ("parent", "execution_plan", "plan_sha256", "resources", "generation") if key in context},
            "native_runtime": context.get("native_runtime", context["parent"]["params"])})


def resume_md_workflow(context_path: Path, *, operation_id: str, pause_operation_id: str,
                       boot_id: str, continuation_lease_id: str, resources: Mapping[str, Any],
                       checkpoints: Mapping[str, Any] | None = None, native_invocations: list | None = None) -> dict[str, Any]:
    """Native production continuation on the retained attempt and replica roster."""
    from component_runtime import digest
    from services.nextflow import compile_component_retry_invocation, component_checkpoint_parent_snapshot
    runtime = runtime_from_environment(context_path)
    if runtime is None:
        raise ValueError('MD continuation requires retained component owner')
    state = runtime.root_state() or {}
    prior = state.get('continuation_edge', {})
    if prior.get('operation_id') == operation_id:
        if (prior.get('pause_operation_id') != pause_operation_id
                or prior.get('continuation_lease_id') != continuation_lease_id
                or prior.get('resources') != dict(resources)
                or (checkpoints is not None and prior.get('md_resume') != dict(checkpoints))):
            raise ValueError('MD continuation replay conflicts')
        if native_invocations is not None:
            invocation = compile_component_retry_invocation(prior['md_compiler_context'],
                component_id=runtime.root_job_id, operation_id=operation_id, generation=state['generation'],
                output_dir=prior['parent_snapshot']['output_dir'],
                working_directory=str(Path(prior['native_parameters']['work_dir']).parent),
                spawn_receipt=json.loads(Path(prior['native_parameters']['md_retry_spawn_receipt']).read_bytes()))
            if (list(invocation.command) != prior['command']
                    or invocation.execution_plan.plan_sha256 != prior['plan_sha256']):
                raise ValueError('MD continuation compiler replay changed')
            native_invocations.append(invocation)
        return state
    ids = runtime.group_children(f'{runtime.root_job_id}:md_replica')
    rows = []
    retained = {}
    for identity in ids:
        request = runtime.request(identity)
        params = request.payload['params']
        status = runtime.child_status(identity)
        if status['status'] == 'paused':
            retained[identity] = status['result']
        elif status['status'] not in {'queued', 'completed', 'execution_finished'}:
            raise ValueError('MD continuation has unresolved replica evidence')
        rows.append(dict(id=identity, name=request.payload.get('name', ''),
            replica_index=params['md_replica_index'], replica_seed=params['md_replica_seed'],
            attempt=params.get('md_attempt', 0), status=status['status']))
    rows.sort(key=lambda row: row['replica_index'])
    if not rows or [row['replica_index'] for row in rows] != list(range(params['md_replica_count'])):
        raise ValueError('MD continuation requires the original complete replica roster')
    supplied = dict(checkpoints) if checkpoints is not None else retained
    for identity in supplied:
        unknown = set(supplied[identity]) - set(retained[identity]) - {'md_resume_segment_id'}
        if unknown:
            raise ValueError('MD continuation cannot override science')
    previous = runtime.context['resources']
    if resources.get('execution_target_id') != runtime.target_id or resources.get('gpu_ids') != previous.get('gpu_ids'):
        raise ValueError('MD continuation target/GPU ownership conflicts')
    context = dict(runtime.context, resources=dict(resources))
    key = digest([runtime.root_job_id, operation_id])
    invocation = compile_component_retry_invocation(context, component_id=runtime.root_job_id,
        operation_id=operation_id, generation=int(state.get('generation', 0)) + 1,
        output_dir=str(runtime.artifact_root / 'generations' / ('resume-' + key)),
        working_directory=str(Path(context['working_directory']) / 'component-resumes' / key),
        spawn_receipt=dict(schema='bms.md.replica-spawn.v1', parent_job_id=runtime.root_job_id,
            engine=params['md_engine'], replica_count=len(rows), children=rows))
    from types import SimpleNamespace
    from services.remote_execution.targets import selected_plan_target_resources
    selected = selected_plan_target_resources(SimpleNamespace(id=runtime.target_id),
        invocation.execution_plan, gpu_ids=resources['gpu_ids'], scratch_bytes=0)
    for budget in ('required', 'compute', 'coordinator_overlap'):
        budget_ceiling = _admitted_budget_ceiling(resources, budget)
        if any(selected[budget][key] > budget_ceiling[key] for key in ('cpus', 'memory_bytes')):
            raise ValueError('MD continuation exceeds renewed root resources')
    if native_invocations is not None:
        native_invocations.append(invocation)
    return runtime.resume_md_production(operation_id=operation_id, pause_operation_id=pause_operation_id,
        boot_id=boot_id, continuation_lease_id=continuation_lease_id, invocation=invocation,
        parent_snapshot=component_checkpoint_parent_snapshot(invocation, context),
        resources=resources, checkpoints=supplied, compiler_context=context)


class LocalExternalServiceResponder:
    """Answer declared controller services for a local attempt.

    Remote attempts get the same data from the controller reconciler over SSH;
    here the attempt owner is already the controller host, so it calls the same
    provider-agnostic preparation and acceptance code and writes into the same
    ledger. Provider choice, credentials and retry timing stay in the shared
    MSA modules; nothing here names a provider.
    """

    def __init__(self, runtime):
        import threading
        self.runtime = runtime
        self.stop_event = threading.Event()
        self.thread = None
        self.retry_at = 0.0

    def poll(self) -> None:
        import threading
        import time
        if self.runtime.target_id != 'local' or self.stop_event.is_set():
            return
        if self.thread is not None and self.thread.is_alive():
            return
        if time.monotonic() < self.retry_at:
            return
        pending = self.runtime.pending_external_services()
        if not pending:
            return
        self.thread = threading.Thread(target=self._serve, args=(pending[0],), daemon=True,
                                       name='local-external-service')
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def _serve(self, request: dict) -> None:
        import shutil
        import time
        from biomodstack_msa_api import ClientConfig, PendingMSA, preparation_stop_scope
        from services.model_msa_handoff import (accept_generated_msa, generated_msa_service_supported,
                                                prepare_generated_msa)
        runtime, request_id = self.runtime, request['request_id']
        if not generated_msa_service_supported(request['service']):
            runtime.fail_external_service(request_id)
            return
        root = runtime.artifact_root / 'external-services'
        staging = root / ('.staging-' + request_id)
        try:
            shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True)
            with preparation_stop_scope(self.stop_event):
                sha = prepare_generated_msa(request, staging / 'prepared')
            destination = root / request_id / sha
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                os.replace(staging / 'prepared', destination)
            accept_generated_msa(runtime, request_id, sha)
        except PendingMSA as exc:
            delay = max(1.0, float((exc.operation or {}).get('retry_after_seconds', ClientConfig().poll_seconds)))
            self.retry_at = time.monotonic() + delay
        except BaseException as exc:
            message = f'generated MSA preparation failed: {type(exc).__name__}: {str(exc)[:500]}'
            print('[component_adapter] ' + message, file=sys.stderr, flush=True)
            try:  # the ledger keeps only a fixed message; keep the cause beside it
                root.mkdir(parents=True, exist_ok=True)
                (root / (request_id + '.failure.txt')).write_text(message + '\n')
            except OSError:
                pass
            if not self.stop_event.is_set():
                runtime.fail_external_service(request_id)
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def _is_source_checkout(directory: Path) -> bool:
    return directory == _ROOT or (directory / ".git").exists()


def _resolve_root_log_path(context: Mapping[str, Any], runtime: ComponentRuntime, work: Path) -> Path:
    """Keep component-root.log out of local source checkouts while preserving remote attempt paths."""
    explicit = context.get("root_log_path")
    if isinstance(explicit, str) and explicit.strip():
        candidate = Path(explicit)
        if candidate.is_absolute():
            return candidate
    if runtime.target_id == "local" or _is_source_checkout(work):
        parent_output = (context.get("parent") or {}).get("output_dir")
        if isinstance(parent_output, str) and parent_output.strip():
            candidate = Path(parent_output).resolve()
            if candidate == runtime.artifact_root or candidate.is_relative_to(runtime.artifact_root):
                return candidate / "component-root.log"
        return runtime.artifact_root / "component-root.log"
    return work / "component-root.log"


def run_component_workflow(context_path: Path) -> int:
    """Pump native root and serialized children on the same selected worker.

    The compiler and native workflow collectors remain scientific authorities.
    Exit zero exposes child bytes for native collection, never fabricated result
    references. Each native process owns a separate process group in this same
    session, so the worker's existing session-wide cancellation remains valid.
    """
    import signal
    import subprocess
    import time
    from component_runtime import NativeInvocation, canonical_bytes, durable_write
    from services.nextflow import compile_component_nextflow_invocation, component_native_parent_snapshot

    context_path = Path(context_path).resolve(strict=True)
    context = json.loads(context_path.read_text())
    command = context["root_command"]
    if not isinstance(command, list) or not command or any(type(x) is not str or "\x00" in x for x in command):
        raise ValueError("trusted root compiler argv is required")
    work = Path(context["working_directory"]).resolve(strict=True)
    os.environ["BMS_COMPONENT_CONTEXT"] = str(context_path)
    os.environ["APPTAINERENV_BMS_COMPONENT_CONTEXT"] = str(context_path)
    runtime = _runtime()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    identity = _process_identity(os.getpid())
    owner = f"pid:{identity['pid']}:start:{identity['start_ticks']}"
    state_path = Path(context.get("root_state_path", str(context_path.with_suffix(".state.json"))))
    state_path.parent.mkdir(parents=True, exist_ok=True)
    prior = runtime.root_state() or {}
    generation = int(prior.get("generation", 0))
    edge = prior.get("continuation_edge")
    if edge:
        context = current_generation_context(context, prior)
        if prior.get("state") == "resume_ready":
            command = edge["command"]

    def publish(state: str, **detail: Any) -> None:
        if edge is not None:
            detail['continuation_edge'] = edge
        pause = (runtime.root_state() or {}).get('md_pause')
        if pause:
            detail['md_pause'] = pause
        runtime.set_root_state(state, owner_id=owner, boot_id=boot, generation=generation, **detail)
        durable_write(state_path, canonical_bytes(dict(attempt_id=runtime.attempt_id,
            target_id=runtime.target_id, lease_id=runtime.lease_id, **runtime.root_state())))
        if state in {"completed", "failed", "cancelled", "paused"} and detail.get("quiescent"):
            runtime.publish_projection()

    if not runtime.claim_root(owner_id=owner, boot_id=boot):
        # Never overwrite a live predecessor's projection, relaunch an ambiguous
        # root, or convert a paused checkpoint into an automatic continuation.
        previous = runtime.root_state()
        if previous["state"] == "completed":
            return 0
        return 75 if previous["state"] == "paused" else 1

    output_root = Path(context.get("child_output_root", runtime.artifact_root / "components")).resolve()
    default_child_work = (state_path.parent / "components"
                          if runtime.target_id == "local" or _is_source_checkout(work)
                          else work / "components")
    child_work_root = Path(context.get("child_work_root", default_child_work)).resolve()
    if not output_root.is_relative_to(runtime.artifact_root):
        raise ValueError("child output root must remain in attempt artifacts")
    output_root.mkdir(parents=True, exist_ok=True)
    child_work_root.mkdir(parents=True, exist_ok=True)
    processes = []
    root = None
    active = []
    responder = LocalExternalServiceResponder(runtime)
    stopping = False
    old_handlers = {}

    def stop_requested(signum, frame):
        nonlocal stopping
        stopping = True

    for signum in (signal.SIGTERM, signal.SIGINT):
        old_handlers[signum] = signal.signal(signum, stop_requested)

    def start_native(argv, cwd, log_path, *, job_id=None, output_dir=None):
        environment = os.environ.copy()
        values = {'BMS_COMPONENT_CONTEXT': str(context_path),
                  'BMS_COMPONENT_JOB_ID': str(job_id or runtime.root_job_id),
                  'BMS_COMPONENT_OUTPUT_DIR': str(output_dir or context.get('parent', {}).get('output_dir', runtime.artifact_root))}
        for key, value in values.items():
            environment[key] = value
            environment['APPTAINERENV_' + key] = value
            environment['SINGULARITYENV_' + key] = value
        source_root = Path(__file__).resolve().parents[2]
        pythonpath = os.pathsep.join([str(source_root), str(_API), environment.get('PYTHONPATH', '')])
        environment['PYTHONPATH'] = pythonpath
        environment['APPTAINERENV_PYTHONPATH'] = pythonpath
        environment['SINGULARITYENV_PYTHONPATH'] = pythonpath
        # The ledger is an explicit task dependency, not a staged scientific
        # input. Bind its small attempt workspace at the same path in containers.
        directories = dict.fromkeys([context_path.parent, Path(context["ledger_path"]).parent, runtime.artifact_root])
        binds = ','.join(f'{path}:{path}' for path in directories)
        for key in ('APPTAINER_BINDPATH', 'SINGULARITY_BINDPATH'):
            environment[key] = ','.join(value for value in (environment.get(key), binds) if value)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log:
            try:
                process = subprocess.Popen(list(argv), cwd=cwd, env=environment,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, process_group=0)
            except OSError as exc:
                if job_id is not None:
                    # Popen itself rejected before returning a process: genuine
                    # launcher evidence, not a scientific nonzero-exit guess.
                    runtime.fail(str(job_id), owner_id=owner, boot_id=boot, quiescent=True,
                        reason="native process spawn rejected", failure_receipt=dict(
                            code="spawn_rejected", source="scheduler_launch",
                            message="native process spawn rejected"))
                raise RuntimeError("native process spawn rejected") from exc
        processes.append(process)
        process._bms_identity = _process_identity(process.pid)
        process._bms_writer_identity = dict(boot_id=boot, supervisor_pid=process.pid,
            supervisor_start_ticks=process._bms_identity['start_ticks'], component_scope=values)
        return process

    try:
        publish("starting", quiescent=False, owned_writers=[])
        root_log_path = _resolve_root_log_path(context, runtime, work)
        root = start_native(resource_bound_command(command, None, context, state_path.parent), work, root_log_path)
        publish("running", quiescent=False, owned_writers=[dict(_process_identity(root.pid), boot_id=boot)])
        while True:
            if stopping:
                runtime.request_cancel()
            try:
                runtime.check_active()
            except RuntimeError:
                quiet = _stop_processes(processes)
                publish("cancelled" if quiet else "uncertain", quiescent=quiet,
                        reason="cancellation requested; native writers reconciled" if quiet else "native writers remain")
                return 130

            pause = (runtime.root_state() or {}).get('md_pause')
            if pause:
                from services.md.pause_actuator import _pause_boundary
                for child_id, process, output_dir in active:
                    if child_id in pause['component_ids'] and process.poll() is None:
                        native = Path(runtime.native_parent(child_id)['params']['md_resume_output_dir'])
                        native.mkdir(parents=True, exist_ok=True)
                        _pause_boundary(native, idempotency_key=pause['operation_id'], reuse_existing=True)

            for child_id, process, output_dir in tuple(active):
                code = process.poll()
                if code is not None and not _owned_group_writers(process):
                    if pause and child_id in pause['component_ids'] and code != 0:
                        from services.md.pause_actuator import (_checkpoint_receipt, _snapshot_checkpoint)
                        native = Path(runtime.native_parent(child_id)['params']['md_resume_output_dir'])
                        boundary = native / '.bms-pause-boundary.json'
                        receipt, checkpoint, relative = _checkpoint_receipt([native],
                            minimum_mtime_ns=boundary.stat().st_mtime_ns)
                        params = runtime.request(child_id).payload['params']
                        if (receipt['execution_plan_sha256'] != params['md_execution_plan_sha256']
                                or receipt['compatibility_key'] != params['md_compatibility_key']):
                            raise ValueError('MD pause receipt science identity conflicts')
                        snapshot, _, _ = _snapshot_checkpoint(checkpoint_path=checkpoint,
                            source_relative_path=relative, segment_id=__import__('hashlib').sha256(pause['operation_id'].encode()).hexdigest(),
                            sha256=receipt['sha256'])
                        runtime.md_execution_paused(child_id, owner_id=owner, boot_id=boot, checkpoint=dict(
                            md_resume_checkpoint=str(snapshot), md_resume_checkpoint_sha256=receipt['sha256'],
                            md_resume_output_dir=str(native), receipt=receipt,
                            receipt_bytes=(native / 'md-checkpoint-receipt.json').stat().st_size, output_dir=str(output_dir)))
                    else:
                        runtime.execution_finished(child_id, owner_id=owner, boot_id=boot,
                            output_dir=str(output_dir), exit_code=code)
                    active.remove((child_id, process, output_dir))

            if pause and not active:
                quiet = _stop_processes([root])
                publish('paused' if quiet else 'uncertain', quiescent=quiet,
                        md_checkpoints={identity: runtime.child_status(identity)['result']
                            for identity in pause['component_ids']
                            if runtime.child_status(identity)['status'] == 'paused'},
                        reason='MD production checkpoint stop' if quiet else 'native root writers remain')
                return 75 if quiet else 1

            root_code = root.poll()
            if root_code is not None:
                if active or _owned_group_writers(root):
                    quiet = _stop_processes(processes)
                    publish("failed" if quiet else "uncertain", quiescent=quiet,
                            reason="root exited while native writers remained", exit_code=root_code)
                    return 1
                checkpoints = runtime.pending_checkpoints()
                if checkpoints and root_code == 0:
                    publish("paused", quiescent=True, exit_code=root_code,
                            checkpoint_ids=[row["checkpoint"]["checkpoint_id"] for row in checkpoints])
                    return 75
                if root_code == 0:
                    children = runtime.children()
                    if children:
                        runtime.join_children([row['job_id'] for row in children])
                state = "completed" if root_code == 0 else "failed"
                publish(state, quiescent=True, exit_code=root_code,
                        reason="native workflow collectors finished" if state == "completed" else "native workflow failed or children remain queued")
                return 0 if state == "completed" else 1

            responder.poll()
            pending = runtime.pending()
            if active:
                # Only descend into the active parent's declared children;
                # siblings stay serialized without a fleet of idle JVMs.
                pending = tuple(child for child in pending
                    if runtime.request(child).parent_job_id == active[-1][0])
            if pending and not pause:
                child_id = pending[0]
                child_dir = child_id.replace(":", "-")
                output_dir = output_root / child_dir
                child_work = child_work_root / child_dir
                output_dir.mkdir(parents=True, exist_ok=True)
                child_work.mkdir(parents=True, exist_ok=True)
                child_context = dict(context, child_id=child_id,
                    child_output_dir=str(output_dir), child_working_directory=str(child_work),
                    native_runtime=context.get('native_runtime', context.get('parent', {}).get('params', {})),
                    md_resume=(edge or {}).get('md_resume', {}))
                request = runtime.request(child_id)
                if request.parent_job_id != runtime.root_job_id:
                    child_context['parent'] = runtime.native_parent(request.parent_job_id)
                launched = []

                def compile_native(request):
                    invocation = compile_component_nextflow_invocation(request, child_context)
                    if not isinstance(invocation, NativeInvocation):
                        raise ValueError("native compiler must return NativeInvocation")
                    if child_id not in child_context['md_resume']:
                        runtime.bind_native_parent(child_id,
                            component_native_parent_snapshot(invocation, request, child_context),
                            owner_id=owner, boot_id=boot)
                    return invocation

                def launch_native(invocation, request, owner_runtime):
                    invocation.materialize_inputs(output_dir)
                    launched.append(start_native(resource_bound_command(invocation.command, invocation, child_context, child_work),
                        child_work, child_work / "component.log", job_id=child_id, output_dir=output_dir))

                try:
                    claimed = runtime.dispatch(child_id, owner_id=owner, boot_id=boot,
                        compile_native=compile_native, launch_native=launch_native)
                except Exception:
                    if runtime.child_status(child_id)["status"] == "failed":
                        # A compiler rejection is definitive, not an ambiguous
                        # launch. Existing native parent failure policy decides.
                        continue
                    raise
                if claimed:
                    active.append((child_id, launched[0], output_dir))
                    publish("running", quiescent=False, owned_writers=[
                        dict(_process_identity(p.pid), boot_id=boot)
                        for p in [root, *(row[1] for row in active)] if p.poll() is None])
            time.sleep(0.1)
    except BaseException:
        quiet = _stop_processes(processes)
        if (runtime.root_state() or {}).get("state") not in {"completed", "failed", "cancelled", "paused"}:
            publish("failed" if quiet else "uncertain", quiescent=quiet,
                    reason="component owner interrupted; durable claims retained")
        raise
    finally:
        responder.stop()
        for signum, handler in old_handlers.items():
            signal.signal(signum, handler)


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Run the shared native component workflow owner")
    parser.add_argument("--context", required=True, type=Path)
    args = parser.parse_args()
    if not args.context.is_absolute():
        parser.error("--context must be an absolute trusted launch context")
    return run_component_workflow(args.context)


if __name__ == "__main__":
    raise SystemExit(main())
