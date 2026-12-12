"""Family MSA execution inside the existing owned workflow runner."""
import asyncio
import hashlib
import json
import os
import signal
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

from bms_alignment import AlignmentRequest
from bms_alignment.native import compile_mafft, prepare_mafft_inputs


def _hydrate_blob_tree(value):
    from services.storage_blobs import hydrate_if_blob_ref, is_blob_ref

    if is_blob_ref(value):
        return _hydrate_blob_tree(hydrate_if_blob_ref(value))
    if isinstance(value, dict):
        return {k: _hydrate_blob_tree(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_hydrate_blob_tree(item) for item in value]
    return value


def _hydrate_family_msa_payload(payload: dict) -> dict:
    return {
        key: _hydrate_blob_tree(value) if key in {'roster', '_family_msa_requested'} else value
        for key, value in payload.items()
    }


def compile_command(payload: dict, executable: str, input_path: str) -> list[str]:
    hydrated = _hydrate_family_msa_payload(payload)
    request = AlignmentRequest.model_validate({key: value for key, value in hydrated.items() if key != '_family_msa_requested'})
    if request.settings.engine != 'mafft':
        raise ValueError('compile_command is MAFFT-only; use the native engine adapter')
    return compile_mafft(request, executable, input_path)


async def run_owned_job(job_id: str, payload: dict, output_dir: str, session_factory) -> None:
    """Run MAFFT in the transient unit; the unit owns and cancels its children."""
    from database import Job, JobArtifact
    from services.execution_ownership import cancellation_intent_requested, latest_execution_attempt
    from sqlalchemy import text

    async with session_factory() as session:
        job = await session.get(Job, job_id)
        if not job or job.status != 'running' or cancellation_intent_requested(job):
            return
        attempt = job.retry_count or 0
        run_identity = os.environ.get('BMS_TRANSIENT_WORKFLOW_UNIT_NAME') or job.nextflow_run_id
        nonce = os.environ.get('BMS_TRANSIENT_WORKFLOW_OWNER_NONCE', '')
        invocation = os.environ.get('INVOCATION_ID', '')
        authority = latest_execution_attempt(job.params)
        if invocation and (not authority or authority.get('unit') != run_identity
                           or authority.get('owner_nonce') != nonce
                           or authority.get('invocation_id') != invocation
                           or authority.get('state') != 'started'):
            return
        original_run_id = job.nextflow_run_id
        original_retry = job.retry_count
    # A unique directory also isolates re-entry after an interrupted attempt.
    from services.job_readback import resolve_output_dir
    resolved_output_root = (resolve_output_dir(output_dir) or Path(output_dir)).resolve()
    work = resolved_output_root / 'family_msa' / f'attempt-{attempt}-{uuid.uuid4().hex}'
    work.mkdir(parents=True)
    input_file = work / 'input.fasta'
    output = work / 'alignment.fasta'
    log = work / 'engine.log'
    receipt_path = work / 'receipt.json'
    code = None
    error = None
    argv = []
    runtime = None
    native_roster = None
    focus_report = None
    try:
        managed = payload.get('managed_operation')
        if managed:
            (work / 'operation.json').write_text(json.dumps(managed), encoding='utf8')
            argv = [sys.executable, str(Path(__file__).with_name('operation_worker.py')), str(work), job_id]
            runtime = {'kind': 'owned-python-operation'}
        else:
            payload = _hydrate_family_msa_payload(payload)
            request = AlignmentRequest.model_validate({key: payload[key] for key in ('roster', 'settings')})
            if request.settings.engine == 'mafft':
                input_file, native_roster, focus_report = prepare_mafft_inputs(request, work)
            else:
                input_file.write_text(''.join(f'>{r.row_id}\n{r.sequence}\n' for r in request.roster.rows), encoding='utf8')
            from services.family_msa.runtime import select_runtime
            image, selection = select_runtime()
            if image:
                runtime = {'kind': 'image', 'path': image, **selection}
                try:
                    digest = hashlib.sha256()
                    with open(image, 'rb') as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                            digest.update(chunk)
                    runtime['sha256'] = digest.hexdigest()
                except OSError as exc:
                    runtime['identity_error'] = str(exc)
            else:
                runtime = {'kind': 'host', 'executable': shutil.which(request.settings.engine), **selection}
            if request.settings.engine == 'mafft':
                if image:
                    argv = ['apptainer', 'exec', '--cleanenv', '--no-home', '--bind', f'{work}:{work}', image]
                argv += compile_mafft(request, 'mafft', str(input_file))
            else:
                (work / 'request.json').write_text(request.model_dump_json(), encoding='utf8')
                argv = [sys.executable, str(Path(__file__).with_name('worker.py')), str(work), image]
        with output.open('wb') as stdout, log.open('wb') as stderr:
            process = await asyncio.create_subprocess_exec(*argv, cwd=str(work), stdout=stdout, stderr=stderr,
                                                           start_new_session=True)
            try:
                code = await process.wait()
            except asyncio.CancelledError:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(process.wait(), timeout=5)
                except asyncio.TimeoutError:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await process.wait()
                raise
        if code:
            error = f'{managed["request"]["operation"] if managed else request.settings.engine} exited with status {code}'
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
        with log.open('a', encoding='utf8') as stream:
            stream.write(error + '\n')
    observations = None
    output_integrity = None
    if 'request' in locals() and request.settings.engine == 'mafft':
        from bms_alignment.observations import observe_alignment, validate_alignment_output
        observations = observe_alignment(output, native_roster or request.roster,
            allow_reverse_complement=request.settings.direction is not None)
        output_integrity = validate_alignment_output(request, observations)
    elif 'request' in locals():
        worker_receipt = work / 'worker-result.json'
        try:
            if worker_receipt.is_file():
                output_integrity = json.loads(worker_receipt.read_text()).get('output_integrity')
        except (OSError, ValueError, AttributeError):
            output_integrity = None
        if (not isinstance(output_integrity, dict)
                or output_integrity.get('status') not in {'valid', 'invalid', 'not_alignment'}
                or not isinstance(output_integrity.get('errors'), list)
                or not all(isinstance(item, str) for item in output_integrity['errors'])):
            output_integrity = {'status': 'unavailable', 'errors': ['Output check receipt is unavailable']}
    # The output check is recorded evidence for the reader. It never changes the
    # engine's own exit status or hides a result the engine produced.
    receipt_path.write_text(json.dumps({'requested': payload.get('_family_msa_requested', payload), 'argv': argv, 'returncode': code,
        'effective_settings': request.settings.model_dump(mode='json') if 'request' in locals() else payload.get('settings'), 'runtime': runtime, 'error': error,
        'observations': observations, 'output_integrity': output_integrity,
        **({'focus_mapping': focus_report} if focus_report is not None else {})}, indent=2) + '\n', encoding='utf8')
    files = [(input_file, 'input', 'text/x-fasta'),
             (log, 'engine_log', 'text/plain'), (receipt_path, 'receipt', 'application/json')]
    publication = {}
    if payload.get('managed_operation'):
        files += [(work / 'operation.json', 'operation_request', 'application/json')]
        publication_path = work / 'operation-publication.json'
        if publication_path.is_file():
            publication = json.loads(publication_path.read_text())
            files += [(publication_path, 'operation_publication', 'application/json'),
                      (work / publication['result_path'], 'operation_result', publication['media_type'])]
    elif payload.get('settings', {}).get('engine', 'mafft') == 'mafft':
        files += [(output, 'alignment', 'text/x-fasta'),
                  (Path(str(input_file) + '.tree'), 'guide_tree', 'text/plain')]
        registered = {path for path, _, _ in files}
        for path in sorted(work.iterdir()):
            if path.is_file() and path not in registered:
                role = 'row_map' if path.name == 'row-map.json' else 'native_artifact'
                media = 'application/json' if path.suffix == '.json' else 'text/plain'
                files.append((path, role, media))
    else:
        files.extend([(work / 'request.json', 'native_request', 'application/json'),
                      (output, 'engine_stdout', 'text/plain'),
                      (work / 'worker-result.json', 'native_receipt', 'application/json')])
        for path in (work / 'native').rglob('*'):
            if not path.is_file():
                continue
            name = path.name
            role = ('guide_preparation' if 'guide-preparation' in path.parts and not name.endswith(('.nwk', '.tree'))
                    else 'alignment' if name == 'alignment.fasta' or name.startswith('ensemble.') and name.endswith('.fasta')
                    else 'guide_tree' if name.endswith(('.nwk', '.tree'))
                    else 'row_map' if name == 'row-map.json'
                    else 'native_receipt' if name == 'receipt.json'
                    else 'engine_log' if name == 'engine.log' else 'native_artifact')
            media = 'text/x-fasta' if name.endswith('.fasta') else 'application/json' if name.endswith('.json') else 'text/plain'
            files.append((path, role, media))
    async with session_factory() as session:
        # Serialize the authority read and terminal write with cancellation.
        await session.execute(text('BEGIN IMMEDIATE'))
        job = await session.get(Job, job_id)
        if (not job or job.status != 'running' or cancellation_intent_requested(job)
                or job.retry_count != original_retry
                or latest_execution_attempt(job.params) != authority
                or (job.nextflow_run_id != original_run_id and
                    not (authority and original_run_id is None and job.nextflow_run_id == run_identity))):
            return
        job.status = 'failed' if error else 'completed'
        job.queue_status = job.status
        job.completed_at = datetime.utcnow()
        job.error_message = error
        job.assigned_gpu = None
        artifacts = []
        for path, role, media_type in files:
            if path.is_file():
                digest = hashlib.sha256()
                with path.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        digest.update(chunk)
                artifact = JobArtifact(id=str(uuid.uuid4()), owner_job_id=job_id, attempt=attempt,
                    logical_path=str(path.relative_to(resolved_output_root)), storage_path=str(path),
                    sha256=digest.hexdigest(), bytes=path.stat().st_size, media_type=media_type,
                    provenance={'role': role, 'run_identity': run_identity,
                                **({'retained_resource_id': publication['retained_resource_id']}
                                   if role == 'operation_result' else {})})
                artifacts.append(artifact)
                session.add(artifact)
        from services.family_msa.result_manifest import write_result_manifest
        try:
            manifest_path, manifest_data = write_result_manifest(
                work, job_id=job_id, attempt=attempt, run_identity=run_identity,
                artifacts=artifacts, status='failed' if error else 'completed')
        except Exception:
            # Publication is observational: it must not change Job outcome.
            import logging
            logging.getLogger(__name__).exception('family MSA result manifest unavailable for %s', job_id)
        else:
            session.add(JobArtifact(id=str(uuid.uuid4()), owner_job_id=job_id, attempt=attempt,
                logical_path=str(manifest_path.relative_to(resolved_output_root)),
                storage_path=str(manifest_path), sha256=hashlib.sha256(manifest_data).hexdigest(),
                bytes=len(manifest_data), media_type='application/json',
                provenance={'role': 'result_manifest', 'run_identity': run_identity}))
        await session.commit()
