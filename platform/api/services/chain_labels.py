"""Presentation-only chain display labels and in-memory display mmCIF export.

Chain display labels are strictly presentation metadata stored in
``job.params['chain_labels']``. They never mutate scientific contracts,
sequences, or raw on-disk prediction structure files.
"""
from __future__ import annotations

from collections.abc import Mapping
import gzip
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from database import Job

MAX_CHAIN_LABEL_LENGTH = 120
MAX_CHAIN_LABELS = 256
_CHAIN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")


def _index_to_chain_id(index: int) -> str:
    """Convert 0-based ordinal to A..Z, AA..ZZ chain identifiers."""
    chars: List[str] = []
    n = index
    while True:
        chars.append(chr(ord('A') + (n % 26)))
        n = n // 26 - 1
        if n < 0:
            break
    return ''.join(reversed(chars))


def _next_unused_chain_id(used: set[str], cursor: int) -> Tuple[str, int]:
    while True:
        candidate = _index_to_chain_id(cursor)
        cursor += 1
        if candidate not in used:
            used.add(candidate)
            return candidate, cursor


def _maybe_decode_json(value: Any) -> Any:
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None
    return value


def _sanitize_readback_label(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    cleaned = ' '.join(value.replace('\r', ' ').replace('\n', ' ').split())
    cleaned = ''.join(ch for ch in cleaned if ord(ch) >= 32 and ord(ch) != 127).strip()
    return cleaned[:MAX_CHAIN_LABEL_LENGTH]


def _component_chain_ids(component: Mapping[str, Any], used: set[str], cursor: int) -> Tuple[List[str], int]:
    raw_count = component.get('count')
    count = raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count > 0 else 1

    for list_key in ('copy_ids', 'chain_ids', 'id'):
        raw_list = component.get(list_key)
        if isinstance(raw_list, (list, tuple)):
            ids = [str(item).strip() for item in raw_list if isinstance(item, str) and item.strip()]
            if ids:
                used.update(ids)
                return ids, cursor

    scalar_id: Optional[str] = None
    for scalar_key in ('chain_id', 'id'):
        raw_val = component.get(scalar_key)
        if isinstance(raw_val, str) and raw_val.strip():
            scalar_id = raw_val.strip()
            break

    assigned: List[str] = []
    if scalar_id is not None:
        assigned.append(scalar_id)
        used.add(scalar_id)
        for _ in range(max(0, count - 1)):
            extra, cursor = _next_unused_chain_id(used, cursor)
            assigned.append(extra)
        return assigned, cursor

    for _ in range(count):
        cid, cursor = _next_unused_chain_id(used, cursor)
        assigned.append(cid)
    return assigned, cursor


def extract_complex_component_chain_labels(complex_components: Any) -> Dict[str, str]:
    """Derive default chain display names from ``params.complex_components`` without mutation."""
    decoded = _maybe_decode_json(complex_components)
    if not isinstance(decoded, (list, tuple)):
        return {}
    labels: Dict[str, str] = {}
    used: set[str] = set()
    cursor = 0
    for item in decoded:
        if not isinstance(item, Mapping):
            continue
        chain_ids, cursor = _component_chain_ids(item, used, cursor)
        raw_name = item.get('name')
        if not isinstance(raw_name, str) or not raw_name.strip():
            raw_name = item.get('label')
        display_name = _sanitize_readback_label(raw_name)
        if not display_name:
            continue
        for chain_id in chain_ids:
            labels[chain_id] = display_name
    return labels


def resolve_chain_labels(
    params: Any,
    *,
    complex_components: Any = None,
    raw_chain_labels: Any = None,
) -> Dict[str, str]:
    """Resolve effective chain display labels.

    Merges explicit overrides from ``params['chain_labels']`` over component
    display names from ``params['complex_components']``. Never mutates inputs.
    """
    if isinstance(params, Mapping):
        if complex_components is None:
            complex_components = params.get('complex_components')
        if raw_chain_labels is None:
            raw_chain_labels = params.get('chain_labels')

    resolved = extract_complex_component_chain_labels(complex_components)
    decoded_overrides = _maybe_decode_json(raw_chain_labels)
    if isinstance(decoded_overrides, Mapping):
        for raw_key, raw_value in decoded_overrides.items():
            if not isinstance(raw_key, str):
                continue
            chain_id = raw_key.strip()
            if not chain_id or not _CHAIN_ID_RE.fullmatch(chain_id):
                continue
            display_name = _sanitize_readback_label(raw_value)
            if display_name:
                resolved[chain_id] = display_name
    return resolved


def validate_chain_labels_patch(chain_labels: Any) -> Dict[str, str]:
    """Validate PATCH ``chain_labels`` payload.

    Returns a normalized mapping of ``chain_id -> trimmed_label`` where an
    empty string indicates removing an explicit override.
    """
    if not isinstance(chain_labels, Mapping):
        raise ValueError('chain_labels must be a JSON object mapping chain IDs to display names')
    if len(chain_labels) > MAX_CHAIN_LABELS:
        raise ValueError(f'At most {MAX_CHAIN_LABELS} chain labels may be updated at once')

    normalized: Dict[str, str] = {}
    for raw_key, raw_value in chain_labels.items():
        if not isinstance(raw_key, str):
            raise ValueError('Chain IDs must be strings')
        chain_id = raw_key.strip()
        if not _CHAIN_ID_RE.fullmatch(chain_id):
            raise ValueError(f'Invalid chain ID: {raw_key!r}')
        if not isinstance(raw_value, str):
            raise ValueError(f'Display label for chain {chain_id!r} must be a string')
        trimmed = raw_value.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in trimmed):
            raise ValueError(f'Display label for chain {chain_id!r} must not contain control characters')
        if len(trimmed) > MAX_CHAIN_LABEL_LENGTH:
            raise ValueError(
                f'Display label for chain {chain_id!r} exceeds maximum length of {MAX_CHAIN_LABEL_LENGTH} characters'
            )
        normalized[chain_id] = trimmed
    return normalized


def apply_chain_labels_patch(
    existing_params: Any,
    chain_labels_patch: Mapping[str, str],
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Return ``(updated_params, resolved_effective_chain_labels)`` without mutating inputs."""
    normalized_patch = validate_chain_labels_patch(chain_labels_patch)
    new_params: Dict[str, Any] = dict(existing_params) if isinstance(existing_params, Mapping) else {}

    raw_existing = new_params.get('chain_labels')
    overrides: Dict[str, str] = {}
    if isinstance(raw_existing, Mapping):
        for k, v in raw_existing.items():
            if isinstance(k, str) and _CHAIN_ID_RE.fullmatch(k.strip()):
                cleaned = _sanitize_readback_label(v)
                if cleaned:
                    overrides[k.strip()] = cleaned

    for chain_id, label in normalized_patch.items():
        if not label:
            overrides.pop(chain_id, None)
        else:
            overrides[chain_id] = label

    if len(overrides) > MAX_CHAIN_LABELS:
        raise ValueError(f'Job cannot exceed {MAX_CHAIN_LABELS} persisted chain labels')

    new_params['chain_labels'] = overrides
    effective = resolve_chain_labels(new_params)
    return new_params, effective


async def persist_job_chain_labels(
    session: AsyncSession,
    job: Job,
    chain_labels_patch: Mapping[str, str],
) -> Dict[str, str]:
    """Validate and persist presentation-only chain labels onto ``job.params['chain_labels']"."""
    updated_params, effective = apply_chain_labels_patch(job.params, chain_labels_patch)
    # Reassign a fresh dict so SQLAlchemy detects the JSON column mutation.
    job.params = updated_params
    await session.commit()
    return effective


def _detect_structure_format(text: str, source_format: Optional[str]) -> str:
    if source_format in {'mmcif', 'cif'}:
        return 'mmcif'
    if source_format == 'pdb':
        return 'pdb'
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if stripped.startswith('data_') or stripped.startswith('loop_') or stripped.startswith('_atom_site.'):
            return 'mmcif'
        return 'pdb'
    return 'mmcif'


def _append_unique(mapping: Dict[str, List[str]], key: str, value: str) -> None:
    if not key or not value or key in {'.', '?'} or value in {'.', '?'}:
        return
    bucket = mapping.setdefault(key, [])
    if value not in bucket:
        bucket.append(value)


def _entity_chain_mappings(block: Any) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    import gemmi

    entity_auth_chains: Dict[str, List[str]] = {}
    entity_label_chains: Dict[str, List[str]] = {}

    atom_table = block.find('_atom_site.', ['label_entity_id', '?auth_asym_id', '?label_asym_id'])
    for row in atom_table:
        eid = gemmi.cif.as_string(row[0]).strip()
        if row.has(1):
            _append_unique(entity_auth_chains, eid, gemmi.cif.as_string(row[1]).strip())
        if row.has(2):
            _append_unique(entity_label_chains, eid, gemmi.cif.as_string(row[2]).strip())

    poly_table = block.find('_entity_poly.', ['entity_id', '?pdbx_strand_id'])
    for row in poly_table:
        eid = gemmi.cif.as_string(row[0]).strip()
        if row.has(1):
            strands = gemmi.cif.as_string(row[1])
            for strand in strands.split(','):
                _append_unique(entity_auth_chains, eid, strand.strip())

    asym_table = block.find('_struct_asym.', ['id', 'entity_id'])
    for row in asym_table:
        asym_id = gemmi.cif.as_string(row[0]).strip()
        eid = gemmi.cif.as_string(row[1]).strip()
        _append_unique(entity_label_chains, eid, asym_id)

    return entity_auth_chains, entity_label_chains


def build_display_mmcif(
    raw_bytes: bytes,
    chain_labels: Mapping[str, str],
    *,
    source_format: Optional[str] = None,
    block_name: Optional[str] = None,
) -> bytes:
    """Build an in-memory display mmCIF with ``_entity.pdbx_description`` populated.

    Operates exclusively on in-memory bytes; never reads or writes disk paths.
    Raw on-disk prediction files remain byte-identical.
    """
    import gemmi

    if not raw_bytes:
        raise ValueError('Empty structure payload')
    payload = gzip.decompress(raw_bytes) if raw_bytes[:2] == b'\x1f\x8b' else raw_bytes
    text = payload.decode('utf-8', errors='replace')
    detected = _detect_structure_format(text, source_format)

    if detected == 'pdb':
        structure = gemmi.read_pdb_string(text)
        if len(structure) == 0:
            raise ValueError('PDB payload contains no coordinate models')
        if block_name and not structure.name:
            structure.name = re.sub(r'[^A-Za-z0-9_.-]+', '_', block_name)[:64] or 'structure'
        structure.setup_entities()
        structure.assign_label_seq_id()
        doc = structure.make_mmcif_document()
        block = doc.sole_block()
    else:
        doc = gemmi.cif.read_string(text)
        if len(doc) == 0:
            raise ValueError('mmCIF payload contains no data blocks')
        block = doc[0]
        existing_entity = block.find_mmcif_category('_entity.')
        if not existing_entity or '_entity.id' not in list(existing_entity.tags):
            structure = gemmi.make_structure_from_block(block)
            if len(structure) == 0:
                raise ValueError('mmCIF payload contains no coordinate models')
            structure.setup_entities()
            structure.assign_label_seq_id()
            doc = structure.make_mmcif_document()
            block = doc.sole_block()

    entity_auth_chains, entity_label_chains = _entity_chain_mappings(block)

    clean_labels: Dict[str, str] = {}
    for raw_k, raw_v in (chain_labels or {}).items():
        if isinstance(raw_k, str) and raw_k.strip():
            cleaned = _sanitize_readback_label(raw_v)
            if cleaned:
                clean_labels[raw_k.strip()] = cleaned

    entity_table = block.find_mmcif_category('_entity.')
    if entity_table and '_entity.id' in list(entity_table.tags):
        tags = [tag.split('.', 1)[1] for tag in entity_table.tags]
        rows = [[row[idx] for idx in range(len(tags))] for row in entity_table]
        entity_table.erase()

        if 'pdbx_description' not in tags:
            tags.append('pdbx_description')
            for row in rows:
                row.append('?')

        id_idx = tags.index('id')
        desc_idx = tags.index('pdbx_description')

        for row in rows:
            eid = gemmi.cif.as_string(row[id_idx]).strip()
            matched: List[str] = []
            for cid in entity_auth_chains.get(eid, ()):
                lbl = clean_labels.get(cid)
                if lbl and lbl not in matched:
                    matched.append(lbl)
            if not matched:
                for cid in entity_label_chains.get(eid, ()):
                    lbl = clean_labels.get(cid)
                    if lbl and lbl not in matched:
                        matched.append(lbl)
            if not matched and eid in clean_labels:
                matched.append(clean_labels[eid])
            if matched:
                row[desc_idx] = gemmi.cif.quote(' / '.join(matched))

        loop = block.init_mmcif_loop('_entity.', tags)
        for row in rows:
            loop.add_row(row)

    return doc.as_string().encode('utf-8')
