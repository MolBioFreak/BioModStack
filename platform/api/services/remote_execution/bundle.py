"""Compile immutable workflow-neutral packages for remote execution."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import fcntl

import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tarfile
import threading
import uuid

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Literal, Mapping
from component_runtime import NativeInvocation, SelectedExecutionPlan, SourceIdentity

from paths import get_code_root, get_container_dir, get_data_root, get_weights_root, get_inputs_dir, get_results_dir
from services.result_contracts import resolve_result_contract

from .contracts import RemoteExecutionEnvelope, RemoteFileRecord
from .images import IMAGE_SELECTORS, resolve_image, image_reference


class RemoteBundleError(RuntimeError):
    pass


_SOURCE_IDENTITY_RE = re.compile(r"^[0-9a-f]{40}$")

# Process-level verified stamp caches for immutable runtime CAS images and weights.
# Never used for writable or job-private input files (role == 'input').
from lib import shared_runtime_images as _shared_runtime_images

_VERIFIED_IMAGE_STAMPS = _shared_runtime_images._VERIFIED_IMAGE_STAMPS
_VERIFIED_WEIGHT_STAMPS_LOCK = threading.Lock()
_VERIFIED_WEIGHT_STAMPS: OrderedDict[tuple[str, tuple[int, ...]], str] = OrderedDict()
_VERIFIED_WEIGHT_STAMPS_MAX = 8192


def clear_verified_stamp_caches() -> None:
    """Clear process-level verified image and runtime weight stamp caches."""
    _shared_runtime_images.clear_verified_image_stamps()
    with _VERIFIED_WEIGHT_STAMPS_LOCK:
        _VERIFIED_WEIGHT_STAMPS.clear()


def _get_verified_weight_sha256(concrete: Path, stamp: tuple[int, ...]) -> str | None:
    key = (str(concrete), stamp)
    with _VERIFIED_WEIGHT_STAMPS_LOCK:
        digest = _VERIFIED_WEIGHT_STAMPS.get(key)
        if digest is not None:
            _VERIFIED_WEIGHT_STAMPS.move_to_end(key)
        return digest


def _put_verified_weight_sha256(concrete: Path, stamp: tuple[int, ...], digest: str) -> None:
    key = (str(concrete), stamp)
    with _VERIFIED_WEIGHT_STAMPS_LOCK:
        _VERIFIED_WEIGHT_STAMPS[key] = digest
        _VERIFIED_WEIGHT_STAMPS.move_to_end(key)
        while len(_VERIFIED_WEIGHT_STAMPS) > _VERIFIED_WEIGHT_STAMPS_MAX:
            _VERIFIED_WEIGHT_STAMPS.popitem(last=False)


@dataclass(frozen=True, slots=True)
class TransferPlan:
    source: Path
    remote_destination: str
    origin: Path | None = None


@dataclass(frozen=True, slots=True)
class PreparedRemoteBundle:
    attempt_id: str
    local_attempt_dir: Path
    remote_attempt_dir: str
    remote_source_dir: str
    remote_runtime_dir: str
    remote_output_alias: str
    local_output_dir: Path
    envelope: RemoteExecutionEnvelope
    envelope_sha256: str
    runtime_identity_sha256: str
    source_transfer: TransferPlan
    runtime_transfers: tuple[TransferPlan, ...]
    input_transfers: tuple[TransferPlan, ...]
    runtime_images: tuple[CacheTransferArtifact, ...] = ()
    runtime_weights: tuple[CacheTransferArtifact, ...] = ()
    weight_layout: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class CacheTransferArtifact:
    source: Path
    remote_destination: str
    sha256: str
    size_bytes: int
    mode: int
    role: str
    aliases: tuple[str, ...] = ()
    link_target: str | None = None


def bind_resource_admission(bundle: PreparedRemoteBundle, admission: dict, *,
                            resource_monitor: dict | None = None) -> PreparedRemoteBundle:
    """Seal admission into existing context/envelope bytes before their staging CAS."""
    from dataclasses import replace
    resources = json.loads(bundle.envelope.environment['BMS_TARGET_RESOURCES'])
    if (admission.get('execution_target_id') != bundle.envelope.execution_target_id
            or admission.get('required') != resources['required']
            or admission.get('minimum_gpu_memory_mb', 0) < resources.get('minimum_gpu_memory_mb', 0)):
        raise RemoteBundleError('Target resource admission differs from the selected plan')
    resources.update(admission=admission, admission_required=False)
    records = list(bundle.envelope.files)
    for transfer in bundle.input_transfers:
        if transfer.source.name == 'component-context.json':
            context = json.loads(transfer.source.read_text())
            context['resources'].update(resources)
            transfer.source.write_bytes(_canonical_bytes(context))
            records = [_record_file(transfer.source, row.relative_path, row.role)
                       if row.relative_path == 'inputs/component-context.json' else row for row in records]
    envelope = bundle.envelope.model_copy(update={'files': records, 'resource_monitor': resource_monitor,
        'environment': {**bundle.envelope.environment, 'BMS_TARGET_RESOURCES': json.dumps(resources, sort_keys=True)}})
    payload = _canonical_bytes(envelope.model_dump(mode='json', by_alias=True))
    (bundle.local_attempt_dir / 'execution-envelope.json').write_bytes(payload)
    return replace(bundle, envelope=envelope, envelope_sha256=hashlib.sha256(payload).hexdigest())


def uncached_runtime_transfers(bundle: PreparedRemoteBundle) -> tuple[TransferPlan, ...]:
    """Private generated metadata only; shared support bodies use the CAS path."""
    private = []
    for row in bundle.envelope.files:
        if row.role != 'runtime' or row.link_target is not None or not row.mode & 0o222:
            continue
        destination = bundle.remote_runtime_dir.rstrip('/') + '/' + row.relative_path.removeprefix('runtime/')
        matches = [t for t in bundle.runtime_transfers if destination == t.remote_destination
                   or destination.startswith(t.remote_destination.rstrip('/') + '/')]
        if len(matches) != 1:
            raise RemoteBundleError('Private runtime file has ambiguous transport authority')
        transfer = matches[0]
        suffix = destination[len(transfer.remote_destination):].lstrip('/')
        private.append(TransferPlan(transfer.source / suffix if suffix else transfer.source, destination))
    return tuple(private)


def cache_transfer_artifacts(bundle: PreparedRemoteBundle) -> tuple[CacheTransferArtifact, ...]:
    """Project the existing authoritative envelope, never a second model registry.

    Relocated support-python bodies and internal links use the same cache path.
    Small destination-dependent configs/listings travel privately; they do not
    populate the shared payload cache. Source archives carry source members.
    Shared SIF identities/aliases come from the authenticated manifest and use the
    worker's shared-image store. Scientific readers pin canonical regular objects;
    semantic aliases exist only for compatible callers.
    """
    result: list[CacheTransferArtifact] = []
    for record in bundle.envelope.files:
        relative = PurePosixPath(record.relative_path)
        if (record.link_target is not None or relative.parts[0] not in {"source", "runtime"}
                or record.role != relative.parts[0]):
            continue
        if record.role == "runtime" and record.mode & 0o222:
            continue
        if relative.parts[0] == "source":
            # The archive carries every workflow/source leaf without thousands of SSH calls.
            if record.relative_path not in {"source/.bms-source.tar", "source/.bms-source.tar.gz"}:
                continue
            leaf = PurePosixPath(*relative.parts[1:])
            source = bundle.source_transfer.source.joinpath(*leaf.parts)
            destination = f"{bundle.remote_source_dir}/{leaf}"
        else:
            destination = f"{bundle.remote_runtime_dir}/{'/'.join(relative.parts[1:])}"
            matches = [transfer for transfer in bundle.runtime_transfers
                       if destination == transfer.remote_destination
                       or destination.startswith(transfer.remote_destination.rstrip('/') + '/')]
            if len(matches) != 1:
                raise RemoteBundleError("Cache artifact has ambiguous transport authority")
            transfer = matches[0]
            suffix = destination[len(transfer.remote_destination):].lstrip('/')
            source = transfer.source / suffix if suffix else transfer.source
        result.append(CacheTransferArtifact(
            source=source, remote_destination=destination, sha256=record.sha256,
            size_bytes=record.size_bytes, mode=record.mode, role=relative.parts[0],
        ))
    return tuple(result) + tuple(getattr(bundle, "runtime_images", ()))


def _plan_uses_opendde(plan: SelectedExecutionPlan | None) -> bool:
    if plan is None:
        return False
    metadata = getattr(plan, 'metadata', None)
    for component in (*getattr(metadata, 'static_components', ()), *getattr(metadata, 'dynamic_templates', ())):
        authority = str(getattr(component, 'authority', '') or '').lower()
        comp_key = str(getattr(component, 'component_key', '') or '').lower()
        if 'opendde' in authority or 'opendde' in comp_key:
            return True
    for dependency in getattr(plan, 'dependencies', ()) or ():
        rel = str(getattr(dependency, 'relative_path', '') or '').lower()
        if rel == 'opendde.sif' or rel.startswith('opendde/'):
            return True
    return False


def _plan_has_opendde_backbone_design(plan: SelectedExecutionPlan | None) -> bool:
    if plan is None:
        return False
    metadata = getattr(plan, 'metadata', None)
    for component in (*getattr(metadata, 'static_components', ()), *getattr(metadata, 'dynamic_templates', ())):
        comp_key = str(getattr(component, 'component_key', '') or '')
        authority = str(getattr(component, 'authority', '') or '')
        if comp_key == 'OpenDDEDesignBackbone' or 'OpenDDEDesignBackbone' in authority:
            return True
    return False


def _opendde_co_nested_settings(params: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(params, dict):
        return {}
    raw = params.get('pcad_opendde_co_settings_json') or params.get('opendde_co_settings')
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _opendde_bool_flag(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {'true', '1', 'yes', 'on'}:
        return True
    if text in {'false', '0', 'no', 'off'}:
        return False
    return default


def _validate_remote_opendde_contract(job: Any, effective_params: dict[str, Any], plan: SelectedExecutionPlan | None) -> None:
    model_id = str(getattr(job, 'model_id', '') or '').strip().lower()
    mode = str(getattr(job, 'mode', '') or '').strip().lower()
    is_opendde_model = model_id == 'opendde'
    is_cm_model = model_id == 'conformational_mapping'
    is_co_design = (
        (is_opendde_model and mode == 'design_backbone')
        or str(effective_params.get('pcad_backend') or '').strip().lower() == 'opendde_co'
        or str(effective_params.get('generator') or '').strip().lower() == 'opendde_co'
        or _plan_has_opendde_backbone_design(plan)
    )
    uses_opendde = (
        is_opendde_model
        or is_co_design
        or str(effective_params.get('pred_method') or '').strip().lower() == 'opendde'
        or _plan_uses_opendde(plan)
    )
    if not uses_opendde:
        return
    if is_opendde_model and not is_co_design and effective_params.get('pred_method', 'opendde') != 'opendde':
        raise RemoteBundleError('A mixed model invocation requires separate model-native MSA preparation')
    merged_params = dict(effective_params)
    if is_co_design:
        nested_co = _opendde_co_nested_settings(effective_params)
        for key in (
            'opendde_use_msa',
            'opendde_msa_backend',
            'opendde_checkpoint',
            'opendde_layernorm_type',
            'opendde_use_rna_msa',
            'opendde_cp_size',
            'opendde_kernel_mode',
        ):
            if key in nested_co and nested_co[key] is not None:
                merged_params[key] = nested_co[key]
    if is_co_design:
        for candidate in (effective_params.get('opendde_checkpoint'), merged_params.get('opendde_checkpoint') or 'opendde_v2_co'):
            if candidate is None or (isinstance(candidate, str) and not candidate.strip()):
                continue
            raw_ckpt = str(candidate).strip().lower()
            if 'v1' in raw_ckpt or raw_ckpt != 'opendde_v2_co':
                raise RemoteBundleError(
                    f'OpenDDE masked backbone design requires opendde_v2_co before remote bundling; rejected: {raw_ckpt}'
                )
    elif is_opendde_model or merged_params.get('opendde_checkpoint') is not None:
        raw_ckpt = str(merged_params.get('opendde_checkpoint') or 'opendde_v2').strip().lower()
        if 'v1' in raw_ckpt or raw_ckpt not in {'opendde_v2', 'opendde_v2_co'}:
            raise RemoteBundleError(f'OpenDDE v1 or unsupported checkpoint rejected before remote bundling: {raw_ckpt}')
    for dependency in getattr(plan, 'dependencies', ()) or ():
        rel = str(getattr(dependency, 'relative_path', '') or '')
        if rel.lower().startswith('opendde/') and 'v1' in Path(rel).name.lower():
            raise RemoteBundleError(f'OpenDDE v1 checkpoint dependency rejected before remote bundling: {rel}')
        if is_co_design and rel.lower() == 'opendde/checkpoint/opendde_v2.pt':
            raise RemoteBundleError(f'OpenDDE CO design requires opendde_v2_co.pt, not {rel}')
    raw_backend = str(merged_params.get('opendde_msa_backend') or ('' if is_co_design else 'auto')).strip().lower()
    if raw_backend == 'local':
        raise RemoteBundleError('OpenDDE local MSA search is forbidden for remote execution')
    if effective_params.get('opendde_layernorm_type') is not None:
        top_ln = str(effective_params.get('opendde_layernorm_type') or 'torch').strip().lower()
        if top_ln not in {'torch', 'fast_layernorm'}:
            raise RemoteBundleError(f'Unsupported opendde_layernorm_type before remote bundling: {top_ln!r}')
    raw_ln = str(merged_params.get('opendde_layernorm_type') or 'torch').strip().lower()
    if raw_ln not in {'torch', 'fast_layernorm'}:
        raise RemoteBundleError(f'Unsupported opendde_layernorm_type before remote bundling: {raw_ln!r}')
    default_use_msa = not is_co_design
    use_msa_flag = _opendde_bool_flag(merged_params.get('opendde_use_msa'), default=default_use_msa) and raw_backend != 'none'
    if _opendde_bool_flag(merged_params.get('opendde_use_rna_msa'), default=False) and not use_msa_flag:
        raise RemoteBundleError('OpenDDE v2 RNA MSA (opendde_use_rna_msa=true) requires opendde_use_msa=true')
    if merged_params.get('opendde_cp_size') is not None:
        raw_cp = merged_params.get('opendde_cp_size')
        if isinstance(raw_cp, bool):
            raise RemoteBundleError(f'Invalid opendde_cp_size before remote bundling: {raw_cp!r}')
        if isinstance(raw_cp, str) and raw_cp.strip().isdigit():
            cp_size = int(raw_cp.strip())
        elif isinstance(raw_cp, int):
            cp_size = raw_cp
        else:
            raise RemoteBundleError(f'Invalid opendde_cp_size before remote bundling: {raw_cp!r}')
        if not 1 <= cp_size <= 8:
            raise RemoteBundleError(f'opendde_cp_size must be between 1 and 8, got {cp_size}')
        if cp_size > 1 and str(merged_params.get('opendde_kernel_mode') or 'auto').strip().lower() == '0':
            raise RemoteBundleError('Multi-GPU OpenDDE context parallelism (opendde_cp_size > 1) requires OPENDDE_KERNEL != 0')
    if is_cm_model and effective_params.get('cm_request_path'):
        cm_path = Path(str(effective_params['cm_request_path']))
        if not cm_path.is_symlink() and cm_path.is_file():
            try:
                cm_req = json.loads(cm_path.read_bytes())
            except Exception as exc:
                raise RemoteBundleError(f'Invalid CM request JSON before remote bundling: {exc}') from exc
            if isinstance(cm_req, dict) and cm_req.get('backend') == 'opendde_v2_ensemble':
                od_cfg = cm_req.get('opendde') or {}
                cm_ckpt = str(od_cfg.get('checkpoint') or 'opendde_v2').strip().lower()
                if 'v1' in cm_ckpt or cm_ckpt != 'opendde_v2':
                    raise RemoteBundleError(f'OpenDDE v1 or unsupported CM checkpoint rejected before remote bundling: {cm_ckpt}')
                fp = cm_req.get('feature_policy') or {}
                if fp.get('templates_enabled'):
                    raise RemoteBundleError('OpenDDE v2 template search is forbidden for remote execution')
                if fp.get('rna_msa_enabled'):
                    raise RemoteBundleError('OpenDDE v2 RNA MSA search is forbidden for remote execution')
                if str(fp.get('msa_provider') or '').strip().lower() == 'local':
                    raise RemoteBundleError('OpenDDE local MSA search is forbidden for remote execution')
                cm_cp = od_cfg.get('cp_size', 1)
                if isinstance(cm_cp, bool) or not isinstance(cm_cp, int) or not 1 <= cm_cp <= 8:
                    raise RemoteBundleError(f'CM opendde.cp_size must be between 1 and 8, got {cm_cp!r}')
                if cm_cp > 1 and str(od_cfg.get('kernel_mode') or 'auto').strip().lower() == '0':
                    raise RemoteBundleError('Multi-GPU OpenDDE context parallelism (opendde_cp_size > 1) requires OPENDDE_KERNEL != 0')
    all_generated_services = [
        svc for svc in getattr(getattr(plan, 'metadata', None), 'external_services', ())
        if getattr(svc, 'logical_id', None) in {'opendde:generated_msa', 'protenix:generated_msa'}
    ]
    active_generated_services = [
        svc for svc in all_generated_services
        if getattr(svc, 'state', None) == 'planned_from_generated_candidates'
    ]
    raw_provider = str(effective_params.get('msa_provider') or '').strip().lower()
    if raw_provider == 'local':
        raise RemoteBundleError('OpenDDE local MSA search is forbidden for remote execution')
    if is_cm_model:
        return
    search = use_msa_flag
    if all_generated_services:
        if active_generated_services and any(
            str(getattr(svc, 'provider', '') or '').strip().lower() == 'local'
            for svc in active_generated_services
        ):
            raise RemoteBundleError('OpenDDE local MSA search is forbidden for remote execution')
    elif search:
        if not effective_params.get('opendde_prepared_msa_dir'):
            raise RemoteBundleError('Controller-prepared OpenDDE MSA inputs are required before remote bundling')


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return completed.stdout.strip()


def current_source_identity(source_root: Path | None = None) -> tuple[str, str]:
    """Return the committed source identity used for new remote Jobs."""
    repo_root = (source_root or get_code_root()).resolve()
    if _git(repo_root, "status", "--porcelain", "--untracked-files=no"):
        raise RemoteBundleError("Remote execution requires a clean tracked source checkout")
    revision = _git(repo_root, "rev-parse", "HEAD")
    tree = _git(repo_root, "rev-parse", f"{revision}^{{tree}}")
    if not _SOURCE_IDENTITY_RE.fullmatch(revision) or not _SOURCE_IDENTITY_RE.fullmatch(tree):
        raise RemoteBundleError("Committed BMS source identity is invalid")
    return revision, tree


def _execution_plan_result_contract(execution_plan: Any) -> dict[str, Any] | None:
    plan_meta = getattr(execution_plan, "metadata", None) if execution_plan is not None else None
    raw_plan_contract = plan_meta.get("result_contract_json") if isinstance(plan_meta, dict) else None
    if isinstance(raw_plan_contract, str) and raw_plan_contract.strip():
        try:
            parsed = json.loads(raw_plan_contract)
            if isinstance(parsed, dict) and parsed:
                return parsed
        except ValueError:
            pass
    elif isinstance(raw_plan_contract, dict) and raw_plan_contract:
        return dict(raw_plan_contract)
    return None


def resolve_job_result_contract(job: Any) -> dict[str, Any]:
    """Resolve the exact local ingestion contract bound into a remote attempt."""
    from .workflow_contract import get_workflow_adapter

    return get_workflow_adapter(getattr(job, "model_id", None), getattr(job, "mode", None), getattr(job, "params", None)).resolve_result_contract(job)


def _source_archive_members(archive_path: Path) -> tuple[RemoteFileRecord, ...]:
    """Read each member once when the existing archive owner builds a revision."""
    records = []
    with tarfile.open(archive_path, 'r|*') as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if path.is_absolute() or '..' in path.parts or not (member.isfile() or member.isdir()):
                raise RemoteBundleError('Git archive contains an unsafe member')
            if member.isfile():
                with archive.extractfile(member) as stream:
                    sha = hashlib.file_digest(stream, 'sha256').hexdigest()
                records.append(RemoteFileRecord(relative_path='source/' + path.as_posix(),
                    size_bytes=member.size, sha256=sha, role='source', mode=member.mode & 0o555))
    return tuple(records)


def _source_archive_records(archive_path: Path, digest: str) -> list[RemoteFileRecord]:
    # Staging already checks the cached archive's exact bytes. Its member
    # inventory shares that identity; warm requests need not decompress again.
    members = next((rows for sha, rows in tuple(_SOURCE_ARCHIVE_DIGESTS.values())
                    if sha == digest), None)
    if members is None:
        members = _source_archive_members(archive_path)
    return [_record_file(archive_path, 'source/' + archive_path.name, 'source',
                         staged_sha256=digest),
            *(row.model_copy() for row in members)]


def _safe_extract(archive_path: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    with tarfile.open(archive_path, "r:*") as archive:
        for member in archive.getmembers():
            member_path = PurePosixPath(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise RemoteBundleError("Git archive contains an unsafe path")
            if member.issym() or member.islnk():
                raise RemoteBundleError("Git archive symlinks are not accepted by the remote package")
            resolved = destination.joinpath(*member_path.parts).resolve()
            if resolved != root and root not in resolved.parents:
                raise RemoteBundleError("Git archive path escapes the revision root")
        archive.extractall(destination, filter="fully_trusted")


def _private_runtime_file(path: Path, relative: str) -> bool:
    if relative in {'runtime/.bms-runtime-images.json',
                    'runtime/data/ngs/wf-clone-validation/relocated.lock.json'}:
        return True
    if relative.startswith('runtime/support-python/'):
        if path.name == 'pyvenv.cfg' or path.name in {'activate', 'activate.csh', 'activate.fish',
                'activate.nu', 'activate.ps1', 'Activate.ps1', 'activate_this.py'}:
            return True
        if relative.startswith('runtime/support-python/venv/bin/'):
            with path.open('rb') as stream:
                header = stream.read(22)
                return header.startswith(b"#!/bin/sh\n") and b"exec'" in header
    return False


def _record_file(
    path: Path,
    relative_path: str,
    role: Literal["source", "input", "runtime", "result", "log", "receipt"],
    *,
    staged_sha256: str | None = None,
    input_inventory: dict | None = None,
) -> RemoteFileRecord:
    from scripts.lib.portable_inputs import file_stamp
    before = file_stamp(path) if input_inventory is not None else None
    if path.is_symlink() or not path.is_file():
        raise RemoteBundleError(f"Package input is not one regular file: {path}")
    if role == "input" and path.stat().st_nlink != 1 and path.stat().st_mode & 0o222:
        raise RemoteBundleError(f"Package writable input must be an unaliased regular file: {path}")
    if path.stat().st_mode & 0o7000:
        raise RemoteBundleError(f"Package file has an unapproved special mode: {path}")
    if role == 'runtime' and path.name == 'runtime.sif' and path.parent.parent.name == 'sha256':
        # The resolver already established release approval; do not let a later
        # read silently turn changed bytes into a new transport identity.
        from .images import verify_image
        digest = _shared_runtime_images.verify_image_cached(
            path, path.parent.name, _verify_fn=verify_image
        )['sha256']
    else:
        digest = staged_sha256 if staged_sha256 is not None else _sha256_file(path)
    if input_inventory is not None and before is not None and before == file_stamp(path):
        input_inventory[str(path.resolve())] = (digest, before[4], before)
    return RemoteFileRecord(
        relative_path=relative_path,
        size_bytes=path.stat().st_size,
        sha256=digest,
        role=role,
        mode=(path.stat().st_mode & 0o777) if role != "runtime"
             or _private_runtime_file(path, relative_path) else (path.stat().st_mode & 0o555),
    )


def _record_runtime_symlink(path: Path, relative_path: str) -> RemoteFileRecord:
    target = os.readlink(path)
    payload = target.encode("utf-8")
    return RemoteFileRecord(
        relative_path=relative_path,
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        role="runtime",
        link_target=target,
    )


def _records_for_source(
    source: Path,
    prefix: str,
    role: Literal["source", "input", "runtime", "result", "log", "receipt"],
    *,
    source_archive_sha256: str | None = None,
    input_inventory: dict | None = None,
    runtime_sources: dict | None = None,
) -> list[RemoteFileRecord]:
    if role == 'runtime' and prefix.startswith(('runtime/weights/', 'weights/')):
        # Native weight snapshots (including HF internal aliases) travel as
        # concrete files. Only the manifest-bound path above may escape the
        # selected tree into acquisition storage; never serialize host targets.
        from scripts.lib.portable_inputs import file_stamp
        root = source.resolve(strict=True)
        records = []
        # Invocation-local concrete identity, not logical pathname: native HF
        # aliases and hardlinks keep all rows without rereading the same body.
        inventory = runtime_sources if runtime_sources is not None else {}
        def visit(native, name, ancestry):
            concrete = native.resolve(strict=True)
            if concrete != root and not concrete.is_relative_to(root):
                raise RemoteBundleError(f'Runtime package symlink escapes its release: {native}')
            if concrete.is_dir():
                if concrete in ancestry:
                    raise RemoteBundleError(f'Runtime package symlink cycles: {native}')
                for child in sorted(concrete.iterdir()):
                    visit(child, name + '/' + child.name, ancestry | {concrete})
            else:
                stamp = file_stamp(concrete)
                key = ('runtime-file', stamp)
                cached_sha = inventory.get(key)
                from_process_cache = False
                if cached_sha is None:
                    cached_sha = _get_verified_weight_sha256(concrete, stamp)
                    from_process_cache = cached_sha is not None
                record = _record_file(concrete, name, role,
                                      staged_sha256=cached_sha)
                if file_stamp(concrete) != stamp and cached_sha is not None:
                    stamp = file_stamp(concrete)
                    key = ('runtime-file', stamp)
                    record = _record_file(concrete, name, role)
                    from_process_cache = False
                if file_stamp(concrete) == stamp:
                    inventory[key] = record.sha256
                    if not from_process_cache:
                        _put_verified_weight_sha256(concrete, stamp, record.sha256)
                records.append(record)
                if runtime_sources is not None:
                    runtime_sources[("runtime-source", name)] = concrete
        visit(source, prefix.rstrip('/'), set())
        if not records:
            raise RemoteBundleError(f'Required package directory is empty: {source}')
        return records
    if source.is_symlink():
        if role != "runtime":
            raise RemoteBundleError(f"Package path cannot be a symlink: {source}")
        return [_record_runtime_symlink(source, prefix)]
    if source.is_file():
        return [_record_file(source, prefix, role, input_inventory=input_inventory)]
    if not source.is_dir():
        raise RemoteBundleError(f"Required package path is unavailable: {source}")
    records: list[RemoteFileRecord] = []
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            if role != "runtime":
                raise RemoteBundleError(f"Package tree contains a symlink: {path}")
            relative_path = path.relative_to(source).as_posix()
            resolved = path.resolve()
            resolved_source = source.resolve()
            if resolved != resolved_source and resolved_source not in resolved.parents:
                if relative_path == "venv/.venv":
                    continue
                raise RemoteBundleError(f"Runtime package symlink escapes its release: {path}")
            relative = f"{prefix.rstrip('/')}/{relative_path}"
            records.append(_record_runtime_symlink(path, relative))
            continue
        if path.is_file():
            # Only the archive just verified while staging can reuse its digest.
            # Extracted leaves and all other inventory retain their body checks.
            staged_sha256 = (source_archive_sha256
                if role == "source" and path == source / '.bms-source.tar.gz' else None)
            records.append(
                _record_file(path, f"{prefix.rstrip('/')}/{path.relative_to(source).as_posix()}", role,
                             staged_sha256=staged_sha256, input_inventory=input_inventory)
            )
    if not records:
        raise RemoteBundleError(f"Required package directory is empty: {source}")
    return records


def _flatten_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _flatten_strings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _flatten_strings(child)


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _is_runtime_image(path: Path, relative: str) -> bool:
    """Only SIF runtime leaves use immutable references, never inputs/weights trees."""
    # Nested clone .img files deliberately remain ordinary authenticated runtime
    # leaves. Its native lock requires same-directory, non-symlink images; SIF CAS
    # semantic aliases are symlinks. The regular artifact cache already dedupes
    # and materializes these leaves without changing that native contract.
    return relative.lower().endswith(".sif") and path.is_file()


def verify_selected_runtime_hashes(plan, observed_hashes):
    """Match selected metadata digests to the final existing byte inventory."""
    prefixes = {'image': 'containers', 'weights': 'weights', 'database': 'data',
                'reference_database': 'data', 'runtime_data': 'data'}
    for dependency in plan.dependencies:
        release = dependency.semantic_release
        if not isinstance(release, str) or not release.startswith('sha256:'):
            continue
        digest = release.removeprefix('sha256:')
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise RemoteBundleError('Invalid selected runtime metadata identity: ' + dependency.logical_id)
        if dependency.kind not in prefixes or not dependency.relative_path:
            raise RemoteBundleError('Selected runtime metadata has no artifact binding: ' + dependency.logical_id)
        name = prefixes[dependency.kind] + '/' + dependency.relative_path
        if observed_hashes.get(name) != digest:
            raise RemoteBundleError('Selected runtime metadata changed or is missing: ' + name)


def verify_selected_preparation_inputs(plan, observed=None):
    """Bind native preparation decisions to their declared immutable input bytes.

    Bundle callers supply their existing final input inventory. Read-only
    preview/local admission checks hash only the explicitly declared inputs.
    """
    expected = {}
    for component in (*plan.metadata.static_components, *plan.metadata.dynamic_templates):
        selection = json.loads(component.selection_json)
        native = selection.get('native_preparation_metadata') or {}
        for record in (native.get('config_identity', {}).get('input_files') or {}).values():
            path = record['path']
            identity = (record['sha256'], record['size_bytes'])
            if path in expected and expected[path] != identity:
                raise RemoteBundleError('Conflicting native preparation input identities')
            expected[path] = identity
    if not expected:
        return
    if observed is None:
        from scripts.lib.portable_inputs import _contained, MAX_DOCUMENT_BYTES
        import stat
        roots = [get_inputs_dir(), get_results_dir(), get_data_root(), get_code_root()]
        observed = {}
        for original in expected:
            path = _contained(original, [root.resolve() for root in roots])
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, 'rb') as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode) or (before.st_nlink != 1 and before.st_mode & 0o222) or before.st_size > MAX_DOCUMENT_BYTES:
                    raise RemoteBundleError('Native preparation input is not a bounded regular file')
                data = stream.read(MAX_DOCUMENT_BYTES + 1)
                after = os.fstat(stream.fileno())
            if len(data) > MAX_DOCUMENT_BYTES or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise RemoteBundleError('Native preparation input changed during verification')
            observed[original] = (hashlib.sha256(data).hexdigest(), len(data))
    for path, identity in expected.items():
        if observed.get(path) != identity:
            raise RemoteBundleError('Native preparation input changed or is missing: ' + path)


def _published_runtime_records(source: Path, prefix: str, *, publication=None, resolved=None):
    """Reuse declared shared assets only at their existing installation binding.

    Attempt source/inputs and custom weight overrides retain their byte inventory.
    """
    from .hf_assets import published_asset_rows
    from .images import image_reference
    logical = prefix.removeprefix('runtime/')
    if logical.startswith('weights/'):
        expected = get_weights_root().resolve() / logical.removeprefix('weights/')
        if source != expected:
            return None
        rows = published_asset_rows(logical, index=publication, resolved=resolved)
    elif logical.startswith('containers/'):
        name = logical.removeprefix('containers/')
        if not _is_runtime_image(source, name):
            return None  # Nested regular .img leaves use their actual file records.
        path, digest = image_reference(name, get_container_dir().resolve())
        if source != path.resolve():
            if name not in IMAGE_SELECTORS:
                return None
            path, digest = image_reference(name, get_container_dir().resolve(),
                {IMAGE_SELECTORS[name][0]: str(source)})
            if source != path.resolve():
                return None
        if digest is not None:
            # The managed selector already owns the immutable image identity.
            # Do not re-inventory an unrelated publication (or an older image
            # published under this name) before using that declaration. Upload
            # and worker receiving still verify the actual selected bytes.
            info = path.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise RemoteBundleError('Selected runtime image is not regular')
            rows = [dict(name=logical, sha256=digest, size_bytes=info.st_size,
                         mode=stat.S_IMODE(info.st_mode))]
        else:
            rows = published_asset_rows(logical, index=publication, resolved=resolved)
            if rows and any(Path(r.get('source', str(path.resolve()))) != source for r in rows):
                return None
    else:
        return None
    if rows is None:
        return None
    return [RemoteFileRecord(relative_path=('runtime/' if prefix.startswith('runtime/') else '') + r['name'],
        sha256=r['sha256'], size_bytes=r['size_bytes'], mode=r['mode'], role='runtime',
        link_target=r.get('target')) for r in rows]


def _selected_weight_members(source: Path, model_id: str | None, *, resolved=None):
    """Resolve only exact registry-manifest layouts to their acquisition bodies.

    Native names survive transport. A controller link target is never a worker
    alias, and an arbitrary external symlink is not a selected acquisition.
    """
    if not source.exists():
        return None  # Existing HF publication may supply bytes absent on this controller.
    from model_registry import model_acquisition_plan
    from services.runtime_acquisition import _layouts
    from scripts.lib.pinned_weight_layout import _verify_tree
    weights = get_weights_root().resolve()
    # Resolve a selected directory alias, but keep a leaf's native name until
    # the manifest authenticates its acquisition referent.
    source = source.resolve(strict=True) if source.is_dir() else source.parent.resolve(strict=True) / source.name
    if not source.is_relative_to(weights / 'layouts'):
        return None
    # A pack (or a downstream selected component) can consume a layout owned
    # by a different model. Match its exact declared layout digest, not an
    # inferred model name or arbitrary symlink destination. Cache metadata only
    # within this inventory operation; byte custody remains _verify_tree's.
    def declared_layouts():
        layout_parts = source.relative_to(weights / 'layouts').parts
        if layout_parts and layout_parts[0] in {
                'huggingface', 'complexa-evaluators', 'laproteina-evaluators'}:
            from model_registry import evaluator_acquisition_layouts
            key = ('selected-evaluator-layouts',)
            layouts = resolved.get(key) if resolved is not None else None
            if layouts is None:
                layouts = evaluator_acquisition_layouts()
                if resolved is not None:
                    resolved[key] = layouts
            yield from layouts

        def owned(owner):
            key = ('acquisition-layouts', owner)
            layouts = resolved.get(key) if resolved is not None else None
            if layouts is None:
                layouts = list(_layouts(model_acquisition_plan(owner, include_optional=True)))
                if resolved is not None:
                    resolved[key] = layouts
            return layouts
        if model_id:
            yield from owned(model_id)
        from model_registry import get_registry
        for model in get_registry().list_models():
            if model.id != model_id:
                yield from owned(model.id)
    for dependency, entries in declared_layouts():
        digest = hashlib.sha256(json.dumps({'dependency': dependency, 'members': sorted(
            entries, key=lambda e: e['member_path'])}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        root = weights / 'layouts' / dependency['relative_path'] / digest
        if source != root and not source.is_relative_to(root):
            continue
        key = ('pinned-weight-layout', str(root))
        inventory = resolved.get(key) if resolved is not None else None
        if inventory is None:
            inventory = _verify_tree(root, entries, frozen=True, weights_root=weights)
            inventory = {name: dict(row, source=(root / name).resolve(strict=True))
                         for name, row in inventory.items()}
            if resolved is not None:
                resolved[key] = inventory
        result = {}
        for name, row in inventory.items():
            native = root / name
            if native == source or native.is_relative_to(source):
                suffix = '' if native == source else native.relative_to(source).as_posix()
                result[suffix] = (row['source'], row)
        return result
    return None


def _runtime_records(source: Path, prefix: str, *, publication=None, resolved=None, model_id=None):
    if prefix == 'runtime/support-python':
        from .critical_runtime import support_receipt, _support_members
        receipt = support_receipt(source)
        members = {row['path']: row for row in receipt['members']} if receipt else {}
        result = []
        for name, path, target in _support_members(source):
            relative = prefix + '/' + name
            if target is not None:
                result.append(_record_runtime_symlink(path, relative))
            else:
                result.append(_record_file(path, relative, 'runtime',
                    staged_sha256=members.get(name, {}).get('sha256')))
        return result
    if prefix.startswith(('runtime/weights/', 'weights/')):
        selected = _selected_weight_members(source, model_id, resolved=resolved)
        if selected is not None:
            records = []
            for suffix, (concrete, row) in sorted(selected.items()):
                name = prefix + ('/' + suffix if suffix else '')
                records.append(RemoteFileRecord(relative_path=name, role='runtime',
                    # Ordinary immutable weights share the worker CAS's 0444
                    # projection. Canonical image/acquisition donors stay intact.
                    sha256=row['sha256'], size_bytes=row['size'], mode=0o444))
                if resolved is not None:
                    resolved[('runtime-source', name)] = concrete
            return records
    rows = _published_runtime_records(source, prefix, publication=publication, resolved=resolved)
    records = rows if rows is not None else _records_for_source(source, prefix, 'runtime', runtime_sources=resolved)
    if prefix.startswith(('runtime/weights/opendde', 'weights/opendde')) or model_id == 'opendde':
        records = [
            row for row in records
            if not (
                '/opendde/' in f'/{row.relative_path}'
                and 'v1' in Path(row.relative_path).name.lower()
            )
        ]
    return records


def _runtime_assets(model_id: str, mode: str, params: dict[str, Any], *,
                    include_support=False, native_invocation: NativeInvocation | None = None,
                    selected_plan: SelectedExecutionPlan | None = None,
                    only_kinds: frozenset[str] | None = None, publication=None,
                    resolved=None) -> list[tuple[Path, str]]:
    """Materialize the shared selected dependency projection, never reselect science.

    The native compiler owns conditional stage selection. This boundary only
    binds its declared logical references to installation-owned filesystem paths;
    the existing cache/manifest owner pins and verifies their immutable bytes.
    """
    if native_invocation is not None:
        if (not isinstance(native_invocation, NativeInvocation)
                or native_invocation.model_id != model_id or native_invocation.mode != mode
                or native_invocation.execution_plan is None):
            raise RemoteBundleError('Runtime selection requires the matching selected native invocation')
        if selected_plan is not None and selected_plan != native_invocation.execution_plan:
            raise RemoteBundleError('Runtime selection has conflicting selected plans')
        selected_plan = native_invocation.execution_plan
    if (not isinstance(selected_plan, SelectedExecutionPlan)
            or selected_plan.model_id != model_id or selected_plan.mode != mode):
        raise RemoteBundleError('Runtime selection requires the matching selected execution plan')
    plan = selected_plan
    blocking = [item for item in plan.blockers
                if item.field == 'dependency_closure' and 'provision' in item.blocks]
    if not plan.dependency_closure_complete or blocking:
        raise RemoteBundleError('Selected dependency closure is incomplete: ' + '; '.join(
            item.component_or_dependency_id + ': ' + item.reason for item in blocking))
    roots = {'image': get_container_dir().resolve(), 'weights': get_weights_root().resolve(),
             'database': get_data_root().resolve(), 'reference_database': get_data_root().resolve(),
             'runtime_data': get_data_root().resolve()}
    prefixes = {'image': 'containers', 'weights': 'weights', 'database': 'data',
                'reference_database': 'data', 'runtime_data': 'data'}
    source_root = (Path(params['code_root']).resolve()
        if model_id == 'nanopore' and params.get('resume_work_dir') and params.get('code_root')
        else get_code_root().resolve())
    clone_paths = {}
    if any(row.logical_id == 'runtime_data:ngs/wf-clone-validation/runtime.lock.json'
           for row in plan.dependencies):
        from native_components import ngs_clone_runtime_dependencies
        _, clone_paths = ngs_clone_runtime_dependencies(params)
    assets = {}
    for dependency in plan.dependencies:
        if only_kinds is not None and dependency.kind not in only_kinds:
            continue
        if dependency.kind in {'source_release', 'critical_runtime'}:
            continue  # Existing source archive/attached critical generation own these.
        if dependency.kind == 'support_tool':
            if dependency.relative_path is None:
                raise RemoteBundleError('Selected source dependency has no contained reference')
            source = source_root / dependency.relative_path
            if not source.resolve().is_relative_to(source_root) or not source.is_file():
                raise RemoteBundleError('Required source dependency is unavailable: ' + dependency.logical_id)
            continue
        if dependency.kind == 'support_python':
            if include_support:
                from .critical_runtime import selected_support_root
                assets['support-python'] = selected_support_root()
            continue
        if dependency.kind not in roots:
            raise RemoteBundleError('Unsupported declared runtime role: ' + dependency.kind)
        root = roots[dependency.kind]
        relative = dependency.relative_path
        selected = params.get(dependency.selector) if dependency.selector else None
        if dependency.logical_id in clone_paths:
            path = clone_paths[dependency.logical_id]
        elif dependency.kind == 'image' and relative:
            if relative in IMAGE_SELECTORS or not selected:
                path, digest = image_reference(relative, root, params)
                from .hf_assets import published_asset_rows
                if digest is None:
                    rows = published_asset_rows('containers/' + relative, index=publication,
                                                resolved=resolved)
                    if rows is None:
                        path = resolve_image(relative, root, params)
                    elif (len(rows) == 1 and rows[0]['name'] == 'containers/' + relative
                          and rows[0].get('source') == str(path.resolve())):
                        # Adoption records the physical source for legacy aliases.
                        # Bind that owner-published path, not an arbitrary referent;
                        # retain the no-follow/managed-storage checks below.
                        path = Path(rows[0]['source'])
            else:
                path = Path(str(selected)).expanduser()
        elif selected:
            path = Path(str(selected)).expanduser()
        elif relative and dependency.kind == 'weights':
            # Same locator independent_plan uses: a plain path wins, otherwise the one
            # pinned layout generation (e.g. complexa-evaluators/, huggingface/).
            from paths import resolve_weight_dependency
            path = resolve_weight_dependency(relative, root)
        elif (dependency.logical_id == 'runtime_data:md-preparation/env-v2-explicit.txt'
              and relative == 'md-preparation/env-v2-explicit.txt'
              and not (root / relative).exists()
              and (source_root / 'containers' / 'md-preparation' / 'env-v2-explicit.txt').is_file()):
            path = source_root / 'containers' / 'md-preparation' / 'env-v2-explicit.txt'
        else:
            path = root / relative if relative else None
        if dependency.selector_subpath is not None:
            member = PurePosixPath(dependency.selector_subpath)
            declared = PurePosixPath(relative) if relative else None
            if (not dependency.selector or not member.parts or member.is_absolute()
                    or '..' in member.parts or '\\' in dependency.selector_subpath
                    or declared is None or declared.parts[-len(member.parts):] != member.parts):
                raise RemoteBundleError('Selected runtime dependency has an invalid selector member: ' + dependency.logical_id)
            if selected and path is not None:
                selected_root = path
                path = selected_root / member
                if (not path.resolve().is_relative_to(selected_root.resolve())
                        and not (dependency.kind == "weights" and _selected_weight_members(path, model_id, resolved=resolved))):
                    raise RemoteBundleError('Selected runtime dependency escapes selector root: ' + dependency.logical_id)
        if path is None or not path.is_absolute():
            raise RemoteBundleError('Selected runtime dependency has no managed binding: ' + dependency.logical_id)
        if dependency.kind == 'image' and (path.is_symlink() or any(parent.is_symlink() for parent in path.parents)):
            raise RemoteBundleError(f'Selected runtime image is not a no-follow path: {path}')
        # Preserve manifest-native weight names until their concrete inventory.
        if dependency.kind != "weights":
            path = path.resolve()
        allowed = (get_container_dir().resolve(), get_weights_root().resolve(), get_data_root().resolve(),
            Path(os.environ.get('BMS_RUNTIME_IMAGE_STORE') or get_container_dir() / '.image-store').resolve())
        # Lock/patch are source-owned; the selected framework JAR is supplied by
        # the existing critical-runtime cache, which need not live under BMS_DATA.
        clone_source_leaf = (dependency.logical_id in clone_paths and
            (relative in {'ngs/wf-clone-validation/runtime.lock.json',
                          'ngs/wf-clone-validation/compatibility.patch'}
             and _under(path, source_root)
             or (relative or '').startswith('ngs/wf-clone-validation/nxf-home/framework/')))
        md_prep_source_leaf = (
            dependency.logical_id == 'runtime_data:md-preparation/env-v2-explicit.txt'
            and relative == 'md-preparation/env-v2-explicit.txt'
            and path == (source_root / 'containers' / 'md-preparation' / 'env-v2-explicit.txt').resolve()
        )
        if not clone_source_leaf and not md_prep_source_leaf and not any(_under(path, allowed_root) for allowed_root in allowed):
            raise RemoteBundleError('Selected runtime dependency escapes managed storage: ' + dependency.logical_id)
        if not path.exists():
            raise RemoteBundleError('Required runtime asset is unavailable: ' + dependency.logical_id)
        logical = relative or (path.relative_to(root).as_posix() if _under(path, root) else
            'selected/' + dependency.logical_id.replace(':', '-') + '/' + path.name)
        if PurePosixPath(logical).is_absolute() or '..' in PurePosixPath(logical).parts:
            raise RemoteBundleError('Selected runtime dependency has an invalid logical reference')
        destination = prefixes[dependency.kind] + '/' + logical
        if destination in assets and assets[destination] != path:
            raise RemoteBundleError('Selected runtime dependency destination collision: ' + destination)
        assets[destination] = path
    return [(path, relative) for relative, path in sorted(assets.items())]


def verify_approved_native_inputs(job: Any, runtime_references: dict[str, dict[str, Any]],
                                  input_hashes: dict[str, tuple[str, int]] | None = None,
                                  input_inventory: dict | None = None) -> None:
    """Carry reviewed static byte/membership authority through shared dispatch.

    Prepared/generated additions retain their existing compiler/service authority;
    they cannot change the original operator-reviewed input closure.
    """
    approval = (getattr(job, 'provenance', None) or {}).get('execution_plan_approval')
    if approval is None:
        return  # Existing internal component/source authority is not a public preview.
    from .manifest_store import hydrate_execution_plan_approval
    try:
        approval = hydrate_execution_plan_approval(approval, require_inputs=True)
    except ValueError as exc:
        raise RemoteBundleError('Remote input approval lacks retained byte authority; re-preview the job') from exc
    if not isinstance(approval, dict):
        raise RemoteBundleError('Remote input approval lacks retained byte authority; re-preview the job')
    request = approval.get('input_request')
    expected = approval.get('input_identities')
    if not isinstance(request, dict) or not isinstance(expected, list):
        raise RemoteBundleError('Remote input approval lacks retained byte authority; re-preview the job')
    from scripts.lib.portable_inputs import discover_native_input_references
    import yaml
    try:
        from services.storage_paths import resolve_storage_path
        current = discover_native_input_references(request['model_id'], request['mode'],
            request['params'], (), output_dir=resolve_storage_path(request['output_dir'], data_dir=get_data_root()),
            allowed_roots=(get_data_root(), get_inputs_dir(), get_results_dir()),
            yaml_loader=yaml.safe_load, runtime_references=runtime_references,
            input_inventory=input_inventory)
    except (KeyError, OSError, ValueError) as exc:
        raise RemoteBundleError('Approved native input closure is no longer available') from exc
    if _canonical_bytes(current) != _canonical_bytes(expected):
        raise RemoteBundleError('Approved native input bytes or membership changed before dispatch')
    if input_hashes is not None:
        for record in expected:
            actual = input_hashes.get(record['source_path'])
            if actual is not None and actual != (record['sha256'], record['size_bytes']):
                raise RemoteBundleError('Approved native input changed during bundle inventory')


_MSA_PATH_KEYS = frozenset({'unpairedMsaPath', 'pairedMsaPath', 'msa_path'})
_MAX_DECOMPRESSED_A3M_BYTES = 128 * 1024 * 1024


def _iter_msa_path_values(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _MSA_PATH_KEYS and isinstance(item, str):
                stripped = item.strip()
                if stripped and stripped.lower() != 'empty':
                    found.append(stripped)
            elif isinstance(item, (dict, list)):
                found.extend(_iter_msa_path_values(item))
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)):
                found.extend(_iter_msa_path_values(item))
    return found


def _resolve_managed_input_path(
    raw_value: str,
    *,
    base_dir: Path | None,
    input_roots: tuple[Path, ...],
) -> Path:
    from scripts.lib.portable_inputs import _contained
    candidate = Path(str(raw_value).strip()).expanduser()
    if not candidate.is_absolute():
        if base_dir is not None:
            rel_to_base = base_dir / candidate
            if rel_to_base.exists():
                return _contained(rel_to_base, input_roots)
        for root in input_roots:
            rel_to_root = root / candidate
            if rel_to_root.exists():
                return _contained(rel_to_root, input_roots)
        if base_dir is not None:
            candidate = base_dir / candidate
        elif input_roots:
            candidate = input_roots[0] / candidate
    return _contained(candidate, input_roots)


def _stage_decompressed_a3m(
    source_gz: Path,
    staging_root: Path,
    *,
    max_bytes: int = _MAX_DECOMPRESSED_A3M_BYTES,
) -> tuple[Path, str, int]:
    import gzip
    if any(part.is_symlink() for part in (source_gz, *source_gz.parents)) or not source_gz.is_file():
        raise RemoteBundleError(f'Gzipped MSA input is unavailable or symlinked: {source_gz}')
    gz_bytes = source_gz.read_bytes()
    if len(gz_bytes) < 2 or gz_bytes[:2] != bytes((0x1F, 0x8B)):
        raise RemoteBundleError(f'Gzipped MSA input is not valid gzip data: {source_gz}')
    gz_sha256 = hashlib.sha256(gz_bytes).hexdigest()
    gz_size = len(gz_bytes)
    plain_name = source_gz.name[:-3] if source_gz.name.lower().endswith('.a3m.gz') else (source_gz.stem + '.a3m')
    out_dir = staging_root / 'decompressed-msa' / hashlib.sha256(str(source_gz).encode('utf-8')).hexdigest()[:16]
    out_dir.mkdir(parents=True, exist_ok=True)
    staged = out_dir / plain_name
    total = 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(gz_bytes), mode='rb') as reader, staged.open('wb') as writer:
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise RemoteBundleError(f'Decompressed MSA exceeds {max_bytes} byte limit: {source_gz}')
                writer.write(chunk)
    except RemoteBundleError:
        staged.unlink(missing_ok=True)
        raise
    except (OSError, EOFError, ValueError) as exc:
        staged.unlink(missing_ok=True)
        raise RemoteBundleError(f'Failed to decompress gzipped MSA input {source_gz}: {exc}') from exc
    return staged, gz_sha256, gz_size


def _input_assets(
    params: dict[str, Any],
    *,
    native_invocation: NativeInvocation,
    repo_root: Path,
    runtime_paths: set[Path],
    output_dir: Path,
    references: list[dict[str, Any]] | None = None,
    runtime_references: dict[str, dict[str, Any]] | None = None,
    selected_staging: Path | None = None,
    selected_remote_attempt: str | None = None,
    decompressed_msa_aliases: dict[Path, tuple[Path, str, int, set[str]]] | None = None,
) -> list[tuple[Path, str]]:
    selected: dict[Path, str] = {}
    msa_source_paths: set[Path] = set()
    raw_rel_by_path: dict[Path, set[str]] = {}
    if native_invocation.model_id == 'nanopore':
        from scripts.lib.portable_inputs import NGS_OPTIONAL_INPUTS, selected_ngs_input_fields
        active = selected_ngs_input_fields(native_invocation.mode, params)
        params = {key: value for key, value in params.items()
                  if key not in NGS_OPTIONAL_INPUTS or key in active}
    input_roots = (get_data_root().resolve(), get_inputs_dir().resolve(), get_results_dir().resolve())
    selected_runtime_paths = set(runtime_paths)
    if native_invocation.execution_plan is not None:
        for dependency in native_invocation.execution_plan.metadata.dependencies:
            if dependency.kind == 'weights' and dependency.selector and dependency.selector_subpath:
                selected_val = params.get(dependency.selector)
                if selected_val:
                    selected_runtime_paths.add(Path(str(selected_val)).expanduser().resolve())
    runtime_roots = [path for path in selected_runtime_paths if path.is_dir()]
    system_roots = {get_weights_root().resolve(), get_container_dir().resolve()}
    # Store destinations are worker-owned output locations, not input assets.
    if params.get("runtime_image_store"):
        system_roots.add(Path(params["runtime_image_store"]).resolve())
    destinations = {"work_dir", "out_dir", "out", "data_root", "code_root",
                    "weights_root", "container_dir", "msa_cache_dir", "cm_api_runtime_dir",
                    "runtime_image_store", "wf_clone_nxf_home", "md_source_provenance",
                    *(flag for flag, _ in IMAGE_SELECTORS.values())}
    from .workflow_contract import get_workflow_adapter

    destinations.update(
        get_workflow_adapter(native_invocation.model_id, native_invocation.mode, params).extra_destination_keys(
            native_invocation.model_id, native_invocation.mode, params
        )
    )
    from scripts.lib.portable_inputs import prepared_generation_source_fields
    destinations.update(prepared_generation_source_fields(
        native_invocation.model_id, native_invocation.mode, params))
    runtime_fields = {"laproteina_checkpoint_dir", "laproteina_data_path",
                      "disco_checkpoint_path", "disco_cutlass_path"}
    for key in runtime_fields:
        value = params.get(key)
        if not value:
            continue
        if params.get("backend") and not key.startswith(str(params["backend"]) + "_"):
            continue
        if str(Path(value).resolve()) not in (runtime_references or {}):
            raise RemoteBundleError(f"Native runtime field has no selected dependency binding: {key}")
    selected_pdb_list = (native_invocation.model_id, native_invocation.mode) in {
        ('template_antibody_denovo', 'maturation_child'),
        ('binder_refinement', 'refine'), ('caliby_binder', 'design')}
    candidates = list(_flatten_strings({key: value for key, value in params.items()
                                   if key not in destinations and key not in runtime_fields
                                   and not (key == 'ligandmpnn_interface_selection'
                                            and native_invocation.model_id == 'ligandmpnn'
                                            and native_invocation.mode == 'interface_context')
                                   and not (key == 'blind_pose_selected'
                                            and (native_invocation.model_id, native_invocation.mode)
                                            == ('esmfold2', 'blind_pose'))
                                   and not (key == 'pdb_paths' and selected_pdb_list)}))
    if selected_pdb_list and params.get('pdb_paths'):
        # Native child syntax is a comma-separated list, not one filesystem path.
        candidates.extend(part.strip() for part in str(params['pdb_paths']).split(',') if part.strip())
    for raw in candidates:
        if not raw.startswith("/"):
            continue
        candidate = Path(raw).expanduser()
        path = candidate.resolve()
        if path in system_roots or path in selected_runtime_paths or any(_under(path, root) for root in runtime_roots):
            continue
        if any(part.is_symlink() for part in (candidate, *candidate.parents)):
            raise RemoteBundleError(f"Input path traverses a symlink: {candidate}")
        if path == output_dir.resolve() or _under(path, repo_root):
            continue
        if not path.exists():
            raise RemoteBundleError(f"Declared input is unavailable: {candidate}")
        if not any(_under(path, root) for root in input_roots):
            raise RemoteBundleError(
                f"Job input is outside BMS-managed storage and cannot be transferred: {path}"
            )
        digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]
        selected[path] = f"{digest}/{path.name}"
    for raw_msa in _iter_msa_path_values(params):
        raw_msa_path = Path(raw_msa).expanduser()
        if raw_msa_path.is_absolute():
            resolved_msa_candidate = raw_msa_path.resolve()
            if resolved_msa_candidate in system_roots or resolved_msa_candidate in selected_runtime_paths or any(_under(resolved_msa_candidate, root) for root in runtime_roots):
                continue
        try:
            resolved_msa = _resolve_managed_input_path(raw_msa, base_dir=output_dir, input_roots=input_roots)
        except (OSError, ValueError) as exc:
            if raw_msa.startswith('/') or raw_msa.startswith('blobs/sha256/'):
                raise RemoteBundleError(f'Declared MSA input is unavailable or outside managed storage: {raw_msa}') from exc
            continue
        if resolved_msa.is_file():
            msa_digest = hashlib.sha256(str(resolved_msa).encode('utf-8')).hexdigest()[:16]
            selected.setdefault(resolved_msa, f'{msa_digest}/{resolved_msa.name}')
            msa_source_paths.add(resolved_msa)
            if not raw_msa_path.is_absolute():
                raw_rel_by_path.setdefault(resolved_msa, set()).add(raw_msa)
    for generated in native_invocation.generated_inputs:
        candidate = output_dir / generated.relative_path
        if any(part.is_symlink() for part in (candidate, *candidate.parents)):
            raise RemoteBundleError(f"Generated input path traverses a symlink: {candidate}")
        path = candidate.resolve()
        if not _under(path, output_dir) or path == output_dir.resolve():
            raise RemoteBundleError("Generated input escapes its output binding")
        if not path.is_file():
            raise RemoteBundleError(f"Declared generated input is unavailable: {candidate}")
        digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]
        selected[path] = f"{digest}/{path.name}"
    import sys
    import yaml
    scripts_root = str(Path(__file__).resolve().parents[4] / "scripts")
    if scripts_root not in sys.path:
        sys.path.insert(0, scripts_root)
    from lib.portable_inputs import discover_native_input_references
    document_owners = {}
    prepared = params.get("bcp_input_path")
    if prepared and params.get("boltz_prepared_msa_sha256"):
        prepared_root = Path(prepared)
        if (not prepared_root.is_absolute()
                or not any(prepared_root.resolve() != root and _under(prepared_root, root)
                           for root in input_roots)
                or any(part.is_symlink() for part in (prepared_root, *prepared_root.parents))):
            raise RemoteBundleError("Prepared Fold-CP root is outside managed storage or traverses a symlink")
        manifest_path = prepared_root / "msa-inputs.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise RemoteBundleError("Prepared Fold-CP manifest must be a regular file")
        if _sha256_file(manifest_path) != params["boltz_prepared_msa_sha256"]:
            raise RemoteBundleError("Prepared Fold-CP manifest identity changed")
        manifest = json.loads(manifest_path.read_bytes())
        if manifest.get("schema") == "bms.boltz-cp-msa-inputs.v1":
            requested = json.loads(native_invocation.requested_json)
            declared_source = requested.get("bcp_input_path") or requested.get("input_path")
            original = Path(declared_source) if declared_source else None
            if original is not None and (not original.is_absolute()
                    or not any(_under(original, root) for root in input_roots)):
                raise RemoteBundleError("Prepared Fold-CP configs have no trusted native source owner")
            for config in manifest["configs"]:
                relative = PurePosixPath(config["path"])
                if (relative.is_absolute() or ".." in relative.parts
                        or not relative.parts or relative.as_posix() != config["path"]):
                    raise RemoteBundleError("Prepared Fold-CP config escapes its root")
                packaged = prepared_root / str(relative)
                if any(part.is_symlink() for part in (packaged, *packaged.parents)):
                    raise RemoteBundleError("Prepared Fold-CP config traverses a symlink")
                if not packaged.is_file() or _sha256_file(packaged) != config["sha256"]:
                    raise RemoteBundleError("Prepared Fold-CP packaged config identity changed")
                # A fresh request has no source path: native preparation creates
                # the config. Its sealed packaged bytes own relative references.
                # An explicitly supplied source retains its independent identity
                # and remains the owner of non-MSA references (e.g. templates).
                source = packaged
                if original is not None:
                    source = original / str(relative) if original.is_dir() else original
                    if any(part.is_symlink() for part in (source, *source.parents)):
                        raise RemoteBundleError("Fold-CP source owner traverses a symlink")
                    if not source.is_file() or _sha256_file(source) != config["source_sha256"]:
                        raise RemoteBundleError("Prepared Fold-CP source owner identity changed")
                document_owners[str(packaged.resolve())] = str(source)
    try:
        discovered = discover_native_input_references(
            native_invocation.model_id, native_invocation.mode, params,
            native_invocation.generated_inputs, output_dir=output_dir,
            allowed_roots=input_roots, yaml_loader=yaml.safe_load,
            runtime_references=runtime_references, document_owners=document_owners)
    except (OSError, ValueError) as exc:
        raise RemoteBundleError(f"Native input closure is invalid: {exc}") from exc
    if references is not None:
        references.extend(discovered)
    for reference in discovered:
        if reference["role"] == "runtime":
            continue
        path = Path(reference["source_path"])
        digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]
        selected.setdefault(path, f"{digest}/{path.name}")
        if reference.get("role") == "msa":
            msa_source_paths.add(path)
        rel_src = reference.get("relative_source_path")
        if isinstance(rel_src, str) and rel_src:
            raw_rel_by_path.setdefault(path, set()).add(rel_src)
    if (native_invocation.model_id == 'opendde'
            or _plan_uses_opendde(native_invocation.execution_plan)
            or str(params.get('pcad_backend') or params.get('generator') or '').strip().lower() == 'opendde_co'):
        from scripts.lib.portable_inputs import _contained, native_reference_fields
        prepared_msa = params.get('opendde_prepared_msa_dir')
        if prepared_msa:
            prepared_dir = Path(str(prepared_msa)).expanduser()
            if (not prepared_dir.is_absolute()
                    or any(part.is_symlink() for part in (prepared_dir, *prepared_dir.parents))):
                raise RemoteBundleError('Prepared OpenDDE MSA directory must be an absolute symlink-free path')
            resolved_msa = prepared_dir.resolve()
            if not resolved_msa.is_dir() or not any(_under(resolved_msa, root) for root in input_roots):
                raise RemoteBundleError('Prepared OpenDDE MSA directory is unavailable or outside managed inputs')
            manifest_file = resolved_msa / 'msa-inputs.json'
            if manifest_file.is_symlink() or not manifest_file.is_file():
                raise RemoteBundleError('Prepared OpenDDE MSA directory lacks a regular msa-inputs.json')
            expected_sha = params.get('opendde_prepared_msa_sha256')
            if expected_sha and _sha256_file(manifest_file) != str(expected_sha):
                raise RemoteBundleError('Prepared OpenDDE MSA manifest digest mismatch')
            msa_digest = hashlib.sha256(str(resolved_msa).encode('utf-8')).hexdigest()[:16]
            selected.setdefault(resolved_msa, f'{msa_digest}/{resolved_msa.name}')
        for file_key in (
            'opendde_distance_constraint_file',
            'opendde_tfg_constraint_file',
            'opendde_complex_components_file',
            'opendde_motif_structure_path',
            'opendde_target_structure_path',
            'opendde_target_ligand_sdf',
        ):
            raw_file = params.get(file_key)
            if not raw_file:
                continue
            target_path = _contained(raw_file, input_roots)
            if not target_path.is_file():
                raise RemoteBundleError(f'Declared OpenDDE input is not a regular file: {file_key}')
            f_digest = hashlib.sha256(str(target_path).encode('utf-8')).hexdigest()[:16]
            selected.setdefault(target_path, f'{f_digest}/{target_path.name}')
        nested_co = _opendde_co_nested_settings(params)
        for nested_file_key in (
            'opendde_motif_structure_path',
            'opendde_target_structure_path',
            'opendde_target_ligand_sdf',
            'motif_structure_path',
            'target_structure_path',
            'target_ligand_sdf',
        ):
            raw_nested_file = nested_co.get(nested_file_key)
            if not raw_nested_file:
                continue
            nested_path = _contained(raw_nested_file, input_roots)
            if not nested_path.is_file():
                raise RemoteBundleError(f'Declared nested OpenDDE CO input is not a regular file: {nested_file_key}')
            nf_digest = hashlib.sha256(str(nested_path).encode('utf-8')).hexdigest()[:16]
            selected.setdefault(nested_path, f'{nf_digest}/{nested_path.name}')
        for inline_components in (nested_co.get('complex_components'), params.get('complex_components')):
            if not isinstance(inline_components, list):
                continue
            for comp in inline_components:
                if not isinstance(comp, dict):
                    continue
                for ref_key in ('ligand_file', 'templatesPath', 'unpairedMsaPath', 'pairedMsaPath'):
                    raw_comp_file = comp.get(ref_key)
                    if not isinstance(raw_comp_file, str) or not raw_comp_file.strip():
                        continue
                    comp_text = raw_comp_file.strip()
                    comp_path = _resolve_managed_input_path(comp_text, base_dir=output_dir, input_roots=input_roots)
                    if comp_path.is_file():
                        cf_digest = hashlib.sha256(str(comp_path).encode('utf-8')).hexdigest()[:16]
                        selected.setdefault(comp_path, f'{cf_digest}/{comp_path.name}')
                        if ref_key in ('unpairedMsaPath', 'pairedMsaPath'):
                            msa_source_paths.add(comp_path)
                            if not Path(comp_text).is_absolute():
                                raw_rel_by_path.setdefault(comp_path, set()).add(comp_text)
        # Discover nested ligand_file / MSA paths inside OpenDDE complex JSONs
        complex_docs = []
        for doc_key in ('complex_json_path', 'opendde_complex_components_file'):
            if params.get(doc_key):
                complex_docs.append(_contained(params[doc_key], input_roots))
        if params.get('complex_batch_dir'):
            batch_root = _contained(params['complex_batch_dir'], input_roots)
            if batch_root.is_dir():
                complex_docs.extend(sorted(item for item in batch_root.glob('*.json') if item.is_file()))
        existing_ref_paths = {ref['source_path'] for ref in (references or [])}
        for doc_path in complex_docs:
            if not doc_path.is_file():
                continue
            try:
                doc = json.loads(doc_path.read_bytes())
            except Exception as exc:
                raise RemoteBundleError(f'Invalid OpenDDE complex JSON {doc_path}: {exc}') from exc
            nested_refs = []
            if isinstance(doc, dict):
                nested_refs.extend(native_reference_fields(doc, 'protenix-complex'))
            elif isinstance(doc, list):
                for item_idx, item in enumerate(doc):
                    if not isinstance(item, dict):
                        continue
                    if 'type' in item:
                        nested_refs.extend(
                            ((item_idx, *sel), raw_ref, role)
                            for sel, raw_ref, role in native_reference_fields({'components': [item]}, 'protenix-complex')
                        )
                    for seq_key, seq_list in (('sequences', item.get('sequences')), ('root', [item])):
                        if not isinstance(seq_list, list):
                            continue
                        for s_idx, entry in enumerate(seq_list):
                            if not isinstance(entry, dict):
                                continue
                            lig = entry.get('ligand')
                            if isinstance(lig, dict) and lig.get('ligand_file'):
                                nested_refs.append(((item_idx, seq_key, s_idx, 'ligand', 'ligand_file'), lig['ligand_file'], 'ligand'))
                            pc = entry.get('proteinChain')
                            if isinstance(pc, dict):
                                for msa_k in ('unpairedMsaPath', 'pairedMsaPath'):
                                    if pc.get(msa_k):
                                        nested_refs.append(((item_idx, seq_key, s_idx, 'proteinChain', msa_k), pc[msa_k], 'msa'))
                                if pc.get('templatesPath'):
                                    nested_refs.append(((item_idx, seq_key, s_idx, 'proteinChain', 'templatesPath'), pc['templatesPath'], 'template'))
                            rc = entry.get('rnaSequence')
                            if isinstance(rc, dict) and rc.get('unpairedMsaPath'):
                                nested_refs.append(((item_idx, seq_key, s_idx, 'rnaSequence', 'unpairedMsaPath'), rc['unpairedMsaPath'], 'msa'))
            for child_selector, child_raw, child_role in nested_refs:
                raw_text = str(child_raw).strip()
                orig_child_path = Path(raw_text)
                child_path = orig_child_path if orig_child_path.is_absolute() else (doc_path.parent / orig_child_path)
                resolved_child = _resolve_managed_input_path(raw_text, base_dir=doc_path.parent, input_roots=input_roots)
                c_digest = hashlib.sha256(str(resolved_child).encode('utf-8')).hexdigest()[:16]
                selected.setdefault(resolved_child, f'{c_digest}/{resolved_child.name}')
                if child_role == 'msa':
                    msa_source_paths.add(resolved_child)
                if not orig_child_path.is_absolute():
                    raw_rel_by_path.setdefault(resolved_child, set()).add(raw_text)
                if references is not None and str(resolved_child) not in existing_ref_paths and resolved_child.is_file():
                    file_sha = _sha256_file(resolved_child)
                    file_size = resolved_child.stat().st_size
                    identity_blob = json.dumps(['opendde', native_invocation.mode, str(doc_path), list(child_selector), file_sha], separators=(',', ':'))
                    ref_record = {
                        'logical_id': 'native-input:' + hashlib.sha256(identity_blob.encode('utf-8')).hexdigest(),
                        'role': child_role,
                        'format': resolved_child.suffix.lstrip('.') or 'binary',
                        'source_path': str(resolved_child),
                        'sha256': file_sha,
                        'size_bytes': file_size,
                        'owner': str(doc_path),
                        'lineage': [],
                        'selector': list(child_selector),
                    }
                    if os.path.abspath(str(child_path)) != str(resolved_child):
                        ref_record['reference_path'] = os.path.abspath(str(child_path))
                    if not orig_child_path.is_absolute():
                        ref_record['relative_source_path'] = raw_text
                    references.append(ref_record)
                    existing_ref_paths.add(str(resolved_child))
    if native_invocation.model_id == 'nanopore':
        # Both native reference readers resolve declared FASTAs beside their
        # manifest. Preserve that layout, not unrelated retained revisions.
        from scripts.pooled_ont_reference_assignment import _safe_snapshot_relative_path
        from scripts.lib.portable_inputs import _contained
        for key in ('reference_set_manifest', 'comparison_panel_snapshot'):
            if not params.get(key):
                continue
            manifest = _contained(params[key], input_roots)
            document = json.loads(manifest.read_bytes())
            snapshot = manifest.parent
            prefix = hashlib.sha256(str(snapshot).encode()).hexdigest()[:16] + '/' + snapshot.name
            selected[manifest] = prefix + '/' + manifest.name
            for entry in document['entries']:
                relative = _safe_snapshot_relative_path(entry['fasta_path'])
                path = _contained(snapshot / relative, (snapshot,))
                selected[path] = prefix + '/' + relative.as_posix()
    # CM owns sibling request/plan/registry and relative registered assets, not
    # a synthetic job-output alias. Preserve that layout below a trusted root.
    cm_roots = {Path(ref["source_path"]).parent for ref in discovered if ref["format"] == "cm-request"}
    trusted = get_results_dir().resolve()
    for root in cm_roots:
        if root == trusted or not _under(root, trusted):
            raise RemoteBundleError("Canonical request must be below the trusted results root")
        for path in selected:
            if _under(path, root):
                selected[path] = "trusted-results/" + path.relative_to(trusted).as_posix()
    # Selection is one immutable directory contract: manifest basenames must
    # resolve beside candidate and independent-target snapshots on the worker.
    if (native_invocation.model_id, native_invocation.mode) == ('esmfold2', 'blind_pose'):
        from services.binder_blind_pose_selected import KEY, _verify_request_snapshots
        from types import SimpleNamespace
        binding = json.loads(native_invocation.requested_json).get(KEY)
        if not isinstance(binding, dict):
            raise RemoteBundleError('Selected blind pose has no request binding')
        _verify_request_snapshots(SimpleNamespace(params=params), binding)
        root = Path(params['blind_pose_selection_manifest']).parent.resolve()
        if not any(_under(root, allowed) and root != allowed for allowed in input_roots):
            raise RemoteBundleError('Selected blind pose directory is outside managed inputs')
        selected[root] = f"blind-pose/{hashlib.sha256(str(root).encode()).hexdigest()[:16]}"
    if (native_invocation.model_id, native_invocation.mode) == ('ligandmpnn', 'interface_context'):
        from services.ligandmpnn_interface_publication import KEY, verify_binding
        binding = json.loads(native_invocation.requested_json).get(KEY)
        if not isinstance(binding, dict) or binding.get('manifest') != params.get('interface_context_manifest'):
            raise RemoteBundleError('Selected interface-context manifest differs from request')
        verify_binding(binding)
        root = Path(binding['manifest']).parent
        if not any(_under(root, allowed) and root != allowed for allowed in input_roots):
            raise RemoteBundleError('Selected interface-context directory is outside managed inputs')
        if selected_staging is None or selected_remote_attempt is None:
            raise RemoteBundleError('Selected interface-context staging directory is missing')
        relative = f"ligandmpnn-selection/{hashlib.sha256(str(root).encode()).hexdigest()[:16]}"
        remote_dir = f"{selected_remote_attempt}/bundle/inputs/{relative}"
        staged = _stage_ligandmpnn_selection(binding, selected_staging, remote_dir)
        selected = {path: value for path, value in selected.items()
                    if path != root and not _under(path, root)}
        selected[staged] = relative
        for reference in discovered:
            path = Path(reference['source_path'])
            if path == root or _under(path, root):
                replacement = staged / path.relative_to(root)
                reference['source_path'] = str(replacement)
                reference['sha256'] = _sha256_file(replacement)
                reference['size_bytes'] = replacement.stat().st_size
    if native_invocation.model_id == 'bindcraft2' and params.get('bc2_compilation'):
        # Compiler/runtime own this exact layout, including copied resume state.
        # Inventory it once with the normal no-follow input owner; neither scan
        # arbitrary historical campaigns nor rewrite sealed compilation bytes.
        root = Path(params['bc2_compilation']).parent
        selected[root] = 'bindcraft2'
    # A selected input directory already owns its contained generated files.
    # Do not transfer/hash the same bytes again as standalone child inputs.
    selected = {path: relative for path, relative in selected.items()
                if not any(parent in selected for parent in path.parents)}
    if selected_staging is not None:
        for path in list(selected):
            if (
                path.is_file()
                and path.name.lower().endswith('.a3m.gz')
                and (path in msa_source_paths or 'blobs/sha256/' in path.as_posix())
            ):
                staged_a3m, gz_sha, gz_size = _stage_decompressed_a3m(path, selected_staging)
                staged_sha = _sha256_file(staged_a3m)
                staged_size = staged_a3m.stat().st_size
                plain_name = staged_a3m.name
                digest = hashlib.sha256(str(path).encode('utf-8')).hexdigest()[:16]
                selected.pop(path)
                selected[staged_a3m] = f'{digest}/{plain_name}'
                if decompressed_msa_aliases is not None:
                    decompressed_msa_aliases[staged_a3m] = (
                        path,
                        gz_sha,
                        gz_size,
                        set(raw_rel_by_path.get(path, set())),
                    )
                if references is not None:
                    resolved_src = path.resolve()
                    for ref in references:
                        if ref.get('role') == 'runtime':
                            continue
                        if Path(ref['source_path']).resolve() == resolved_src:
                            ref['sha256'] = staged_sha
                            ref['size_bytes'] = staged_size
                            ref['format'] = 'a3m'
    return [(path, relative) for path, relative in sorted(selected.items(), key=lambda item: str(item[0]))]

def _stage_ligandmpnn_selection(binding: dict, staging: Path, remote_dir: str) -> Path:
    """Relocate both documents, retaining original source and request identities."""
    from services.ligandmpnn_interface_publication import verify_binding
    verify_binding(binding)
    root = Path(binding['manifest']).parent
    expected = {Path(binding['manifest'])}
    for row in binding['sources'].values():
        expected.update((Path(row['path']), Path(row['request'])))
        original_snapshot = (row.get('original') or {}).get('snapshot_path')
        if original_snapshot:
            expected.add(Path(original_snapshot))
    if {path for path in root.rglob('*') if not path.is_dir()} != expected or any(
        path.is_symlink() for path in root.rglob('*')):
        raise RemoteBundleError('Selected interface-context directory changed')
    staged = staging / 'ligandmpnn-selection'
    shutil.copytree(root, staged, symlinks=False)
    records = []
    for index, candidate in enumerate(binding['candidate_ids']):
        original = binding['sources'][candidate]
        source = staged / Path(original['path']).relative_to(root)
        request = staged / Path(original['request']).relative_to(root)
        if _sha256_file(source) != original['sha256'] or _sha256_file(request) != original['request_sha256']:
            raise RemoteBundleError('Selected interface-context source changed during staging')
        source_remote = remote_dir + '/' + source.relative_to(staged).as_posix()
        request_remote = remote_dir + '/' + request.relative_to(staged).as_posix()
        data = json.loads(request.read_bytes())
        data['structure_path'] = source_remote
        request.write_bytes((json.dumps(data, sort_keys=True, allow_nan=False) + '\n').encode())
        records.append({'invocation_id': f'{index:03d}', 'request_path': request_remote,
                        'source_path': source_remote})
    manifest = staged / Path(binding['manifest']).relative_to(root)
    manifest.write_bytes((json.dumps(records, sort_keys=True) + '\n').encode())
    return staged


def _rewrite(value: str, path_map: dict[str, str]) -> str:
    candidate = PurePosixPath(value)
    if ".." in candidate.parts:
        return value
    if value in path_map:
        return path_map[value]
    if not candidate.is_absolute():
        return value
    for local, remote in sorted(path_map.items(), key=lambda item: len(item[0]), reverse=True):
        try:
            relative = candidate.relative_to(PurePosixPath(local))
        except ValueError:
            continue
        return str(PurePosixPath(remote) / relative)
    return value


def _rewrite_maturation_pdb_paths(value: str, path_map: dict[str, str]) -> str:
    """Place each native comma-delimited child input without changing its order."""
    return ','.join(_rewrite(part.strip(), path_map) for part in value.split(','))


def _rewrite_md_source_provenance(value: str, path_map: dict[str, str]) -> str:
    """Relocate the two executable snapshot leaves, not observational strings."""
    document = json.loads(value)
    for section, field in (('snapshot', 'structure'), ('original_snapshot', 'path')):
        snapshot = document.get(section)
        if isinstance(snapshot, dict) and isinstance(snapshot.get(field), str):
            snapshot[field] = _rewrite(snapshot[field], path_map)
    return json.dumps(document, separators=(',', ':'))


def _rewrite_opendde_co_settings_json(value: str, path_map: dict[str, str]) -> str:
    """Relocate controller-side file paths nested inside --pcad_opendde_co_settings_json."""
    document = json.loads(value)
    if not isinstance(document, dict):
        return value
    for field in (
        'opendde_motif_structure_path',
        'opendde_target_structure_path',
        'opendde_target_ligand_sdf',
        'motif_structure_path',
        'target_structure_path',
        'target_ligand_sdf',
    ):
        raw = document.get(field)
        if isinstance(raw, str) and raw:
            document[field] = _rewrite(raw, path_map)
    components = document.get('complex_components')
    if isinstance(components, list):
        for comp in components:
            if not isinstance(comp, dict):
                continue
            for field in ('ligand_file', 'templatesPath', 'unpairedMsaPath', 'pairedMsaPath'):
                raw = comp.get(field)
                if isinstance(raw, str) and raw:
                    comp[field] = _rewrite(raw, path_map)
    return json.dumps(document, separators=(',', ':'))


def _rewrite_opendde_complex_components_json(value: str, path_map: dict[str, str]) -> str:
    """Relocate controller-side file paths inside inline --complex_components JSON."""
    document = json.loads(value)
    if not isinstance(document, list):
        return value
    for comp in document:
        if not isinstance(comp, dict):
            continue
        for field in ('ligand_file', 'templatesPath', 'unpairedMsaPath', 'pairedMsaPath'):
            raw = comp.get(field)
            if isinstance(raw, str) and raw:
                comp[field] = _rewrite(raw, path_map)
    return json.dumps(document, separators=(',', ':'))


def _relocate_ngs_clone_lock(params, *, staging_root, remote_runtime, remote_source,
                             nextflow_executable, expected_lock_sha256):
    """Project only host-owned lock locations; retain every scientific identity."""
    from native_components import ngs_clone_runtime_dependencies
    from scripts.validate_wf_clone_runtime import resolve_lock_path, selected_images
    _, paths = ngs_clone_runtime_dependencies(params)
    original = paths['runtime_data:ngs/wf-clone-validation/runtime.lock.json']
    lock_bytes = original.read_bytes()
    if hashlib.sha256(lock_bytes).hexdigest() != expected_lock_sha256:
        raise RemoteBundleError('Selected clone runtime lock changed during relocation')
    lock = json.loads(lock_bytes)
    prefix = remote_runtime + '/data/ngs/wf-clone-validation'
    lock['patched_source']['path'] = prefix + '/source'
    lock['compatibility_patch']['path'] = prefix + '/compatibility.patch'
    lock['nextflow']['executable'] = nextflow_executable
    lock['containers']['cache_dir'] = remote_runtime + '/containers/ngs/wf-clone-validation/images'
    lock['containers']['images'] = selected_images(lock, params.get('wf_clone_assembly_tool') or 'flye')
    for image in lock['containers']['images']:
        if image.get('definition'):
            definition = resolve_lock_path(original, image['definition'])
            image['definition'] = _rewrite(str(definition), {str(get_code_root().resolve()): remote_source})
    relocated = staging_root / 'wf-clone-relocated.lock.json'
    relocated.write_bytes(_canonical_bytes(lock))
    destination = prefix + '/relocated.lock.json'
    return (TransferPlan(relocated, destination, origin=original),
            _record_file(relocated, 'runtime/data/ngs/wf-clone-validation/relocated.lock.json', 'runtime'),
            prefix + '/nxf-home', lock['nextflow']['version'])


def compile_remote_dependencies(
    model_id: str, mode: str, command: list[str], *, native_invocation: NativeInvocation,
) -> tuple[list[str], dict[str, Any]]:
    """Project sealed native parameters into a separate placement copy."""
    if not isinstance(native_invocation, NativeInvocation):
        raise RemoteBundleError("Remote compilation requires a NativeInvocation")
    if (model_id != native_invocation.model_id or mode != native_invocation.mode
            or tuple(command) != native_invocation.command):
        raise RemoteBundleError("Remote command/model/mode does not match its native invocation")
    command = list(command)
    # Native admission owns supported modes. Remote placement consumes the same
    # complete selected plan; filenames are not a separate callback allowlist.
    plan = native_invocation.execution_plan
    if (not isinstance(plan, SelectedExecutionPlan)
            or plan.model_id != model_id or plan.mode != mode
            or plan.entrypoint != native_invocation.entrypoint or not plan.complete):
        raise RemoteBundleError(
            'Remote execution requires its complete selected native execution plan; '
            'no local fallback or partial scientific execution was performed.'
        )
    params = native_invocation.native_parameters
    if any(row.kind == 'image' and row.relative_path == 'dorado.sif' for row in plan.dependencies):
        # Dorado preflight rejects symlink runtime_sif. Pin the supported typed
        # selector explicitly rather than letting Nextflow choose our name alias.
        if not params.get("dorado_runtime_sif"):
            selected = os.getenv("BMS_NGS_RUNTIME_SIF") or str(get_container_dir() / "dorado.sif")
            command = [*command, "--dorado_runtime_sif", selected]
            params["dorado_runtime_sif"] = selected
        selected = params["dorado_runtime_sif"]
        if not isinstance(selected, str) or not Path(selected).is_absolute():
            raise RemoteBundleError("Dorado runtime SIF selector must be an absolute managed path")
    if (any(row.logical_id == 'runtime_data:ngs/wf-clone-validation/runtime.lock.json'
            for row in plan.dependencies) and not params.get('wf_clone_runtime_lock')):
        selected = os.environ.get('BMS_WF_CLONE_RUNTIME_LOCK') or str(
            get_code_root() / 'config/ngs/wf_clone_validation_v1.8.4.lock.json')
        params['wf_clone_runtime_lock'] = selected
        command.extend(['--wf_clone_runtime_lock', selected])
    if any(row.selector == 'dorado_model_root' for row in plan.dependencies):
        for key, value in {
            'dorado_lock_manifest': str(get_code_root() / 'config/ngs/dorado_v2.1.2.lock.json'),
            'dorado_model_root': str(get_weights_root() / 'dorado/2.1.2'),
        }.items():
            if not params.get(key):
                params[key] = value
                command.extend(['--' + key, value])
    # The compiler emits these shared system defaults even when their native
    # runtime role is not selected. Classify by the selected dependency closure,
    # never by top-level model or by containment in biological input storage.
    defaults = {"rfd_models": ("weights", "rfantibody"),
                "alphafold_params": ("weights", "alphafold"),
                "boltz_models": ("weights", "boltz"),
                "rfd4_proteina_bundle": ("weights", "rfd4-proteina"),
                "msa_local_db": ("reference_database", None)}
    dependencies = plan.metadata.dependencies
    omitted = {key for key, (kind, relative) in defaults.items()
               if not any(row.selector == key or
                          (relative is not None and row.kind == kind and
                           row.relative_path == relative)
                          for row in dependencies)}
    compiled: list[str] = []
    index = 0
    while index < len(command):
        value = command[index]
        if value.startswith("--") and value[2:] in omitted:
            index += 1
            if index < len(command) and not command[index].startswith("--"):
                index += 1
            continue
        compiled.append(value)
        index += 1
    params = {key: value for key, value in params.items() if key not in omitted}
    # Resolve before inventory AND argv translation. This also covers saved-job
    # prewarm, whose argv is rebuilt by the ordinary Job command compiler.
    # A native request can retain settings for disabled optional operations.
    # Only the selected plan owns image closure; neither a saved selector nor a
    # top-level model name may turn an off-stage image into a launch requirement.
    names = {row.relative_path for row in dependencies
             if row.kind == 'image' and row.relative_path in IMAGE_SELECTORS}
    for name in sorted(names):
        flag, selector = IMAGE_SELECTORS[name]
        try:
            selected = str(image_reference(name, get_container_dir().resolve(), params)[0])
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            raise RemoteBundleError(f"Selected runtime image is unavailable: {name}") from exc
        if (flag not in params and selected == str(get_container_dir().resolve() / name)):
            # Legacy default has no typed override. Inventory still requires it;
            # the authenticated worker environment selects its published object.
            continue
        if '--' + flag in compiled:
            for index, value in enumerate(compiled[:-1]):
                if value == '--' + flag:
                    compiled[index + 1] = selected
        else:
            compiled.extend(['--' + flag, selected])
        params[flag] = selected
    return compiled, params


def _input_records(path: Path, prefix: str, *, native_invocation: NativeInvocation,
                   output_dir: Path, generated_by_path=None, input_inventory=None) -> list[RemoteFileRecord]:
    """Check compiler bytes using the hashes already required for transfer."""
    if generated_by_path is None:
        generated_by_path = {bound: item.reference for item in native_invocation.generated_inputs
                             if (bound := (output_dir / item.relative_path).resolve()) == path
                             or path in bound.parents}
    unmatched = set(generated_by_path)
    records = _records_for_source(path, prefix, "input", input_inventory=input_inventory)
    for record in records:
        suffix = record.relative_path[len(prefix):].lstrip('/')
        bound = path / suffix if suffix else path
        reference = generated_by_path.get(bound)
        unmatched.discard(bound)
        if reference is not None and (record.sha256 != reference["sha256"]
                or record.size_bytes != reference["size_bytes"]):
            raise RemoteBundleError("Compiler-generated input identity changed during recording")
    if unmatched:
        raise RemoteBundleError("Compiler-generated input disappeared during recording")
    return records


def _file_backed_nextflow_parameters(command):
    """Transport large native parameter strings without Linux's per-argument limit.

    Nextflow's existing JSON params-file reader preserves string values, including
    serialized scientific settings. Do not decode/reduce their molecular content.
    """
    placed, parameters = [], {}
    index = 0
    while index < len(command):
        value = command[index]
        if (value.startswith('--') and index + 1 < len(command)
                and len(command[index + 1].encode('utf-8')) >= 65536):
            parameters[value[2:]] = command[index + 1]
            index += 2
        else:
            placed.append(value)
            index += 1
    return placed, parameters


def _write_portable_bindings(*, staging_root: Path, remote_attempt: str,
                            references: list[dict[str, Any]], input_transfers: list[TransferPlan],
                            input_records: list[RemoteFileRecord], remote_runtime: str,
                            remote_results: str, shared_weights: str | None = None,
                            selected_inputs: dict[str, str] | None = None) -> tuple[TransferPlan, RemoteFileRecord]:
    """Seal placement separately, using the already-recorded transfer identities."""
    files = {}
    directories = {}
    directory_references = {}
    record_by_path = {record.relative_path: record for record in input_records}
    for transfer in input_transfers:
        prefix = transfer.remote_destination.removeprefix(remote_attempt + "/bundle/")
        directory = transfer.source.is_dir()
        if directory:
            source_key = str(transfer.source)
            directories[source_key] = transfer.remote_destination
            members = [record.model_dump(mode="json") for name, record in record_by_path.items()
                       if name.startswith(prefix + "/")]
            directory_references[source_key] = dict(
                logical_id="native-directory:" + hashlib.sha256(source_key.encode()).hexdigest(),
                source_path=source_key, role="input", format="directory-manifest",
                sha256=hashlib.sha256(_canonical_bytes(members)).hexdigest(),
                size_bytes=sum(member["size_bytes"] for member in members),
                owner="native-invocation", lineage=[], selector=[])
        for name, record in record_by_path.items():
            if name != prefix and not name.startswith(prefix + "/"):
                continue
            suffix = name[len(prefix):].lstrip("/")
            source = transfer.source / suffix if suffix else transfer.source
            destination = transfer.remote_destination + ("/" + suffix if suffix else "")
            files[str(source)] = (destination, record)
            if not suffix and transfer.origin is not None and not directory:
                files[str(transfer.origin)] = (destination, record)
                files[str(transfer.origin.resolve())] = (destination, record)
    bindings = []
    covered = set()
    for reference in references:
        source = reference["source_path"]
        if reference["role"] == "runtime":
            if reference["format"] == "runtime-directory":
                directories[source] = reference["path"]
                directory_references[source] = reference
            else:
                bindings.append({"reference": reference, "path": reference["path"]})
            continue
        if source not in files:
            raise RemoteBundleError("Native input reference is absent from transferred closure")
        destination, record = files[source]
        if (reference["sha256"], reference["size_bytes"]) != (record.sha256, record.size_bytes):
            raise RemoteBundleError("Native input changed between discovery and transfer recording")
        bindings.append({"reference": reference, "path": destination})
        covered.add(source)
        if reference["format"] == "boltz-authority":
            authority = json.loads(Path(source).read_bytes())
            result_root = authority.get("result_root")
            if not isinstance(result_root, str) or not Path(result_root).is_absolute():
                raise RemoteBundleError("Boltz authority requires an absolute result root identity")
            directories[result_root] = remote_results
    for source, (destination, record) in files.items():
        if source in covered:
            continue
        reference = dict(logical_id="native-input:" + hashlib.sha256(source.encode()).hexdigest(),
                         source_path=source, sha256=record.sha256, size_bytes=record.size_bytes,
                         role="input", format=Path(source).suffix.lstrip(".") or "binary",
                         owner="native-invocation", lineage=[], selector=[])
        for key, value in sorted((selected_inputs or {}).items(),
                                 key=lambda item: len(item[1]), reverse=True):
            selected = Path(value)
            if key in {'reference_set_manifest', 'comparison_panel_snapshot'} and Path(source) != selected:
                selected = selected.parent
            if Path(source) == selected or selected in Path(source).parents:
                suffix = Path(source).relative_to(selected).as_posix()
                reference['selector'] = [key] + ([suffix] if suffix != '.' else [])
                break
        bindings.append({"reference": reference, "path": destination})
    payload = {
        "schema": "bms.portable-input-bindings.v1",
        "roots": [remote_attempt + "/bundle/inputs", remote_runtime, remote_results,
                  remote_attempt + "/work", remote_attempt + "/msa-cache",
                  *([shared_weights] if shared_weights else [])],
        "results_root": remote_attempt + "/bundle/inputs/trusted-results",
        "bindings": bindings,
        "directories": [{"source_path": source, "path": target,
                         **({"reference": directory_references[source]} if source in directory_references else {})}
                        for source, target in sorted(directories.items())],
    }
    path = staging_root / "portable-input-bindings.json"
    path.write_bytes(_canonical_bytes(payload))
    relative = "inputs/.bms/portable-input-bindings.json"
    return (TransferPlan(path, remote_attempt + "/bundle/" + relative),
            _record_file(path, relative, "input"))


def _relocate_python_runtime(source: Path, destination: Path, remote_destination: str) -> Path:
    """Project immutable bodies; only relocation-owned files get private bytes."""
    source = source.resolve()
    from .critical_runtime import support_receipt
    receipt = support_receipt(source)
    changed = set()
    def share(original, target):
        original, target = Path(original), Path(target)
        if original.stat().st_mode & 0o222:
            # Legacy mutable installations require adoption by their installer.
            # Never change their mode or expose a writable donor through links.
            return shutil.copy2(original, target)
        os.link(original, target)
        return str(target)
    shutil.copytree(source, destination, symlinks=True, copy_function=share,
                    ignore=lambda directory, names: [n for n in names if n in {
                        'support-payload.json', '.bms-support-payload.json'} or
                        (n == '.venv' and Path(directory) == source / 'venv')])
    # copytree preserves donor directory modes; these directories belong only
    # to the projection and must permit private config replacement as non-root.
    destination.chmod(0o700)
    for directory in destination.rglob('*'):
        if directory.is_dir() and not directory.is_symlink():
            directory.chmod(0o700)
    mapping = {str(source): remote_destination}
    # Absolute internal links become relative so validation also works in staging.
    for original in sorted(source.rglob("*")):
        relative = original.relative_to(source)
        copied = destination / relative
        if relative == Path("venv/.venv"):
            continue
        if original.is_symlink():
            resolved = original.resolve()
            if not resolved.is_relative_to(source) or not resolved.exists():
                raise RemoteBundleError(f"Runtime symlink escapes or is missing: {original}")
            copied.unlink()
            copied.symlink_to(os.path.relpath(destination / resolved.relative_to(source), copied.parent),
                              target_is_directory=resolved.is_dir())
    for config in destination.rglob("pyvenv.cfg"):
        lines = []
        for line in config.read_text().splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() in {"home", "executable"}:
                base_path = Path(value.strip()).resolve()
                translated = _rewrite(str(base_path), mapping)
                if not base_path.is_relative_to(source) or not base_path.exists():
                    raise RemoteBundleError("Python base runtime is not contained in its managed release")
                line = f"{key.strip()} = {translated}"
            lines.append(line)
        changed.add(config.relative_to(destination).as_posix())
        mode = config.stat().st_mode & 0o777
        config.unlink()
        config.write_text("\n".join(lines) + "\n")
        config.chmod(mode | 0o200)
    # A shell/Python prologue supports long or spaced remote interpreter paths.
    launcher = ("#!/bin/sh\n'''exec' " + shlex.quote(remote_destination + '/venv/bin/python')
                + " \"$0\" \"$@\"\n' '''\n").encode()
    for script in (destination / "venv" / "bin").iterdir():
        if script.is_symlink() or not script.is_file():
            continue
        with script.open("rb") as handle:
            first = handle.readline(4096)
        activation = script.name in {'activate', 'activate.csh', 'activate.fish', 'activate.nu',
                                     'activate.ps1', 'Activate.ps1', 'activate_this.py'}
        if not first.startswith(b"#!") and not activation:
            continue
        payload = script.read_bytes()
        if activation:
            relocated = payload.replace(str(source / 'venv').encode(),
                                        (remote_destination + '/venv').encode())
        elif first.startswith(b"#!") and b"python" in first:
            relocated = launcher + payload[len(first):]
        else:
            # Installer-owned /bin/sh trampoline may already contain the Python
            # path on its second line. Never rewrite arbitrary module bodies.
            lines = payload.splitlines(keepends=True)
            for index in range(min(3, len(lines))):
                lines[index] = lines[index].replace(str(source).encode(), remote_destination.encode())
            relocated = b''.join(lines)
        if relocated != payload:
            changed.add(script.relative_to(destination).as_posix())
            mode = script.stat().st_mode & 0o777
            script.unlink()
            script.write_bytes(relocated)
            script.chmod(mode | 0o200)
    if receipt:
        members = []
        for row in receipt['members']:
            # Match the host-only source-venv alias omitted by copytree and
            # link projection above; every other declared link must still exist.
            if row['path'] == 'venv/.venv':
                continue
            row = dict(row)
            path = destination / row['path']
            if row['path'] in changed:
                row.update(sha256=_sha256_file(path), size=path.stat().st_size,
                           mode=path.stat().st_mode & 0o777)
            elif row['kind'] == 'symlink':
                row['target'] = os.readlink(path)
            members.append(row)
        receipt = dict(receipt, members=members, payload_root=str(destination))
        receipt['published_member_manifest_sha256'] = hashlib.sha256(
            json.dumps(members, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        (destination / 'support-payload.json').write_bytes(_canonical_bytes(receipt))
    return destination


# Execution projection is distinct from the full scientific Git revision/tree.
# Keep the policy at this single archive owner; historical envelopes retain
# their bound archive records and need not adopt a newer projection.
SOURCE_MEMBERSHIP_POLICY = 'bms.execution-source.v1'
_SOURCE_ARCHIVE_PATHS = (
    '.',
    ':(exclude,glob)artifacts/android/*.apk',
    ':(exclude)platform/api/tests',
    ':(exclude)platform/frontend',
    ':(exclude)platform/mobile-cordova',
    ':(exclude)platform/mobile-tauri',
    ':(exclude)platform/desktop-tauri',
    ':(exclude)platform/desktop-electron',
    ':(exclude)docs',
    ':(exclude)tests',
    ':(exclude)docker',
    ':(exclude)packages',
)

# Digest and member inventory have one process-owned, revision-keyed lifetime.
_SOURCE_ARCHIVE_DIGESTS: dict[str, tuple[str, tuple[RemoteFileRecord, ...]]] = {}


def _prune_source_archives(cache_root: Path) -> None:
    # Keep the current and one preceding revision. A different process may be
    # copying an older archive; its per-revision lock makes that one ineligible.
    archives = []
    for path in cache_root.glob('*.tar.gz'):
        if not _SOURCE_IDENTITY_RE.fullmatch(path.name.removesuffix('.tar.gz')):
            continue
        try:
            identity = path.lstat()
        except FileNotFoundError:  # Another controller just pruned it.
            continue
        if stat.S_ISREG(identity.st_mode):
            archives.append((identity.st_mtime_ns, path))
    for _, path in sorted(archives, reverse=True)[2:]:
        lock_path = cache_root / (path.name.removesuffix('.tar.gz') + '.lock')
        with lock_path.open('a+b') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            path.unlink(missing_ok=True)
            _SOURCE_ARCHIVE_DIGESTS.pop(str(path), None)


def _staged_source_archive(repo_root: Path, data_root: Path, revision: str,
                           source_root: Path, *, extract: bool = True) -> str:
    """Reuse a verified revision-keyed archive; stage privately, optionally extract."""
    cache_root = data_root / 'remote-execution' / 'source-archives'
    cache_root.mkdir(parents=True, exist_ok=True)
    archive = cache_root / (revision + '.tar.gz')
    key = str(archive)
    with (cache_root / (revision + '.lock')).open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # The expected digest is held by this process, not loaded from a
        # writable sidecar. After a restart regenerate from the Git object.
        cached = _SOURCE_ARCHIVE_DIGESTS.get(key)
        expected = cached[0] if cached is not None else None
        if archive.is_symlink() or (archive.exists() and not archive.is_file()):
            raise RemoteBundleError('Unsafe cached source archive')
        if not archive.exists() or not expected:
            temporary = cache_root / ('.archive-' + uuid.uuid4().hex)
            try:
                with temporary.open('xb') as output:
                    subprocess.run(['git', 'archive', '--format=tar.gz', '-6', revision,
                                    '--', *_SOURCE_ARCHIVE_PATHS],
                                   cwd=repo_root, check=True, stdout=output,
                                   stderr=subprocess.PIPE, timeout=300)
                    output.flush()
                    os.fsync(output.fileno())
                expected = _sha256_file(temporary)
                members = _source_archive_members(temporary)
                temporary.chmod(0o444)
                os.replace(temporary, archive)
                _SOURCE_ARCHIVE_DIGESTS[key] = (expected, members)
            finally:
                temporary.unlink(missing_ok=True)
        staged = source_root / '.bms-source.tar.gz'
        source_root.mkdir(parents=True, exist_ok=False)
        if _sha256_file(archive) != expected:
            _SOURCE_ARCHIVE_DIGESTS.pop(key, None)
            raise RemoteBundleError('Cached source archive changed during staging')
        # Each publisher needs a private inode: sibling staging links/unlinks
        # and cache recency updates otherwise change its HF generation identity.
        # Keep the broker's byte and metadata checks intact.
        from scripts.lib.runtime_image_views import allocate_private_file
        descriptor = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, 'rb') as donor, staged.open('xb') as private:
            allocate_private_file(donor.fileno(), private.fileno(), os.fstat(donor.fileno()))
        shutil.copystat(archive, staged, follow_symlinks=False)
        os.utime(archive, None, follow_symlinks=False)
        _prune_source_archives(cache_root)
    # Only the shared archive/copy needs serialization. Extraction writes into
    # this attempt's private tree; holding the revision lock here stalls every
    # other warm launch on an unrelated attempt's extraction.
    if extract:
        _safe_extract(staged, source_root)
    return expected


def stage_retained_ont_source(source: SourceIdentity) -> Path:
    """Recover a private ONT source tree through the existing archive owner."""
    repo = get_code_root().resolve()
    if _git(repo, 'rev-parse', f'{source.revision}^{{tree}}') != source.tree:
        raise RemoteBundleError('Inherited source tree does not match the inherited revision')
    data = get_data_root().resolve()
    root = data / 'remote-execution' / 'staging' / str(uuid.uuid4()) / 'source'
    _staged_source_archive(repo, data, source.revision, root)
    return root


def retained_ont_lock_bytes(source: SourceIdentity) -> bytes:
    """Read the historical module's selected lock from the verified archive.

    Only its path declaration is evaluated, not the module or another Python
    interpreter. Completion needs two archive members, not a whole source tree.
    """
    import ast
    import tempfile
    repo = get_code_root().resolve()
    if _git(repo, 'rev-parse', f'{source.revision}^{{tree}}') != source.tree:
        raise RemoteBundleError('Inherited source tree does not match the inherited revision')
    with tempfile.TemporaryDirectory(prefix='ont-lock-') as temporary:
        root = Path(temporary) / 'source'
        _staged_source_archive(repo, get_data_root().resolve(), source.revision, root, extract=False)
        member = 'platform/api/services/ont_ngs_contract.py'
        try:
            with tarfile.open(root / '.bms-source.tar.gz', 'r:gz') as archive:
                module_file = archive.extractfile(member)
                if module_file is None:
                    raise ValueError('Historical contract is not a file')
                module = ast.parse(module_file.read())
                declaration = next(node for node in module.body if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == 'DORADO_LOCK_PATH'
                            for target in node.targets))
                namespace = {'Path': Path, '__file__': str(root / member)}
                exec(compile(ast.Module(body=[declaration], type_ignores=[]), member, 'exec'), namespace)
                relative = namespace['DORADO_LOCK_PATH'].relative_to(root).as_posix()
                lock_file = archive.extractfile(relative)
                if lock_file is None:
                    raise ValueError('Historical lock is not a file')
                return lock_file.read()
        except (KeyError, StopIteration, SyntaxError, NameError, AttributeError,
                TypeError, ValueError, tarfile.TarError) as exc:
            raise RemoteBundleError('Historical Dorado lock is unavailable or malformed') from exc


def _private_weight_copy_upper_bound(metadata, weight_entries):
    """Largest selected per-task body allocation, not a concurrent job peak."""
    by_id = {row.logical_id: row for row in metadata.dependencies}
    peaks, processes = [], {}
    for component in (*metadata.static_components, *metadata.dynamic_templates):
        processes.setdefault(component.authority, set()).update(component.dependency_ids)
    for dependency_ids in processes.values():
        paths = [by_id[key].relative_path for key in dependency_ids
                 if by_id[key].kind == 'weights']
        bodies = {(row['sha256'], row['mode']): int(row['size_bytes']) for row in weight_entries
                  if 'target' not in row and (None in paths or any(path is not None and (
                      row['name'] == path or str(row['name']).startswith(path + '/')) for path in paths))}
        peaks.append(sum(bodies.values()))
    return max(peaks, default=0)


_GIB = 1024 ** 3
_MIB = 1024 ** 2
_COLAB_TIER_CEILINGS: dict[tuple[str, str], tuple[int, int]] = {
    ("T4", "standard"): (2, 10 * _GIB),
    ("T4", "hm"): (8, 44 * _GIB),
    ("L4", "hm"): (12, 46 * _GIB),
    ("L4", "standard"): (12, 46 * _GIB),
    ("G4", "hm"): (48, 160 * _GIB),
    ("G4", "standard"): (48, 160 * _GIB),
    ("A100", "hm"): (12, 74 * _GIB),
    ("A100", "standard"): (12, 74 * _GIB),
    ("H100", "hm"): (26, 150 * _GIB),
    ("H100", "standard"): (26, 150 * _GIB),
}


def _positive_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if 0 < val < float("inf") else None


def _safe_ram_budget(available_bytes: int) -> int:
    if available_bytes >= 3 * _GIB:
        return max(_GIB, ((available_bytes - _GIB) // _GIB) * _GIB)
    if available_bytes >= _GIB:
        return min(available_bytes, max(_GIB, (available_bytes // (256 * _MIB)) * (256 * _MIB)))
    return max(0, int(available_bytes))


def _target_resource_ceiling(target: Any) -> tuple[int | None, int | None]:
    """Observe remote CPU/RAM ceiling from fresh cached telemetry or target capabilities."""
    obs_cpus: int | None = None
    obs_mem: int | None = None
    try:
        from .telemetry import remote_telemetry
        sample = remote_telemetry.read(target, include_history=False)
    except Exception:
        sample = None
    if isinstance(sample, dict) and sample.get("available"):
        cores = _positive_number((sample.get("cpu") or {}).get("allocated_cores"))
        if cores is not None:
            obs_cpus = max(1, int(cores))
        ram = sample.get("ram") or {}
        limit = _positive_number(ram.get("limit_bytes"))
        used = ram.get("used_bytes")
        used_val = float(used) if not isinstance(used, bool) and isinstance(used, (int, float)) and used >= 0 else None
        if limit is not None:
            if used_val is not None:
                avail = max(0, int(limit - used_val))
            else:
                avail = max(0, int(limit * 0.85))
            if avail > 0:
                obs_mem = _safe_ram_budget(avail)
        if obs_cpus is not None or obs_mem is not None:
            return obs_cpus, obs_mem

    caps = getattr(target, "capabilities", None)
    caps = caps if isinstance(caps, dict) else {}
    readiness = caps.get("readiness") if isinstance(caps.get("readiness"), dict) else {}
    for source in (readiness, caps):
        if obs_cpus is None:
            for key in ("allocated_cores", "cpu_count", "cpus", "vcpus"):
                cores = _positive_number(source.get(key))
                if cores is not None:
                    obs_cpus = max(1, int(cores))
                    break
        if obs_mem is None:
            for key in ("ram_available_bytes", "memory_available_bytes"):
                avail = _positive_number(source.get(key))
                if avail is not None:
                    obs_mem = _safe_ram_budget(int(avail))
                    break
        if obs_mem is None:
            for key, unit in (
                ("ram_limit_bytes", 1),
                ("ram_bytes", 1),
                ("memory_total_bytes", 1),
                ("memory_bytes", 1),
                ("ram_mb", _MIB),
                ("memory_mb", _MIB),
                ("ram_gb", _GIB),
                ("memory_gb", _GIB),
            ):
                total = _positive_number(source.get(key))
                if total is not None:
                    obs_mem = _safe_ram_budget(int(total * unit * 0.85))
                    break

    if (obs_cpus is None or obs_mem is None) and str(getattr(target, "provider", "") or "").strip().lower() == "colab":
        meta = getattr(target, "provider_metadata", None)
        colab_meta = meta.get("colab") if isinstance(meta, dict) and isinstance(meta.get("colab"), dict) else {}
        accel = str(caps.get("accelerator") or colab_meta.get("accelerator") or "").strip().upper()
        shape = str(caps.get("machine_shape") or colab_meta.get("machine_shape") or "standard").strip().lower() or "standard"
        tier = _COLAB_TIER_CEILINGS.get((accel, shape)) or _COLAB_TIER_CEILINGS.get((accel, "standard"))
        if tier is not None:
            if obs_cpus is None:
                obs_cpus = tier[0]
            if obs_mem is None:
                obs_mem = tier[1]
    return obs_cpus, obs_mem


def _format_nextflow_memory(memory_bytes: int) -> str:
    if memory_bytes >= _GIB and memory_bytes % _GIB == 0:
        return f"{memory_bytes // _GIB}GB"
    if memory_bytes >= _MIB:
        return f"{max(1, memory_bytes // _MIB)}MB"
    return f"{max(1, memory_bytes)}B"


def _set_nextflow_cli_flag(command: list[str], flag: str, value: str) -> list[str]:
    offset = 0
    if "--" in command and any("bms_artifact_cache.py" in str(arg) for arg in command[:command.index("--")]):
        offset = command.index("--") + 1
    prefix = list(command[:offset])
    nf = list(command[offset:])
    for index, token in enumerate(nf[:-1]):
        if token == flag:
            nf[index + 1] = value
            return prefix + nf
    nf.extend([flag, value])
    return prefix + nf


def _adapt_remote_target_resources(
    target: Any,
    resources: dict[str, Any],
    plan_dict: dict[str, Any],
    translated_command: list[str],
    *,
    is_nextflow_command: bool,
    original_command: list[str],
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Adapt Nextflow CPU/RAM requests and executor caps to the remote target tier."""
    target_cpus, target_mem_bytes = _target_resource_ceiling(target)
    if target_cpus is None and target_mem_bytes is None:
        return resources, plan_dict, translated_command

    import copy

    resources = copy.deepcopy(resources)
    plan_dict = copy.deepcopy(plan_dict)
    original_required = copy.deepcopy(resources["required"])
    original_compute = copy.deepcopy(resources["compute"])
    original_overlap = copy.deepcopy(resources["coordinator_overlap"])
    is_colab = str(getattr(target, "provider", "") or "").strip().lower() == "colab"

    changed = False
    clamped = False
    if target_cpus is not None:
        req_cpus = resources["required"]["cpus"]
        overlap_cpus = resources["coordinator_overlap"]["cpus"]
        if req_cpus > target_cpus:
            overlap = min(overlap_cpus, max(0, target_cpus - 1))
            compute = max(1, target_cpus - overlap)
            resources["coordinator_overlap"]["cpus"] = overlap
            resources["compute"]["cpus"] = compute
            resources["required"]["cpus"] = compute + overlap
            changed = True
            clamped = True

    if target_mem_bytes is not None and target_mem_bytes > 0:
        req_mem = resources["required"]["memory_bytes"]
        overlap_mem = resources["coordinator_overlap"]["memory_bytes"]
        if req_mem > target_mem_bytes:
            overlap = min(overlap_mem, target_mem_bytes // 4) if overlap_mem > 0 else 0
            compute = max(1, target_mem_bytes - overlap)
            resources["coordinator_overlap"]["memory_bytes"] = overlap
            resources["compute"]["memory_bytes"] = compute
            resources["required"]["memory_bytes"] = compute + overlap
            changed = True
            clamped = True

    if clamped:
        resources["target_adapted"] = {
            "cpus": target_cpus,
            "memory_bytes": target_mem_bytes,
            "unclamped_required": {
                "cpus": original_required["cpus"],
                "memory_bytes": original_required["memory_bytes"],
            },
            "unclamped_compute": {
                "cpus": original_compute["cpus"],
                "memory_bytes": original_compute["memory_bytes"],
            },
            "unclamped_coordinator_overlap": {
                "cpus": original_overlap["cpus"],
                "memory_bytes": original_overlap["memory_bytes"],
            },
        }

    compute_cpus = resources["compute"]["cpus"]
    compute_mem = resources["compute"]["memory_bytes"]
    for component in plan_dict.get("metadata", {}).get("static_components", ()):
        res = component.get("resources_json")
        if isinstance(res, dict):
            cpu_info = res.get("cpus")
            if isinstance(cpu_info, dict) and isinstance(cpu_info.get("value"), int) and cpu_info["value"] > compute_cpus:
                cpu_info["value"] = compute_cpus

    should_emit_cli = is_nextflow_command and (
        changed
        or is_colab
        or (target_cpus is not None and target_cpus < 8)
        or (target_mem_bytes is not None and target_mem_bytes < 16 * _GIB)
    )
    if should_emit_cli:
        mem_gpu_str = _format_nextflow_memory(compute_mem)
        mem_cpu_bytes = min(compute_mem, 24 * _GIB if is_colab and compute_mem > 12 * _GIB else compute_mem)
        mem_cpu_str = _format_nextflow_memory(mem_cpu_bytes)
        for flag, value in (
            ("--cpus", str(compute_cpus)),
            ("--cpus_per_gpu", str(compute_cpus)),
            ("--memory_cpu", mem_cpu_str),
            ("--memory_gpu", mem_gpu_str),
        ):
            translated_command = _set_nextflow_cli_flag(translated_command, flag, value)

    return resources, plan_dict, translated_command


def _augment_resident_serve_resource_config(config_text: str) -> str:
    extra_vars = (
        "BMS_RESIDENT_SERVE_ENABLED,"
        "BMS_RESIDENT_SERVE_DIR,"
        "BMS_RESIDENT_SERVE_CONTAINER_DIR,"
        "BMS_RESIDENT_SERVE_POOL_ROOT,"
        "BMS_RESIDENT_SERVE_FAMILY,"
        "BMS_RESIDENT_SERVE_BUNDLE,"
        "BMS_RESIDENT_SERVE_NO_FP8,"
        "BMS_RESIDENT_SERVE_POOL_KEY"
    )
    marker = "apptainer.envWhitelist = '"
    idx = config_text.find(marker)
    if idx != -1:
        end = config_text.find("'", idx + len(marker))
        if end != -1:
            current = config_text[idx + len(marker):end]
            if "BMS_RESIDENT_SERVE_DIR" not in current:
                updated = f"{current},{extra_vars}" if current else extra_vars
                return config_text[: idx + len(marker)] + updated + config_text[end:]
    return config_text


def prepare_remote_bundle(
    *,
    job: Any,
    target: Any,
    command: list[str],
    native_invocation: NativeInvocation,
    environment: dict[str, str] | None = None,
    attempt_id: str | None = None,
    cached_work_attempt_id: str | None = None,
    resident_serve_info: Mapping[str, Any] | None = None,
) -> PreparedRemoteBundle:
    if not isinstance(native_invocation, NativeInvocation):
        raise RemoteBundleError("Remote bundling requires a NativeInvocation")
    repo_root = get_code_root().resolve()
    data_root = get_data_root().resolve()
    container_root = get_container_dir().resolve()
    weights_root = get_weights_root().resolve()
    from services.storage_paths import resolve_lexical_storage_path, to_relative_storage_path
    raw_output_str = str(job.child_output_dir or job.output_dir or "").strip()
    if not raw_output_str:
        raise RemoteBundleError("Remote Job output path is missing")
    try:
        raw_output = resolve_lexical_storage_path(raw_output_str, data_dir=data_root)
    except ValueError as exc:
        raise RemoteBundleError("Remote Job output must remain under BMS-managed storage") from exc
    if not Path(raw_output_str).expanduser().is_absolute() and not raw_output.exists():
        results_root = get_results_dir().resolve()
        rel_parts = Path(raw_output_str).parts
        if rel_parts and rel_parts[0] == results_root.name:
            alt_output = resolve_lexical_storage_path(raw_output_str, data_dir=results_root.parent)
            if alt_output.exists():
                raw_output = alt_output
    local_output = raw_output.resolve()
    if raw_output.is_symlink() or Path(os.path.abspath(str(raw_output))) != local_output:
        raise RemoteBundleError("Remote Job output path cannot traverse symlinks")
    reserved_output_roots = (
        container_root,
        weights_root,
        data_root / "runtime",
        data_root / "remote-execution",
    )
    if (
        not any(_under(local_output, root) and local_output != root for root in (data_root, get_results_dir().resolve()))
        or any(_under(local_output, reserved_root.resolve()) for reserved_root in reserved_output_roots)
    ):
        raise RemoteBundleError("Remote Job output must remain under BMS-managed storage")
    attempt_id = str(attempt_id or uuid.uuid4())
    try:
        parsed_attempt_id = uuid.UUID(attempt_id)
    except ValueError as exc:
        raise RemoteBundleError("Remote attempt identity is invalid") from exc
    if str(parsed_attempt_id) != attempt_id:
        raise RemoteBundleError("Remote attempt identity is invalid")
    remote_root = str(target.remote_root).rstrip("/")
    remote_attempt = f"{remote_root}/attempts/{attempt_id}"
    # Native cached resume shares only work + LevelDB/history, never the old
    # attempt's launch/lease/PID state. Fresh computations keep private roots.
    native_work_attempt = remote_attempt
    if (cached_work_attempt_id and job.model_id == 'nanopore'
            and (job.params or {}).get('resume_work_dir')):
        uuid.UUID(cached_work_attempt_id)  # Existing attempt UUID, never a supplied path.
        native_work_attempt = f"{remote_root}/attempts/{cached_work_attempt_id}"
    root_job_id = str(job.lineage_root_job_id or job.parent_job_id or job.id)
    safe_root_job_id = re.sub(r"[^A-Za-z0-9_.-]", "_", root_job_id)
    if not safe_root_job_id:
        raise RemoteBundleError("Job lineage root identity is invalid")

    staging_root = data_root / "remote-execution" / "staging" / attempt_id
    staging_root.mkdir(parents=True, exist_ok=False)
    source_root = staging_root / "source"
    revision = str(job.execution_source_revision or "").strip()
    inherited_tree = str(job.execution_source_tree or "").strip()
    if not _SOURCE_IDENTITY_RE.fullmatch(revision) or not _SOURCE_IDENTITY_RE.fullmatch(
        inherited_tree
    ):
        raise RemoteBundleError("Remote Job is missing a valid immutable source identity")
    current_revision, current_tree = current_source_identity(repo_root)
    if native_invocation.source_identity != SourceIdentity(revision, inherited_tree):
        raise RemoteBundleError("Native invocation source identity does not match the Remote Job")
    retained_ont = (job.model_id == 'nanopore' and
                    bool((job.params or {}).get('resume_work_dir')))
    if (current_revision != revision or current_tree != inherited_tree) and not retained_ont:
        raise RemoteBundleError(
            "Job source identity no longer matches the code compiling this remote command"
        )
    tree = _git(repo_root, "rev-parse", f"{revision}^{{tree}}")
    if inherited_tree != tree:
        raise RemoteBundleError("Inherited source tree does not match the inherited revision")
    source_archive_sha256 = _staged_source_archive(repo_root, data_root, revision, source_root, extract=False)
    archive_copy = source_root / '.bms-source.tar.gz'
    if current_revision != revision or current_tree != inherited_tree:
        # Historical NGS was compiled in its private verified source tree. Check
        # those exact executable bytes against this bundle's Git-owned archive;
        # accepting an old identity on a current compiler is not sufficient.
        compiled_root = Path(native_invocation.native_parameters['code_root'])
        if compiled_root == repo_root:
            raise RemoteBundleError('Retained ONT command was compiled from current source')
        with tarfile.open(archive_copy, 'r:gz') as archive:
            for member in archive:
                if member.isdir():
                    continue
                compiled = compiled_root / member.name
                if member.issym():
                    matches = compiled.is_symlink() and os.readlink(compiled) == member.linkname
                else:
                    matches = (not any(p.is_symlink() for p in (compiled, *compiled.parents))
                        and compiled.is_file() and
                        (compiled.stat().st_mode & 0o111) == (member.mode & 0o111) and
                        _sha256_file(compiled) == hashlib.file_digest(archive.extractfile(member), "sha256").hexdigest())
                if not matches:
                    raise RemoteBundleError('Retained ONT compiler source changed: ' + member.name)
        repo_root = compiled_root

    # Byte-addressed cache objects are shared; runnable trees never are.
    remote_source = f"{remote_attempt}/materialized/source"
    command, effective_params = compile_remote_dependencies(
        str(job.model_id), str(job.mode), command, native_invocation=native_invocation)
    # Preparation is controller-owned and happens before command compilation in
    # nextflow.launch_nextflow_job, identically for local and remote execution.
    # Never start a provider search while materializing a remote worker bundle.
    if (str(job.model_id).lower() == 'boltz2'
            and str(effective_params.get('boltz_use_msa', False)).lower() == 'true'
            and not effective_params.get('msa_path')
            and not effective_params.get('boltz_prepared_msa_dir')
            and not effective_params.get('complex_json_path')):
        raise RemoteBundleError('Controller-prepared or supplied Boltz MSA inputs are required before remote bundling')
    if str(job.model_id).lower() == 'protenix':
        if effective_params.get('pred_method', 'protenix') != 'protenix':
            raise RemoteBundleError('A mixed model invocation requires separate model-native MSA preparation')
        search = (str(effective_params.get('protenix_use_msa', True)).lower() != 'false'
                  and effective_params.get('protenix_msa_backend') not in {'none', 'esm'})
        if search and not effective_params.get('protenix_prepared_msa_dir'):
            raise RemoteBundleError('Controller-prepared Protenix MSA inputs are required before remote bundling')
    _validate_remote_opendde_contract(job, effective_params, native_invocation.execution_plan)
    binding = (getattr(target, "capabilities", None) or {}).get("critical_runtime_binding")
    if binding and binding.get('environment', {}).get('BMS_CONTAINER_BACKEND') == 'udocker':
        bound_paths, bound_environment = binding.get('paths', {}), binding.get('environment', {})
        if (not bound_paths.get('nextflow_container') or not bound_environment.get('BMS_NEXTFLOW_EXECUTABLE')
                or bound_paths.get('nextflow') != bound_environment['BMS_NEXTFLOW_EXECUTABLE']):
            raise RemoteBundleError('Managed Nextflow container runtime needs updating; reattach the target')
    from .hf_assets import publication_index
    publication = publication_index() or {}
    resolved = {}
    runtime_assets = _runtime_assets(str(job.model_id), str(job.mode), effective_params,
                                    include_support=not bool(binding), native_invocation=native_invocation,
                                    publication=publication, resolved=resolved)
    runtime_paths = {path.resolve() for path, _ in runtime_assets}
    runtime_references: dict[str, dict[str, Any]] = {}
    runtime_records: list[RemoteFileRecord] = []
    runtime_hashes: dict[str, str] = {}
    runtime_transfers: list[TransferPlan] = []
    runtime_path_map: dict[str, str] = {}
    images: dict[str, CacheTransferArtifact] = {}
    weight_records: list[RemoteFileRecord] = []
    weight_sources: dict[str, Path] = {}
    shared_weights = f"{remote_root}/cache/artifacts/v1/weights"
    manifest_destination = ""
    manifest_sha256 = ""
    remote_runtime = f"{remote_attempt}/materialized/runtime"
    support_root = (str(PurePosixPath(binding["paths"]["python"]).parents[2])
                    if binding else f"{remote_runtime}/support-python")
    if binding:
        from .critical_runtime import selected_support_root
        host_support = selected_support_root()
        runtime_path_map[str(host_support)] = support_root
        runtime_path_map[str(host_support.resolve())] = support_root
        runtime_paths.add(host_support.resolve())
        if effective_params.get("api_python"):
            runtime_paths.add(Path(effective_params["api_python"]).resolve())
    for path, relative in runtime_assets:
        destination = f"{remote_runtime}/{relative}"
        source = path
        if _is_runtime_image(path, relative):
            # Preserve semantic aliases, but transfer/publish only one object per digest.
            source = path.resolve()
            record, = _runtime_records(source, f"runtime/{relative}",
                                       publication=publication, resolved=resolved,
                                       model_id=str(job.model_id))
            runtime_hashes[relative] = record.sha256
            shared = f"{remote_root}/cache/runtime-images/objects/sha256/{record.sha256}/runtime.sif"
            previous = images.get(record.sha256)
            aliases = tuple(sorted(set((previous.aliases if previous else ()) + (destination,))))
            images[record.sha256] = CacheTransferArtifact(
                previous.source if previous else source, shared, record.sha256,
                record.size_bytes, 0o400, "image", aliases)
            runtime_path_map[str(path)] = shared
            runtime_path_map[str(source)] = shared
            continue
        if relative == "support-python":
            source = _relocate_python_runtime(path, staging_root / "support-python", destination)
            lexical_runtime = Path(os.getenv("BMS_CM_API_RUNTIME_DIR", str(data_root / "runtime" / "cm-api-python")))
            runtime_path_map[str(lexical_runtime / "current")] = destination
        recorded = _runtime_records(source, f"runtime/{relative}", publication=publication, resolved=resolved,
                                    model_id=str(job.model_id))
        (weight_records if relative.startswith("weights/") else runtime_records).extend(recorded)
        runtime_hashes.update({record.relative_path.removeprefix("runtime/"): record.sha256
                               for record in recorded if record.link_target is None})
        # Reuse this exact inventory for typed runtime fields; no second tree scan.
        for record in recorded:
            suffix = record.relative_path[len(f"runtime/{relative}"):].lstrip("/")
            original = path / suffix if suffix else path
            if relative.startswith("weights/"):
                weight_sources[record.relative_path] = (resolved.get(('runtime-source', record.relative_path)) or original.resolve()) if record.link_target is None else original
            if record.link_target is None:
                runtime_references[str(original)] = dict(
                    sha256=record.sha256, size_bytes=record.size_bytes,
                    format=original.suffix.lstrip(".") or "binary",
                    path=destination + ("/" + suffix if suffix else ""))
        if path.is_dir():
            directory_members: dict[Path, list[RemoteFileRecord]] = {path: []}
            for record in recorded:
                suffix = record.relative_path[len(f"runtime/{relative}"):].lstrip("/")
                for parent in (path / suffix).parents:
                    if not _under(parent, path):
                        break
                    directory_members.setdefault(parent, []).append(record)
            for directory, members in directory_members.items():
                suffix = directory.relative_to(path).as_posix()
                runtime_references[str(directory)] = dict(
                    sha256=hashlib.sha256(_canonical_bytes([r.model_dump(mode="json") for r in members])).hexdigest(),
                    size_bytes=sum(r.size_bytes for r in members), format="runtime-directory",
                    path=destination if suffix == "." else destination + "/" + suffix)
        runtime_transfers.append(TransferPlan(source, destination, origin=path))
        runtime_path_map[str(path)] = destination
        runtime_path_map[str(path.resolve())] = destination
    # Member selectors bind an installed root even when only selected files
    # belong to the dependency closure. Keep custom root relocation intact.
    assert native_invocation.execution_plan is not None  # validated by _runtime_assets
    for dependency in native_invocation.execution_plan.metadata.dependencies:
        member = dependency.selector_subpath
        selected = effective_params.get(dependency.selector) if dependency.selector else None
        if dependency.kind == 'weights' and member and selected:
            assert dependency.relative_path is not None  # validated selector/member pair
            destination = PurePosixPath('weights') / dependency.relative_path
            for _ in PurePosixPath(member).parts:
                destination = destination.parent
            selected_root = Path(str(selected)).expanduser()
            runtime_paths.add(selected_root.resolve())
            for original in (str(selected_root), str(selected_root.resolve())):
                mapped = remote_runtime + '/' + str(destination)
                if original in runtime_path_map and runtime_path_map[original] != mapped:
                    raise RemoteBundleError('Selected runtime root has conflicting bindings: ' + dependency.logical_id)
                runtime_path_map[original] = mapped
    verify_selected_runtime_hashes(native_invocation.execution_plan, runtime_hashes)
    from tools.bms_artifact_cache import weight_layout
    weight_entries = [dict(name=r.relative_path.removeprefix("runtime/weights/"),
                           sha256=r.sha256, size_bytes=r.size_bytes, mode=r.mode,
                           **({"target": r.link_target} if r.link_target is not None else {}))
                      for r in weight_records]
    weights = []
    if weight_entries:
        if binding and binding.get('environment', {}).get('BMS_CONTAINER_BACKEND') == 'udocker' and binding['environment'].get('BMS_SHARED_WEIGHTS_MODE') != 'cow':
            raise RemoteBundleError('Managed shared-weight isolation needs updating; reattach the target')
        weight_digest, weight_entries, _ = weight_layout(weight_entries)
        shared_weights += '/' + weight_digest
        old = remote_runtime + '/weights'
        runtime_path_map = {k: (shared_weights + v[len(old):] if v == old or v.startswith(old + '/') else v)
                            for k, v in runtime_path_map.items()}
        for reference in runtime_references.values():
            value = reference['path']
            if value == old or value.startswith(old + '/'):
                reference['path'] = shared_weights + value[len(old):]
        runtime_transfers = [t for t in runtime_transfers if not t.remote_destination.startswith(old + '/')]
        for record in weight_records:
            if record.link_target is None:
                weights.append(CacheTransferArtifact(weight_sources[record.relative_path],
                    shared_weights + '/' + record.relative_path.removeprefix('runtime/weights/'),
                    record.sha256, record.size_bytes, record.mode, 'weights'))
    if images or weight_entries:
        manifest = staging_root / ".bms-runtime-images.json"
        manifest.write_bytes(_canonical_bytes({
            "schema": "bms.runtime-image-references.v1",
            "runtime_root": remote_runtime,
            **({"weights": weight_entries} if weight_entries else {}),
            "images": [{"sha256": image.sha256, "size_bytes": image.size_bytes,
                        "aliases": list(image.aliases)} for image in sorted(images.values(), key=lambda x: x.sha256)],
        }))
        manifest_destination = f"{remote_runtime}/{manifest.name}"
        manifest_record = _record_file(manifest, f"runtime/{manifest.name}", "runtime")
        manifest_sha256 = manifest_record.sha256
        runtime_records.append(manifest_record)
        runtime_transfers.append(TransferPlan(manifest, manifest_destination, origin=manifest))
    clone_placement = None
    if any(row.logical_id == 'runtime_data:ngs/wf-clone-validation/runtime.lock.json'
           for row in native_invocation.execution_plan.dependencies):
        engine = binding['paths']['nextflow'] if binding else f'{remote_root}/runner/nextflow'
        clone_transfer, clone_record, clone_home, clone_version = _relocate_ngs_clone_lock(
            effective_params, staging_root=staging_root, remote_runtime=remote_runtime,
            remote_source=remote_source, nextflow_executable=engine,
            expected_lock_sha256=runtime_hashes['data/ngs/wf-clone-validation/runtime.lock.json'])
        runtime_transfers.append(clone_transfer)
        runtime_records.append(clone_record)
        clone_placement = (clone_transfer.remote_destination, clone_home, engine, clone_version)
    runtime_payload = [record.model_dump(mode="json") for record in runtime_records
                       if record.link_target is not None or not record.mode & 0o222]
    runtime_identity = hashlib.sha256(_canonical_bytes(
        {"files": runtime_payload, "critical_runtime": binding,
         "images": [{"sha256": image.sha256, "size_bytes": image.size_bytes}
                    for image in sorted(images.values(), key=lambda value: value.sha256)],
         "weights": weight_entries}
    )).hexdigest()

    from .workflow_contract import get_workflow_adapter

    workflow_adapter = get_workflow_adapter(str(job.model_id), str(job.mode), effective_params)
    workflow_adapter.verify_bundle_inputs(job)
    native_references: list[dict[str, Any]] = []
    input_discovery_params = workflow_adapter.prepare_input_discovery_params(job, effective_params)
    if native_work_attempt != remote_attempt:
        # These locate retained worker state, not controller-side input trees.
        input_discovery_params = {key: value for key, value in input_discovery_params.items()
                                  if key not in {'resume_work_dir', 'resume_source_dir'}}
    verify_approved_native_inputs(job, runtime_references)
    decompressed_msa_aliases: dict[Path, tuple[Path, str, int, set[str]]] = {}
    input_assets = _input_assets(
        input_discovery_params,
        native_invocation=native_invocation,
        repo_root=repo_root,
        runtime_paths=runtime_paths,
        output_dir=local_output,
        references=native_references, runtime_references=runtime_references,
        selected_staging=staging_root, selected_remote_attempt=remote_attempt,
        decompressed_msa_aliases=decompressed_msa_aliases,
    )
    input_records: list[RemoteFileRecord] = []
    input_transfers: list[TransferPlan] = []
    input_path_map: dict[str, str] = {}
    input_hashes: dict[str, tuple[str, int]] = {}
    # Only this invocation may reuse these observations; missing/changed stamps
    # take the existing body-read path, never a new refusal or persistent cache.
    input_inventory: dict = {}
    generated_by_source = {path: {} for path, _ in input_assets}
    for item in native_invocation.generated_inputs:
        bound = (local_output / item.relative_path).resolve()
        owner = next((path for path in (bound, *bound.parents)
                      if path in generated_by_source), None)
        if owner is None:
            raise RemoteBundleError("Compiler-generated input is absent from the input projection")
        generated_by_source[owner][bound] = item.reference
    for path, relative in input_assets:
        prefix = f"inputs/{relative}"
        recorded = _input_records(path, prefix, native_invocation=native_invocation,
                                  output_dir=local_output, generated_by_path=generated_by_source[path],
                                  input_inventory=input_inventory)
        input_records.extend(recorded)
        for record in recorded:
            suffix = record.relative_path[len(prefix):].lstrip("/")
            original = path / suffix if suffix else path
            if record.link_target is None:
                input_hashes[str(original.resolve())] = (record.sha256, record.size_bytes)
        remote_destination = f"{remote_attempt}/bundle/{prefix}"
        msa_alias = decompressed_msa_aliases.get(path)
        if msa_alias is not None:
            orig_gz, gz_sha, gz_size, rel_keys = msa_alias
            input_hashes[str(orig_gz.resolve())] = (gz_sha, gz_size)
            input_transfers.append(TransferPlan(path, remote_destination, origin=orig_gz))
            input_path_map[str(orig_gz.resolve())] = remote_destination
            input_path_map[str(orig_gz)] = remote_destination
            for rel_key in rel_keys:
                input_path_map[rel_key] = remote_destination
            try:
                portable_rel = to_relative_storage_path(orig_gz, data_dir=data_root)
                if not Path(portable_rel).is_absolute():
                    input_path_map[portable_rel] = remote_destination
            except ValueError:
                pass
        else:
            input_transfers.append(TransferPlan(path, remote_destination))
        input_path_map[str(path.resolve())] = remote_destination
        if (job.model_id, job.mode) == ('ligandmpnn', 'interface_context') and path.name == 'ligandmpnn-selection':
            original_root = Path(effective_params['interface_context_manifest']).parent
            input_path_map[str(original_root)] = remote_destination

    verify_approved_native_inputs(job, runtime_references, input_hashes, input_inventory)
    verify_selected_preparation_inputs(native_invocation.execution_plan, input_hashes)
    source_records = _source_archive_records(archive_copy, source_archive_sha256)
    remote_results = f"{remote_attempt}/results"
    bindings_transfer, bindings_record = _write_portable_bindings(
        staging_root=staging_root, remote_attempt=remote_attempt,
        references=native_references, input_transfers=input_transfers,
        input_records=input_records, remote_runtime=remote_runtime,
        remote_results=remote_results, shared_weights=shared_weights if weight_entries else None,
        selected_inputs=workflow_adapter.selected_portable_inputs(job, input_discovery_params))
    input_transfers.append(bindings_transfer)
    input_records.append(bindings_record)
    path_map: dict[str, str] = {
        **runtime_path_map,
        **input_path_map,
        str(repo_root): remote_source,
        str(container_root): f"{remote_runtime}/containers",
        str(weights_root): shared_weights if weight_entries else f"{remote_runtime}/weights",
        str(data_root): f"{remote_attempt}/data",
        str(local_output): remote_results,
    }
    for flag, destination in {"-w": f"{native_work_attempt}/work", "--work_dir": f"{native_work_attempt}/work",
                              "--msa_cache_dir": f"{remote_attempt}/msa-cache",
                              "--cm_api_runtime_dir": support_root,
                              "--runtime_image_store": f"{remote_root}/cache/runtime-images"}.items():
        if flag in command:
            path_map[command[command.index(flag) + 1]] = destination
    nextflow_executable = str(command[0]) if command else ""
    translated_command = [_rewrite(str(value), path_map) for value in command]
    translated_command = workflow_adapter.rewrite_remote_command(
        job, list(command), translated_command, path_map
    )
    if workflow_adapter.name != 'opendde' and '--pcad_opendde_co_settings_json' in command:
        position = command.index('--pcad_opendde_co_settings_json') + 1
        if position < len(translated_command):
            translated_command[position] = _rewrite_opendde_co_settings_json(str(command[position]), path_map)
    if job.mode == 'blind_pose' and job.model_id == 'esmfold2' and '--blind_pose_candidate_pdbs' in command:
        position = command.index('--blind_pose_candidate_pdbs') + 1
        translated_command[position] = _rewrite_maturation_pdb_paths(str(command[position]), path_map)
    if translated_command and Path(nextflow_executable).name == "nextflow":
        translated_command, large_parameters = _file_backed_nextflow_parameters(translated_command)
        if large_parameters:
            parameter_file = staging_root / 'large-native-parameters.json'
            parameter_file.write_text(json.dumps(large_parameters, ensure_ascii=True) + '\n')
            parameter_destination = f'{remote_attempt}/bundle/inputs/{parameter_file.name}'
            input_records.append(_record_file(parameter_file, f'inputs/{parameter_file.name}', 'input'))
            input_transfers.append(TransferPlan(parameter_file, parameter_destination))
            translated_command.extend(['-params-file', parameter_destination])
        translated_command[0] = binding["paths"]["nextflow"] if binding else f"{remote_root}/runner/nextflow"
    elif translated_command and Path(nextflow_executable).name in {"python", "python3"}:
        translated_command[0] = f"{support_root}/venv/bin/python"

    if clone_placement:
        for flag, value in zip(('--wf_clone_runtime_lock', '--wf_clone_nxf_home'), clone_placement[:2]):
            if flag in translated_command:
                translated_command[translated_command.index(flag) + 1] = value
            else:
                translated_command.extend([flag, value])

    if images or weight_entries:
        # The normal worker authenticates this small manifest as a regular bundle file.
        # This stdlib-only boundary verifies immutable objects and all semantic aliases
        # before exec; no SIF or external symlink is smuggled through file records.
        translated_command = [binding["paths"]["python"] if binding else f"{support_root}/venv/bin/python",
                              f"{remote_source}/platform/api/tools/bms_artifact_cache.py",
                              "--root", f"{remote_root}/cache/artifacts/v1",
                              "--execute-runtime", manifest_destination,
                              "--manifest-sha256", manifest_sha256, "--", *translated_command]

    is_nextflow_command = bool(
        translated_command
        and Path(nextflow_executable).name == "nextflow"
    )
    result_contract = _execution_plan_result_contract(native_invocation.execution_plan) or resolve_job_result_contract(job)
    assignment = (
        dict(job.provenance.get("remote_execution_assignment") or {})
        if isinstance(job.provenance, dict)
        else {}
    )
    assigned_gpu_indices = assignment.get("gpu_indices")
    if not isinstance(assigned_gpu_indices, list) or any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in assigned_gpu_indices
    ):
        assigned_gpu_indices = [] if job.assigned_gpu is None else [int(job.assigned_gpu)]
    from .targets import selected_plan_target_resources
    resources = selected_plan_target_resources(target, native_invocation.execution_plan,
        gpu_ids=assigned_gpu_indices,
        # Cached source/runtime/images are installation capacity, not new
        # per-job scratch. Their lifecycle/provisioning owner handles misses.
        scratch_bytes=sum(row.size_bytes for row in input_records if row.link_target is None))
    plan_dict = native_invocation.execution_plan.to_dict()
    resources, plan_dict, translated_command = _adapt_remote_target_resources(
        target, resources, plan_dict, translated_command,
        is_nextflow_command=is_nextflow_command, original_command=command,
    )
    # Diagnostic upper bound, not a new capacity/admission gate: FICLONE support
    # is known only at task allocation. The task launcher reports actual copy
    # bytes separately. Persistent CAS accounting intentionally excludes these.
    if (binding or {}).get('environment', {}).get('BMS_CONTAINER_BACKEND') == 'udocker':
        private_weight_bytes = _private_weight_copy_upper_bound(native_invocation.execution_plan.metadata, weight_entries)
        resources['scratch_estimates'] = {
            'input_bytes': resources['required']['scratch_bytes'],
            'private_weights_per_task_copy_upper_bound_bytes': private_weight_bytes,
            'scope': 'per-task selected weight projection; not job peak or persistent storage',
            'allocation_observation': 'BMS_PRIVATE_INPUT_ALLOCATION in task stderr',
        }
    import sys
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from scripts.lib.component_adapter import native_resource_config

    resolved_resident_info: dict[str, Any] | None = None
    if isinstance(resident_serve_info, Mapping) and len(assigned_gpu_indices) == 1:
        cf_alias = f"{remote_runtime}/containers/colabfold_cuda.sif"
        cf_image = next((img for img in images.values() if cf_alias in img.aliases), None)
        explicit_digest = str(resident_serve_info.get("container_digest") or "").strip()
        cf_digest = explicit_digest or (cf_image.sha256 if cf_image is not None else "")
        if cf_digest:
            from scripts.lib.cf_resident_pool import ResidentServerSpec
            try:
                res_spec = ResidentServerSpec(
                    family=str(resident_serve_info["family"]),
                    weights_bundle_id=str(resident_serve_info["weights_bundle_id"]),
                    container_digest=cf_digest,
                    gpu_id=str(resident_serve_info.get("gpu_id", assigned_gpu_indices[0])),
                    slot_index=int(resident_serve_info.get("slot_index", 0)),
                    no_fp8=bool(resident_serve_info.get("no_fp8", False)),
                )
                pool_root_str = str(resident_serve_info.get("pool_root") or f"{remote_root}/resident-serve").rstrip("/")
                res_key = str(resident_serve_info.get("pool_key") or res_spec.pool_key())
                spool_dir_str = str(resident_serve_info.get("spool_dir") or f"{pool_root_str}/{res_key}/spool")
                container_spool_str = str(resident_serve_info.get("container_spool_dir") or spool_dir_str)
                resolved_resident_info = {
                    "pool_root": pool_root_str,
                    "pool_key": res_key,
                    "spool_dir": spool_dir_str,
                    "container_spool_dir": container_spool_str,
                    "spec": res_spec.to_dict(),
                    "container_digest": cf_digest,
                }
            except (KeyError, ValueError):
                resolved_resident_info = None

    resource_file = staging_root / 'component-resources.config'
    resource_destination = f'{remote_attempt}/bundle/inputs/{resource_file.name}'
    resource_lock = f'{remote_attempt}/compute.lock'
    resource_config_text = native_resource_config(
        plan_dict,
        resources,
        resource_lock,
        repo_root,
        container_runtime={
            'backend': (binding or {}).get('environment', {}).get('BMS_CONTAINER_BACKEND', 'apptainer'),
            'executable': (binding or {}).get('environment', {}).get('BMS_CONTAINER_EXECUTABLE', 'apptainer'),
        },
        bind_paths=((resolved_resident_info["pool_root"],) if resolved_resident_info is not None else ()),
    )
    if resolved_resident_info is not None:
        resource_config_text = _augment_resident_serve_resource_config(resource_config_text)
    resource_file.write_text(resource_config_text)
    input_records.append(_record_file(resource_file, f'inputs/{resource_file.name}', 'input'))
    input_transfers.append(TransferPlan(resource_file, resource_destination))
    if is_nextflow_command:
        if "-c" not in translated_command or resource_destination not in translated_command:
            translated_command = [*translated_command, '-c', resource_destination]
    assigned_gpu_csv = ",".join(str(value) for value in assigned_gpu_indices) if assigned_gpu_indices else None
    opendde_gpu_csv = (
        assigned_gpu_csv
        if _plan_uses_opendde(native_invocation.execution_plan) and len(assigned_gpu_indices) > 1
        else None
    )
    if opendde_gpu_csv and is_nextflow_command:
        translated_command = _set_nextflow_cli_flag(translated_command, "--opendde_gpu_ids", opendde_gpu_csv)
    if assigned_gpu_csv and len(assigned_gpu_indices) > 1 and is_nextflow_command:
        translated_command = _set_nextflow_cli_flag(translated_command, "--gpu_ids", assigned_gpu_csv)
    effective_environment = {
        "BMS_TARGET_RESOURCES": json.dumps(resources, sort_keys=True),
        "BMS_REMOTE_ROOT": remote_root,
        "BMS_HOME": remote_source,
        "BMS_DATA": f"{remote_attempt}/data",
        "XDG_CACHE_HOME": f"{remote_root}/cache",
        "BMS_JIT_CACHE_ROOT": f"{remote_root}/cache/jit",
        "CUDA_CACHE_PATH": f"{remote_root}/cache/jit/nv_compute_cache",
        "CUDA_CACHE_MAXSIZE": "2147483648",
        "CUDA_MODULE_LOADING": "LAZY",
        "BMS_WEIGHTS": shared_weights if weight_entries else f"{remote_runtime}/weights",
        **({"BMS_SHARED_WEIGHTS_ROOT": shared_weights} if weight_entries else {}),
        "BMS_CONTAINER_DIR": f"{remote_runtime}/containers",
        "BMS_COLABFOLD_CUDA_WEIGHTS_DIR": f"{shared_weights if weight_entries else remote_runtime + '/weights'}/colabfold_cuda",
        "BMS_RUNTIME_IMAGE_STORE": f"{remote_root}/cache/runtime-images",
        "BMS_CM_API_RUNTIME_DIR": support_root,
        "BMS_API_PYTHON": f"{support_root}/venv/bin/python",
        "BMS_POD5_PYTHON": f"{support_root}/venv/bin/python",
        "BMS_MSA_CACHE": f"{remote_attempt}/msa-cache",
        "BMS_REMOTE_EXECUTION": "1",
        "PYTHONPYCACHEPREFIX": f"{remote_attempt}/pycache",
        "BMS_REMOTE_ATTEMPT_ID": attempt_id,
        "BMS_REMOTE_JOB_ID": str(job.id),
        "BMS_REMOTE_OUTPUT_ROOT": remote_results,
        "BMS_PORTABLE_INPUT_BINDINGS": bindings_transfer.remote_destination,
        "APPTAINERENV_BMS_PORTABLE_INPUT_BINDINGS": bindings_transfer.remote_destination,
        "BMS_WORK": f"{native_work_attempt}/work",
        "NXF_CACHE_DIR": f"{native_work_attempt}/.nextflow",
        "NXF_HOME": f"{remote_root}/cache/nextflow",
        "NXF_APPTAINER_CACHEDIR": f"{remote_attempt}/apptainer-cache",
        "NXF_ANSI_LOG": "false",
        "CUDA_VISIBLE_DEVICES": ",".join(str(value) for value in assigned_gpu_indices),
        **({"BMS_ASSIGNED_GPU_IDS": assigned_gpu_csv} if assigned_gpu_csv else {}),
        **({"BMS_OPENDDE_GPU_IDS": opendde_gpu_csv} if opendde_gpu_csv else {}),
        **({"NCCL_ASYNC_ERROR_HANDLING": "1", "TORCH_NCCL_ASYNC_ERROR_HANDLING": "1"} if len(assigned_gpu_indices) > 1 else {}),
    }

    if resolved_resident_info is not None:
        res_spec_dict = resolved_resident_info["spec"]
        resident_env = {
            "BMS_RESIDENT_SERVE_ENABLED": "1",
            "BMS_RESIDENT_SERVE_DIR": resolved_resident_info["spool_dir"],
            "BMS_RESIDENT_SERVE_CONTAINER_DIR": resolved_resident_info["container_spool_dir"],
            "BMS_RESIDENT_SERVE_POOL_ROOT": resolved_resident_info["pool_root"],
            "BMS_RESIDENT_SERVE_FAMILY": str(res_spec_dict["family"]),
            "BMS_RESIDENT_SERVE_BUNDLE": str(res_spec_dict["weights_bundle_id"]),
            "BMS_RESIDENT_SERVE_NO_FP8": "1" if res_spec_dict.get("no_fp8") else "0",
            "BMS_RESIDENT_SERVE_POOL_KEY": resolved_resident_info["pool_key"],
        }
        for rk, rv in resident_env.items():
            effective_environment[rk] = rv
            effective_environment[f"APPTAINERENV_{rk}"] = rv
            effective_environment[f"SINGULARITYENV_{rk}"] = rv

    if binding:
        effective_environment.update(binding["environment"])
    workflow_adapter.prepare_remote_environment(
        job,
        effective_params,
        runtime_assets,
        runtime_path_map,
        remote_root,
        effective_environment,
    )
    # Envelope-bound execution membership, not an assertion of a full Git tree.
    effective_environment['BMS_SOURCE_MEMBERSHIP_POLICY'] = SOURCE_MEMBERSHIP_POLICY

    if clone_placement:
        # Keep the selected bridge (including udocker's CLI adapter), not the
        # controller's lock executable. Validation and launch see the same path.
        effective_environment['BMS_NEXTFLOW_EXECUTABLE'] = clone_placement[2]
        effective_environment['NXF_HOME'] = clone_placement[1]
        effective_environment['NXF_VER'] = clone_placement[3]
        effective_environment['NXF_OFFLINE'] = 'true'

    for name, (_, selector) in IMAGE_SELECTORS.items():
        alias = f"{remote_runtime}/containers/{name}"
        for image in images.values():
            if alias in image.aliases:
                effective_environment[selector] = image.remote_destination

    # MD gates and analysis identities belong to the controller installation,
    # not scientific params or the caller's per-job environment. Keep absent and
    # explicit OFF values unchanged. Image paths remain relocation-owned above.
    for key in (
        "BMS_FEATURE_MOLECULAR_DYNAMICS",
        "BMS_MD_ANALYSIS_ENABLED",
        "BMS_MD_ANALYSIS_SIF_SHA256",
        "BMS_MD_ANALYSIS_IMPLEMENTATION_SHA256",
    ):
        if key in os.environ:
            effective_environment[key] = os.environ[key]
    if str(job.model_id) == "molecular_dynamics":
        if "BMS_MD_ANALYSIS_IMPLEMENTATION_SHA256" not in effective_environment:
            from services.md.results import expected_analysis_implementation_sha256
            effective_environment["BMS_MD_ANALYSIS_IMPLEMENTATION_SHA256"] = (
                expected_analysis_implementation_sha256()
            )
        if "BMS_MD_ANALYSIS_SIF_SHA256" not in effective_environment:
            from scripts.bms_md.spawn_analysis import QUALIFIED_RUNTIME_SHA256
            effective_environment["BMS_MD_ANALYSIS_SIF_SHA256"] = (
                QUALIFIED_RUNTIME_SHA256
            )

    for key, value in dict(environment or {}).items():
        if key in {
            "PYTORCH_CUDA_ALLOC_CONF",
            "OMP_NUM_THREADS",
            "MKL_NUM_THREADS",
            "OPENBLAS_NUM_THREADS",
        }:
            effective_environment[key] = str(value)

    from services.nextflow import component_launch_context, needs_component_runtime
    if needs_component_runtime(native_invocation):
        context_file = staging_root / 'component-context.json'
        context_destination = f'{remote_attempt}/bundle/inputs/{context_file.name}'
        context = component_launch_context(native_invocation, job,
            command=translated_command, context_path=context_destination,
            artifact_root=remote_results, working_directory=remote_source,
            attempt_id=attempt_id, target_id=target.id,
            lease_id=assignment['lease_id'],
            resources={**resources, 'gpu_id': job.assigned_gpu})
        workflow_adapter.rewrite_component_context(job, context, path_map)
        context['resource_lock_path'] = resource_lock
        context.update(ledger_path=f'{remote_attempt}/component-runtime.sqlite',
                       root_state_path=f'{remote_attempt}/component-state.json',
                       child_work_root=f'{remote_attempt}/component-work')
        context_file.write_bytes(_canonical_bytes(context))
        input_records.append(_record_file(context_file, f'inputs/{context_file.name}', 'input'))
        input_transfers.append(TransferPlan(context_file, context_destination))
        effective_environment['BMS_COMPONENT_CONTEXT'] = context_destination
        effective_environment['APPTAINERENV_BMS_COMPONENT_CONTEXT'] = context_destination
        translated_command = [binding['paths']['python'] if binding else f'{support_root}/venv/bin/python',
                              f'{remote_source}/scripts/lib/component_adapter.py',
                              '--context', context_destination]

    records = [*source_records, *runtime_records, *input_records]
    envelope = RemoteExecutionEnvelope(
        job_id=str(job.id),
        root_job_id=root_job_id,
        parent_job_id=str(job.parent_job_id) if job.parent_job_id else None,
        attempt_id=attempt_id,
        execution_target_id=str(target.id),
        source_revision=revision,
        source_tree=tree,
        source_archive_sha256=source_archive_sha256,
        command=translated_command,
        working_directory=remote_source,
        environment=effective_environment,
        output_directory=remote_results,
        expected_result_contract=result_contract,
        path_map=path_map,
        files=records,
        created_at=datetime.now(timezone.utc),
    )
    envelope_payload = envelope.model_dump(mode="json", by_alias=True)
    envelope_bytes = _canonical_bytes(envelope_payload)
    envelope_sha256 = hashlib.sha256(envelope_bytes).hexdigest()
    local_attempt = staging_root / "attempt"
    local_attempt.mkdir()
    (local_attempt / "execution-envelope.json").write_bytes(envelope_bytes)
    return PreparedRemoteBundle(
        attempt_id=attempt_id,
        local_attempt_dir=local_attempt,
        remote_attempt_dir=remote_attempt,
        remote_source_dir=remote_source,
        remote_runtime_dir=remote_runtime,
        remote_output_alias=remote_results,
        local_output_dir=local_output,
        envelope=envelope,
        envelope_sha256=envelope_sha256,
        runtime_identity_sha256=runtime_identity,
        source_transfer=TransferPlan(source_root, remote_source),
        runtime_transfers=tuple(runtime_transfers),
        input_transfers=tuple(input_transfers),
        runtime_images=tuple(sorted(images.values(), key=lambda image: image.sha256)),
        runtime_weights=tuple(weights),
        weight_layout=tuple(weight_entries),
    )
