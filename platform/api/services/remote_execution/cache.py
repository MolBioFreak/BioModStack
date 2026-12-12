"""Shared artifact cache transport for bundle launch and explicit saved-Job prewarm."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
from pathlib import Path, PurePosixPath
import tempfile
import time
from types import SimpleNamespace
import uuid

from paths import get_code_root, get_data_root
from .bundle import (CacheTransferArtifact, cache_transfer_artifacts, uncached_runtime_transfers, current_source_identity,
                     compile_remote_dependencies, _runtime_assets, _records_for_source, _published_runtime_records,
                     _staged_source_archive, _is_runtime_image, verify_selected_runtime_hashes, verify_selected_preparation_inputs)
import base64
from . import transport as _transport
from .transport import RemoteHelperError, run_remote, rsync_to_remote
from .images import image_reference
from . import hf_assets


BATCH_COUNT = 2048
BATCH_BYTES = 256 * 1024 * 1024
HF_MIN_BYTES = 8 * 1024 * 1024


def _concurrency(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


# Staging is latency-bound, not bandwidth-bound. The measured lane moved 2,048
# small files per batch at ~34 files/s because each batch waited on four
# sequential remote round trips, and a probe sweep of the shared weight tree
# needed one round trip per 2,048 objects. Independent batches and probe pages
# now run concurrently, bounded so a worker is never asked to run more helper
# processes at once than it can hash for. Every batch keeps its own operation
# id, incoming directory and lock set, so concurrency does not share state.
PROBE_CONCURRENCY = _concurrency('BMS_CACHE_PROBE_CONCURRENCY', 8)
TRANSFER_CONCURRENCY = _concurrency('BMS_CACHE_TRANSFER_CONCURRENCY', 6)
HF_TRANSFER_CONCURRENCY = _concurrency('BMS_HF_TRANSFER_CONCURRENCY', 2)
HF_TRANSIENT_RETRIES = 2
HF_TRANSIENT_RETRY_DELAY = 2.0
HF_TRANSIENT_ERROR_CODES = frozenset({
    'hf_transfer_timeout',
    'hf_transport_timeout',
    'hf_transport_failed',
    'hf_range_length_mismatch',
})
MATERIALIZE_CONCURRENCY = _concurrency('BMS_CACHE_MATERIALIZE_CONCURRENCY', 4)


def _stage_error(error: BaseException) -> BaseException:
    while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    return error


async def _bounded_group(items, worker):
    """Run independent staging units concurrently, preserving caller contracts.

    Each unit owns its own remote incoming directory and locks, so concurrency
    never shares mutable worker state. A failure cancels the siblings (the group
    does that) and the original exception type is re-raised, because callers
    distinguish a fence failure, an SSH loss, a cancellation and a corrupt
    ingest by type.
    """
    if not items:
        return []
    tasks = []
    try:
        async with asyncio.TaskGroup() as group:
            for item in items:
                tasks.append(group.create_task(worker(item)))
    except BaseException as error:
        raise _stage_error(error) from error
    return [task.result() for task in tasks]


async def _noop(*args, **kwargs):
    pass


async def _install_helper(connection, check_fence, helper_name='bms_artifact_cache.py'):
    if helper_name not in {'bms_artifact_cache.py', 'bms_managed_runtime.py'}:
        raise ValueError('Unknown managed helper')
    await check_fence()
    payloads = {helper_name: (Path(__file__).parents[2] / 'tools' / helper_name).read_bytes()}
    if helper_name == 'bms_artifact_cache.py':
        payloads['shared_runtime_images.py'] = (Path(__file__).parents[4] / 'scripts/lib/shared_runtime_images.py').read_bytes()
        # Lifecycle retention is mandatory, not an optional worker capability.
        lifecycle = Path(__file__).parents[4] / 'scripts/lib/runtime_image_lifecycle.py'
        payloads[lifecycle.name] = lifecycle.read_bytes()
        views = lifecycle.with_name('runtime_image_views.py')
        payloads[views.name] = views.read_bytes()
        payloads['bms_hf_transfer.py'] = (Path(__file__).parents[2] / 'tools/bms_hf_transfer.py').read_bytes()
    generation = hashlib.sha256(b''.join(payloads.values())).hexdigest()
    destination = f'{connection.remote_root}/runner/cache-{generation}/{helper_name}'
    # A generation is content-addressed, but the remote directory is not a
    # trust boundary: check all installed bytes on every call, then transfer
    # only missing/mismatched modules. This avoids repeated stdin uploads and
    # atomic replaces of an already warm helper without trusting a local flag.
    digests = {name: hashlib.sha256(payload).hexdigest() for name, payload in payloads.items()}
    probe = """import hashlib,os,pathlib,stat,sys
root=pathlib.Path(sys.argv[1]);names=sys.argv[2:];valid=[]
q=pathlib.Path('/')
for part in root.parts[1:]:
 q=q/part
 if q.is_symlink(): raise RuntimeError('unsafe helper path')
for pair in names:
 name,expected=pair.split(':',1)
 try:
  fd=os.open(root/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
  try:
   if not stat.S_ISREG(os.fstat(fd).st_mode): continue
   h=hashlib.sha256()
   while chunk:=os.read(fd,1048576): h.update(chunk)
   if h.hexdigest()==expected: valid.append(name)
  finally: os.close(fd)
 except (OSError,ValueError): pass
print(' '.join(valid))
"""
    await check_fence()
    result = await run_remote(connection, ['python3', '-c', probe, str(Path(destination).parent),
                                           *[f'{name}:{digest}' for name, digest in digests.items()]])
    await check_fence()
    output = result.stdout.decode() if isinstance(result.stdout, bytes) else result.stdout
    valid = set(output.strip().split())
    if not valid <= payloads.keys():
        raise ValueError('Unexpected helper probe response')

    script = """import hashlib,os,pathlib,sys,tempfile
p=pathlib.Path(sys.argv[1]);expected=sys.argv[2];data=sys.stdin.buffer.read()
if hashlib.sha256(data).hexdigest()!=expected: raise RuntimeError('helper identity mismatch')
q=pathlib.Path('/')
for part in p.parent.parts[1:]:
 q=q/part
 if q.is_symlink(): raise RuntimeError('unsafe helper path')
 q.mkdir(mode=0o700,exist_ok=True)
fd,t=tempfile.mkstemp(prefix='.cache-helper-',dir=p.parent)
try:
 with os.fdopen(fd,'wb') as f: f.write(data);f.flush();os.fsync(f.fileno())
 os.chmod(t,0o500);os.replace(t,p)
finally:
 if os.path.exists(t): os.unlink(t)
"""
    for name, payload in payloads.items():
        if name in valid:
            continue
        await check_fence()
        path = str(Path(destination).with_name(name))
        await run_remote(connection, ['python3', '-c', script, path,
                                     hashlib.sha256(payload).hexdigest()], input_bytes=payload)
        await check_fence()
    return destination


async def _cache_artifacts(*, connection, artifacts, operation_id, progress, check_fence,
                           materialize=False, links=(), runtime_root=None, track_artifacts=False, helper=None):
    # Caller owns operation identity and destination authority; never use public paths.
    uuid.UUID(operation_id)
    artifacts = tuple(artifacts)
    unique = {}
    for entry in artifacts:
        previous = unique.setdefault((entry.role == 'image', entry.sha256), entry)
        if previous.size_bytes != entry.size_bytes:
            raise ValueError('Conflicting cache object sizes')
    tool = helper or await _install_helper(connection, check_fence)
    root = f'{connection.remote_root}/cache/artifacts/v1'
    async def call(request):
        await check_fence()
        result = await run_remote(connection, ['python3', tool, '--root', root],
                                  input_bytes=json.dumps(request).encode(), timeout=3600)
        await check_fence()
        return json.loads(result.stdout)
    states = {}
    activity = [dict(name=e.remote_destination.removeprefix(connection.remote_root.rstrip("/") + "/"),
                     sha256=e.sha256, size_bytes=e.size_bytes, state="pending") for e in artifacts]
    summary = dict(total_count=len(activity), total_bytes=sum(e.size_bytes for e in artifacts),
                   verified_count=0, verified_bytes=0)
    async def report(phase, artifact, message, *, delta=(), reset=False):
        event = dict(phase=phase, artifact=artifact, message=message)
        if track_artifacts:
            event['artifact_summary'] = dict(summary)
            if reset:
                event['artifact_progress'] = [dict(row) for row in activity]
            else:
                event['artifact_delta'] = [(index, dict(activity[index])) for index in delta]
        await progress(event)
    # Each call owns a roster: packed/remainder/source calls replace, never append.
    if track_artifacts:
        await report('checking', None, 'Checking selected artifact declarations', reset=True)
    def identity(entry):
        return {'sha256': entry.sha256, 'size_bytes': entry.size_bytes,
                **({'kind': 'runtime_image'} if entry.role == 'image' else {})}
    def key(entry):
        return (entry.role == 'image', entry.sha256)
    objects = tuple(unique.values())
    probe_pages = [objects[offset:offset + BATCH_COUNT]
                   for offset in range(0, len(objects), BATCH_COUNT)]
    if probe_pages:
        await report('checking', None,
                     f'Verifying {len(objects)} cached artifact identities across {len(probe_pages)} page(s)')
    probe_limit = asyncio.Semaphore(PROBE_CONCURRENCY)

    async def probe_page(page):
        async with probe_limit:
            return await call({'action': 'probe',
                               'artifacts': [identity(entry) for entry in page]})

    for response in await _bounded_group(probe_pages, probe_page):
        states.update({(row.get('kind') == 'runtime_image', row['sha256']): row['state']
                       for row in response['artifacts']})
    # HF is a byte source, not a second registry. Verified worker hits remain
    # offline; selected bulk misses alone consult controller-owned cloud config.
    # Keep small support files batched rather than doing thousands of HTTP calls.
    bulk = {key(e) for e in objects if states[key(e)] != 'cache_hit'
            and e.role in hf_assets.DELIVERY_ROLES and e.size_bytes >= HF_MIN_BYTES}
    hf_enabled = bool(bulk) and hf_assets.configuration() is not None
    indices = {}
    for index, entry in enumerate(artifacts):
        indices.setdefault(key(entry), []).append(index)
    async def batch_progress(batch, state):
        changed = []
        for entry in batch:
            for index in indices[key(entry)]:
                previous = activity[index]['state']
                if previous == state:
                    continue
                if previous == 'verified':
                    summary['verified_count'] -= 1
                    summary['verified_bytes'] -= activity[index]['size_bytes']
                if state == 'verified':
                    summary['verified_count'] += 1
                    summary['verified_bytes'] += activity[index]['size_bytes']
                activity[index]['state'] = state
                changed.append(index)
        await report('verifying' if state == 'verified' else state,
                     activity[indices[key(batch[0])][0]]['name'] if len(batch) == 1 else None,
                     'Transferring artifact batch' if state == 'transferring'
                     else 'Verifying and publishing artifact batch', delta=changed)

    async def transfer(batch, *, direct=False, use_hf=False):
        batch_id = uuid.uuid4().hex
        owner = {'operation_id': operation_id, 'batch_id': batch_id}
        incoming = f'{root}/incoming/{operation_id}/{batch_id}'
        await call({'action': 'prepare_incoming', **owner})
        await batch_progress(batch, 'transferring')
        if direct:
            # Images and oversized single objects never acquire task-local copies.
            entry = batch[0]
            source = incoming + '/' + entry.sha256
            await check_fence()
            if use_hf:
                name = activity[indices[key(entry)][0]]['name']
                acquired = {}
                busy_deadline = time.monotonic() + max(0.0, float(os.getenv('BMS_HF_BUSY_WAIT_SECONDS', '300')))
                busy_wait = 1.0
                transient_retries = 0
                cached_by_peer = False
                for _renewal in range(4):
                    while True:
                        await check_fence()
                        await report('transferring', name, 'Preparing private Hugging Face asset delivery')
                        sources = await hf_assets.prepare_sources([entry], check_fence=check_fence)
                        await report('transferring', name, 'Downloading artifact from Hugging Face')
                        try:
                            acquired = await call({'action': 'acquire_hf', 'artifact': identity(entry),
                                                   **owner, 'source': sources[key(entry)]})
                            break
                        except RemoteHelperError as exc:
                            if exc.code == 'hf_acquisition_busy':
                                if time.monotonic() >= busy_deadline:
                                    raise
                                await report('transferring', name, 'Waiting for concurrent Hugging Face download')
                                await asyncio.sleep(min(busy_wait, max(0.1, busy_deadline - time.monotonic())))
                                busy_wait = min(10.0, busy_wait * 1.5)
                            elif exc.code in HF_TRANSIENT_ERROR_CODES and transient_retries < HF_TRANSIENT_RETRIES:
                                transient_retries += 1
                                await report('transferring', name, 'Resuming interrupted Hugging Face download')
                                delay = HF_TRANSIENT_RETRY_DELAY * (2 ** (transient_retries - 1))
                                if delay > 0:
                                    await asyncio.sleep(delay)
                            else:
                                raise
                            await check_fence()
                            probed = await call({'action': 'probe', 'artifacts': [identity(entry)]})
                            rows = probed.get('artifacts') or []
                            if rows and rows[0].get('state') == 'cache_hit':
                                cached_by_peer = True
                                break
                    if cached_by_peer:
                        break
                    # A finite fresh-link retry is not a route fallback. Neither
                    # expiry nor cancellation publishes an unverified partial.
                    if acquired.get('state') != 'source_expired':
                        break
                if cached_by_peer:
                    await call({'action': 'remove_incoming', **owner})
                    states[key(entry)] = 'cache_hit'
                    if track_artifacts:
                        await batch_progress(batch, 'verified')
                    return
                if (acquired.get('state') != 'downloaded'
                        or acquired.get('sha256') != entry.sha256
                        or acquired.get('size_bytes') != entry.size_bytes):
                    raise ValueError('Hugging Face artifact acquisition did not verify')
            else:
                await rsync_to_remote(connection, entry.source, source, delete=False)
            await check_fence()
            await batch_progress(batch, 'verifying')
            await call({'action': 'ingest', 'artifact': identity(entry), 'source': source})
        else:
            with tempfile.TemporaryDirectory(prefix='bms-cache-batch-') as temporary:
                staging = Path(temporary)
                await check_fence()
                def stage_files():
                    for entry in batch:
                        info = entry.source.lstat()
                        if not stat.S_ISREG(info.st_mode) or info.st_size != entry.size_bytes:
                            raise ValueError('Cache source size or type changed')
                        destination = staging / entry.sha256
                        try:
                            os.link(entry.source, destination, follow_symlinks=False)
                        except OSError:
                            shutil.copyfile(entry.source, destination, follow_symlinks=False)
                        if destination.is_symlink() or not destination.is_file():
                            raise ValueError('Cache source is not a regular file')

                staging_task = asyncio.create_task(asyncio.to_thread(stage_files))
                try:
                    await asyncio.shield(staging_task)
                except asyncio.CancelledError:
                    # A thread cannot be cancelled: retain ownership until it
                    # stops writing, even if cancellation is requested again.
                    while not staging_task.done():
                        try:
                            await asyncio.shield(staging_task)
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            break
                    if not staging_task.cancelled():
                        staging_task.exception()
                    raise
                await check_fence()
                await rsync_to_remote(connection, staging, incoming + '/', delete=False)
                await check_fence()
            await batch_progress(batch, 'verifying')
            await call({'action': 'ingest_many', 'artifacts': [identity(e) for e in batch], **owner})
        # Never clean uncertain ingest/SSH/cancellation state; retry probes the CAS.
        await call({'action': 'remove_incoming', **owner})
        for entry in batch:
            states[key(entry)] = 'cache_hit'
        if track_artifacts:
            await batch_progress(batch, 'verified')

    batch, size = [], 0
    staged_plans: list[tuple[list, bool, bool]] = []
    for entry in objects:
        if states[key(entry)] == 'cache_hit':
            continue
        use_hf = hf_enabled and key(entry) in bulk
        # Acquisition objects retain their single-link identity while another
        # controller may verify the selected layout. Relay them directly, not
        # through temporary hardlinks (or duplicate staging copies).
        acquisition_object = (entry.source.name == 'runtime.sif'
                              and entry.source.parent.parent.name == 'sha256')
        direct = use_hf or entry.role == 'image' or acquisition_object or entry.size_bytes > BATCH_BYTES
        if batch and (direct or len(batch) >= BATCH_COUNT or size + entry.size_bytes > BATCH_BYTES):
            staged_plans.append((batch, False, False))
            batch, size = [], 0
        if direct:
            staged_plans.append(([entry], True, use_hf))
        else:
            batch.append(entry)
            size += entry.size_bytes
    if batch:
        staged_plans.append((batch, False, False))
    hits = [entry for entry in objects if states[key(entry)] == 'cache_hit']
    if hits and track_artifacts:
        await batch_progress(hits, 'verified')
    if staged_plans:
        await report('transferring', None,
                     f'Transferring {len(staged_plans)} artifact batch(es), {TRANSFER_CONCURRENCY} at a time')
    transfer_limit = asyncio.Semaphore(TRANSFER_CONCURRENCY)
    hf_transfer_limit = asyncio.Semaphore(max(1, min(TRANSFER_CONCURRENCY, HF_TRANSFER_CONCURRENCY)))

    async def run_plan(plan):
        batch, direct, use_hf = plan
        if use_hf:
            async with hf_transfer_limit:
                async with transfer_limit:
                    await transfer(batch, direct=direct, use_hf=use_hf)
        else:
            async with transfer_limit:
                await transfer(batch, direct=direct, use_hf=use_hf)

    # A fence failure or cancelled staging must not leave sibling batches
    # running: the group cancels them, and each batch owns its own incoming
    # directory so a partial one is never mistaken for evidence.
    await _bounded_group(staged_plans, run_plan)
    receipts = []
    for index, entry in enumerate(artifacts):
        name = activity[index]['name']
        receipts.append({'name': name, 'sha256': entry.sha256, 'size_bytes': entry.size_bytes})

    if track_artifacts:
        await report('verifying', None, 'Artifact cache identities verified', reset=True)
    if materialize:
        materialize_batches = [artifacts[offset:offset + 128] for offset in range(0, len(artifacts), 128)]
        if materialize_batches:
            await progress({'phase': 'verifying', 'artifact': None,
                            'message': f'Materializing {len(artifacts)} verified artifact(s) in {len(materialize_batches)} batch(es)'})
        materialize_limit = asyncio.Semaphore(MATERIALIZE_CONCURRENCY)

        async def materialize_batch(batch):
            async with materialize_limit:
                await call({'action': 'materialize_many', 'destination_root': connection.remote_root,
                            'entries': [{'artifact': identity(entry),
                                         'destination': entry.remote_destination, 'mode': entry.mode,
                                         'aliases': list(entry.aliases), 'runtime_root': runtime_root} for entry in batch]})

        await _bounded_group(materialize_batches, materialize_batch)
        link_batches = [links[offset:offset + 128] for offset in range(0, len(links), 128)]

        async def materialize_link_batch(batch):
            async with materialize_limit:
                await call({'action': 'materialize_links', 'destination_root': runtime_root,
                            'entries': list(batch)})

        await _bounded_group(link_batches, materialize_link_batch)
        source_entries = [entry for entry in artifacts if entry.role == 'source']

        async def extract_source_entry(entry):
            async with materialize_limit:
                await call({'action': 'extract_source',
                            'artifact': {'sha256': entry.sha256, 'size_bytes': entry.size_bytes},
                            'destination': str(Path(entry.remote_destination).parent),
                            'immutable': not bool(entry.mode & 0o222)})

        await _bounded_group(source_entries, extract_source_entry)
    await check_fence()
    return receipts


def _weights_archive_artifact(artifacts=None):
    """The declared packed shared weight tree, or None when none is configured.

    It is published out of band, so there is no local source to publish from: an
    absent object fails visibly instead of being uploaded from the controller.
    """
    identity = hf_assets.weights_archive()
    if identity is None:
        return None
    digest, size = identity
    if artifacts is not None:
        # Advisory packing catalog only: it can avoid an irrelevant/oversized
        # archive, never authenticate bytes or refuse a launch. Absent or stale
        # catalogs preserve the existing configured archive route.
        catalog = get_data_root() / 'remote-execution' / 'hf-archives' / digest / 'index.json'
        try:
            index = json.loads(catalog.read_bytes())
            if (isinstance(index, dict)
                    and index.get('archive') == {'sha256': digest, 'size_bytes': size}
                    and isinstance(index.get('digest_sizes'), dict)):
                sizes = index['digest_sizes']
                matched = {e.sha256: e.size_bytes for e in artifacts
                           if sizes.get(e.sha256) == e.size_bytes}
                if not matched or (len(matched) <= BATCH_COUNT and sum(matched.values()) < size):
                    return None  # The ordinary selected-object route is smaller.
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return SimpleNamespace(source=Path('/nonexistent-bms-weight-archive'), role='weights',
                           sha256=digest, size_bytes=size)


async def _install_weight_archive(*, connection, helper, layout, operation_id, progress, check_fence, artifacts=None):
    """Obtain the shared weight tree as one object, then unpack it on the worker.

    Returns the digests the archive delivered into the worker content store, or
    None when no packed archive is declared. Those files never travel through
    the controller: the worker verifies every member against the bundle's own
    authenticated weight layout, and only then publishes the shared view.
    """
    archive = _weights_archive_artifact(artifacts)
    if archive is None or hf_assets.configuration() is None or archive.size_bytes < hf_assets.MIN_BYTES:
        return None
    detail = {'sha256': archive.sha256, 'size_bytes': archive.size_bytes}
    root = f'{connection.remote_root}/cache/artifacts/v1'

    async def call(request):
        await check_fence()
        result = await run_remote(connection, ['python3', helper, '--root', root],
                                  input_bytes=json.dumps(request).encode(), timeout=3600)
        await check_fence()
        return json.loads(result.stdout)

    def announce(message):
        return progress(dict(phase='transferring', artifact=None, message=message))

    # A finished pass is its own evidence. The worker answers from the record it
    # wrote, so a retried stage installs the shared view from the objects that
    # are already verified instead of downloading the whole archive again.
    observed = await call({'action': 'weights_archive_probe', 'archive': detail, 'layout': layout})
    if observed.get('state') == 'ready':
        await announce('Shared weight archive is already unpacked on the worker')
        return set(observed.get('matched', ()))

    batch_id = uuid.uuid4().hex
    owner = {'operation_id': operation_id, 'batch_id': batch_id}
    await call({'action': 'prepare_incoming', **owner})
    await announce('Preparing private Hugging Face weight archive delivery')
    acquired = {}
    busy_deadline = time.monotonic() + max(0.0, float(os.getenv('BMS_HF_BUSY_WAIT_SECONDS', '300')))
    busy_wait = 1.0
    transient_retries = 0
    for _renewal in range(4):
        while True:
            sources = await hf_assets.prepare_sources([archive], check_fence=check_fence)
            if (False, archive.sha256) not in sources:
                await call({'action': 'remove_incoming', **owner})
                return None
            await announce('Downloading shared weight archive from Hugging Face')
            try:
                acquired = await call({'action': 'acquire_hf', 'artifact': detail, **owner,
                                       'source': sources[(False, archive.sha256)]})
                break
            except RemoteHelperError as exc:
                if exc.code == 'hf_acquisition_busy':
                    if time.monotonic() >= busy_deadline:
                        raise
                    await announce('Waiting for concurrent shared weight archive download')
                    await asyncio.sleep(min(busy_wait, max(0.1, busy_deadline - time.monotonic())))
                    busy_wait = min(10.0, busy_wait * 1.5)
                elif exc.code in HF_TRANSIENT_ERROR_CODES and transient_retries < HF_TRANSIENT_RETRIES:
                    transient_retries += 1
                    await announce('Resuming interrupted shared weight archive download')
                    delay = HF_TRANSIENT_RETRY_DELAY * (2 ** (transient_retries - 1))
                    if delay > 0:
                        await asyncio.sleep(delay)
                else:
                    raise
                await check_fence()
                observed = await call({'action': 'weights_archive_probe', 'archive': detail, 'layout': layout})
                if observed.get('state') == 'ready':
                    await call({'action': 'remove_incoming', **owner})
                    return set(observed.get('matched', ()))
        # Same finite fresh-link renewal as every other HF acquisition; neither
        # expiry nor cancellation publishes an unverified partial.
        if acquired.get('state') != 'source_expired':
            break
    if (acquired.get('state') != 'downloaded' or acquired.get('sha256') != archive.sha256
            or acquired.get('size_bytes') != archive.size_bytes):
        raise ValueError('Hugging Face weight archive acquisition did not verify')
    await announce('Unpacking shared model weights from the archive')
    unpacked = await call({'action': 'unpack_weights_archive', 'archive': detail,
                          'layout': layout, **owner})
    if unpacked.get('state') != 'ready' or unpacked.get('archive') != detail:
        raise ValueError('Shared weight archive was not unpacked completely')
    await call({'action': 'remove_incoming', **owner})
    return set(unpacked.get('matched', ()))


async def stage_cached_bundle(*, connection, bundle, progress=_noop, check_fence=_noop):
    """Stage shared source/runtime bodies and private generated runtime metadata.

    Do NOT run the old full source/runtime/support rsync after this call. Preserve
    executor-owned scientific input transfer, attempt symlinks and final verify.
    """
    # Claim one fresh generation before any upload/materialization. A failed or
    # replayed stage must use a new attempt, never merge into an existing tree.
    attempt_id = str(uuid.UUID(bundle.attempt_id))
    generation = f'{connection.remote_root.rstrip("/")}/attempts/{attempt_id}/materialized'
    if (bundle.attempt_id != attempt_id
            or bundle.remote_source_dir != generation + '/source'
            or bundle.remote_runtime_dir != generation + '/runtime'):
        raise ValueError('Cache materialization paths must belong to this attempt')
    uncached = uncached_runtime_transfers(bundle)
    uncached_parents = sorted({
        str(PurePosixPath(transfer.remote_destination).parent)
        for transfer in uncached
    })
    script = """import pathlib,sys
p=pathlib.Path(sys.argv[1])
if not p.is_absolute() or '..' in p.parts: raise RuntimeError('unsafe generation path')
q=pathlib.Path('/')
for part in p.parent.parts[1:]:
 q=q/part
 if q.is_symlink(): raise RuntimeError('unsafe generation path')
 q.mkdir(mode=0o700,exist_ok=True)
p.mkdir(mode=0o700,exist_ok=False)
(p/'source').mkdir(mode=0o700)
runtime_dir=p/'runtime'
runtime_dir.mkdir(mode=0o700)
for extra in sys.argv[2:]:
 target=pathlib.Path(extra)
 if not target.is_absolute() or '..' in target.parts or not target.is_relative_to(runtime_dir):
  raise RuntimeError('unsafe runtime directory')
 target.mkdir(mode=0o700,parents=True,exist_ok=True)
"""
    inline_uncached = []
    rsync_uncached = list(uncached)
    if (
        uncached
        and connection is not None
        and getattr(connection, 'provision_operation_id', None) is None
        and run_remote is _transport.run_remote
        and rsync_to_remote is _transport.rsync_to_remote
    ):
        cand_inline = []
        cand_bytes = 0
        cand_rest = []
        for transfer in uncached:
            try:
                st = os.lstat(transfer.source)
            except OSError:
                cand_rest.append(transfer)
                continue
            if stat.S_ISREG(st.st_mode) and st.st_size <= 512 * 1024 and cand_bytes + st.st_size <= 1024 * 1024:
                cand_inline.append((transfer, st.st_mode & 0o777))
                cand_bytes += st.st_size
            else:
                cand_rest.append(transfer)
        if cand_inline:
            inline_uncached = cand_inline
            rsync_uncached = cand_rest
    inline_payload = None
    if inline_uncached:
        script += "\nimport base64,json,os\nfor item in json.loads(sys.stdin.buffer.read()):\n dst=pathlib.Path(item['destination'])\n if not dst.is_absolute() or '..' in dst.parts or not dst.is_relative_to(runtime_dir):\n  raise RuntimeError('unsafe uncached destination')\n dst.parent.mkdir(mode=0o700,parents=True,exist_ok=True)\n data=base64.b64decode(item['data'])\n tmp=dst.with_name(dst.name+'.tmp.'+str(os.getpid()))\n fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)\n try:\n  view=memoryview(data)\n  while view:\n   n=os.write(fd,view)\n   view=view[n:]\n  os.fchmod(fd,int(item['mode']))\n finally:\n  os.close(fd)\n os.replace(tmp,dst)\n"
        inline_payload = json.dumps([
            {
                'destination': tr.remote_destination,
                'mode': mode,
                'data': base64.b64encode(tr.source.read_bytes()).decode('ascii'),
            }
            for tr, mode in inline_uncached
        ]).encode('utf-8')
    await check_fence()
    if inline_payload is not None:
        await run_remote(connection, ['python3', '-c', script, generation, *uncached_parents], input_bytes=inline_payload)
    else:
        await run_remote(connection, ['python3', '-c', script, generation, *uncached_parents])
    links = [{'artifact': {'sha256': record.sha256, 'size_bytes': record.size_bytes},
              'destination': bundle.remote_runtime_dir.rstrip('/') + '/' + record.relative_path.removeprefix('runtime/'),
              'target': record.link_target}
             for record in bundle.envelope.files
             if record.role == 'runtime' and record.link_target is not None
             and record.relative_path.startswith('runtime/')]
    helper = await _install_helper(connection, check_fence)
    transferable = cache_transfer_artifacts(bundle)
    receipts = []
    for transfer in rsync_uncached:
        await check_fence()
        await rsync_to_remote(connection, transfer.source, transfer.remote_destination)
        await check_fence()
    if bundle.weight_layout:
        # The layout travels by reference to the runtime listing this bundle
        # already carries and the envelope already authenticates; its production
        # row count exceeds the helper's declared request budget. The private
        # document was transferred above; let the helper re-verify its
        # digest, schema and placement before it is used.
        listing_destination = bundle.remote_runtime_dir.rstrip('/') + '/.bms-runtime-images.json'
        listing = next((row for row in bundle.envelope.files
                        if row.relative_path == 'runtime/.bms-runtime-images.json'), None)
        if listing is None:
            raise ValueError('Weight layout listing is unavailable for this bundle')
        layout = {'path': listing_destination, 'sha256': listing.sha256}
        async def weights(action):
            await check_fence()
            result = await run_remote(connection, ['python3', helper, '--root',
                connection.remote_root + '/cache/artifacts/v1'],
                input_bytes=json.dumps(dict(action=action, layout=layout)).encode(), timeout=3600)
            await check_fence()
            response = json.loads(result.stdout)
            if response.get('root') != bundle.envelope.environment['BMS_WEIGHTS']:
                raise ValueError('Shared weight placement identity mismatch')
            return response
        await progress(dict(phase='checking', artifact=None, message='Resolving installed model weights'))
        observed = await weights('weights_probe')
        if observed['state'] == 'missing':
            # The packed shared tree is one object the worker unpacks itself;
            # only the rows it does not carry keep the per-file relay path.
            delivered = await _install_weight_archive(connection=connection, helper=helper,
                layout=layout, operation_id=bundle.attempt_id, progress=progress, check_fence=check_fence,
                artifacts=bundle.runtime_weights)
            pending = [entry for entry in bundle.runtime_weights
                       if delivered is None or entry.sha256 not in delivered]
            if pending:
                receipts += await _cache_artifacts(connection=connection, artifacts=pending,
                    operation_id=bundle.attempt_id, progress=progress, check_fence=check_fence, helper=helper)
            if (await weights('weights_install'))['state'] != 'ready':
                raise ValueError('Shared model weights were not installed')
            receipts += [dict(name=entry.remote_destination.removeprefix(connection.remote_root + '/'),
                              sha256=entry.sha256, size_bytes=entry.size_bytes)
                         for entry in bundle.runtime_weights
                         if delivered is not None and entry.sha256 in delivered]
        elif observed['state'] != 'ready':
            raise ValueError('Shared model weights are damaged')
        else:
            receipts += [dict(name=e.remote_destination.removeprefix(connection.remote_root + '/'),
                              sha256=e.sha256, size_bytes=e.size_bytes) for e in bundle.runtime_weights]
    receipts += await _cache_artifacts(connection=connection, artifacts=transferable,
                                      operation_id=bundle.attempt_id, progress=progress,
                                      check_fence=check_fence, materialize=True, helper=helper,
                                      links=links, runtime_root=bundle.remote_runtime_dir)
    return receipts


def _prewarm_plan(job, command, source_revision, source_tree, directory, *, native_invocation):
    repo = get_code_root().resolve()
    if current_source_identity(repo) != (source_revision, source_tree):
        raise ValueError('Prewarm source identity does not match current committed source')
    identity = native_invocation.source_identity
    if identity is None or (identity.revision, identity.tree) != (source_revision, source_tree):
        raise ValueError('Prewarm source identity does not match current committed source')
    if tuple(command) != native_invocation.command:
        raise ValueError('Prewarm command does not match selected native invocation')
    # Download consumes the selected dependency closure, not launch completeness.
    effective = json.loads(native_invocation.native_parameters_json)
    entries = []
    publication = hf_assets.publication_index() or {}
    resolved = {}
    assets = [(path, 'runtime/' + relative) for path, relative in
              _runtime_assets(str(job.model_id), str(job.mode), effective,
                              native_invocation=native_invocation, publication=publication, resolved=resolved)
              if relative != 'support-python']
    if not any(prefix.startswith('runtime/weights/') for _, prefix in assets):
        entries.append(_workflow_source_archive(directory, (source_revision, source_tree)))
    for path, prefix in assets:
        if prefix.startswith('runtime/') and _is_runtime_image(path, prefix):
            path = path.resolve()
        for record in _declared_runtime_records(path, prefix, publication, resolved=resolved,
                                                model_id=native_invocation.model_id):
            suffix = record.relative_path[len(prefix):].lstrip('/')
            local = resolved.get(('runtime-source', record.relative_path)) or (path / suffix if suffix else path)
            if record.link_target is None and local.is_symlink():
                local = local.resolve(strict=True)
            entries.append(CacheTransferArtifact(local, record.relative_path, record.sha256,
                                                  record.size_bytes, record.mode,
                                                  'image' if _is_runtime_image(local, record.relative_path) else 'runtime',
                                                  link_target=record.link_target))
    verify_selected_preparation_inputs(native_invocation.execution_plan)
    verify_selected_runtime_hashes(native_invocation.execution_plan,
        {entry.remote_destination.removeprefix('runtime/'): entry.sha256 for entry in entries})
    return entries


_CF_CUDA_PRELOAD_IMAGE = 'colabfold_cuda.sif'
_CF_CUDA_IMAGE_MODELS = frozenset({'protenix', 'boltz2', 'opendde', 'esmfold2', 'rfd4_proteina'})
_CF_CUDA_LAYOUT_GROUPS: dict[str, tuple[str, ...]] = {
    'protenix_cf_cuda': ('colabfold_cuda/af3am-protenix2', 'protenix/common/components.cif'),
    'opendde_cf_cuda': ('colabfold_cuda/af3am-opendde_v2', 'opendde/common/components.cif'),
    'boltz2_cf_cuda': ('colabfold_cuda/af3am-boltz2', 'protenix/common/components.cif'),
    'esmfold2_fast_cf_cuda': ('colabfold_cuda/af3am-esmfold2_1_fast', 'colabfold_cuda/af3am-esmc', 'protenix/common/components.cif'),
    'esmfold2_full_cf_cuda': ('colabfold_cuda/af3am-esmfold2_1', 'colabfold_cuda/af3am-esmc', 'protenix/common/components.cif'),
    'rfd4_proteina_cf_cuda': ('colabfold_cuda/model-rfd4p-int8',),
    'bioemu2_cf_cuda': ('colabfold_cuda/af3am-bioemu2',),
}
# Reference legacy weight drop rules + default reference weight roots per scoped model key:
# (legacy_image, exact_drop, prefix_drop_with_keeps, default_reference_weights)
_SCOPED_REFERENCE_WEIGHT_RULES: dict[
    str, tuple[str, tuple[str, ...], tuple[tuple[str, frozenset[str]], ...], tuple[str, ...]]
] = {
    'protenix': ('protenix.sif', ('protenix',), (('protenix/', frozenset({'protenix/common/components.cif'})),), ('protenix',)),
    'opendde': ('opendde.sif', ('opendde',), (('opendde/', frozenset({'opendde/common/components.cif'})),), ('opendde',)),
    'boltz2': ('boltz2.sif', ('boltz',), (('boltz/', frozenset()),), ('boltz',)),
    'esmfold2': ('esmfold2.sif', ('esmfold2',), (('esmfold2/', frozenset()),), ('esmfold2',)),
    'rfd4_proteina': ('rfd4_proteina.sif', ('rfd4-proteina',), (('rfd4-proteina/', frozenset()),), ('rfd4-proteina',)),
    'bioemu2': ('bioemu2.sif', ('bioemu2',), (('bioemu2/', frozenset()),), ('bioemu2',)),
}


def _ref_matches_model_reference_weights(rel_path: str, model_key: str) -> bool:
    rule = _SCOPED_REFERENCE_WEIGHT_RULES.get(model_key)
    if rule is None:
        return False
    _, exact_drop, prefix_drop, _ = rule
    if rel_path in exact_drop:
        return True
    for prefix, keep_set in prefix_drop:
        if rel_path.startswith(prefix) and rel_path not in keep_set:
            return True
    return False


def resolve_stage_decision_asset_refs(stage_decisions, *, base_refs=()):
    """Derive exact compact/reference RuntimeDependencyRefs from finalized R1.04 stage_decisions.

    Pure metadata projection (R1.05): never inspects controller filesystem markers or
    recursively walks asset bodies. Resolves every stage independently (including common
    assets and independently required postprocessors), preserves mixed native/reference
    stages and non-scoped base_refs, and deduplicates by asset identity (kind, relative_path)
    only after per-stage resolution.
    """
    from collections.abc import Mapping
    from model_registry import RuntimeDependencyRef
    from services.colabfold_cuda_policy import (
        COLABFOLD_CUDA_SIF_NAME,
        MODEL_REFERENCE_IMAGES,
        WEIGHT_BUNDLE_RELPATHS,
    )

    base_list = list(base_refs or ())
    if not isinstance(stage_decisions, Mapping) or not stage_decisions:
        return tuple({(r.kind, r.relative_path): r for r in base_list}.values())

    per_stage_refs: list[RuntimeDependencyRef] = []
    models_with_cf: set[str] = set()
    models_with_pytorch: set[str] = set()
    has_fold_cp = any(r.kind == 'image' and r.relative_path == 'fold-cp.sif' for r in base_list)

    for stage_id, dec in stage_decisions.items():
        if not isinstance(dec, Mapping):
            continue
        model_key = str(dec.get('model_key') or '').strip().lower()
        backend = str(dec.get('backend') or 'pytorch').strip().lower()
        image_role = str(dec.get('image_role') or '').strip()
        if image_role == 'fold-cp.sif':
            has_fold_cp = True

        stage_resolved: list[RuntimeDependencyRef] = []
        if backend == 'colabfold_cuda':
            if model_key:
                models_with_cf.add(model_key)
            stage_resolved.append(
                RuntimeDependencyRef(kind='image', relative_path=image_role or COLABFOLD_CUDA_SIF_NAME)
            )
            for wk in dec.get('weight_keys') or ():
                rel = WEIGHT_BUNDLE_RELPATHS.get(str(wk))
                if not rel:
                    raise ValueError(f'Unknown colabfold_cuda weight key in stage {stage_id}: {wk!r}')
                stage_resolved.append(RuntimeDependencyRef(kind='weights', relative_path=rel))
            for common_rel in dec.get('common_asset_roles') or ():
                c_rel = str(common_rel).strip()
                if c_rel:
                    stage_resolved.append(RuntimeDependencyRef(kind='weights', relative_path=c_rel))
        else:
            if model_key:
                models_with_pytorch.add(model_key)
            ref_img = image_role or MODEL_REFERENCE_IMAGES.get(model_key, '')
            if ref_img:
                stage_resolved.append(RuntimeDependencyRef(kind='image', relative_path=ref_img))
            # Preserve any base reference weights for this model; if caller supplied no base_refs
            # covering this model, emit its canonical reference weight root.
            base_model_weights = [
                r for r in base_list
                if r.kind == 'weights' and _ref_matches_model_reference_weights(r.relative_path, model_key)
            ]
            if base_model_weights:
                stage_resolved.extend(base_model_weights)
            else:
                rule = _SCOPED_REFERENCE_WEIGHT_RULES.get(model_key)
                if rule is not None:
                    for w_rel in rule[3]:
                        stage_resolved.append(RuntimeDependencyRef(kind='weights', relative_path=w_rel))

        for pp in dec.get('postprocessor_roles') or ():
            pp_rel = str(pp).strip()
            if pp_rel:
                stage_resolved.append(RuntimeDependencyRef(kind='image', relative_path=pp_rel))

        per_stage_refs.extend(stage_resolved)

    # Only drop legacy reference image/weights from base_refs when EVERY stage for that model
    # selected colabfold_cuda (preserving mixed native/reference stages and fold-cp.sif weights).
    models_all_cf = models_with_cf - models_with_pytorch
    drop_images = {
        _SCOPED_REFERENCE_WEIGHT_RULES[m][0]
        for m in models_all_cf
        if m in _SCOPED_REFERENCE_WEIGHT_RULES
    }

    def _keep_base(ref) -> bool:
        if ref.kind == 'image' and ref.relative_path in drop_images:
            return False
        if ref.kind == 'weights':
            for m in models_all_cf:
                if m == 'boltz2' and has_fold_cp:
                    continue
                if _ref_matches_model_reference_weights(ref.relative_path, m):
                    return False
        return True

    combined = [r for r in base_list if _keep_base(r)] + per_stage_refs
    # Deduplicate by existing asset identity ONLY after all stages have been resolved.
    return tuple({(r.kind, r.relative_path): r for r in combined}.values())


def _cf_generic_asset_available(
    kind: str,
    relative_path: str,
    *,
    publication,
    container_root: Path | None,
    weights_root: Path | None,
) -> bool:
    """Check generic-warming asset availability without recursive disk walks (no rglob).

    Prefers NAMED_INDEX_SCHEMA publication metadata (zero local disk I/O), falling back
    only to shallow O(1) presence checks on managed local roots.
    """
    prefix = ('containers/' if kind == 'image' else 'weights/') + relative_path
    if publication:
        if hf_assets.published_asset_rows(prefix, index=publication) is not None:
            return True
    if kind == 'image':
        if container_root is None:
            return False
        try:
            sif_path, _ = image_reference(relative_path, container_root)
        except Exception:
            return False
        return sif_path.is_file()
    if weights_root is None:
        return False
    target = weights_root / relative_path
    if target.is_file():
        return True
    if not target.is_dir():
        return False
    from services.colabfold_cuda_policy import WEIGHT_BUNDLE_RELPATHS, WEIGHT_MARKERS
    cf_root = weights_root / 'colabfold_cuda'
    for wk, rel in WEIGHT_BUNDLE_RELPATHS.items():
        if rel == relative_path:
            markers = WEIGHT_MARKERS.get(wk, ())
            if any((cf_root / m).is_file() for m in markers):
                return True
            break
    # Shallow non-recursive entry check (never rglob('*')).
    try:
        with os.scandir(target) as it:
            return any(True for _ in it)
    except OSError:
        return False


def _apply_generic_warming_colabfold_cuda_refs(selection, refs, *, publication=None):
    """Generic target warming (model/image/workflow_pack only; separate from job decisions).

    Uses NAMED_INDEX_SCHEMA publication metadata first (supporting controller-minimal
    hosts) and shallow non-recursive local checks otherwise; never touches job decisions.
    """
    if os.environ.get('BMS_COLABFOLD_CUDA_DISABLE', '').strip().lower() in {'1', 'true', 'yes', 'on'}:
        return tuple(refs)
    from model_registry import RuntimeDependencyRef
    from paths import get_container_dir, get_weights_root

    pub = hf_assets.publication_index() or {} if publication is None else publication
    try:
        container_root = get_container_dir().resolve()
    except Exception:
        container_root = None
    try:
        weights_root = get_weights_root().resolve()
    except Exception:
        weights_root = None

    if not _cf_generic_asset_available(
        'image', _CF_CUDA_PRELOAD_IMAGE,
        publication=pub, container_root=container_root, weights_root=weights_root,
    ):
        return tuple(refs)

    ref_list = list(refs)
    if selection.kind == 'image':
        if getattr(selection, 'model_id', None) in _CF_CUDA_IMAGE_MODELS:
            return (RuntimeDependencyRef(kind='image', relative_path=_CF_CUDA_PRELOAD_IMAGE),)
        return tuple(ref_list)

    def _weights_available(rel_paths) -> bool:
        return all(
            _cf_generic_asset_available(
                'weights', rel, publication=pub, container_root=container_root, weights_root=weights_root,
            )
            for rel in rel_paths
        )

    present_images = {r.relative_path for r in ref_list if r.kind == 'image'}
    has_fold_cp = 'fold-cp.sif' in present_images

    replace_images: set[str] = set()
    drop_weight_exact: set[str] = set()
    drop_weight_prefixes: list[tuple[str, set[str]]] = []
    add_refs: list[RuntimeDependencyRef] = []

    def _enable(legacy_img: str, cf_weights: list[str], *, exact_drop=(), prefix_drop=()):
        replace_images.add(legacy_img)
        drop_weight_exact.update(exact_drop)
        drop_weight_prefixes.extend(prefix_drop)
        add_refs.append(RuntimeDependencyRef(kind='image', relative_path=_CF_CUDA_PRELOAD_IMAGE))
        for w in cf_weights:
            add_refs.append(RuntimeDependencyRef(kind='weights', relative_path=w))

    if 'protenix.sif' in present_images and _weights_available(
        ('colabfold_cuda/af3am-protenix2', 'protenix/common/components.cif')
    ):
        _enable(
            'protenix.sif',
            ['colabfold_cuda/af3am-protenix2', 'protenix/common/components.cif'],
            exact_drop=('protenix',),
            prefix_drop=(('protenix/', {'protenix/common/components.cif'}),),
        )

    if 'opendde.sif' in present_images and _weights_available(
        ('colabfold_cuda/af3am-opendde_v2', 'opendde/common/components.cif')
    ):
        _enable(
            'opendde.sif',
            ['colabfold_cuda/af3am-opendde_v2', 'opendde/common/components.cif'],
            exact_drop=('opendde',),
            prefix_drop=(('opendde/', {'opendde/common/components.cif'}),),
        )

    if 'boltz2.sif' in present_images and _weights_available(
        ('colabfold_cuda/af3am-boltz2', 'protenix/common/components.cif')
    ):
        _enable(
            'boltz2.sif',
            ['colabfold_cuda/af3am-boltz2', 'protenix/common/components.cif'],
            exact_drop=() if has_fold_cp else ('boltz',),
            prefix_drop=() if has_fold_cp else (('boltz/', set()),),
        )

    if 'esmfold2.sif' in present_images and _weights_available(
        ('colabfold_cuda/af3am-esmc', 'protenix/common/components.cif')
    ):
        ef2_bundles = [
            rel for rel in ('colabfold_cuda/af3am-esmfold2_1_fast', 'colabfold_cuda/af3am-esmfold2_1')
            if _weights_available((rel,))
        ]
        if ef2_bundles:
            _enable(
                'esmfold2.sif',
                [*ef2_bundles, 'colabfold_cuda/af3am-esmc', 'protenix/common/components.cif'],
                exact_drop=('esmfold2',),
                prefix_drop=(('esmfold2/', set()),),
            )

    if 'rfd4_proteina.sif' in present_images and _weights_available(
        ('colabfold_cuda/model-rfd4p-int8',)
    ):
        _enable(
            'rfd4_proteina.sif',
            ['colabfold_cuda/model-rfd4p-int8'],
            exact_drop=('rfd4-proteina',),
            prefix_drop=(('rfd4-proteina/', set()),),
        )

    if 'bioemu2.sif' in present_images and _weights_available(
        ('colabfold_cuda/af3am-bioemu2',)
    ):
        _enable(
            'bioemu2.sif',
            ['colabfold_cuda/af3am-bioemu2'],
            exact_drop=('bioemu2',),
            prefix_drop=(('bioemu2/', set()),),
        )

    if not replace_images:
        return tuple(ref_list)

    def _keep(ref) -> bool:
        if ref.kind == 'image' and ref.relative_path in replace_images:
            return False
        if ref.kind == 'weights':
            if ref.relative_path in drop_weight_exact:
                return False
            for prefix, keep_set in drop_weight_prefixes:
                if ref.relative_path.startswith(prefix) and ref.relative_path not in keep_set:
                    return False
        return True

    merged = [r for r in ref_list if _keep(r)] + add_refs
    return tuple({(r.kind, r.relative_path): r for r in merged}.values())


def _apply_colabfold_cuda_preload_overrides(selection, refs, *, stage_decisions=None, publication=None):
    """Resolve compact colabfold_cuda asset refs without job-specific controller-marker overrides.

    - Finalized R1.04 stage_decisions: resolves per-stage compact/reference refs directly
      (zero controller filesystem inspection; controller caches supply bytes only).
    - Workflow/job selections without stage_decisions: returns refs untouched (never lets
      controller markers substitute a job's backend).
    - Generic warming (model/image/workflow_pack): delegated to its separate warming path.
    """
    if stage_decisions is not None:
        return resolve_stage_decision_asset_refs(stage_decisions, base_refs=refs)
    if getattr(selection, 'kind', None) == 'workflow':
        return tuple(refs)
    return _apply_generic_warming_colabfold_cuda_refs(selection, refs, publication=publication)


def _independent_dependencies(selection):
    from model_registry import (model_runtime_dependencies, model_image_dependencies,
                                workflow_pack_dependencies)
    if selection.kind == 'workflow_pack':
        refs = workflow_pack_dependencies(selection.workflow_id, selection.component_ids)
    else:
        refs = (model_image_dependencies(selection.model_id) if selection.kind == 'image'
                else model_runtime_dependencies(selection.model_id))
    publication = hf_assets.publication_index() or {}
    return _apply_colabfold_cuda_preload_overrides(selection, refs, publication=publication)


def workflow_pack_weight_layouts(selection, entries):
    """Project consumer subsets from already inventoried bytes; never rescan.

    Returns group name -> tuple[CacheTransferArtifact, ...]. Destinations retain
    weights/ prefixes; the shared weight-layout owner removes that prefix and
    canonicalizes/deduplicates layout identities as it does for normal launch.
    """
    from model_registry import workflow_pack_weight_groups
    groups = dict(workflow_pack_weight_groups(selection.workflow_id))
    selected = {ref.relative_path for ref in _independent_dependencies(selection) if ref.kind == "weights"}
    def _covered(member: str) -> bool:
        return any(member == root or member.startswith(root + '/') for root in selected)
    for cf_name, cf_members in _CF_CUDA_LAYOUT_GROUPS.items():
        if all(_covered(m) for m in cf_members):
            groups[cf_name] = cf_members
    if selection.component_ids is not None:
        # Never publish a partial combined layout as a complete consumer layout.
        groups = {name: members for name, members in groups.items() if all(_covered(m) for m in members)}
    else:
        # Drop legacy groups whose weights were replaced by colabfold_cuda bundles on this host.
        groups = {name: members for name, members in groups.items()
                  if not name.endswith('_cf_cuda') and not any(m.startswith('colabfold_cuda/') for m in selected)
                  or all(_covered(m) for m in members)}
    return {name: tuple(entry for entry in entries if any(
        entry.remote_destination == 'weights/' + member or
        entry.remote_destination.startswith('weights/' + member + '/')
        for member in members)) for name, members in groups.items()}


def _declared_runtime_records(path, prefix, publication, *, resolved=None, model_id=None):
    from .bundle import _runtime_records
    return _runtime_records(path, prefix, publication=publication, resolved=resolved, model_id=model_id)


def independent_plan(selection, *, dependencies=None, publication=None):
    """Resolve only reviewed registry dependencies; no Job or biological inputs."""
    from paths import get_container_dir, get_weights_root, get_data_root
    entries = []
    resolved = {}
    refs = _independent_dependencies(selection) if dependencies is None else dependencies
    from model_registry import workflow_pack_weight_owners
    weight_owners = (workflow_pack_weight_owners(selection.workflow_id)
                     if selection.kind == 'workflow_pack' else None)
    publication = hf_assets.publication_index() or {} if publication is None else publication
    for ref in {(r.kind, r.relative_path): r for r in refs}.values():
        model_id = (weight_owners.get(ref.relative_path) if weight_owners is not None
                    else getattr(selection, 'model_id', None))
        if selection.kind == 'image' and ref.kind != 'image':
            continue
        root = {'image': get_container_dir, 'weights': get_weights_root,
                'runtime_data': get_data_root}[ref.kind]().resolve()
        # Preserve installation selection authority before resolving legacy aliases.
        source_owned = False
        if ref.kind == 'weights':
            from paths import resolve_weight_dependency
            path = resolve_weight_dependency(ref.relative_path, root)
        elif (ref.kind == 'runtime_data'
              and ref.relative_path == 'md-preparation/env-v2-explicit.txt'
              and not (root / ref.relative_path).exists()):
            source_root = Path(__file__).resolve().parents[4]
            candidate = source_root / 'containers' / 'md-preparation' / 'env-v2-explicit.txt'
            if candidate.is_file() and candidate.resolve().is_relative_to(source_root.resolve()):
                path = candidate.resolve()
                source_owned = True
            else:
                path = root / ref.relative_path
        else:
            path = (image_reference(ref.relative_path, root)[0].resolve() if ref.kind == 'image'
                    else root / ref.relative_path)
        from .bundle import _selected_weight_members
        selected = (_selected_weight_members(path, model_id, resolved=resolved) if ref.kind == 'weights' and path.exists() else None)
        if ((path.is_symlink() and selected is None)
                or (ref.kind != 'image' and not source_owned and not path.resolve().is_relative_to(root))):
            raise ValueError('Independent runtime asset is not a contained regular asset')
        prefix = {'image': 'containers/', 'weights': 'weights/',
                  'runtime_data': 'data/'}[ref.kind] + ref.relative_path
        for record in _declared_runtime_records(path, prefix, publication, resolved=resolved, model_id=model_id):
            suffix = record.relative_path[len(prefix):].lstrip('/')
            local = resolved.get(('runtime-source', record.relative_path)) or (path / suffix if suffix else path)
            if record.link_target is None and local.is_symlink():
                local = local.resolve(strict=True)
            entries.append(CacheTransferArtifact(local,
                record.relative_path, record.sha256, record.size_bytes, record.mode,
                'image' if ref.kind == 'image' else 'runtime', link_target=record.link_target))
    return entries


def validate_workflow_provision_authority(params):
    """Runtime acquisition is server-owned; typed biological references are not.

    The scientific compiler still owns unknown/model-specific scientific keys.
    Inspect key names, not path-looking values or input-reference sha256 fields.
    """
    from .images import IMAGE_SELECTORS
    forbidden = {flag for flag, _ in IMAGE_SELECTORS.values()} | {
        'command', 'argv', 'shell', 'environment', 'container', 'container_path',
        'container_dir', 'image_path', 'image_digest', 'image_sha256', 'runtime_sif',
        'runtime_image_store', 'runtime_assets', 'runtime_lock', 'runtime_root',
        'weights_path', 'weights_dir', 'weights_root', 'checkpoint_path', 'repo_path',
        'code_root', 'data_root', 'work_dir', 'out_dir', 'out', 'output_dir',
        'cm_api_runtime_dir', 'msa_cache_dir', 'acquisition_url', 'acquisition_command',
    }
    suffixes = ('_container_path', '_runtime_sif', '_repo_path', '_checkpoint_path',
                '_weights_path', '_weights_dir', '_runtime_lock', '_runtime_root',
                '_image_digest', '_image_sha256', '_acquisition_url')
    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in forbidden or str(key).endswith(suffixes):
                    raise ValueError('Workflow provisioning runtime acquisition is server-owned')
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(params)


def workflow_plan(selection, *, compiled_plan=None, publication=None):
    """Bind an authorized shared plan; inspect runtime leaves, never inputs."""
    from services.nextflow import compile_workflow_provision_request
    from schemas import JobCreate

    if compiled_plan is None:
        if not isinstance(selection.workflow_request, JobCreate):
            raise ValueError('Native workflow requires fresh authenticated compilation')
        validate_workflow_provision_authority(selection.workflow_request.params)
        invocation = compile_workflow_provision_request(selection.workflow_request)
        plan = invocation.execution_plan
    else:
        plan = compiled_plan
    source = current_source_identity()
    identity = plan.source_identity if plan is not None else None
    if identity is None or (identity.revision, identity.tree) != source:
        raise ValueError('Workflow provision source identity changed')
    if plan is None or not plan.dependency_closure_complete:
        raise ValueError('Workflow dependency closure is unresolved')
    entries = []
    publication = hf_assets.publication_index() or {} if publication is None else publication
    resolved = {}

    for path, prefix in _runtime_assets(plan.model_id, plan.mode,
            json.loads(plan.native_parameters_json), include_support=False, selected_plan=plan,
            publication=publication, resolved=resolved):
        for record in _declared_runtime_records(path, prefix, publication, resolved=resolved, model_id=plan.model_id):
            suffix = record.relative_path[len(prefix):].lstrip('/')
            local = resolved.get(('runtime-source', record.relative_path)) or (path / suffix if suffix else path)
            if record.link_target is None and local.is_symlink():
                local = local.resolve(strict=True)
            entries.append(CacheTransferArtifact(local, record.relative_path, record.sha256,
                record.size_bytes, record.mode, 'image' if _is_runtime_image(local, record.relative_path) else 'runtime',
                link_target=record.link_target))
    verify_selected_runtime_hashes(plan, {entry.remote_destination: entry.sha256 for entry in entries})
    verify_selected_preparation_inputs(plan)
    return entries, plan


def independent_preview(selection, target, *, compiled_plan=None):
    from .contracts import ProvisionPreview, CachedArtifactReceipt
    from .bundle import RemoteBundleError
    plan = compiled_plan
    invocation = None
    dependencies, blockers = [], []
    refs = None
    publication = hf_assets.publication_index() or {}
    if selection.kind == 'workflow':
        if plan is None:
            from schemas import JobCreate
            from services.nextflow import compile_workflow_provision_request
            if not isinstance(selection.workflow_request, JobCreate):
                raise ValueError('Native workflow requires fresh authenticated compilation')
            validate_workflow_provision_authority(selection.workflow_request.params)
            invocation = compile_workflow_provision_request(selection.workflow_request)
            plan = invocation.execution_plan
        prefixes = {'image': 'containers', 'weights': 'weights', 'database': 'data',
                    'reference_database': 'data', 'runtime_data': 'data'}
        dependencies = [dict(name=(prefixes[d.kind] + '/' + d.relative_path
                                  if d.kind in prefixes and d.relative_path else d.logical_id), kind=d.kind)
                        for d in plan.dependencies]
    else:
        try:
            refs = _independent_dependencies(selection)
            dependencies = [dict(name={'image': 'containers/', 'weights': 'weights/',
                                      'runtime_data': 'data/'}[r.kind] + r.relative_path,
                                 kind=r.kind) for r in refs]
        except ValueError:
            blockers = ['binding_unavailable: Use the typed workflow form to prepare its selected dependencies; '
                        'this independent selection has no reviewed binding.']
    entries = []
    if not blockers:
        try:
            if selection.kind == 'workflow':
                entries, plan = workflow_plan(selection, compiled_plan=plan, publication=publication)
            else:
                entries = independent_plan(selection, dependencies=refs, publication=publication)
        except (RemoteBundleError, ValueError, OSError) as exc:
            # Project only known preparation failures, never raw exception paths,
            # biological inputs or arbitrary compiler diagnostics. Other failures
            # retain the existing error route and cannot grant start authority.
            message = str(exc)
            if isinstance(exc, FileNotFoundError) or message.startswith((
                    'Required package path is unavailable:', 'Required package directory is empty:',
                    'Required runtime asset is unavailable:', 'Required source dependency is unavailable:')):
                # Match only server-declared logical names; never reflect the
                # arbitrary absolute path carried by filesystem exceptions.
                unavailable = [d['name'] for d in dependencies if message.endswith('/' + d['name'].split('/', 1)[-1])]
                if plan is not None:
                    unavailable.extend(d.logical_id for d in plan.dependencies if message.endswith(': ' + d.logical_id))
                detail = (' Unavailable: ' + ', '.join(sorted(set(unavailable))) + '.') if unavailable else ''
                blockers = ['host_asset_unavailable:' + detail + ' Install the selected assets on the host using managed setup '
                            '(including any required license), then preview again. Worker/backend presence is separate.']
            elif message.startswith(('Workflow dependency closure is unresolved',
                    'Selected dependency closure is incomplete:', 'Selected runtime dependency has no managed binding:')):
                blockers = ['dependency_binding_unresolved: The selected workflow lacks complete managed dependency '
                            'bindings. Resolve its dependency metadata through managed setup, then preview again.']
            else:
                raise
    # A shared dependency may occur in many components, but one destination has
    # exactly one immutable identity. Do not hide conflicting selected assets.
    unique = {}
    for entry in entries:
        previous = unique.setdefault(entry.remote_destination, entry)
        if (previous.sha256, previous.size_bytes, previous.mode, previous.role, previous.link_target) != (
                entry.sha256, entry.size_bytes, entry.mode, entry.role, entry.link_target):
            raise ValueError('Conflicting managed dependency destinations')
    entries = list(unique.values())
    artifacts = [dict(name=e.remote_destination, sha256=e.sha256, size_bytes=e.size_bytes) for e in entries]
    source = current_source_identity()
    if any(e.link_target is not None for e in entries):
        from .managed_inventory import manifest_for
        from tools import bms_managed_runtime, bms_artifact_cache
        bms_managed_runtime.validate_manifest(manifest_for(selection, entries, source), bms_artifact_cache)
    if plan is not None and source != (plan.source_identity.revision, plan.source_identity.tree):
        raise ValueError('Workflow provision source identity changed')
    identity = dict(scope='managed_asset_activation.v1', selection=selection.model_dump(mode='json'),
        target=[target.id, target.host, target.port, target.username, target.remote_root, target.host_key_sha256],
        source=source, artifacts=artifacts, modes=[e.mode for e in entries],
        links=[e.link_target for e in entries],
        dependencies=dependencies, blockers=blockers)
    if plan is not None:
        identity['plan_sha256'] = plan.plan_sha256
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    observed = getattr(target, 'managed_inventory', None)
    inventory_state = observed.state if observed is not None else 'unobserved'
    known = {}
    if inventory_state == 'current':
        for release in observed.releases:
            for row in release.artifacts:
                key = (row.name, row.sha256, row.size_bytes)
                # Conflicting observations cannot certify readiness.
                if key in known and known[key] != row.state:
                    known[key] = 'unknown'
                else:
                    known[key] = row.state
    states = [dict(row, state=known.get((row['name'], row['sha256'], row['size_bytes']), 'unknown'))
              for row in artifacts]
    objects = {(e.role == 'image', e.sha256, e.size_bytes) for e in entries if e.link_target is None}
    # Cache.weights and managed installation hardlink the 0444 CAS body.
    # Other immutable modes have one cached copy per digest/mode, shared by
    # every destination and persistent consumer sublayout. Links are metadata.
    projections = {(e.sha256, e.size_bytes, e.mode & 0o555) for e in entries
                   if e.role != 'image' and e.link_target is None and e.mode & 0o555 != 0o444}
    missing = {(e.role == 'image', e.sha256, e.size_bytes) for e, row in zip(entries, states, strict=True)
               if row['state'] != 'verified' and e.link_target is None}
    return ProvisionPreview(selection=selection, preview_sha256=digest,
        dependencies=dependencies, blockers=blockers, estimates_complete=not blockers,
        artifacts=[CachedArtifactReceipt.model_validate(r) for r in artifacts],
        total_bytes=sum(e.size_bytes for e in entries),
        destination=dict(target_id=target.id, remote_root=target.remote_root),
        effective_params=json.loads(plan.effective_json) if plan else None,
        plan_sha256=plan.plan_sha256 if plan else None,
        asset_states=states, inventory_state=inventory_state,
        transfer_bytes=sum(size for _, _, size in missing),
        # Persistent payload estimate, not transient upload/scratch or metadata.
        storage_bytes=sum(size for _, _, size in objects) + sum(size for _, size, _ in projections)), entries


def _workflow_source_archive(directory, source_identity):
    """Use the job archive owner, without extracting or compiling a job."""
    repo = get_code_root().resolve()
    current = current_source_identity(repo)
    if source_identity is not None and tuple(source_identity) != current:
        raise ValueError('Workflow provision source identity changed')
    source = directory / 'source'
    digest = _staged_source_archive(repo, get_data_root().resolve(), current[0], source, extract=False)
    path = source / '.bms-source.tar.gz'
    info = path.stat()
    return CacheTransferArtifact(path, 'source/.bms-source.tar.gz', digest,
                                 info.st_size, stat.S_IMODE(info.st_mode), 'source')


async def _prepare_workflow_runtime(*, connection, entries, operation_id, progress,
                                    check_fence, selection, backend, source_identity):
    """Download source/assets and publish consumer layouts, never expand images.

    An archive union is only an unpacking manifest, not a published union view.
    Returned evidence is bounded preparation evidence, not scientific readiness.
    The attached backend is reported, not a download prerequisite.
    """
    from dataclasses import replace
    from tools.bms_artifact_cache import weight_layout, LAYOUT_SCHEMA, LAYOUT_DOCUMENT
    from .managed_inventory import request_document_reference, _REQUEST_DOCUMENT_WRITER

    operation_id = str(uuid.UUID(operation_id))
    await check_fence()
    helper = await _install_helper(connection, check_fence)
    root = connection.remote_root.rstrip('/') + '/cache/artifacts/v1'

    async def call(request):
        await check_fence()
        result = await run_remote(connection, ['python3', helper, '--root', root],
                                 input_bytes=json.dumps(request).encode(), timeout=3600)
        await check_fence()
        return json.loads(result.stdout)

    def layout_for(group):
        return weight_layout([dict(name=e.remote_destination.removeprefix('weights/'),
            sha256=e.sha256, size_bytes=e.size_bytes,
            mode=0o777 if e.link_target is not None else e.mode,
            **({'target': e.link_target} if e.link_target is not None else {})) for e in group])

    async def reference(digest, rows):
        runtime_root = f'{root}/incoming/{operation_id}/layouts/{digest}'
        ref, payload = request_document_reference(dict(schema=LAYOUT_SCHEMA,
            runtime_root=runtime_root, images=[], weights=rows))
        path = runtime_root + '/' + LAYOUT_DOCUMENT
        await check_fence()
        await run_remote(connection, ['python3', '-c', _REQUEST_DOCUMENT_WRITER,
            path, ref['sha256']], input_bytes=payload, timeout=3600)
        await check_fence()
        return dict(path=path, sha256=ref['sha256'])

    if getattr(selection, 'kind', None) == 'workflow_pack':
        groups = workflow_pack_weight_layouts(selection, entries)
    else:
        weight_entries = tuple(e for e in entries if e.remote_destination.startswith('weights/'))
        groups = {'selected': weight_entries}
        if getattr(selection, 'model_id', None) == 'esmfold2':
            for cf_name in ('esmfold2_fast_cf_cuda', 'esmfold2_full_cf_cuda'):
                cf_members = _CF_CUDA_LAYOUT_GROUPS[cf_name]
                subset = tuple(e for e in weight_entries if any(
                    e.remote_destination == 'weights/' + member or
                    e.remote_destination.startswith('weights/' + member + '/')
                    for member in cf_members))
                if subset and all(any(
                    e.remote_destination == 'weights/' + member or
                    e.remote_destination.startswith('weights/' + member + '/')
                    for e in subset) for member in cf_members):
                    groups[cf_name] = subset
    layouts = {}
    for group in groups.values():
        if group:
            digest, rows, _ = layout_for(group)
            layouts.setdefault(digest, rows)
    limit = asyncio.Semaphore(MATERIALIZE_CONCURRENCY)

    async def probe_layout(item):
        digest, rows = item
        async with limit:
            ref = await reference(digest, rows)
            response = await call(dict(action='weights_probe', layout=ref))
            if response.get('root') != f'{root}/weights/{digest}':
                raise ValueError('Shared weight placement identity mismatch')
            if response.get('state') not in {'missing', 'ready'}:
                raise ValueError('Shared model weights are damaged')
            return digest, ref, response['state']

    observed = await _bounded_group(list(layouts.items()), probe_layout)
    missing = [(digest, ref) for digest, ref, state in observed if state == 'missing']
    # Bind role semantics without changing reviewed entry identities or rescanning.
    weights = tuple(replace(e, role='weights') for e in entries
                    if e.remote_destination.startswith('weights/'))
    delivered = set()
    if missing and weights:
        digest, rows, _ = layout_for(weights)
        ref = await reference(digest, rows)
        delivered = await _install_weight_archive(connection=connection, helper=helper,
            layout=ref, operation_id=operation_id, progress=progress,
            check_fence=check_fence, artifacts=weights) or set()
    warm_weights = {row['sha256'] for digest, _, state in observed if state == 'ready'
                    for row in layouts[digest] if 'target' not in row}
    pending = [e for e in entries if e.link_target is None and not (
        e.remote_destination.startswith('weights/') and
        (e.sha256 in delivered or e.sha256 in warm_weights))]
    with tempfile.TemporaryDirectory(prefix='bms-workflow-prewarm-') as temporary:
        await check_fence()
        task = asyncio.create_task(asyncio.to_thread(_workflow_source_archive,
                                                     Path(temporary), source_identity))
        try:
            source = await asyncio.shield(task)
        except asyncio.CancelledError:
            # Retain the scratch tree through repeated cancellation until its
            # non-cancellable archive writer has stopped touching it.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()
            raise
        await check_fence()
        await _cache_artifacts(connection=connection, artifacts=(*pending, source),
            operation_id=operation_id, progress=progress, check_fence=check_fence,
            helper=helper, track_artifacts=True)

    async def install_layout(item):
        digest, ref = item
        async with limit:
            response = await call(dict(action='weights_install', layout=ref))
            if (response.get('state') != 'ready'
                    or response.get('root') != f'{root}/weights/{digest}'):
                raise ValueError('Shared model weights were not installed')
    await _bounded_group(missing, install_layout)
    image_evidence = 'not_requested'
    await check_fence()
    return dict(source_artifact=dict(name=source.remote_destination, sha256=source.sha256,
                                    size_bytes=source.size_bytes),
                artifacts=[dict(name=e.remote_destination, sha256=e.sha256,
                               size_bytes=e.size_bytes) for e in entries],
                preparation=dict(source='cached', weight_layouts=len(layouts),
                                 images=image_evidence, backend=backend))


async def provision_cache(*, connection, entries, operation_id, progress, check_fence,
                          selection=None, backend=None, source_identity=None):
    if (getattr(selection, 'kind', None) == 'workflow_pack'
            or any(e.remote_destination.startswith('weights/') for e in entries)):
        return await _prepare_workflow_runtime(connection=connection, entries=tuple(entries),
            operation_id=operation_id, progress=progress, check_fence=check_fence,
            selection=selection, backend=backend, source_identity=source_identity)
    # Alias identities are carried by the release manifest, not byte objects.
    # Its existing authenticated link publisher runs after verified leaves.
    entries = tuple(e for e in entries if e.link_target is None)
    receipts = await _cache_artifacts(connection=connection, artifacts=entries,
        operation_id=operation_id, progress=progress, check_fence=check_fence, track_artifacts=True)
    await check_fence()
    return receipts


async def prewarm_cache(*, connection, job, command, source_revision, source_tree,
                        operation_id, progress, check_fence, native_invocation):
    """Only source/runtime: no input admission, envelope creation or scientific run."""
    await check_fence()
    with tempfile.TemporaryDirectory(prefix='bms-prewarm-') as temporary:
        plan_task = asyncio.create_task(asyncio.to_thread(_prewarm_plan, job, command, source_revision,
                                           source_tree, Path(temporary),
                                           native_invocation=native_invocation))
        try:
            entries = await asyncio.shield(plan_task)
        except asyncio.CancelledError:
            # Retain the writer's directory through repeated cancellation.
            while not plan_task.done():
                try:
                    await asyncio.shield(plan_task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not plan_task.cancelled():
                plan_task.exception()
            raise
        if any(e.remote_destination.startswith('runtime/weights/') for e in entries):
            from dataclasses import replace
            runtime = [e for e in entries if e.role != 'source']
            prepared = await provision_cache(connection=connection,
                entries=[replace(e, remote_destination=e.remote_destination.removeprefix('runtime/'))
                         for e in runtime], operation_id=operation_id, progress=progress,
                check_fence=check_fence, source_identity=(source_revision, source_tree))
            receipts = [dict(r, name='runtime/' + r['name']) for r in prepared['artifacts']]
            receipts.append(prepared['source_artifact'])
        else:
            receipts = await _cache_artifacts(connection=connection, artifacts=entries,
                operation_id=operation_id, progress=progress, check_fence=check_fence, track_artifacts=True)
    return {'source_revision': source_revision, 'source_tree': source_tree, 'artifacts': receipts,
            'excluded': [{'name': 'runtime/support-python', 'reason': 'destination-dependent relocation at launch'}]}
