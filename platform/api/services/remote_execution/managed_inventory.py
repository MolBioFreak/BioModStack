"""Managed asset releases: host-authorized identity, worker-observed bytes.

The inventory covers independently provisioned releases, not arbitrary worker
files or a certified critical/scientific runtime. GET is a read-only projection;
explicit refresh performs bounded SSH readback without requiring local weights.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Literal
import uuid

from pydantic import Field

from .contracts import (StrictModel, ProvisionSelection, CachedArtifactReceipt,
                        CriticalRuntimeSelection, CriticalRuntimeCompatibility, WorkflowRuntimeSelection)


class ManagedArtifact(CachedArtifactReceipt):
    state: Literal['verified', 'missing', 'corrupt', 'incompatible']


class ManagedImageIdentity(StrictModel):
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    size: int = Field(ge=0, strict=True)
    device: int = Field(ge=0, strict=True)
    inode: int = Field(ge=0, strict=True)
    mtime_ns: int = Field(strict=True)
    ctime_ns: int = Field(strict=True)


class ManagedImageReference(StrictModel):
    store_root: str = Field(pattern=r'^/[^\x00]*$')
    owner: str = Field(pattern=r'^managed-release:[0-9a-f]{64}$')
    lease_token: str = Field(pattern=r'^[0-9a-f]{32}$')
    identities: dict[str, ManagedImageIdentity] = Field(min_length=1)


class NativeProbeEvidence(StrictModel):
    # Retained manual/historical diagnostic contract, not a production task dependency.
    authority: Literal['scripts/check_rfantibody_runtime.py:run_preflight']
    outcome: Literal['passed', 'failed']
    gpu_id: int | None = Field(default=None, ge=0)
    gpu_uuid: str | None = None
    observed_at: datetime | None = None
    release_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    image_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    script_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    source_revision: str = Field(pattern=r'^[0-9a-f]{40}$')
    source_tree: str = Field(pattern=r'^[0-9a-f]{40}$')
    boot_id: uuid.UUID


class NativeReadiness(StrictModel):
    # No "ready" state until a native probe has a selected-image execution
    # authority. Asset provisioning and inference acceptance remain independent.
    state: Literal['blocked', 'unverified', 'stale', 'not_applicable']
    scope: Literal['native_runtime_preflight_only'] = 'native_runtime_preflight_only'
    authority: str
    missing_authorities: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    probe: NativeProbeEvidence | None = None


class ManagedRelease(StrictModel):
    selection: ProvisionSelection | CriticalRuntimeSelection | WorkflowRuntimeSelection
    critical: CriticalRuntimeCompatibility | None = None
    image_reference: ManagedImageReference | None = None
    native_readiness: NativeReadiness | None = None
    release_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    source_revision: str = Field(pattern=r'^[0-9a-f]{40}$')
    source_tree: str = Field(pattern=r'^[0-9a-f]{40}$')
    state: Literal['verified', 'missing', 'partial', 'corrupt', 'incompatible', 'unverified']
    artifacts: list[ManagedArtifact]
    bounded_readiness: Literal['verified_assets_and_critical_runtime', 'blocked', 'stale'] = 'blocked'
    readiness_scope: Literal['asset_integrity_and_critical_compatibility_only'] = 'asset_integrity_and_critical_compatibility_only'


class ManagedReleaseSummary(StrictModel):
    selection: ProvisionSelection | CriticalRuntimeSelection | WorkflowRuntimeSelection
    critical: CriticalRuntimeCompatibility | None = None
    native_readiness: NativeReadiness | None = None
    release_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    source_revision: str = Field(pattern=r'^[0-9a-f]{40}$')
    source_tree: str = Field(pattern=r'^[0-9a-f]{40}$')
    state: Literal['verified', 'missing', 'partial', 'corrupt', 'incompatible', 'unverified']
    artifact_count: int = Field(ge=0)
    bounded_readiness: Literal['verified_assets_and_critical_runtime', 'blocked', 'stale'] = 'blocked'
    readiness_scope: Literal['asset_integrity_and_critical_compatibility_only'] = 'asset_integrity_and_critical_compatibility_only'


class ManagedInventorySummary(StrictModel):
    observation_id: str
    observed_at: datetime
    boot_id: uuid.UUID
    state: Literal['current', 'stale']
    scope: Literal['managed_independent_asset_releases'] = 'managed_independent_asset_releases'
    releases: list[ManagedReleaseSummary]
    scientific_ready: Literal[False] = False
    critical_runtime_ready: bool
    blockers: list[str]


class ManagedInventoryArtifactPage(StrictModel):
    observation_id: str
    release_sha256: str
    offset: int
    limit: int
    total: int
    artifacts: list[ManagedArtifact]


class ManagedInventory(StrictModel):
    observed_at: datetime
    boot_id: uuid.UUID
    state: Literal['current', 'stale'] = 'stale'
    scope: Literal['managed_independent_asset_releases'] = 'managed_independent_asset_releases'
    releases: list[ManagedRelease]
    scientific_ready: Literal[False] = False
    critical_runtime_ready: bool = False
    blockers: list[Literal['critical_release_not_verified', 'scientific_readiness_not_checked']] = Field(
        default_factory=lambda: ['critical_release_not_verified', 'scientific_readiness_not_checked'])


def endpoint_digest(target):
    return hashlib.sha256(json.dumps((target.host, target.port, target.username,
        target.remote_root, target.host_key_sha256)).encode()).hexdigest()


def compact_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Persist full manifest bytes in content-addressed storage; keep compact ref in SQLite."""
    if not isinstance(manifest, dict):
        return manifest
    if 'artifacts' not in manifest:
        return dict(manifest)
    from . import manifest_store
    artifacts = manifest.get('artifacts') or []
    digest = release_digest(manifest)
    stored_sha, _ = manifest_store.put_json(manifest)
    compact: dict[str, Any] = {
        'schema': 'bms.compact-manifest-ref.v1',
        'selection': manifest.get('selection'),
        'source_revision': manifest.get('source_revision'),
        'source_tree': manifest.get('source_tree'),
        'release_sha256': digest,
        'manifest_sha256': stored_sha,
        'artifact_count': len(artifacts),
        'total_bytes': sum(int(r.get('size_bytes') or 0) for r in artifacts if isinstance(r, dict)),
    }
    if 'critical' in manifest:
        compact['critical'] = manifest['critical']
    return compact


def hydrate_manifest(raw: Any) -> dict[str, Any] | None:
    """Load a manifest from inline legacy JSON or content-addressed disk store."""
    if not isinstance(raw, dict):
        return None
    if 'artifacts' in raw:
        return raw
    digest = raw.get('manifest_sha256')
    if not isinstance(digest, str):
        return None
    from . import manifest_store
    loaded = manifest_store.get_json(digest)
    if not isinstance(loaded, dict) or 'artifacts' not in loaded:
        return None
    return loaded


def compact_release_capability(release: ManagedRelease | dict[str, Any]) -> dict[str, Any]:
    """Store critical_runtime capability summary without inlining multi-thousand-file rosters."""
    raw = release.model_dump(mode='json') if hasattr(release, 'model_dump') else dict(release)
    artifacts = raw.pop('artifacts', None)
    if isinstance(artifacts, list):
        from . import manifest_store
        digest, _ = manifest_store.put_json(artifacts)
        raw['artifact_count'] = len(artifacts)
        raw['artifacts_sha256'] = digest
    return raw


def _release_witness_artifacts(release_dict: dict[str, Any], raw_artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract only the handful of witness entries required by project_native_readiness."""
    selection = release_dict.get('selection') or {}
    prefixes: list[str] = ['containers/rfantibody.sif']
    if selection.get('kind') == 'model' and selection.get('model_id'):
        from model_registry import model_runtime_dependencies
        try:
            for dep in model_runtime_dependencies(selection['model_id']):
                prefix = (
                    'containers/' if dep.kind == 'image'
                    else 'data/' if dep.kind == 'runtime_data'
                    else 'weights/'
                ) + dep.relative_path
                if prefix not in prefixes:
                    prefixes.append(prefix)
        except ValueError:
            pass
    witnesses: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for prefix in prefixes:
        is_weight = prefix.startswith('weights/')
        is_rf = prefix == 'containers/rfantibody.sif'
        best = None
        for row in raw_artifacts:
            if not isinstance(row, dict):
                continue
            name = str(row.get('name') or '')
            matched = (name == prefix) or (is_weight and name.startswith(prefix + '/'))
            if not matched:
                continue
            if not is_rf and row.get('state') != 'verified':
                continue
            if best is None or (row.get('state') == 'verified' and best.get('state') != 'verified'):
                best = row
                if best.get('state') == 'verified':
                    break
        if best is not None:
            key = (best.get('name'), best.get('sha256'), best.get('size_bytes'), best.get('state'))
            if key not in seen:
                seen.add(key)
                witnesses.append(dict(best))
    return witnesses


def compact_managed_inventory_payload(manifests: list[dict[str, Any]], observation: ManagedInventory | dict[str, Any], endpoint_sha256: str) -> dict[str, Any]:
    """Build compact SQLite managed_inventory payload backed by content-addressed disk rosters."""
    from . import manifest_store
    obs_dict = observation.model_dump(mode='json') if hasattr(observation, 'model_dump') else dict(observation)
    compact_releases = []
    for rel in obs_dict.get('releases', []):
        rel_copy = dict(rel)
        raw_artifacts = rel_copy.pop('artifacts', None)
        if isinstance(raw_artifacts, list):
            artifacts_sha, _ = manifest_store.put_json(raw_artifacts)
            rel_copy['artifact_count'] = len(raw_artifacts)
            rel_copy['artifacts_sha256'] = artifacts_sha
            rel_copy['artifact_witnesses'] = _release_witness_artifacts(rel_copy, raw_artifacts)
        compact_releases.append(rel_copy)
    obs_dict['releases'] = compact_releases
    return dict(
        manifests=[compact_manifest(m) for m in manifests],
        observation=obs_dict,
        endpoint_sha256=endpoint_sha256,
    )


def saved_manifests(target):
    """Existing endpoint-bound manifests, including the attached critical release."""
    metadata = target.provider_metadata or {}
    endpoint = endpoint_digest(target)
    previous = metadata.get('managed_inventory') or {}
    raw_manifests = list(previous.get('manifests', [])) if previous.get('endpoint_sha256') == endpoint else []
    manifests = []
    for item in raw_manifests:
        hydrated = hydrate_manifest(item)
        if hydrated is not None:
            manifests.append(hydrated)
    critical_raw = metadata.get('critical_runtime_manifest')
    if critical_raw and metadata.get('critical_runtime_endpoint_sha256') == endpoint:
        critical = hydrate_manifest(critical_raw)
        if critical is not None:
            manifests = [m for m in manifests if m['selection'] != critical['selection']] + [critical]
    return manifests


# A managed release installs only image and shared-weight namespaces. Other selected
# bytes (for example runtime_data under data/) travel through the artifact cache and
# are never members of a release, so they stay out of the release manifest.
RELEASE_NAMESPACES = ('containers/', 'weights/')


def manifest_for(selection, entries, source) -> dict[str, Any]:
    # Never transfer the scientific request, sequences, paths or generated inputs.
    entries = [e for e in entries if e.remote_destination.startswith(RELEASE_NAMESPACES)]
    wire_selection = selection.model_dump(mode="json")
    if selection.kind in {"workflow", "workflow_pack"}:
        wire_selection = dict(kind="workflow", model_id=hashlib.sha256(json.dumps(
            wire_selection, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
    return dict(selection=wire_selection, source_revision=source[0], source_tree=source[1],
        artifacts=[dict(name=e.remote_destination, sha256=e.sha256, size_bytes=e.size_bytes,
                        mode=0o777 if e.link_target is not None else e.mode,
                        **({'kind': 'runtime_link', 'target': e.link_target} if e.link_target is not None else
                           {'kind': 'runtime_image'} if e.role == 'image' else {}))
                   for e in entries])


def release_digest(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


# Request documents the managed helper reads back from the worker. The helper's
# declared request budget is bounded, so a manifest whose inline form would exceed
# it is published here once and passed by reference; the helper re-verifies the
# digest, and the manifest identity checks below are unchanged.
REQUEST_DOCUMENT_DIRECTORY = 'requests'

_REQUEST_DOCUMENT_WRITER = """import hashlib,os,pathlib,sys,tempfile
p=pathlib.Path(sys.argv[1]);expected=sys.argv[2];data=sys.stdin.buffer.read()
if hashlib.sha256(data).hexdigest()!=expected: raise RuntimeError('request document identity mismatch')
q=pathlib.Path('/')
for part in p.parent.parts[1:]:
 q=q/part
 if q.is_symlink(): raise RuntimeError('unsafe request document path')
 q.mkdir(mode=0o700,exist_ok=True)
fd,t=tempfile.mkstemp(prefix='.request-document-',dir=p.parent)
try:
 with os.fdopen(fd,'wb') as f: f.write(data);f.flush();os.fsync(f.fileno())
 os.chmod(t,0o400);os.replace(t,p)
finally:
 if os.path.exists(t): os.unlink(t)
"""


def request_document_reference(document):
    """Canonical bytes and the closed by-reference form for one request document."""
    from tools.bms_managed_runtime import MAX_DOCUMENT_BYTES
    payload = json.dumps(document, sort_keys=True, separators=(',', ':')).encode()
    if len(payload) > MAX_DOCUMENT_BYTES:
        raise ValueError('Managed request document exceeds the declared document budget')
    return {'sha256': hashlib.sha256(payload).hexdigest()}, payload


async def _reference_request_documents(connection, request, check_fence):
    """Publish request documents that cannot travel inline, and pass references.

    Below the declared helper request budget the existing inline form is sent
    byte-for-byte; above it every document in the request is published once and
    referenced by path and digest, so the request no longer grows with row count.
    """
    from tools.bms_managed_runtime import MAX_REQUEST_BYTES
    keys = [key for key in ('manifest', 'manifests') if key in request]
    if not keys or len(json.dumps(request).encode()) <= MAX_REQUEST_BYTES:
        return request
    from . import cache
    root = f'{connection.remote_root.rstrip("/")}/managed-assets/v1/{REQUEST_DOCUMENT_DIRECTORY}'
    referenced = dict(request)
    for key in keys:
        documents = request[key] if key == 'manifests' else [request[key]]
        replaced = []
        for document in documents:
            reference, payload = request_document_reference(document)
            path = f'{root}/{reference["sha256"]}.json'
            await check_fence()
            await cache.run_remote(connection, ['python3', '-c', _REQUEST_DOCUMENT_WRITER,
                                                path, reference['sha256']],
                                   input_bytes=payload, timeout=3600)
            await check_fence()
            replaced.append({'path': path, 'sha256': reference['sha256']})
        referenced[key] = replaced if key == 'manifests' else replaced[0]
    if len(json.dumps(referenced).encode()) > MAX_REQUEST_BYTES:
        raise ValueError('Managed request exceeds the declared helper request budget')
    return referenced


async def helper_call(connection, request, check_fence):
    from . import cache
    cache_tool = await cache._install_helper(connection, check_fence)
    tool = await cache._install_helper(connection, check_fence, 'bms_managed_runtime.py')
    await check_fence()
    request = await _reference_request_documents(connection, request, check_fence)
    result = await cache.run_remote(connection, ['python3', tool, '--root',
        connection.remote_root + '/managed-assets/v1', '--cache-helper', cache_tool],
        input_bytes=json.dumps(request).encode(), timeout=3600)
    await check_fence()
    response = json.loads(result.stdout)
    uuid.UUID(response['boot_id'])
    return response


async def activate_release(connection, manifest, check_fence, progress, boot):
    await progress(dict(phase='verifying', artifact=None,
                        message='Checking free space and installing verified managed asset release'))
    # One process holds the worker admission lock through accounting, copying
    # and publication. Separate materialize_many SSH calls cannot do that.
    response = await helper_call(connection, dict(action='install', manifest=manifest, boot_id=boot), check_fence)
    observed = ManagedRelease.model_validate(response['release'])
    if (response['boot_id'] != boot or observed.state != 'verified'
            or observed.release_sha256 != release_digest(manifest)):
        raise ValueError('Managed release activation verification failed')
    validate_observation(ManagedInventory(observed_at=datetime.now(timezone.utc),
        boot_id=boot, releases=[observed]), [manifest])
    return observed


def validate_observation(result, manifests):
    if len(result.releases) != len(manifests):
        raise ValueError('Managed inventory identity mismatch')
    for observed, manifest in zip(result.releases, manifests, strict=True):
        # Old copied-image metadata cannot certify shared-image storage.
        if any((r['name'].startswith('containers/')) != (r.get('kind') == 'runtime_image')
               for r in manifest['artifacts']):
            raise ValueError('Managed image storage identity mismatch')
        expected_artifacts = [{k: r[k] for k in ('name', 'sha256', 'size_bytes')} for r in manifest['artifacts']]
        if (not expected_artifacts or observed.release_sha256 != release_digest(manifest)
                or observed.selection.model_dump() != manifest['selection']
                or observed.source_revision != manifest['source_revision']
                or observed.source_tree != manifest['source_tree']
                or [r.model_dump(exclude={'state'}) for r in observed.artifacts] != expected_artifacts):
            raise ValueError('Managed inventory identity mismatch')
        images = {r['sha256']: r['size_bytes'] for r in manifest['artifacts']
                  if r.get('kind') == 'runtime_image'}
        reference = observed.image_reference
        if reference is not None:
            if (not images or reference.owner != 'managed-release:' + release_digest(manifest)
                    or set(reference.identities) != set(images)
                    or any(identity.sha256 != digest or identity.size != images[digest]
                           for digest, identity in reference.identities.items())):
                raise ValueError('Managed image reference identity mismatch')
        elif images and observed.state == 'verified':
            raise ValueError('Managed image reference missing')
        if 'critical' in manifest:
            from tools.bms_managed_runtime import critical_compatible
            compatibility = observed.critical
            if (compatibility is None or compatibility.requirements != manifest['critical']['requirements']
                    or compatibility.compatible != critical_compatible(compatibility.requirements, compatibility.observed)):
                raise ValueError('Critical compatibility observation mismatch')
            if observed.state == 'verified' and (compatibility.observed.get('backend') not in {'apptainer', 'udocker'}
                    or compatibility.observed.get('cuda') != 'BMS_CUDA_OK'):
                raise ValueError('Critical execution qualification missing')
            if not compatibility.compatible:
                if observed.state != 'incompatible':
                    raise ValueError('Critical compatibility readiness mismatch')
                continue
        elif observed.critical is not None:
            raise ValueError('Unexpected critical compatibility')
        states = {r.state for r in observed.artifacts}
        expected = ('corrupt' if 'corrupt' in states else 'incompatible' if 'incompatible' in states
                    else 'missing' if states == {'missing'} else 'partial' if 'missing' in states else None)
        if observed.state not in ({expected} if expected else {'verified', 'unverified'}):
            raise ValueError('Managed inventory readiness mismatch')


async def observe_releases(connection, manifests, check_fence):
    response = await helper_call(connection, dict(action='bounded_check', manifests=manifests), check_fence)
    result = ManagedInventory(observed_at=datetime.now(timezone.utc), boot_id=response['boot_id'],
                              releases=response['releases'])
    validate_observation(result, manifests)
    result.critical_runtime_ready = any(r.selection.kind == 'critical_runtime' and r.state == 'verified'
                                       for r in result.releases)
    if result.critical_runtime_ready:
        result.blockers = ['scientific_readiness_not_checked']
    return result


def project_native_readiness(release, *, current, critical_ready, boot=None):
    """Use shared dependency metadata; unknown probe coverage is not asset failure.

    Recompute this optional projection, including old observations with no native
    field. Never trust a cached native claim independently of the enclosing
    endpoint/boot/release observation, or introduce a second model catalog.
    """
    from tools.bms_managed_runtime import bounded_native_check
    result = NativeReadiness.model_validate(bounded_native_check(release.model_dump(mode='json')))
    if release.selection.kind == 'critical_runtime':
        return result
    if not critical_ready:
        result.blockers.append('critical_release_not_verified')
    if release.selection.kind == 'model':
        from model_registry import model_runtime_dependencies
        result.authority = 'platform/api/model_registry.py:model_runtime_dependencies'
        try:
            dependencies = model_runtime_dependencies(release.selection.model_id)
        except ValueError:
            result.missing_authorities.append('independent_model_dependency_closure')
        else:
            names = {a.name for a in release.artifacts if a.state == 'verified'}
            for dependency in dependencies:
                prefix = (
                    'containers/' if dependency.kind == 'image'
                    else 'data/' if dependency.kind == 'runtime_data'
                    else 'weights/'
                ) + dependency.relative_path
                if not any(name == prefix if dependency.kind in {'image', 'runtime_data'} else
                           name == prefix or name.startswith(prefix + '/') for name in names):
                    result.blockers.append('dependency_not_verified:' + prefix)
    result.state = ('stale' if not current else 'blocked' if result.blockers else 'unverified')
    probe = release.native_readiness.probe if release.native_readiness else None
    if (probe is not None and probe.release_sha256 == release.release_sha256
            and probe.source_revision == release.source_revision and probe.source_tree == release.source_tree
            and probe.boot_id == boot and any(a.sha256 == probe.image_sha256
                and a.name == 'containers/rfantibody.sif' and a.state == 'verified' for a in release.artifacts)):
        result.probe = probe
        if probe.outcome == 'failed':
            result.blockers.append('native_runtime_preflight_failed')
            result.state = 'blocked' if current else 'stale'
        result.missing_authorities = [m for m in result.missing_authorities
                                      if m not in {'selected_image_native_preflight_binding',
                                          'scripts/check_rfantibody_runtime.py:operation_owned_gpu_probe_not_recorded'}]
        result.missing_authorities.append('complete_selected_model_native_probe_coverage')
    return result


# Compact readers trust the existing immutable observation publication owner.
# SQL removes manifests/artifact bodies before driver decoding; no ORM target or
# full observation validation belongs on this routine saved-evidence path.
async def _saved_header(session, target_id):
    from sqlalchemy import select
    from database import ExecutionTarget as T
    from db_dialect import json_text
    from types import SimpleNamespace
    from .targets import ExecutionTargetError
    paths = ['inventory', 'managed_boot_id', 'managed_inventory.endpoint_sha256',
             'managed_inventory.refresh_failed', 'managed_inventory.observation.observed_at',
             'managed_inventory.observation.boot_id']
    columns = [T.host, T.port, T.username, T.remote_root, T.host_key_sha256, T.active, T.state]
    row = (await session.execute(select(*columns, *[
        json_text(T.provider_metadata, '$.' + path) for path in paths
    ]).where(T.id == target_id))).first()
    if row is None:
        raise ExecutionTargetError('Execution target not found')
    target = SimpleNamespace(**dict(zip(
        ['host', 'port', 'username', 'remote_root', 'host_key_sha256', 'active', 'state'], row[:7])))
    provider, boot, endpoint, failed, when, observed_boot = row[7:]
    target.provider_metadata = {'inventory': json.loads(provider) if provider else {}}
    return target, boot, endpoint, failed, when, observed_boot


def _observation_parameters(target_id, header):
    return dict(target_id=target_id, observed_at=header[4], boot_id=header[5], endpoint=header[2])


_SAVED_RELEASES = """
    FROM execution_targets t,
         json_each(t.provider_metadata, '$.managed_inventory.observation.releases') r
    WHERE t.id = :target_id
      AND json_extract(t.provider_metadata, '$.managed_inventory.observation.observed_at') = :observed_at
      AND json_extract(t.provider_metadata, '$.managed_inventory.observation.boot_id') = :boot_id
      AND json_extract(t.provider_metadata, '$.managed_inventory.endpoint_sha256') = :endpoint
"""


async def read_inventory_summary(session, target_id, *, header=None):
    from sqlalchemy import text
    from .targets import inventory_fresh, INVENTORY_MAX_AGE_SECONDS
    header = header or await _saved_header(session, target_id)
    target, boot, endpoint, failed, when, observed_boot = header
    if when is None:
        return None
    try:
        observed_at = datetime.fromisoformat(when.replace('Z', '+00:00'))
        observed_boot = uuid.UUID(observed_boot)
        age = (datetime.now(timezone.utc) - (observed_at if observed_at.tzinfo else
               observed_at.replace(tzinfo=timezone.utc))).total_seconds()
        provider = target.provider_metadata['inventory']
        current = (0 <= age <= INVENTORY_MAX_AGE_SECONDS and inventory_fresh(target)
            and provider.get('present') is True and provider.get('running') is True
            and target.active and target.state == 'ready' and endpoint == endpoint_digest(target)
            and not failed and str(observed_boot) == boot)
        params = _observation_parameters(target_id, header)
        rows = (await session.execute(text("""
            SELECT json_remove(r.value, '$.artifacts', '$.image_reference',
                               '$.artifact_count', '$.artifacts_sha256', '$.artifact_witnesses'),
                   coalesce(json_extract(r.value, '$.artifact_count'),
                            json_array_length(r.value, '$.artifacts'), 0),
                   json_extract(r.value, '$.artifact_witnesses'),
                   r.key
        """ + _SAVED_RELEASES + ' ORDER BY CAST(r.key AS INTEGER)'), params)).all()
        releases = []
        for payload, count, witnesses_raw, index in rows:
            value = json.loads(payload)
            native = value.pop('native_readiness', None)
            release = ManagedReleaseSummary.model_validate(dict(value, artifact_count=int(count or 0)))
            witnesses = []
            if witnesses_raw is not None:
                parsed_witnesses = json.loads(witnesses_raw) if isinstance(witnesses_raw, str) else witnesses_raw
                if isinstance(parsed_witnesses, list):
                    witnesses = [ManagedArtifact.model_validate(item) for item in parsed_witnesses]
            else:
                # Legacy inline row: query only a dependency witness per required prefix
                # and the RFantibody image, never all names.
                prefixes = []
                if release.selection.kind == 'model':
                    from model_registry import model_runtime_dependencies
                    try:
                        prefixes = [
                            (
                                'containers/' if d.kind == 'image'
                                else 'data/' if d.kind == 'runtime_data'
                                else 'weights/'
                            ) + d.relative_path
                            for d in model_runtime_dependencies(release.selection.model_id)
                        ]
                    except ValueError:
                        pass
                for prefix in dict.fromkeys(['containers/rfantibody.sif', *prefixes]):
                    witness = (await session.execute(text("""
                        SELECT (SELECT a.value FROM json_each(r.value, '$.artifacts') a
                            WHERE (json_extract(a.value, '$.name') = :prefix OR
                                (:weight = 1 AND substr(json_extract(a.value, '$.name'), 1,
                                    length(:prefix) + 1) = :prefix || '/'))
                              AND (:rf = 1 OR json_extract(a.value, '$.state') = 'verified')
                            ORDER BY (json_extract(a.value, '$.state') = 'verified') DESC LIMIT 1)
                    """ + _SAVED_RELEASES + ' AND r.key = :release_index'),
                        params | dict(release_index=index, prefix=prefix, weight=prefix.startswith('weights/'),
                                      rf=prefix == 'containers/rfantibody.sif'))).scalar()
                    if witness:
                        witnesses.append(ManagedArtifact.model_validate_json(witness))
            stub = ManagedRelease.model_construct(**{key: getattr(release, key) for key in
                ('selection', 'critical', 'release_sha256', 'source_revision', 'source_tree', 'state')},
                artifacts=witnesses, native_readiness=None)
            try:
                stub.native_readiness = NativeReadiness.model_validate(native) if native else None
            except ValueError:
                pass
            releases.append((release, stub))
        critical_ready = current and any(r.selection.kind == 'critical_runtime' and r.state == 'verified'
                                         for r, _ in releases)
        for release, stub in releases:
            release.native_readiness = project_native_readiness(stub, current=current,
                critical_ready=critical_ready, boot=observed_boot)
            release.bounded_readiness = ('stale' if not current else 'verified_assets_and_critical_runtime'
                                        if critical_ready and release.state == 'verified' else 'blocked')
        identity = hashlib.sha256(json.dumps([endpoint, when, str(observed_boot),
            [r.release_sha256 for r, _ in releases]], separators=(',', ':')).encode()).hexdigest()
        return ManagedInventorySummary(observation_id=identity, observed_at=observed_at,
            boot_id=observed_boot, state='current' if current else 'stale',
            releases=[r for r, _ in releases], critical_runtime_ready=critical_ready,
            blockers=['scientific_readiness_not_checked'] if critical_ready else
                     ['critical_release_not_verified', 'scientific_readiness_not_checked'])
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


async def read_inventory_artifacts(session, target_id, observation_id, release_sha256, offset, limit):
    from sqlalchemy import text
    from .targets import ExecutionTargetError
    header = await _saved_header(session, target_id)
    summary = await read_inventory_summary(session, target_id, header=header)
    release = next((r for r in summary.releases if r.release_sha256 == release_sha256), None) if summary else None
    if not summary or summary.observation_id != observation_id or release is None:
        raise ExecutionTargetError('Saved inventory observation or release changed; reload saved observation')
    params = _observation_parameters(target_id, header) | dict(release_sha256=release_sha256, offset=offset, limit=limit)
    artifacts_sha = (await session.execute(text('''
        SELECT json_extract(r.value, '$.artifacts_sha256') FROM execution_targets t,
            json_each(t.provider_metadata, '$.managed_inventory.observation.releases') r
        WHERE t.id = :target_id
          AND json_extract(t.provider_metadata, '$.managed_inventory.observation.observed_at') = :observed_at
          AND json_extract(t.provider_metadata, '$.managed_inventory.observation.boot_id') = :boot_id
          AND json_extract(t.provider_metadata, '$.managed_inventory.endpoint_sha256') = :endpoint
          AND json_extract(r.value, '$.release_sha256') = :release_sha256
        LIMIT 1
    '''), params)).scalar_one_or_none()
    if isinstance(artifacts_sha, str) and artifacts_sha:
        from . import manifest_store
        try:
            all_artifacts = manifest_store.get_json(artifacts_sha)
        except ValueError as exc:
            raise ExecutionTargetError('Saved inventory artifact manifest is invalid; refresh inventory') from exc
        if not isinstance(all_artifacts, list):
            raise ExecutionTargetError('Saved inventory artifacts unavailable; refresh inventory')
        page_items = [ManagedArtifact.model_validate(item) for item in all_artifacts[offset:offset + limit]]
    else:
        rows = (await session.execute(text('''
            SELECT a.value FROM execution_targets t,
                json_each(t.provider_metadata, '$.managed_inventory.observation.releases') r,
                json_each(r.value, '$.artifacts') a
            WHERE t.id = :target_id
              AND json_extract(t.provider_metadata, '$.managed_inventory.observation.observed_at') = :observed_at
              AND json_extract(t.provider_metadata, '$.managed_inventory.observation.boot_id') = :boot_id
              AND json_extract(t.provider_metadata, '$.managed_inventory.endpoint_sha256') = :endpoint
              AND json_extract(r.value, '$.release_sha256') = :release_sha256
            ORDER BY CAST(a.key AS INTEGER) LIMIT :limit OFFSET :offset
        '''), params)).scalars().all()
        page_items = [ManagedArtifact.model_validate_json(row) for row in rows]
    if _observation_parameters(target_id, await _saved_header(session, target_id)) != _observation_parameters(target_id, header):
        raise ExecutionTargetError('Saved inventory observation changed; reload saved observation')
    return ManagedInventoryArtifactPage(observation_id=observation_id, release_sha256=release_sha256,
        offset=offset, limit=limit, total=release.artifact_count,
        artifacts=page_items)


def project_inventory(target):
    from .targets import inventory_fresh, INVENTORY_MAX_AGE_SECONDS
    metadata = target.provider_metadata or {}
    raw = metadata.get('managed_inventory')
    if not isinstance(raw, dict):
        return None
    try:
        # Native readiness is an optional derived section. Malformed/old native
        # telemetry must not hide otherwise valid immutable asset inventory.
        from . import manifest_store
        payload = dict(raw['observation'])
        native = [r.get('native_readiness') for r in payload['releases']]
        hydrated_releases = []
        for r in payload['releases']:
            rel = dict(r, native_readiness=None)
            if 'artifacts' not in rel and isinstance(rel.get('artifacts_sha256'), str):
                loaded_artifacts = manifest_store.get_json(rel['artifacts_sha256'])
                if not isinstance(loaded_artifacts, list):
                    return None
                rel['artifacts'] = loaded_artifacts
            for compact_key in ('artifact_count', 'artifacts_sha256', 'artifact_witnesses'):
                rel.pop(compact_key, None)
            hydrated_releases.append(rel)
        payload['releases'] = hydrated_releases
        hydrated_manifests = []
        for item in raw['manifests']:
            hydrated = hydrate_manifest(item)
            if hydrated is None:
                return None
            hydrated_manifests.append(hydrated)
        observation = ManagedInventory.model_validate(payload)
        for release, value in zip(observation.releases, native, strict=True):
            try:
                release.native_readiness = NativeReadiness.model_validate(value) if value is not None else None
            except ValueError:
                pass
        validate_observation(observation, hydrated_manifests)
        when = observation.observed_at
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - when).total_seconds()
        observation.state = 'stale'
        provider = metadata.get('inventory', {})
        if (0 <= age <= INVENTORY_MAX_AGE_SECONDS and inventory_fresh(target)
                and provider.get('present') is True and provider.get('running') is True
                and target.active and target.state == 'ready'
                and raw.get('endpoint_sha256') == endpoint_digest(target)
                and not raw.get('refresh_failed', False)
                and str(observation.boot_id) == metadata.get('managed_boot_id')):
            observation.state = 'current'
        observation.critical_runtime_ready = (observation.state == 'current' and any(
            r.selection.kind == 'critical_runtime' and r.state == 'verified' for r in observation.releases))
        observation.blockers = (['scientific_readiness_not_checked'] if observation.critical_runtime_ready
                                else ['critical_release_not_verified', 'scientific_readiness_not_checked'])
        for release in observation.releases:
            release.native_readiness = project_native_readiness(release,
                current=observation.state == 'current', critical_ready=observation.critical_runtime_ready,
                boot=observation.boot_id)
            release.bounded_readiness = (
                "stale" if observation.state != "current" else
                "verified_assets_and_critical_runtime" if observation.critical_runtime_ready
                and release.state == "verified" else "blocked")
        return observation
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
