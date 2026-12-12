"""Future-only candidate publication validation and producer adapters."""
from collections.abc import Mapping
from typing import Any


class CandidateIntegrityError(RuntimeError):
    def __init__(self, code: str, message: str, candidate_id: str | None = None):
        super().__init__(message)
        self.reason = {'code': code, 'message': message}
        if candidate_id is not None:
            self.reason['candidate_id'] = candidate_id


def _ids(values: Any, label: str) -> set[str]:
    if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) or not v.strip() for v in values):
        raise CandidateIntegrityError('invalid_candidate_ids', f'invalid {label}')
    if len(set(values)) != len(values):
        raise CandidateIntegrityError('duplicate_candidate_id', f'duplicate {label}')
    return set(values)


def validate_candidate_accounting(*, stage_id: str, requested_count: int | None,
                                  generated_ids: list[str], dispositions: list[dict],
                                  expected_publication_ids: list[str], persisted_ids: list[str]) -> dict:
    """Adapter interface, not a producer file schema. No row-count inference.

    Producer adapters supply exact IDs and one disposition per generated candidate.
    Callers must separately validate required artifacts before crediting persisted IDs.
    """
    if not isinstance(stage_id, str) or not stage_id.strip():
        raise CandidateIntegrityError('invalid_stage_id', 'stage identity is required')
    if requested_count is not None and (type(requested_count) is not int or requested_count < 0):
        raise CandidateIntegrityError('invalid_requested_count', 'requested count must be a nonnegative integer or unknown')
    generated = _ids(generated_ids, 'generated candidates')
    expected = _ids(expected_publication_ids, 'expected publication')
    persisted = _ids(persisted_ids, 'persisted candidates')
    if not isinstance(dispositions, list) or any(not isinstance(d, Mapping) for d in dispositions):
        raise CandidateIntegrityError('invalid_dispositions', 'dispositions must be records')
    accounted = _ids([d.get('candidate_id') for d in dispositions], 'dispositions')
    if accounted != generated:
        raise CandidateIntegrityError('candidate_disposition_mismatch', 'each generated candidate requires exactly one disposition')
    selected = set()
    for disposition in dispositions:
        state = disposition.get('disposition')
        if state == 'selected':
            selected.add(disposition['candidate_id'])
        elif state in {'rejected', 'failed', 'unevaluable'}:
            if not isinstance(disposition.get('reason_code'), str) or not disposition['reason_code'].strip():
                raise CandidateIntegrityError('missing_disposition_reason', 'nonselected candidate requires a typed reason')
            if state == 'rejected' and (not isinstance(disposition.get('criterion'), str) or not disposition['criterion'].strip()):
                raise CandidateIntegrityError('missing_rejection_criterion', 'rejection requires an explicit criterion')
        else:
            raise CandidateIntegrityError('invalid_disposition', 'unknown candidate disposition')
    if selected != expected or persisted != expected:
        raise CandidateIntegrityError('candidate_publication_mismatch', 'selected, expected and validated persisted identities must match exactly')
    return {'stage_id': stage_id, 'requested_count': requested_count, 'generated_count': len(generated),
            'selected_count': len(selected), 'published_count': len(persisted),
            'expected_publication_count': len(expected),
            'rejected_count': sum(d['disposition'] == 'rejected' for d in dispositions),
            'failed_count': sum(d['disposition'] == 'failed' for d in dispositions),
            'unevaluable_count': sum(d['disposition'] == 'unevaluable' for d in dispositions)}


class _PreparedPublication(dict):
    """Prepared candidate dict carrying single-pass file/directory stat stamps for revalidation."""

    def __init__(self, *args, observed_stamps=None, dir_stamps=None, observations=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._observed_stamps = dict(observed_stamps) if observed_stamps else {}
        self._dir_stamps = dict(dir_stamps) if dir_stamps else {}
        self._observations = dict(observations) if observations else {}


def _file_stamp(path):
    import os
    import stat
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or (info.st_mode & 0o7000):
        return None
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _dir_stamp(path):
    import os
    import stat
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        return None
    return (info.st_dev, info.st_ino, info.st_mode, info.st_mtime_ns, info.st_ctime_ns)


def _artifact(root, raw, candidate_id=None):
    import hashlib
    from pathlib import Path
    if not isinstance(raw, str) or not raw:
        raise CandidateIntegrityError('candidate_artifact_missing', 'declared artifact path is required', candidate_id)
    path = Path(raw)
    path = (root / path).resolve() if not path.is_absolute() else path.resolve()
    if not path.is_relative_to(root.resolve()):
        raise CandidateIntegrityError('foreign_candidate_artifact', 'artifact escapes producer root', candidate_id)
    if not path.is_file() or path.stat().st_size == 0:
        raise CandidateIntegrityError('candidate_artifact_missing', f'declared artifact is missing: {raw}', candidate_id)
    content = path.read_bytes()
    return {'path': str(path), 'sha256': hashlib.sha256(content).hexdigest()}, content


def _structure_confidence(content: bytes, path: str):
    """Parse the hashed bytes, not a mutable path; require finite atom coordinates.

    Registered PDB/mmCIF readers validate structure syntax without imposing a
    model-specific sequence, chain, or completeness policy. Confidence is taken
    from the same parsed snapshot (first-model CA B factors, as in the viewer).
    """
    from io import StringIO
    import math
    from pathlib import Path
    from Bio.PDB import PDBParser

    try:
        suffix = Path(path).suffix.lower()
        if suffix == '.pdb':
            structure = PDBParser(PERMISSIVE=False, QUIET=True).get_structure(
                'candidate', StringIO(content.decode('utf-8')))
        elif suffix in {'.cif', '.mmcif'}:
            # Reuse the native predictor compatibility reader: absent optional
            # occupancy is supplied only in memory, never in the hashed bytes.
            from services.md.starting_structures import _parse_mmcif_structure
            structure = _parse_mmcif_structure(content)
        else:
            raise ValueError('unsupported structure format')
        atoms = [atom for model in structure for chain in model
                 for residue in chain.get_unpacked_list() for atom in residue.get_unpacked_list()]
        if not atoms:
            raise ValueError('structure contains no atoms')
        if any(not all(math.isfinite(float(v)) for v in atom.coord) for atom in atoms):
            raise ValueError('structure contains nonfinite coordinates')
        first_model = next(structure.get_models())
        scores = [float(atom.bfactor) for atom in first_model.get_atoms() if atom.name == 'CA']
        if not scores or not all(math.isfinite(v) for v in scores):
            return None, None
        return sum(scores) / len(scores), [round(v, 2) for v in scores]
    except Exception as exc:
        raise CandidateIntegrityError('candidate_structure_invalid', f'unusable declared structure: {path}: {exc}') from exc


def _validate_esmfold2_inventory(root, candidates, *, dir_stamps=None):
    """Structures, native metrics and declared optional confidence are publications.

    Summaries, command captures and other ancillary JSON remain allowed.
    """
    from pathlib import Path
    root_resolved = Path(root).resolve()
    expected = {Path(a['path']).resolve() for c in candidates.values() for a in c.values()}
    observed = set()
    if dir_stamps is not None:
        root_stamp = _dir_stamp(root_resolved)
        if root_stamp is not None:
            dir_stamps[str(root_resolved)] = root_stamp
    for p in root_resolved.rglob('*'):
        if dir_stamps is not None and p.is_dir() and not p.is_symlink():
            stamp = _dir_stamp(p)
            if stamp is not None:
                dir_stamps[str(p)] = stamp
        if p.is_file() and (p.suffix.lower() in {'.pdb', '.cif', '.mmcif'}
                            or p.name.endswith(('.metrics.json', '.confidence.npz'))):
            observed.add(p.absolute())
    if observed != expected:
        raise CandidateIntegrityError('candidate_publication_mismatch', 'scientific publication inventory differs from manifest')


def publication_manifests(receipt):
    return receipt['manifests'] if 'manifests' in receipt else [receipt['manifest']]


def candidate_manifest(receipt, name):
    from pathlib import Path
    if 'manifests' not in receipt:
        return receipt['manifest']
    directory = Path(receipt['candidates'][name]['metrics']['path']).parent
    manifest, = [m for m in receipt['manifests'] if Path(m['path']).parent == directory]
    return manifest


def _revalidate_esmfold2_inventory(receipt):
    from pathlib import Path
    if 'manifests' not in receipt:
        _validate_esmfold2_inventory(Path(receipt['manifest']['path']).parent, receipt['candidates'])
        return
    for manifest in receipt['manifests']:
        directory = Path(manifest['path']).parent
        _validate_esmfold2_inventory(directory, {i: a for i, a in receipt['candidates'].items()
                                                if Path(a['metrics']['path']).parent == directory})


def revalidate_prepared_publication(root, receipt, *, prepared=None):
    """Controlled path revalidation only: never reinterpret replacement payloads."""
    from pathlib import Path
    evidence = list(publication_manifests(receipt))
    evidence.extend(r['artifact'] for r in receipt.get('execution_settings', []))
    evidence.extend(artifact for candidate in receipt['candidates'].values() for artifact in candidate.values())
    obs_stamps = getattr(prepared, '_observed_stamps', None) if prepared is not None else None
    dir_stamps = getattr(prepared, '_dir_stamps', None) if prepared is not None else None
    if obs_stamps and dir_stamps:
        stamps_match = True
        try:
            for dir_path, expected_dir_stamp in dir_stamps.items():
                if _dir_stamp(Path(dir_path)) != expected_dir_stamp:
                    stamps_match = False
                    break
            if stamps_match:
                for expected in evidence:
                    expected_stamp = obs_stamps.get(expected['path'])
                    if expected_stamp is None or _file_stamp(Path(expected['path'])) != expected_stamp:
                        stamps_match = False
                        break
        except OSError:
            stamps_match = False
        if stamps_match:
            return
    if receipt['summary'].get('stage_id') == 'esmfold2':
        _revalidate_esmfold2_inventory(receipt)
    for expected in evidence:
        current, _ = _artifact(root, expected['path'])
        if current != expected:
            raise CandidateIntegrityError('candidate_replay_changed', 'prepared publication bytes changed')


def _prepare_esmfold2_task(job, root):
    """Bind the existing ESMFold2 producer samples manifest, before any row mutation."""
    import json
    from pathlib import Path
    observed_stamps = {}
    dir_stamps = {}
    observations = {}

    def _read_artifact(raw, candidate_id=None):
        before = None
        if isinstance(raw, str) and raw:
            p = Path(raw)
            resolved = (root / p).resolve() if not p.is_absolute() else p.resolve()
            try:
                before = _file_stamp(resolved)
            except OSError:
                before = None
        artifact, raw_bytes = _artifact(root, raw, candidate_id)
        art_path = artifact['path']
        observations[art_path] = (artifact, raw_bytes)
        if before is not None:
            try:
                after = _file_stamp(art_path)
                if after == before:
                    observed_stamps[art_path] = before
            except OSError:
                pass
        return artifact, raw_bytes

    manifest_artifact, content = _read_artifact('manifest.json')
    try:
        manifest = json.loads(content)
    except (ValueError, UnicodeError) as exc:
        raise CandidateIntegrityError('missing_candidate_declaration', 'invalid producer manifest JSON') from exc
    if not isinstance(manifest, dict):
        raise CandidateIntegrityError('missing_candidate_declaration', 'producer manifest must be an object')
    if type(manifest.get('schema_version')) is not int or manifest['schema_version'] != 2 or manifest.get('workflow') != 'esmfold2':
        raise CandidateIntegrityError('unsupported_candidate_manifest', 'expected ESMFold2 manifest version 2')
    entries = manifest.get('samples')
    if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
        raise CandidateIntegrityError('missing_candidate_declaration', 'ESMFold2 requires producer samples declaration')
    ids = [e.get('sample_id') for e in entries]
    _ids(ids, 'ESMFold2 samples')
    if type(manifest.get('sample_count')) is not int or manifest['sample_count'] != len(ids):
        raise CandidateIntegrityError('candidate_count_mismatch', 'producer sample_count disagrees with sample identities')
    prepared = {}
    for entry in entries:
        candidate = entry['sample_id']
        cif_decl = entry.get('cif')
        pdb_decl = entry.get('pdb')
        if cif_decl is not None and pdb_decl is not None:
            raise CandidateIntegrityError('foreign_candidate_artifact', 'conflicting structure roles in manifest', candidate)
        if cif_decl is not None:
            structure_role, declared_structure = 'cif', cif_decl
        elif pdb_decl is not None:
            structure_role, declared_structure = 'pdb', pdb_decl
        else:
            raise CandidateIntegrityError('candidate_artifact_missing', 'declared artifact path is required', candidate)
        structure, structure_bytes = _read_artifact(declared_structure, candidate)
        confidence = _structure_confidence(structure_bytes, structure['path'])
        metrics, metrics_bytes = _read_artifact(entry.get('metrics'), candidate)
        try:
            payload = json.loads(metrics_bytes)
        except (ValueError, UnicodeError) as exc:
            raise CandidateIntegrityError('candidate_metrics_invalid', 'invalid candidate metrics JSON') from exc
        if not isinstance(payload, dict) or payload.get('sample_id') != candidate:
            raise CandidateIntegrityError('foreign_candidate_id', 'metrics candidate differs from declared candidate')
        other_role = 'pdb' if structure_role == 'cif' else 'cif'
        if payload.get(structure_role) != declared_structure or payload.get(other_role) is not None:
            raise CandidateIntegrityError('foreign_candidate_artifact', 'metrics structure differs from declared structure')
        from services.esmfold2_scientific_consumer import scalar_block
        block = scalar_block(payload, candidate_id=candidate, document_id=entry['metrics'],
                             artifact_sha256=metrics['sha256'])
        artifacts = {'structure': structure, 'metrics': metrics}
        snapshots = {'structure': structure_bytes, 'metrics': metrics_bytes}
        if payload.get('native_confidence') is not None:
            if payload['native_confidence'] != entry.get('native_confidence'):
                raise CandidateIntegrityError('foreign_candidate_artifact', 'confidence differs from declared sample')
            artifacts['native_confidence'], snapshots['native_confidence'] = _read_artifact(payload['native_confidence'], candidate)
        prepared[candidate] = {'manifest_path': root / 'manifest.json', 'block': block, 'payload': {**manifest, **entry, **payload},
                               'structure_confidence': confidence,
                               'artifacts': artifacts, 'snapshots': snapshots}
    params = job.params or {}
    counts = [params[key] for key in ('num_diffusion_samples', 'esmf_num_diffusion_samples') if key in params]
    if len(counts) == 2 and (type(counts[0]) is not type(counts[1]) or counts[0] != counts[1]):
        raise CandidateIntegrityError('conflicting_requested_count', 'sample-count aliases disagree')
    requested = counts[0] if counts else None
    _validate_esmfold2_inventory(root, {i: prepared[i]['artifacts'] for i in ids}, dir_stamps=dir_stamps)
    summary = validate_candidate_accounting(stage_id='esmfold2', requested_count=requested,
        generated_ids=ids, dispositions=[{'candidate_id': i, 'disposition': 'selected'} for i in ids],
        expected_publication_ids=ids, persisted_ids=ids)
    receipt = {'summary': summary, 'manifest': manifest_artifact,
               'candidates': {i: prepared[i]['artifacts'] for i in ids}}
    if 'core_protein_requested_params' in (job.provenance or {}):
        from services.core_protein_execution_settings import prepare_receipt
        exec_rec = prepare_receipt(job, root, root / 'effective_settings.json')
        receipt['execution_settings'] = [exec_rec]
        exec_path = exec_rec.get('artifact', {}).get('path')
        if isinstance(exec_path, str):
            try:
                est = _file_stamp(exec_path)
                if est is not None:
                    observed_stamps[exec_path] = est
            except OSError:
                pass
    return _PreparedPublication(prepared, observed_stamps=observed_stamps, dir_stamps=dir_stamps, observations=observations), receipt


def prepare_esmfold2_publication(job, root, existing):
    roots = sorted(root.glob('*/esmfold2_results')) if root.name == 'esmfold2' else []
    if not roots:
        prepared, receipt = _prepare_esmfold2_task(job, root)
    else:
        merged_stamps, merged_dirs, merged_obs = {}, {}, {}
        prepared, receipts = {}, []
        for child in roots:
            rows, part = _prepare_esmfold2_task(job, child)
            if set(rows) & prepared.keys() or any(row['payload'].get('sequence_name') != child.parent.name for row in rows.values()):
                raise CandidateIntegrityError('foreign_candidate_id', 'duplicate or foreign ESMFold2 task candidate')
            prepared.update(rows)
            merged_stamps.update(getattr(rows, '_observed_stamps', {}))
            merged_dirs.update(getattr(rows, '_dir_stamps', {}))
            merged_obs.update(getattr(rows, '_observations', {}))
            receipts.append(part)
        prepared = _PreparedPublication(prepared, observed_stamps=merged_stamps, dir_stamps=merged_dirs, observations=merged_obs)
        summary = {key: (value if key == 'stage_id' or value is None else
                         sum(part['summary'][key] for part in receipts))
                   for key, value in receipts[0]['summary'].items()}
        receipt = dict(summary=summary, manifests=[p['manifest'] for p in receipts],
                       candidates={i: row['artifacts'] for i, row in prepared.items()})
        if 'execution_settings' in receipts[0]:
            receipt['execution_settings'] = [item for part in receipts for item in part['execution_settings']]
    prior = _candidate_publication(job)
    if prior is not None and prior != receipt:
        raise CandidateIntegrityError('candidate_replay_changed', 'candidate replay evidence changed')
    if existing or prior is not None:
        if prior != receipt:
            raise CandidateIntegrityError('candidate_replay_changed', 'existing rows have no matching candidate replay receipt')
        validate_persisted_publication(
            job, existing, root, observations=getattr(prepared, '_observations', None), inventory_verified=True,
        )
        from services.esmfold2_scientific_consumer import canonical_bytes
        for row in existing:
            metrics = _resolved_confidence_metrics(row)
            if receipt.get('execution_settings') and canonical_bytes(metrics.get('core_protein_execution_settings')) != canonical_bytes(receipt['execution_settings']):
                raise CandidateIntegrityError('candidate_replay_changed', 'execution receipt replay changed')
            if canonical_bytes(metrics.get('core_protein_scientific')) != canonical_bytes(prepared[row.name]['block']):
                raise CandidateIntegrityError('candidate_replay_changed', 'canonical scalar replay changed')
    return prepared, receipt



def _candidate_publication(job):
    from services.storage_blobs import hydrate_if_blob_ref
    return hydrate_if_blob_ref((job.provenance or {}).get('core_protein_candidate_publication'))


def _resolved_confidence_metrics(row) -> dict:
    """Resolve an in-session Parquet reference without weakening artifact verification."""
    raw = row.confidence_metrics
    if isinstance(raw, dict) and raw.get('schema') in {
        'bms.scientific-artifact-reference.v1',
        'bms.scientific-artifact-row-reference.v1',
    }:
        from services.scientific_artifacts import resolve_json_value
        raw = resolve_json_value(raw)
    return raw if isinstance(raw, dict) else {}


def retained_usable_candidate_count(rows, root) -> int:
    """Failure partialness is retained usable evidence, not mere row existence."""
    from pathlib import Path
    from services.scientific_artifacts import ScientificArtifactError
    count = 0
    for row in rows:
        try:
            evidence = _resolved_confidence_metrics(row).get('core_protein_candidate_artifacts')
            if evidence:
                for artifact in evidence.values():
                    current, _ = _artifact(Path(root), artifact['path'])
                    if current != artifact:
                        raise CandidateIntegrityError('candidate_replay_changed', 'retained bytes changed')
            else:
                _artifact(Path(root), row.pdb_path)
            count += 1
        except (CandidateIntegrityError, ScientificArtifactError, OSError, KeyError, TypeError, ValueError):
            continue
    return count


def _same_storage_path(left: str | None, right: str | None) -> bool:
    if left == right:
        return True
    if not left or not right:
        return False
    from services.storage_paths import resolve_storage_path
    try:
        return resolve_storage_path(left).resolve() == resolve_storage_path(right).resolve()
    except (OSError, ValueError):
        return False


def _persisted_candidate_artifacts(receipt, row):
    """One persisted candidate binding policy for publication and selected reads."""
    artifacts = receipt['candidates'].get(row.name)
    if not isinstance(artifacts, dict) or _resolved_confidence_metrics(row).get('core_protein_candidate_artifacts') != artifacts:
        raise CandidateIntegrityError('candidate_replay_changed', 'persisted candidate artifact evidence changed')
    for role, evidence in artifacts.items():
        native_extra = (receipt['summary'].get('stage_id') == 'boltz'
                        and role in {'manifest', 'ledger', 'pae', 'plddt'})
        native_extra = native_extra or (receipt['summary'].get('stage_id') == 'boltzgen' and role == 'native')
        native_extra = native_extra or (receipt['summary'].get('stage_id') == 'esmfold2' and role == 'native_confidence')
        field = row.pdb_path if role == 'structure' else row.json_path
        if not native_extra and not _same_storage_path(field, evidence['path']):
            raise CandidateIntegrityError('candidate_publication_mismatch', 'persisted artifact identity differs from declaration')
    return artifacts


def validate_persisted_publication(job, rows, root, *, observations=None, inventory_verified=False):
    """Exact row identity plus required artifact/hash validation; no basename join."""
    from pathlib import Path
    receipt = _candidate_publication(job)
    if not isinstance(receipt, dict) or not isinstance(receipt.get('candidates'), dict):
        raise CandidateIntegrityError('missing_candidate_declaration', 'marked generic result lacks candidate publication authority')
    expected = receipt['candidates']
    if receipt['summary'].get('stage_id') == 'esmfold2' and not inventory_verified:
        _revalidate_esmfold2_inventory(receipt)
    actual = _ids([row.name for row in rows], 'persisted candidates')
    if actual != set(expected):
        raise CandidateIntegrityError('candidate_publication_mismatch', 'persisted identities differ from expected publication')
    def observed(evidence):
        prior = (observations or {}).get(evidence['path'])
        return prior[0] if prior is not None else _artifact(Path(root), evidence['path'])[0]

    for row in rows:
        for evidence in _persisted_candidate_artifacts(receipt, row).values():
            current = observed(evidence)
            if current != evidence:
                raise CandidateIntegrityError('candidate_replay_changed', 'candidate artifact bytes changed')
    if any(observed(m) != m for m in publication_manifests(receipt)):
        raise CandidateIntegrityError('candidate_replay_changed', 'producer manifest changed')
    return receipt['summary']


def native_record_index(raw, *, member=None):
    """Byte offsets in the already sealed native artifact, not a result cache."""
    import hashlib
    import json
    text = raw.decode('utf-8')
    offsets = [0]
    for character in text:
        offsets.append(offsets[-1] + len(character.encode('utf-8')))
    decoder = json.JSONDecoder()
    spans = []
    if member is None:
        start = 0
        for line in text.splitlines(keepends=True):
            if line.strip():
                spans.append((start, start + len(line.rstrip('\r\n'))))
            start += len(line)
    else:
        cursor = text.index('{') + 1
        while True:
            while text[cursor].isspace() or text[cursor] == ',':
                cursor += 1
            if text[cursor] == '}':
                break
            key, cursor = decoder.raw_decode(text, cursor)
            while text[cursor].isspace() or text[cursor] == ':':
                cursor += 1
            if key == member:
                if text[cursor] != '[':
                    raise ValueError('Native record collection is not an array')
                cursor += 1
                while True:
                    while text[cursor].isspace() or text[cursor] == ',':
                        cursor += 1
                    if text[cursor] == ']':
                        break
                    start = cursor
                    _, cursor = decoder.raw_decode(text, cursor)
                    spans.append((start, cursor))
                break
            _, cursor = decoder.raw_decode(text, cursor)
    return [{'offset': offsets[start], 'bytes': offsets[end] - offsets[start],
             'sha256': hashlib.sha256(raw[offsets[start]:offsets[end]]).hexdigest()}
            for start, end in spans]


async def read_addressed_native_file(job, session, publication, root, name, prefix, *, record=None):
    """Registered whole-file identity plus bounded addressed-byte verification."""
    import hashlib
    from database import JobArtifact
    from sqlalchemy import select
    from services.bindcraft2_publication import _regular
    info = publication['files'].get(name)
    if info is None:
        raise ValueError('Native artifact is not published')
    rows = list((await session.scalars(select(JobArtifact).where(
        JobArtifact.owner_job_id == job.id, JobArtifact.logical_path == prefix + name))).all())
    if len(rows) != 1:
        raise ValueError('Native registered artifact identity changed')
    row = rows[0]
    if ((row.attempt, row.sha256, row.bytes) != (publication['attempt'], info['sha256'], info['bytes'])
            or not _same_storage_path(row.storage_path, str(root / name))):
        raise ValueError('Native registered artifact changed')
    byte_range = (record['offset'], record['bytes']) if record is not None else None
    path, raw = _regular(root, name, byte_range=byte_range)
    expected = record if record is not None else info
    if path.stat().st_size != info['bytes'] or len(raw) != expected['bytes'] or hashlib.sha256(raw).hexdigest() != expected['sha256']:
        raise ValueError('Native addressed bytes changed')
    return raw


def native_page_root(job, publication, *, schema, campaign_root):
    from pathlib import Path
    if (publication.get('schema') != schema or publication.get('job_id') != job.id
            or publication.get('campaign_root') != campaign_root
            or not job.output_dir or not _same_storage_path(publication.get('root'), job.output_dir)
            or publication.get('attempt') != (job.retry_count or 0)
            or publication.get('remote_attempt_id') != job.remote_attempt_id):
        raise ValueError('Native publication owner, root or attempt changed')
    from services.storage_paths import resolve_lexical_storage_path
    output = resolve_lexical_storage_path(publication['root'])
    if output.is_symlink() or not output.is_dir():
        raise ValueError('Native published root unavailable')
    root = output
    for part in Path(campaign_root).parts:
        root /= part
        if root.is_symlink() or not root.is_dir():
            raise ValueError('Native campaign root unavailable')
    return root


def verify_addressed_design_artifacts(job, row, root, *, verify_file):
    """Verify exactly one retained Design, never its unrelated siblings.

    The native owner selects evidence. The caller supplies its descriptor-bound
    file verifier for the explicit trust boundary (Project attach/reverify).
    Legacy review-only records retain their selected-structure scope and digest.
    A native publication binds all artifacts for this candidate and its manifest.
    """
    from pathlib import Path
    import re

    publication = _candidate_publication(job)
    manifest = row.review_artifact_manifest
    if row.review_contract_source not in {'producer', 'review'} and publication is not None and row.source_stage is None:
        native = _persisted_candidate_artifacts(publication, row)
        manifest = {'artifacts': native}
    artifacts = manifest.get('artifacts') if isinstance(manifest, dict) else None
    if not isinstance(artifacts, dict) or len(artifacts) > 128:
        raise CandidateIntegrityError('missing_candidate_declaration', 'design lacks bounded artifact authority')
    roles = row.review_role_map if isinstance(row.review_role_map, dict) else {}
    preferred = roles.get('result_role') or (manifest.get('roles') or {}).get('result_role')
    ordered = ([artifacts[preferred]] if isinstance(artifacts.get(preferred), dict) else [])
    ordered.extend(value for key, value in artifacts.items() if key != preferred and isinstance(value, dict))
    selected = next((item for item in ordered
                     if item.get('state') in {None, 'ready'}
                     and re.fullmatch(r'[0-9a-f]{64}', str(item.get('sha256') or ''))
                     and isinstance(item.get('path'), str)
                     and _same_storage_path(item['path'], row.pdb_path)), None)
    if selected is None:
        raise CandidateIntegrityError('missing_candidate_declaration', 'design has no authoritative result digest')
    evidence = [selected]
    if publication is not None and row.source_stage is None:
        if not isinstance(publication, dict) or not isinstance(publication.get('candidates'), dict):
            raise CandidateIntegrityError('missing_candidate_declaration', 'invalid native publication')
        native = _persisted_candidate_artifacts(publication, row)
        structure = native.get('structure')
        if not isinstance(structure, dict) or not _same_storage_path(structure.get('path'), row.pdb_path) or structure.get('sha256') != selected['sha256']:
            raise CandidateIntegrityError('candidate_publication_mismatch', 'selected structure differs from native authority')
        evidence = list(native.values()) + [candidate_manifest(publication, row.name)]
        evidence.extend(record['artifact'] for record in publication.get('execution_settings', []))
    seen = set()
    for artifact in evidence:
        if not isinstance(artifact, dict):
            raise CandidateIntegrityError('missing_candidate_declaration', 'invalid native artifact evidence')
        identity = (artifact.get('path'), artifact.get('sha256'), artifact.get('bytes'))
        if identity not in seen:
            verify_file(*identity, canonical_root=root)
            seen.add(identity)
    return selected
