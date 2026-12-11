"""Model-owned BindCraft2 preview and job-owned compilation handoff.

The pinned image resolves presets; this service never implements native settings.
No GPU execution, queue ownership, or scientific result publication lives here.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from paths import get_allowed_roots, get_container_dir, get_results_dir, resolve_allowed_path
from services.bindcraft2_native import PIN, _canonical
from services.bindcraft2_typed import normalize_new_campaign_request, validate_request
from typing import Any, Mapping
import re

SCRIPT = Path(__file__).resolve().parents[3] / 'scripts/compile_bindcraft2_campaign.py'
COMPILE_TIMEOUT_SECONDS = 120


def _source_path(value: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError('BC2 source path must be a nonempty governed path')
    if Path(value).is_absolute():
        candidate = Path(value).resolve(strict=True)
        if not any(candidate.is_relative_to(root.resolve()) for root in get_allowed_roots().values()):
            raise ValueError('BC2 source path is outside governed roots')
    else:
        candidate = resolve_allowed_path(value)
    if not candidate.is_file() or candidate.suffix.lower() not in {'.pdb', '.cif', '.fasta', '.fa'}:
        raise ValueError('BC2 source must be an existing PDB, CIF or FASTA file')
    return candidate


def _sources(request: dict) -> list[tuple[str, int | None, Path]]:
    result = []
    for index, row in enumerate(request.get('targets', [])):
        result.append(('target', index, _source_path(row['target_path'])))
    if request.get('binder_scaffold'):
        path = _source_path(request['binder_scaffold'])
        if path.suffix.lower() not in {'.pdb', '.cif'}:
            raise ValueError('BC2 binder scaffold must be a structure')
        result.append(('scaffold', None, path))
    return result


def _identity(sources: list[tuple[str, int | None, Path]]) -> list[dict]:
    return [{'role': role, 'index': index, 'path': str(path),
             'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
            for role, index, path in sources]


def _native_compile(request: dict, destination: Path, *, resume: bool = False, image: Path | None = None,
                    script: Path = SCRIPT) -> dict:
    if image is None:
        from services.remote_execution.images import resolve_image
        image = resolve_image('bindcraft2.sif', get_container_dir())
    if not image.is_file():
        raise ValueError('Pinned BC2 image is unavailable')
    if not destination.is_absolute():
        raise ValueError('BC2 compilation destination must be absolute')
    # Explicit binds allow arbitrary governed input roots and the job's output root.
    # Bind an existing managed root, not a nonexistent preview/source child.
    binds = {str(script.parents[1]), str(get_results_dir().resolve())}
    for root in get_allowed_roots().values():
        root = root.resolve()
        if root.exists() and any(Path(row['target_path']).is_relative_to(root)
                                 for row in request.get('targets', [])):
            binds.add(str(root))
    if request.get('binder_scaffold'):
        scaffold = Path(request['binder_scaffold'])
        for root in get_allowed_roots().values():
            if root.exists() and scaffold.is_relative_to(root.resolve()):
                binds.add(str(root))
    command = ['apptainer', 'exec', '--no-home', '--env', 'JAX_PLATFORMS=cpu']
    for root in sorted(binds):
        command.extend(['--bind', f'{root}:{root}'])
    command.extend([str(image), 'python3', str(script), str(destination)])
    if resume:
        command.append('--resume')
    try:
        completed = subprocess.run(command, input=json.dumps(request, allow_nan=False), text=True,
                                   capture_output=True, timeout=COMPILE_TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError(f'BC2 native compilation timed out after {COMPILE_TIMEOUT_SECONDS} seconds') from None
    if completed.returncode:
        raise ValueError('Pinned BC2 compilation failed: ' + completed.stderr[-2000:])
    compiled = json.loads(completed.stdout)
    if compiled.get('upstream_commit') != PIN:
        raise ValueError('BC2 compilation source pin mismatch')
    return compiled


def _materialized(request: dict, sources: list[tuple[str, int | None, Path]],
                  destination: Path, *, copy: bool) -> dict:
    mapped = json.loads(json.dumps(request))
    for role, index, path in sources:
        staged = destination / 'sources' / (f'target_{index}{path.suffix.lower()}' if role == 'target' else f'binder_scaffold{path.suffix.lower()}')
        if copy:
            staged.parent.mkdir(parents=True, exist_ok=True)
            if staged.exists():
                if staged.read_bytes() != path.read_bytes():
                    raise ValueError('Existing BC2 source snapshot differs')
            else:
                partial = staged.with_name(staged.name + '.partial')
                shutil.copyfile(path, partial)
                partial.replace(staged)
        if role == 'target':
            mapped['targets'][index]['target_path'] = str(staged)
        else:
            mapped['binder_scaffold'] = str(staged)
    return mapped


def _compile(settings: dict, destination: Path, *, copy: bool,
             compiler: Callable[[dict, Path], dict],
             _resolved: tuple[list[tuple[str, int | None, Path]], list[dict]] | None = None) -> dict:
    if _resolved is None:
        validate_request(settings)
        sources = _sources(settings)
        before = _identity(sources)
    else:
        sources, before = _resolved
    destination = destination.resolve()
    native_request = _materialized(settings, sources, destination, copy=copy)
    if copy:
        for role, index, source in sources:
            staged = Path(native_request['targets'][index]['target_path'] if role == 'target'
                          else native_request['binder_scaffold'])
            original = next(row for row in before if row['role'] == role and row['index'] == index)
            if hashlib.sha256(staged.read_bytes()).hexdigest() != original['sha256']:
                raise ValueError('BC2 materialized source differs from previewed source')
    compiled = compiler(native_request, destination / 'campaign')
    if _identity(sources) != before:
        raise ValueError('BC2 source changed during compilation')
    if compiled.get('requested_settings') != native_request:
        raise ValueError('BC2 native compilation did not retain the materialized request')
    # Preserve the saved operator request separately from CLI-materialized paths.
    compiled['requested_settings'] = settings
    request_sha256 = hashlib.sha256(_canonical(settings)).hexdigest()
    compiled['request_sha256'] = request_sha256
    if compiled.get('effective_sha256') != hashlib.sha256(_canonical(compiled['effective_settings'])).hexdigest():
        raise ValueError('BC2 native compilation digest mismatch')
    return {'compiled': compiled, 'sources': before,
            'requested_settings': settings, 'effective_settings': compiled['effective_settings'],
            'effective_sha256': compiled['effective_sha256'],
            'request_sha256': request_sha256,
            'sweep_budget': compiled['sweep_budget']}


def preview_campaign(settings: dict, *, compiler: Callable[[dict, Path], dict] = _native_compile) -> dict:
    """Native CPU preview against a deterministic logical root; no directory created."""
    settings = normalize_new_campaign_request(settings)
    sources = _sources(settings)
    before = _identity(sources)
    token = hashlib.sha256(_canonical({'request': settings, 'sources': before})).hexdigest()
    destination = get_results_dir().resolve() / '.bc2-preview' / token
    result = _compile(settings, destination, copy=False, compiler=compiler, _resolved=(sources, before))
    result.pop('compiled')
    result['preview_digest'] = hashlib.sha256(_canonical(result)).hexdigest()
    result['note'] = 'Job-owned materialization recompiles with its actual paths; read back that effective digest.'
    return result


def materialize_campaign(settings: dict, output_dir: Path, *, preview_digest: str,
                         compiler: Callable[[dict, Path], dict] = _native_compile) -> dict:
    """Copy governed sources, compile pinned native settings, persist receipt for Nextflow."""
    settings = normalize_new_campaign_request(settings)
    if preview_campaign(settings, compiler=compiler)['preview_digest'] != preview_digest:
        raise ValueError('BC2 preview is stale or source bytes changed')
    destination = Path(output_dir).resolve() / 'bindcraft2'
    if not destination.is_relative_to(get_results_dir().resolve()):
        raise ValueError('BC2 campaign must be inside the managed job output root')
    result = _compile(settings, destination, copy=True, compiler=compiler)
    compiled = result['compiled']
    receipt_path = destination / 'compilation.json'
    data = _canonical(compiled) + b'\n'
    if receipt_path.exists() and receipt_path.read_bytes() != data:
        raise ValueError('Existing BC2 compilation differs')
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    if not receipt_path.exists():
        partial = receipt_path.with_suffix('.json.partial')
        partial.write_bytes(data)
        partial.replace(receipt_path)
    return {'bc2_compilation': str(receipt_path), 'bc2_campaign_dir': str(destination),
            'bindcraft2_settings': settings, 'bc2_effective_sha256': result['effective_sha256'],
            'bc2_effective_settings': result['effective_settings'],
            'bc2_source_identities': result['sources'], 'bc2_request_sha256': result['request_sha256'],
            'bc2_sweep_budget': result['sweep_budget']}


def materialize_native_action(source_output_dir: Path, output_dir: Path, *, operation: str,
                              options: dict | None = None, source_job_id: str | None = None,
                              compiler: Callable = _native_compile,
                              source_campaign_immutable: bool = False) -> dict:
    """Snapshot native state into an existing owner-allocated child Job.

    The Jobs owner resolves source_job_id and its output directory. No arbitrary
    source directory is accepted from a scientific request. Re-entry after restart
    reads the durable child receipt and never overwrites progressed native state.
    """
    from services.bindcraft2_runtime import validate_action_options
    options = validate_action_options(operation, {} if options is None else options)
    source = Path(source_output_dir).resolve() / 'bindcraft2'
    destination = Path(output_dir).resolve() / 'bindcraft2'
    root = get_results_dir().resolve()
    if not source.is_relative_to(root) or not destination.is_relative_to(root):
        raise ValueError('BC2 lifecycle outputs must be inside managed results')
    if source == destination or destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError('BC2 child action must not modify the source campaign')
    action = {'operation': operation, 'options': options, 'source_job_id': source_job_id}
    receipt_path = destination / 'compilation.json'
    if receipt_path.exists():
        compiled = json.loads(receipt_path.read_text())
        if compiled.get('native_action') != action:
            raise ValueError('Existing BC2 child operation differs')
        read_campaign_receipt(output_dir)
    else:
        original = json.loads((source / 'compilation.json').read_text())
        read_campaign_receipt(source_output_dir)
        from services.bindcraft2_runtime import materialize_action_tree
        materialize_action_tree(source, destination, action,
                                campaign_immutable=source_campaign_immutable)
        mapped = json.loads(json.dumps(original['requested_settings']))
        native_source_root = Path(original['native_request']['project_folder']).parent
        for index, row in enumerate(original['native_request'].get('targets', [])):
            relative = Path(row['target_path']).relative_to(native_source_root)
            mapped['targets'][index]['target_path'] = str(destination / relative)
        if original['native_request'].get('binder_scaffold'):
            relative = Path(original['native_request']['binder_scaffold']).relative_to(native_source_root)
            mapped['binder_scaffold'] = str(destination / relative)
        result = _compile(mapped, destination, copy=True,
                          compiler=lambda request, campaign: compiler(request, campaign, resume=operation == 'resume'))
        compiled = result['compiled']
        compiled['requested_settings'] = original['requested_settings']
        compiled['request_sha256'] = original['request_sha256']
        compiled['native_action'] = action
        compiled['source_compilation_sha256'] = hashlib.sha256((source / 'compilation.json').read_bytes()).hexdigest()
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        partial = receipt_path.with_suffix('.json.partial')
        partial.write_bytes(_canonical(compiled) + b'\n')
        partial.replace(receipt_path)
    return {'bc2_compilation': str(receipt_path), 'bc2_campaign_dir': str(destination),
            'bindcraft2_settings': compiled['requested_settings'],
            'bc2_effective_settings': compiled['effective_settings'],
            'bc2_effective_sha256': compiled['effective_sha256'],
            'bc2_request_sha256': compiled['request_sha256'], 'bc2_sweep_budget': compiled['sweep_budget']}


def read_campaign_receipt(output_dir: Path) -> dict:
    """Exact job-owned settings and digest readback, without reparsing result scores."""
    from paths import resolve_runtime_data_path
    from services.storage_paths import same_storage_path
    path = resolve_runtime_data_path(output_dir) / 'bindcraft2' / 'compilation.json'
    if not path.is_relative_to(get_results_dir().resolve()):
        raise ValueError('BC2 output is outside managed results')
    compiled = json.loads(path.read_text())
    if compiled.get('upstream_commit') != PIN or compiled.get('effective_sha256') != hashlib.sha256(_canonical(compiled['effective_settings'])).hexdigest():
        raise ValueError('BC2 persisted effective settings digest differs')
    expected_campaign = path.parent / 'campaign'
    proj_folder = compiled['native_request'].get('project_folder')
    orig_folder = compiled.get('placement', {}).get('original_project_folder')
    if (not (proj_folder and same_storage_path(proj_folder, expected_campaign))
            and not (orig_folder and same_storage_path(orig_folder, expected_campaign))):
        raise ValueError('BC2 receipt is not bound to this output')
    return {'upstream_commit': PIN, 'requested_settings': compiled['requested_settings'],
            'effective_settings': compiled['effective_settings'], 'effective_sha256': compiled['effective_sha256'],
            'request_sha256': compiled['request_sha256'], 'sweep_budget': compiled['sweep_budget'],
            **({'placement': compiled['placement']} if 'placement' in compiled else {}),
            **({'native_action': compiled['native_action']} if 'native_action' in compiled else {})}


def _bc2_prepared_action_output(params: Mapping[str, Any], mode: str) -> tuple[str, Path]:
    """Reopen a controller-allocated native snapshot, never a client output path.

    The existing compilation receipt owns the prepared bytes. No pending Job,
    process-local token, or separate request store is needed for review/restart.
    """
    from services.bindcraft2_launch import read_campaign_receipt

    root = get_results_dir().resolve()
    path = Path(str(params.get('bc2_compilation') or ''))
    output = path.parent.parent
    job_id = output.name
    if (not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}', job_id)
            or output != root / job_id
            or path != output / 'bindcraft2' / 'compilation.json'
            or path.resolve() != path
            or params.get('bc2_campaign_dir') != str(output / 'bindcraft2')):
        raise ValueError('BC2 prepared compilation is not a controller-owned action output')
    receipt = read_campaign_receipt(output)
    if receipt.get('native_action') != {
        'operation': mode, 'options': params.get('bc2_action_options', {}),
        'source_job_id': params.get('bc2_source_job_id'),
    }:
        raise ValueError('BC2 prepared native action changed')
    expected = {'bindcraft2_settings': receipt['requested_settings'],
                'bc2_effective_settings': receipt['effective_settings'],
                'bc2_effective_sha256': receipt['effective_sha256'],
                'bc2_request_sha256': receipt['request_sha256'],
                'bc2_sweep_budget': receipt['sweep_budget']}
    if any(params.get(key) != value for key, value in expected.items()):
        raise ValueError('BC2 prepared native settings changed')
    return job_id, output
